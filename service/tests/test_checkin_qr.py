"""QR check-in: encrypted PINs, rotating room codes, attendee passes and their API."""

from __future__ import annotations

import base64
import importlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any

import pytest
from django.apps import apps as global_apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from engage import secret_store
from engage.accounts.models import User
from engage.events import checkin
from engage.events.models import Attendance, CheckInAttempt, Event, EventQuestion, Registration
from engage.events.services import (
    CHECKIN_CODE_EXPIRED,
    CHECKIN_CODE_REFUSED,
    CHECKIN_MAX_FAILURES,
    CHECKIN_NEEDS_RSVP,
    CHECKIN_NOT_GENERATED,
    add_event_question,
    check_in_registration,
    check_in_with_pass,
    create_event,
    current_checkin_display,
    pass_for_registration,
    publish_event,
    register_for_event,
    revealed_checkin_pin,
    rotate_checkin_pin,
    self_check_in,
    void_attendance,
)
from engage.organizations.models import Organization
from test_api import auth_header_for_user

MIGRATION_MODULE = "engage.events.migrations.0008_checkin_secret_encryption"
FIXED_SECRET = b"\x07" * 32
START = datetime(2030, 6, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def staff(db: None) -> User:
    return User.objects.create_user(
        email="qr-staff@example.edu", display_name="Officer", is_staff=True
    )


@pytest.fixture
def organization(staff: User) -> Organization:
    return Organization.objects.create(slug="robotics", name="Robotics", created_by=staff)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """Pin ``timezone.now`` so windows and expiries are deterministic.

    Returns:
        A function that sets the instant every service sees next.
    """

    def set_now(instant: datetime) -> None:
        monkeypatch.setattr(timezone, "now", lambda: instant)

    set_now(START)
    return set_now


@pytest.fixture
def live_event(staff: User, organization: Organization, clock: Callable[[datetime], None]) -> Event:
    """A published event whose check-in window is open at START."""
    event = create_event(
        staff,
        organization,
        title="Robotics night",
        starts_at=START + timedelta(minutes=10),
        ends_at=START + timedelta(hours=3),
    )
    return publish_event(staff, event)


def _user(email: str) -> User:
    return User.objects.create_user(email=email, display_name=email.split("@")[0])


def _code_at(event: Event, instant: datetime) -> str:
    """Return the room code the officer's screen shows at an instant."""
    secret = base64.urlsafe_b64decode(secret_store.decrypt(event.checkin_secret).encode("ascii"))
    return checkin.code_for_window(secret, checkin.window_index(instant))


# Pure helpers


def test_room_code_is_eight_base32_characters_and_changes_each_window() -> None:
    codes = [checkin.code_for_window(FIXED_SECRET, window) for window in range(4)]
    assert all(len(code) == checkin.CODE_LENGTH for code in codes)
    assert all(set(code) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567") for code in codes)
    assert len(set(codes)) == 4


def test_seconds_remaining_counts_down_within_a_thirty_second_window() -> None:
    assert checkin.seconds_remaining(START) == 30
    assert checkin.seconds_remaining(START + timedelta(seconds=29)) == 1
    assert checkin.seconds_remaining(START + timedelta(seconds=30)) == 30


@pytest.mark.parametrize(
    ("submitted", "expected"),
    [
        ("abcd2345", "ABCD2345"),
        (" ABCD-2345 ", "ABCD2345"),
        ("ABCD 2345", "ABCD2345"),
        ("ABCD234", ""),
        ("ABCD23456", ""),
        ("ABCD2340", ""),
        ("ABCD234!", ""),
        (12345678, ""),
        (None, ""),
    ],
)
def test_normalise_code_accepts_hand_typed_codes_and_rejects_malformed_ones(
    submitted: object, expected: str
) -> None:
    assert checkin.normalise_code(submitted) == expected


def test_pass_token_round_trips_and_is_short_enough_for_a_qr_code() -> None:
    registration_id = uuid.uuid4()
    event_id = uuid.uuid4()
    token = checkin.issue_pass(registration_id, event_id, int(START.timestamp()) + 60)
    assert len(token) <= 72
    claims = checkin.read_pass(token, START)
    assert claims is not None
    assert claims.registration_id == registration_id
    assert claims.event_id == event_id


def test_pass_token_is_refused_once_expired_or_altered() -> None:
    registration_id = uuid.uuid4()
    event_id = uuid.uuid4()
    token = checkin.issue_pass(registration_id, event_id, int(START.timestamp()) + 60)
    assert checkin.read_pass(token, START + timedelta(seconds=60)) is None
    flipped = token[:5] + ("A" if token[5] != "A" else "B") + token[6:]
    assert checkin.read_pass(flipped, START) is None
    assert checkin.read_pass(token[:-2], START) is None
    assert checkin.read_pass(None, START) is None
    assert checkin.read_pass("é" * 70, START) is None


def test_passes_survive_a_secret_key_rotation_only_while_the_old_key_is_a_fallback(
    settings: Any,
) -> None:
    token = checkin.issue_pass(uuid.uuid4(), uuid.uuid4(), int(START.timestamp()) + 60)
    old_key = settings.SECRET_KEY
    settings.SECRET_KEY = "rotated-secret-key-for-tests"
    settings.SECRET_KEY_FALLBACKS = [old_key]
    assert checkin.read_pass(token, START) is not None
    settings.SECRET_KEY_FALLBACKS = []
    assert checkin.read_pass(token, START) is None


# Encryption at rest


@pytest.mark.django_db
def test_stored_pin_and_secret_are_ciphertext_and_readable_by_managers(
    live_event: Event,
) -> None:
    raw_pin, raw_secret = Event.objects.values_list("checkin_pin", "checkin_secret").get(
        pk=live_event.pk
    )
    assert not raw_pin.isdigit()
    assert raw_pin.startswith("gAAAA")
    assert raw_secret.startswith("gAAAA")
    pin = revealed_checkin_pin(live_event)
    assert len(pin) == 6 and pin.isdigit()


@pytest.mark.django_db
def test_event_created_without_a_key_has_blank_values_and_refuses_check_in(
    staff: User, organization: Organization, clock: Callable[[datetime], None]
) -> None:
    with override_settings(ENGAGE_SECRETS_KEYS=()):
        event = create_event(
            staff,
            organization,
            title="No key yet",
            starts_at=START + timedelta(minutes=10),
            ends_at=START + timedelta(hours=3),
        )
        assert event.checkin_pin == ""
        assert event.checkin_secret == ""
        publish_event(staff, event)
        with pytest.raises(ValidationError):
            current_checkin_display(staff, event)
        with pytest.raises(ValidationError, match="Invalid check-in PIN"):
            self_check_in(_user("nokey@example.edu"), event, "123456")
        with pytest.raises(ValidationError):
            rotate_checkin_pin(staff, event)


@pytest.mark.django_db
def test_unreadable_stored_values_refuse_check_in_without_a_server_error(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    other_key = secret_store.generate_key()
    with override_settings(ENGAGE_SECRETS_KEYS=(other_key,)):
        learner = _user("unreadable@example.edu")
        with pytest.raises(ValidationError, match="Invalid check-in PIN"):
            self_check_in(learner, live_event, "123456")
        with pytest.raises(ValidationError, match=CHECKIN_NOT_GENERATED):
            current_checkin_display(staff, live_event)


# Room codes


@pytest.mark.django_db
def test_current_and_previous_window_codes_are_accepted_and_older_ones_refused(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    window_start = START
    clock(window_start)
    display = current_checkin_display(staff, live_event)
    assert display.code == _code_at(live_event, window_start)
    assert display.seconds_remaining == 30

    clock(window_start + timedelta(seconds=29))
    assert self_check_in(_user("late-in-window@example.edu"), live_event, code=display.code)

    clock(window_start + timedelta(seconds=30))
    previous_window_code = display.code
    assert self_check_in(_user("previous@example.edu"), live_event, code=previous_window_code)

    clock(window_start + timedelta(seconds=60))
    with pytest.raises(ValidationError) as expired:
        self_check_in(_user("expired@example.edu"), live_event, code=previous_window_code)
    assert str(expired.value.messages[0]) == CHECKIN_CODE_EXPIRED


@pytest.mark.django_db
def test_a_code_for_the_next_window_is_not_accepted_early(
    live_event: Event, clock: Callable[[datetime], None]
) -> None:
    clock(START)
    next_window_code = _code_at(live_event, START + timedelta(seconds=30))
    with pytest.raises(ValidationError) as refused:
        self_check_in(_user("early-code@example.edu"), live_event, code=next_window_code)
    assert str(refused.value.messages[0]) == CHECKIN_CODE_REFUSED


@pytest.mark.django_db
def test_wrong_and_long_expired_codes_get_the_same_generic_refusal(
    live_event: Event, clock: Callable[[datetime], None]
) -> None:
    clock(START)
    refusals = []
    stale_code = _code_at(live_event, START - timedelta(minutes=5))
    for index, submitted in enumerate(("AAAAAAAA", stale_code)):
        with pytest.raises(ValidationError) as refused:
            self_check_in(_user(f"generic-{index}@example.edu"), live_event, code=submitted)
        refusals.append(str(refused.value.messages[0]))
    assert refusals == [CHECKIN_CODE_REFUSED, CHECKIN_CODE_REFUSED]


@pytest.mark.django_db
def test_codes_from_the_last_few_minutes_say_so_and_never_count_as_failures(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    stale_code = _code_at(live_event, START - timedelta(minutes=2))
    # Photographed screens are scanned again and again. Far more stale scans than the event-wide
    # cap allows must not lock out someone who scans the current code.
    for index in range(11):
        scanner = _user(f"stale-{index}@example.edu")
        for _ in range(CHECKIN_MAX_FAILURES):
            with pytest.raises(ValidationError) as expired:
                self_check_in(scanner, live_event, code=stale_code)
            assert str(expired.value.messages[0]) == CHECKIN_CODE_EXPIRED
    assert not CheckInAttempt.objects.filter(event=live_event, failed_count__gt=0).exists()
    good_code = current_checkin_display(staff, live_event).code
    assert self_check_in(_user("on-time@example.edu"), live_event, code=good_code)


@pytest.mark.django_db
def test_codes_are_case_and_spacing_tolerant(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    code = current_checkin_display(staff, live_event).code
    hand_typed = f"{code[:4].lower()} {code[4:].lower()}"
    attendance = self_check_in(_user("typed@example.edu"), live_event, code=hand_typed)
    assert attendance.checked_in_at == START


@pytest.mark.django_db
def test_codes_are_bound_to_their_event(
    staff: User, organization: Organization, clock: Callable[[datetime], None]
) -> None:
    clock(START)
    first = create_event(
        staff,
        organization,
        title="First",
        starts_at=START + timedelta(minutes=10),
        ends_at=START + timedelta(hours=3),
    )
    second = create_event(
        staff,
        organization,
        title="Second",
        starts_at=START + timedelta(minutes=10),
        ends_at=START + timedelta(hours=3),
    )
    first = publish_event(staff, first)
    second = publish_event(staff, second)
    code_for_first = current_checkin_display(staff, first).code
    with pytest.raises(ValidationError):
        self_check_in(_user("cross@example.edu"), second, code=code_for_first)


@pytest.mark.django_db
def test_rotating_the_pin_retires_the_room_code_on_screen(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    old_code = current_checkin_display(staff, live_event).code
    rotate_checkin_pin(staff, live_event)
    live_event.refresh_from_db()
    with pytest.raises(ValidationError):
        self_check_in(_user("after-rotate@example.edu"), live_event, code=old_code)
    new_code = current_checkin_display(staff, live_event).code
    assert self_check_in(_user("new-code@example.edu"), live_event, code=new_code)


@pytest.mark.django_db
def test_pin_and_code_cannot_both_be_sent(
    live_event: Event, clock: Callable[[datetime], None]
) -> None:
    clock(START)
    with pytest.raises(ValidationError, match="not both"):
        self_check_in(
            _user("both@example.edu"),
            live_event,
            revealed_checkin_pin(live_event),
            code="ABCD2345",
        )


@pytest.mark.django_db
def test_wrong_codes_share_the_pin_throttle(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    good_code = current_checkin_display(staff, live_event).code
    learner = _user("guesser-code@example.edu")
    wrong = "AAAAAAAA" if good_code != "AAAAAAAA" else "BBBBBBBB"
    for _ in range(5):
        with pytest.raises(ValidationError, match="expired or is not valid"):
            self_check_in(learner, live_event, code=wrong)
    assert CheckInAttempt.objects.get(event=live_event, user=learner).failed_count == 5
    with pytest.raises(ValidationError):
        self_check_in(learner, live_event, code=good_code)
    clock(START + timedelta(minutes=10))
    assert self_check_in(
        learner, live_event, code=_code_at(live_event, START + timedelta(minutes=10))
    )


@pytest.mark.django_db
def test_codes_and_pins_share_the_event_wide_failure_cap(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    good_code = current_checkin_display(staff, live_event).code
    for index in range(11):
        guesser = _user(f"crowd-{index}@example.edu")
        for _ in range(5):
            with pytest.raises(ValidationError):
                self_check_in(
                    guesser, live_event, code="AAAAAAAA" if good_code[0] != "A" else "BBBBBBBB"
                )
    # The event-wide cap now refuses even the correct code for a new attendee.
    with pytest.raises(ValidationError):
        self_check_in(_user("bystander@example.edu"), live_event, code=good_code)


@pytest.mark.django_db
def test_display_is_for_managers_of_published_events_only(
    staff: User, organization: Organization, clock: Callable[[datetime], None], live_event: Event
) -> None:
    clock(START)
    learner = _user("display-learner@example.edu")
    with pytest.raises(PermissionDenied):
        current_checkin_display(learner, live_event)
    draft = create_event(
        staff,
        organization,
        title="Draft",
        starts_at=START + timedelta(days=1),
        ends_at=START + timedelta(days=1, hours=2),
    )
    with pytest.raises(ValidationError, match="published events only"):
        current_checkin_display(staff, draft)


# Attendee passes


@pytest.mark.django_db
def test_registrant_pass_checks_in_once_and_is_refused_after_void(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    attendee = _user("pass-holder@example.edu")
    register_for_event(live_event, attendee)
    issued = pass_for_registration(attendee, live_event)
    assert issued.expires_at == live_event.ends_at

    attendance = check_in_with_pass(staff, live_event, issued.token)
    assert attendance.checked_in_by == staff
    assert attendance.checked_in_at == START

    void_attendance(staff, attendance)
    with pytest.raises(ValidationError, match="restored explicitly"):
        check_in_with_pass(staff, live_event, issued.token)


@pytest.mark.django_db
def test_pass_is_refused_for_other_events_forged_tokens_and_after_the_event(
    live_event: Event, clock: Callable[[datetime], None], staff: User, organization: Organization
) -> None:
    clock(START)
    attendee = _user("pass-scope@example.edu")
    register_for_event(live_event, attendee)
    token = pass_for_registration(attendee, live_event).token

    other = create_event(
        staff,
        organization,
        title="Other",
        starts_at=START + timedelta(minutes=10),
        ends_at=START + timedelta(hours=3),
    )
    publish_event(staff, other)
    with pytest.raises(ValidationError, match="not valid for this event"):
        check_in_with_pass(staff, other, token)

    tampered = token[:5] + ("A" if token[5] != "A" else "B") + token[6:]
    with pytest.raises(ValidationError, match="not valid for this event"):
        check_in_with_pass(staff, live_event, tampered)

    clock(live_event.ends_at)
    with pytest.raises(ValidationError, match="not valid for this event"):
        check_in_with_pass(staff, live_event, token)
    with pytest.raises(ValidationError, match="has ended"):
        pass_for_registration(attendee, live_event)


@pytest.mark.django_db
def test_pass_is_issued_only_to_active_registrants(
    live_event: Event, clock: Callable[[datetime], None]
) -> None:
    clock(START)
    stranger = _user("no-seat@example.edu")
    with pytest.raises(PermissionDenied):
        pass_for_registration(stranger, live_event)

    cancelled = _user("cancelled@example.edu")
    registration = register_for_event(live_event, cancelled)
    registration.status = Registration.Status.CANCELLED
    registration.save(update_fields=["status"])
    with pytest.raises(PermissionDenied):
        pass_for_registration(cancelled, live_event)


@pytest.mark.django_db
def test_non_manager_cannot_check_in_with_a_pass(
    live_event: Event, clock: Callable[[datetime], None]
) -> None:
    clock(START)
    attendee = _user("self-scanner@example.edu")
    register_for_event(live_event, attendee)
    token = pass_for_registration(attendee, live_event).token
    with pytest.raises(PermissionDenied):
        check_in_with_pass(attendee, live_event, token)
    assert not Attendance.objects.filter(registration__user=attendee).exists()


@pytest.mark.django_db
def test_voided_registration_needs_an_explicit_restore_before_manager_check_in(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    attendee = _user("direct@example.edu")
    registration = register_for_event(live_event, attendee)
    attendance = check_in_registration(staff, registration)
    void_attendance(staff, attendance)
    with pytest.raises(ValidationError, match="restored explicitly"):
        check_in_registration(staff, registration)


# API


@pytest.fixture
def api() -> APIClient:
    return APIClient()


@pytest.mark.django_db
def test_api_self_check_in_accepts_a_room_code_and_refuses_expired_ones(
    api: APIClient, live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    code = current_checkin_display(staff, live_event).code
    learner = _user("api-learner@example.edu")
    url = f"/api/v1/events/{live_event.pk}/self-check-in/"
    response = api.post(url, {"code": code}, format="json", **auth_header_for_user(learner))
    assert response.status_code == 200
    assert response.json()["checked_in_at"] is not None

    clock(START + timedelta(minutes=5))
    stale = api.post(
        url,
        {"code": code},
        format="json",
        **auth_header_for_user(_user("api-stale@example.edu")),
    )
    assert stale.status_code == 400
    assert CHECKIN_CODE_REFUSED in str(stale.json())


@pytest.mark.django_db
def test_walk_in_check_in_asks_for_required_questions_only_after_the_code_matches(
    staff: User, live_event: Event, clock: Callable[[datetime], None]
) -> None:
    """A walk-in with no RSVP is told to answer the questions, once the code has matched."""
    add_event_question(
        staff, live_event, kind=EventQuestion.Kind.CHECKBOX_ACK, label="I agree", required=True
    )
    clock(START)
    code = current_checkin_display(staff, live_event).code
    walker = _user("walk-in@example.edu")

    with pytest.raises(ValidationError) as wrong:
        self_check_in(walker, live_event, code="ZZZZZZZZ")
    assert wrong.value.messages == [CHECKIN_CODE_REFUSED]

    with pytest.raises(ValidationError) as refused:
        self_check_in(walker, live_event, code=code)
    assert refused.value.messages == [CHECKIN_NEEDS_RSVP]
    assert not Registration.objects.filter(event=live_event, user=walker).exists()


@pytest.mark.django_db
def test_api_display_returns_code_pin_and_countdown_to_managers_only(
    api: APIClient, live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START + timedelta(seconds=7))
    url = f"/api/v1/events/{live_event.pk}/checkin-display/"
    learner = _user("display-api@example.edu")
    assert api.get(url, **auth_header_for_user(learner)).status_code == 403

    response = api.get(url, **auth_header_for_user(staff))
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    assert set(body) == {"code", "pin", "seconds_remaining"}
    assert body["seconds_remaining"] == 23
    assert body["pin"] == revealed_checkin_pin(live_event)
    assert body["code"] == _code_at(live_event, START + timedelta(seconds=7))


@pytest.mark.django_db
def test_api_pass_and_pass_check_in_follow_the_permission_rules(
    api: APIClient, live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    attendee = _user("api-pass@example.edu")
    register_for_event(live_event, attendee)
    pass_url = f"/api/v1/events/{live_event.pk}/pass/"
    checkin_url = f"/api/v1/events/{live_event.pk}/check-in/"

    stranger = _user("api-stranger@example.edu")
    assert api.get(pass_url, **auth_header_for_user(stranger)).status_code == 403

    issued = api.get(pass_url, **auth_header_for_user(attendee))
    assert issued.status_code == 200
    token = issued.json()["token"]
    assert "expires_at" in issued.json()

    assert (
        api.post(
            checkin_url, {"pass_token": token}, format="json", **auth_header_for_user(attendee)
        ).status_code
        == 403
    )
    scanned = api.post(
        checkin_url, {"pass_token": token}, format="json", **auth_header_for_user(staff)
    )
    assert scanned.status_code == 200
    assert scanned.json()["checked_in_at"] is not None

    both = api.post(
        checkin_url,
        {"pass_token": token, "pin": "123456"},
        format="json",
        **auth_header_for_user(staff),
    )
    assert both.status_code == 400


@pytest.mark.django_db
def test_api_detail_shows_the_decrypted_pin_only_to_managers(
    api: APIClient, live_event: Event, staff: User
) -> None:
    url = f"/api/v1/events/{live_event.pk}/"
    manager_view = api.get(url, **auth_header_for_user(staff)).json()
    assert manager_view["checkin_pin"] == revealed_checkin_pin(live_event)
    learner_view = api.get(url, **auth_header_for_user(_user("view@example.edu"))).json()
    assert learner_view["checkin_pin"] == ""


@pytest.mark.django_db
@override_settings(ENGAGE_SECRETS_KEYS=())
def test_officer_generate_pin_without_a_key_asks_an_administrator(
    api: APIClient, live_event: Event, staff: User
) -> None:
    response = api.post(
        f"/api/v1/events/{live_event.pk}/rotate-pin/", **auth_header_for_user(staff)
    )
    assert response.status_code == 400
    assert "An administrator must set a valid ENGAGE_SECRETS_KEY" in response.json()[0]


# Migration and key rotation


@pytest.mark.django_db
def test_migration_encrypts_existing_pins_and_gives_every_event_a_secret(
    live_event: Event,
) -> None:
    Event.objects.filter(pk=live_event.pk).update(checkin_pin="482913", checkin_secret="")
    module = importlib.import_module(MIGRATION_MODULE)
    module.encrypt_checkin_values(global_apps, None)
    module.encrypt_checkin_values(global_apps, None)  # idempotent: nothing is encrypted twice

    raw_pin, raw_secret = Event.objects.values_list("checkin_pin", "checkin_secret").get(
        pk=live_event.pk
    )
    assert secret_store.decrypt(raw_pin) == "482913"
    assert raw_secret
    assert secret_store.decrypt(raw_secret)

    module.decrypt_checkin_values(global_apps, None)
    assert Event.objects.values_list("checkin_pin", flat=True).get(pk=live_event.pk) == "482913"


@pytest.mark.django_db
def test_migration_stops_before_changing_anything_when_no_key_is_set(
    live_event: Event,
) -> None:
    Event.objects.filter(pk=live_event.pk).update(checkin_pin="482913", checkin_secret="")
    module = importlib.import_module(MIGRATION_MODULE)
    with override_settings(ENGAGE_SECRETS_KEYS=()):
        with pytest.raises(RuntimeError, match="must be encrypted"):
            module.encrypt_checkin_values(global_apps, None)
    assert Event.objects.values_list("checkin_pin", flat=True).get(pk=live_event.pk) == "482913"


@pytest.mark.django_db
def test_key_rotation_reencrypts_event_pins_and_room_code_secrets(
    live_event: Event, clock: Callable[[datetime], None], staff: User
) -> None:
    clock(START)
    old_key = secret_store.generate_key()
    new_key = secret_store.generate_key()
    with override_settings(ENGAGE_SECRETS_KEYS=(old_key,)):
        Event.objects.filter(pk=live_event.pk).update(
            checkin_pin=secret_store.encrypt("482913"),
            checkin_secret=secret_store.encrypt("c2VjcmV0"),
        )
    with override_settings(ENGAGE_SECRETS_KEYS=(new_key, old_key)):
        call_command("engage_reencrypt_secrets", stdout=StringIO())
    with override_settings(ENGAGE_SECRETS_KEYS=(new_key,)):
        event = Event.objects.get(pk=live_event.pk)
        assert revealed_checkin_pin(event) == "482913"
        assert secret_store.decrypt(event.checkin_secret) == "c2VjcmV0"

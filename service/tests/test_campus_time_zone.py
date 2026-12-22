"""A campus time zone moves the campus day, and leaves the API, webhooks and logs in UTC."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.badges.models import BadgeAward, BadgeClass, BadgeEvaluationRun
from engage.badges.services import evaluate_badges, run_daily_badge_evaluation
from engage.events.models import Event
from engage.events.services import (
    cancel_registration,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
)
from engage.integrations.models import WebhookEventType
from engage.integrations.services import WEBHOOK_DELIVER_JOB, create_webhook_endpoint
from engage.jobs.models import Job
from engage.media.models import MediaAsset
from engage.organizations.models import Membership, Organization, RecordShare, Term
from engage.organizations.services import (
    _clubs_owing_renewal,
    create_membership_for_staff,
    create_organization,
    current_term,
    end_expired_officer_terms,
    open_renewal_window_if_due,
    renewal_grace_ends_on,
)

LOS_ANGELES = "America/Los_Angeles"
DUBAI = "Asia/Dubai"

# A date and time in any JSON body, with whatever offset it carries.
_TIME = re.compile(r'"\d{4}-\d\d-\d\dT[^"]*"')


@pytest.fixture(params=[LOS_ANGELES, DUBAI])
def campus(request: pytest.FixtureRequest, settings: Any) -> ZoneInfo:
    """Set the campus zone: one west of UTC, then one east of it.

    Returns:
        The campus zone.
    """
    settings.TIME_ZONE = request.param
    return ZoneInfo(request.param)


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff who run the club and its events."""
    return User.objects.create_user(email="zone-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """A listed club."""
    return create_organization(staff, slug="zone-club", name="Zone Club")


@pytest.fixture
def api(staff: User) -> APIClient:
    """An API client signed in as campus staff."""
    client = APIClient()
    client.force_authenticate(user=staff)
    return client


@pytest.fixture
def set_now(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """Return a function that stops the clock at an instant."""
    return lambda instant: monkeypatch.setattr(timezone, "now", lambda: instant)


def _body(club: Organization, **extra: Any) -> dict[str, Any]:
    """Return a request body for a two-hour event, with any fields replaced."""
    return {
        "organization": str(club.pk),
        "title": "Night hike",
        "starts_at": "2030-10-01T12:00:00Z",
        "ends_at": "2030-10-01T14:00:00Z",
        **extra,
    }


def _assert_utc(text: str) -> None:
    """Check that a JSON text holds times and that every one of them ends in Z."""
    times = _TIME.findall(text)
    assert times
    assert [time for time in times if not time.endswith('Z"')] == []


@pytest.mark.django_db
def test_api_times_are_utc_after_a_write_and_after_a_read(
    api: APIClient, club: Organization, campus: ZoneInfo
) -> None:
    """A write answers with the row it just changed, and a read with a row from the database."""
    created = api.post("/api/v1/events/", _body(club), format="json")
    url = f"/api/v1/events/{created.json()['id']}/"
    changed = api.patch(url, {"starts_at": "2030-10-01T15:30:00+04:00"}, format="json")

    assert (created.status_code, changed.status_code) == (201, 200)
    assert created.json()["starts_at"] == "2030-10-01T12:00:00Z"
    assert changed.json()["starts_at"] == "2030-10-01T11:30:00Z"
    Event.objects.update(status=Event.Status.PUBLISHED)
    for response in (created, changed, api.get(url), api.get("/api/v1/events/")):
        _assert_utc(response.content.decode())


@pytest.mark.django_db
def test_an_offer_expiry_built_outside_the_serializer_fields_is_utc(
    staff: User, club: Organization, campus: ZoneInfo
) -> None:
    event = create_event(
        staff,
        club,
        title="One seat",
        starts_at=datetime(2030, 10, 1, 12, tzinfo=UTC),
        ends_at=datetime(2030, 10, 1, 14, tzinfo=UTC),
        capacity=1,
        waitlist_enabled=True,
        waitlist_mode=Event.WaitlistMode.OFFER,
    )
    Event.objects.filter(pk=event.pk).update(status=Event.Status.PUBLISHED)
    event.refresh_from_db()
    first, second = (User.objects.create_user(email=f"zone-{n}@example.edu") for n in (1, 2))
    seat = register_for_event(event, first)
    register_for_event(event, second)
    cancel_registration(first, seat)
    client = APIClient()
    client.force_authenticate(user=second)

    body = client.get(f"/api/v1/events/{event.pk}/").json()

    assert body["offer_expires_at"].endswith("Z")


@pytest.mark.django_db
def test_a_time_without_an_offset_is_read_as_campus_time(
    api: APIClient, club: Organization, campus: ZoneInfo
) -> None:
    body = _body(club, starts_at="2030-10-01T18:00:00", ends_at="2030-10-01T20:00:00")

    created = api.post("/api/v1/events/", body, format="json").json()

    assert datetime.fromisoformat(created["starts_at"]) == datetime(2030, 10, 1, 18, tzinfo=campus)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("zone", "value"),
    [(DUBAI, "0001-01-01T00:00:00"), (LOS_ANGELES, "9999-12-31T23:59:59")],
)
def test_a_campus_time_outside_the_range_of_utc_is_a_bad_request(
    api: APIClient, club: Organization, settings: Any, zone: str, value: str
) -> None:
    settings.TIME_ZONE = zone

    response = api.post("/api/v1/events/", _body(club, starts_at=value), format="json")

    assert response.status_code == 400
    assert "starts_at" in response.json()


@pytest.mark.django_db
def test_webhook_times_are_utc_after_an_api_edit_and_an_admin_edit(
    api: APIClient,
    admin_client: Client,
    staff: User,
    club: Organization,
    campus: ZoneInfo,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """The admin form gives times in the campus zone, and the webhook body still writes UTC."""
    create_webhook_endpoint(
        staff, name="Hook", url="https://8.8.8.8/hook", events=list(WebhookEventType.values)
    )
    event_id = api.post("/api/v1/events/", _body(club), format="json").json()["id"]
    Event.objects.filter(pk=event_id).update(status=Event.Status.PUBLISHED)
    form = {
        "organization": str(club.pk),
        "title": "Night hike",
        "category": "workshop",
        "status": "published",
        "audience": "campus",
        "starts_at_0": "2030-10-03",
        "starts_at_1": "18:00:00",
        "ends_at_0": "2030-10-03",
        "ends_at_1": "20:00:00",
        "timezone": "UTC",
        "waitlist_mode": "auto",
        "offer_hours": "24",
    }

    with django_capture_on_commit_callbacks(execute=True):
        api.patch(f"/api/v1/events/{event_id}/", {"starts_at": "2030-10-01T11:00:00Z"}, "json")
        saved = admin_client.post(reverse("admin:events_event_change", args=[event_id]), form)

    assert saved.status_code == 302
    bodies = [
        json.loads(job.payload["body"])["data"]
        for job in Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).order_by("created_at", "pk")
    ]
    admin_start = datetime(2030, 10, 3, 18, tzinfo=campus).astimezone(UTC)
    assert [body["starts_at"] for body in bodies] == [
        "2030-10-01T11:00:00+00:00",
        admin_start.isoformat(),
    ]
    assert Event.objects.get(pk=event_id).starts_at == admin_start


@pytest.mark.django_db
def test_a_series_date_across_a_clock_change_keeps_its_real_length(
    api: APIClient, club: Organization, settings: Any
) -> None:
    """01:00 to 04:00 on the clock is two hours when the clocks go forward in between."""
    settings.TIME_ZONE = LOS_ANGELES
    body = _body(
        club,
        rrule="FREQ=WEEKLY;BYDAY=SU;COUNT=2",
        starts_at="2030-03-10T01:00:00-08:00",
        ends_at="2030-03-10T04:00:00-07:00",
        timezone=LOS_ANGELES,
    )

    created = api.post("/api/v1/event-series/", body, format="json")

    assert created.status_code == 201, created.content
    assert created.json()["duration_minutes"] == 120


@pytest.mark.django_db
def test_an_officer_keeps_a_seat_until_local_midnight_after_its_last_day(
    staff: User, club: Organization, campus: ZoneInfo, set_now: Callable[[datetime], None]
) -> None:
    officer = User.objects.create_user(email="zone-officer@example.edu")
    membership = create_membership_for_staff(staff, club, officer, role=Membership.Role.OFFICER)
    Membership.objects.filter(pk=membership.pk).update(ends_on=date(2026, 11, 20))

    set_now(datetime(2026, 11, 20, 23, 59, tzinfo=campus))
    assert end_expired_officer_terms() == 0

    set_now(datetime(2026, 11, 21, 0, 0, tzinfo=campus))
    assert end_expired_officer_terms() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("opened_at", [(23, 30), (0, 30)])
def test_a_renewal_window_opens_and_counts_on_the_campus_day(
    staff: User, campus: ZoneInfo, set_now: Callable[[datetime], None], opened_at: tuple[int, int]
) -> None:
    """One of the two times is on another UTC day: late evening in the west, early in the east."""
    day = date(2026, 11, 20)
    term = Term.objects.create(name="Short", starts_on=day, ends_on=day + timedelta(days=1))
    set_now(datetime(2026, 11, 20, *opened_at, tzinfo=campus))

    assert current_term() == term
    assert open_renewal_window_if_due() == term

    term.refresh_from_db()
    assert renewal_grace_ends_on(term) == day + timedelta(days=30)


@pytest.mark.django_db
def test_a_club_owes_a_renewal_when_it_was_created_before_the_first_campus_day(
    staff: User, club: Organization, campus: ZoneInfo
) -> None:
    term = Term.objects.create(
        name="Autumn", starts_on=date(2026, 9, 1), ends_on=date(2026, 12, 18)
    )
    midnight = datetime(2026, 9, 1, tzinfo=campus)

    Organization.objects.filter(pk=club.pk).update(created_at=midnight - timedelta(minutes=30))
    assert list(_clubs_owing_renewal(term)) == [club]

    Organization.objects.filter(pk=club.pk).update(created_at=midnight + timedelta(minutes=30))
    assert list(_clubs_owing_renewal(term)) == []


@pytest.mark.django_db
def test_badges_and_record_links_use_the_campus_day(
    staff: User, campus: ZoneInfo, set_now: Callable[[datetime], None]
) -> None:
    for day, hour in ((20, 0), (22, 23)):
        moment = datetime(2026, 11, day, hour, 30, tzinfo=campus)
        set_now(moment)
        run_daily_badge_evaluation()
        assert BadgeEvaluationRun.objects.filter(day=moment.date()).exists()
        assert RecordShare(user=staff, expires_at=moment).expires_on == moment.date()
    assert BadgeEvaluationRun.objects.count() == 2


def _own_and_shared_record(api: APIClient) -> tuple[Any, Any, Any]:
    """Return the signed-in user's own record, a new link and the record that the link shows."""
    link = api.post("/api/v1/me/record/shares/", {"expires_in_days": 30}, format="json").json()
    shared = APIClient().get(f"/api/v1{link['path']}/")
    return api.get("/api/v1/me/record/").json(), link, shared.json()


@pytest.mark.django_db
@pytest.mark.parametrize("hour", [0, 23])
def test_a_shared_record_and_the_students_own_page_show_the_same_campus_days(
    api: APIClient,
    staff: User,
    club: Organization,
    campus: ZoneInfo,
    set_now: Callable[[datetime], None],
    hour: int,
) -> None:
    """Just after and just before local midnight, one of which is on another UTC day."""
    moment = datetime(2026, 11, 20, hour, 30, tzinfo=campus)
    day = moment.date()
    # The item is on the edge of the term, so the wrong day would put it under "Other".
    term_starts = day if hour == 0 else day - timedelta(days=1)
    term = Term.objects.create(
        name="Fall", starts_on=term_starts, ends_on=term_starts + timedelta(days=1)
    )
    BadgeClass.objects.create(name="Hiker", rule_type=BadgeClass.RuleType.ATTENDED_EVENTS)
    set_now(moment)
    create_membership_for_staff(staff, club, staff)
    starts_at = moment + timedelta(minutes=15)
    ends_at = moment + timedelta(minutes=20)
    event = create_event(staff, club, title="Night hike", starts_at=starts_at, ends_at=ends_at)
    publish_event(staff, event)
    check_in_registration(staff, register_for_event(event, staff), checked_in_at=moment)
    assert evaluate_badges() == 1
    BadgeAward.objects.update(awarded_at=moment)

    own, link, shared = _own_and_shared_record(api)

    for record in (own, shared):
        assert [group["id"] for group in record["terms"]] == [str(term.pk)]
        assert record["terms"][0]["clubs"][0]["joined_on"] == "2026-11-20"
        assert record["terms"][0]["events"][0]["starts_on"] == "2026-11-20"
        assert record["badges"][0]["awarded_on"] == "2026-11-20"
    assert (link["created_on"], link["expires_on"]) == ("2026-11-20", "2026-12-20")
    assert shared["expires_on"] == link["expires_on"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("rule", "counts_from"),
    [
        (BadgeClass.RuleType.OFFICER_TERM, date(2026, 9, 1)),
        (BadgeClass.RuleType.MEMBER_TERMS, date(2026, 10, 25)),
    ],
)
def test_a_shared_record_keeps_badges_given_before_the_campus_zone_was_set(
    api: APIClient,
    staff: User,
    club: Organization,
    campus: ZoneInfo,
    settings: Any,
    set_now: Callable[[datetime], None],
    rule: str,
    counts_from: date,
) -> None:
    """The daily check gave a badge just after midnight UTC, still the day before in the west."""
    term = Term.objects.create(name="Fall", starts_on=date(2026, 9, 1), ends_on=date(2026, 12, 18))
    create_membership_for_staff(staff, club, staff)
    Membership.objects.update(
        role=Membership.Role.OFFICER, term=term, decision_at=datetime(2026, 8, 20, tzinfo=UTC)
    )
    BadgeClass.objects.create(name="Fall badge", rule_type=rule)
    settings.TIME_ZONE = "UTC"
    assert evaluate_badges(today=counts_from - timedelta(days=1)) == 0
    given_at = datetime(counts_from.year, counts_from.month, counts_from.day, 0, 5, tzinfo=UTC)
    set_now(given_at)
    assert evaluate_badges() == 1
    BadgeAward.objects.update(awarded_at=given_at)

    settings.TIME_ZONE = campus.key
    own, _, shared = _own_and_shared_record(api)

    assert [badge["name"] for badge in own["badges"]] == ["Fall badge"]
    assert shared["badges"] == own["badges"]


@pytest.mark.django_db
@pytest.mark.parametrize("hour", [0, 23])
def test_the_badge_image_picker_names_the_campus_upload_day(
    admin_client: Client, club: Organization, campus: ZoneInfo, hour: int
) -> None:
    """The admin shows other times in the campus zone, so this day has to match them."""
    uploaded = datetime(2026, 11, 20, hour, 30, tzinfo=campus).astimezone(UTC)
    page = admin_client.get(reverse("admin:badges_badgeclass_add"))
    field = page.context["adminform"].form.fields["image"]

    label = field.label_from_instance(MediaAsset(organization=club, created_at=uploaded))

    assert label == "Zone Club, uploaded 20 Nov 2026"

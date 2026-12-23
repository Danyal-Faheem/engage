"""Post-event feedback: who may rate, saving, the officer summary and its privacy."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.contrib.admin.models import LogEntry
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.audit.models import AuditEvent
from engage.events.models import Attendance, Event, EventHost, RecordSource, Registration
from engage.events.services import (
    add_co_host,
    cancel_event,
    create_event,
    publish_event,
    remove_co_host,
    restore_attendance,
    update_event,
    void_attendance,
)
from engage.feedback.models import EventFeedback
from engage.feedback.services import (
    delete_feedback,
    feedback_status,
    feedback_summary,
    save_feedback,
)
from engage.integrations.models import ApiScope
from engage.integrations.services import issue_api_token
from engage.organizations.models import Organization
from engage.organizations.services import (
    appoint_officer,
    create_membership_for_staff,
    create_organization,
    remove_officer_role,
)
from test_api import auth_header_for_user

WINDOW_REFUSAL = "Feedback is open for 14 days after the event, for people who checked in."


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user who runs events."""
    return User.objects.create_user(email="fb-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """The hosting club."""
    return create_organization(staff, slug="fb-club", name="Feedback Club")


@pytest.fixture
def learner(db: None) -> User:
    """A student who attended."""
    return User.objects.create_user(email="fb-learner@example.edu")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """Return a function that sets the current time for the services."""

    def move(when: datetime) -> None:
        monkeypatch.setattr(timezone, "now", lambda: when)

    return move


@pytest.fixture
def president(staff: User, club: Organization) -> User:
    """An officer of the hosting club who did not attend."""
    officer = User.objects.create_user(email="fb-president@example.edu")
    appoint_officer(staff, create_membership_for_staff(staff, club, officer), title="President")
    return officer


def _ended_event(
    staff: User, club: Organization, title: str, *, ended_days_ago: float = 1.0
) -> Event:
    """Create and publish an event that ended the given number of days ago."""
    end = timezone.now() - timedelta(days=ended_days_ago)
    draft = create_event(
        staff,
        club,
        title=title,
        starts_at=end - timedelta(hours=2),
        ends_at=end,
    )
    return publish_event(staff, draft)


def _attend(staff: User, event: Event, user: User) -> Registration:
    """Give a person a registration and a check-in on the event."""
    registration = Registration.objects.create(
        event=event, user=user, status=Registration.Status.REGISTERED
    )
    Attendance.objects.create(
        registration=registration,
        checked_in_at=timezone.now(),
        checked_in_by=staff,
    )
    return registration


def _peers(count: int, prefix: str = "fb-peer") -> list[User]:
    """Create ``count`` students with distinct addresses."""
    return [
        User.objects.create_user(
            email=f"{prefix}-{index}@example.edu", display_name=f"Peer {index}"
        )
        for index in range(count)
    ]


def _summary_bytes(viewer: User, event: Event) -> bytes:
    """Return the summary exactly as the API sends it to a manager of the event.

    One changed count is enough to work out one person's answer, so tests compare the bytes.
    """
    response = APIClient().get(_summary_url(event), **auth_header_for_user(viewer))
    assert response.status_code == 200, response.content
    return response.content


def _move_end(officer: User, event: Event, end: datetime) -> None:
    """Have an officer move the end of an event through the API, keeping its length."""
    response = APIClient().patch(
        f"/api/v1/events/{event.pk}/",
        {"starts_at": (end - timedelta(hours=2)).isoformat(), "ends_at": end.isoformat()},
        format="json",
        **auth_header_for_user(officer),
    )
    assert response.status_code == 200, response.content
    event.refresh_from_db()


def _rated_event(staff: User, club: Organization, title: str) -> tuple[Event, list[User]]:
    """Return an event that ended a day ago and the seven attendees who each rated it."""
    event = _ended_event(staff, club, title)
    people = _peers(7)
    for index, person in enumerate(people):
        _attend(staff, event, person)
        save_feedback(person, event, rating=(index % 5) + 1, comment=f"Note {index}")
    return event, people


def test_a_checked_in_student_may_give_feedback_inside_the_window(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Window open", ended_days_ago=13)
    _attend(staff, event, learner)

    status = feedback_status(learner, event)

    assert status.can_give is True
    assert status.rating is None and status.comment == ""
    assert status.closes_at == event.ends_at + timedelta(days=14)


def test_a_student_who_did_not_check_in_cannot_give_feedback(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "No check-in")
    Registration.objects.create(event=event, user=learner, status=Registration.Status.REGISTERED)

    assert feedback_status(learner, event).can_give is False
    with pytest.raises(ValidationError, match="checked in") as excinfo:
        save_feedback(learner, event, rating=4, comment="")
    assert excinfo.value.messages == [WINDOW_REFUSAL]


def test_a_check_in_voided_during_the_event_cannot_give_feedback(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Voided check-in")
    _attend(staff, event, learner)
    Attendance.objects.update(voided_at=event.ends_at - timedelta(minutes=1))

    assert feedback_status(learner, event).can_give is False
    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=4, comment="")


def test_a_check_in_voided_after_the_event_can_still_give_feedback(
    staff: User, club: Organization, president: User, learner: User
) -> None:
    event = _ended_event(staff, club, "Voided afterwards")
    _attend(staff, event, learner)

    void_attendance(president, Attendance.objects.get(registration__user=learner))

    assert feedback_status(learner, event).can_give is True
    save_feedback(learner, event, rating=4, comment="")
    assert feedback_summary(president, event)["response_count"] == 1


def test_moving_the_end_past_a_void_stops_only_those_who_have_not_answered(
    staff: User,
    club: Organization,
    president: User,
    learner: User,
    clock: Callable[[datetime], None],
) -> None:
    event, people = _rated_event(staff, club, "Ended later")
    _attend(staff, event, learner)
    for person in (people[0], learner):
        void_attendance(president, Attendance.objects.get(registration__user=person))
    now = timezone.now() + timedelta(hours=2)
    clock(now)

    _move_end(president, event, now - timedelta(hours=1))

    assert feedback_status(learner, event).can_give is False
    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=1, comment="")
    # An answer that is in the results stays in its author's hands.
    assert feedback_status(people[0], event).can_give is True
    save_feedback(people[0], event, rating=5, comment="Changed after the move")
    summary = feedback_summary(president, event)
    assert summary["response_count"] == len(people)
    assert summary["comments"] is not None and "Changed after the move" in summary["comments"]


def test_feedback_waits_until_the_event_has_ended(
    staff: User, club: Organization, learner: User
) -> None:
    start = timezone.now() + timedelta(hours=1)
    draft = create_event(
        staff,
        club,
        title="Still running",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
    )
    event = publish_event(staff, draft)
    _attend(staff, event, learner)

    assert feedback_status(learner, event).can_give is False
    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=5, comment="too early")


def test_feedback_closes_fourteen_days_after_the_end(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Window shut", ended_days_ago=14.5)
    _attend(staff, event, learner)

    assert feedback_status(learner, event).can_give is False
    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=3, comment="late")


def test_an_imported_event_takes_no_feedback(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Imported gala")
    _attend(staff, event, learner)
    Event.objects.filter(pk=event.pk).update(source=RecordSource.IMPORTED)
    event.refresh_from_db()

    assert feedback_status(learner, event).can_give is False
    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=5, comment="")


def test_a_draft_event_takes_no_feedback(staff: User, club: Organization, learner: User) -> None:
    end = timezone.now() - timedelta(hours=1)
    draft = create_event(
        staff, club, title="Never published", starts_at=end - timedelta(hours=2), ends_at=end
    )
    _attend(staff, draft, learner)

    assert feedback_status(learner, draft).can_give is False
    with pytest.raises(ValidationError):
        save_feedback(learner, draft, rating=2, comment="")


def test_a_cancelled_event_takes_no_feedback(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Cancelled after it ran")
    _attend(staff, event, learner)
    cancelled = cancel_event(staff, event)

    assert cancelled.status == Event.Status.CANCELLED
    assert feedback_status(learner, cancelled).can_give is False
    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=1, comment="")


def test_a_closed_account_is_refused_with_the_closed_message(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Closed account")
    _attend(staff, event, learner)
    learner.is_active = False
    learner.save(update_fields=["is_active"])

    assert feedback_status(learner, event).can_give is False
    with pytest.raises(PermissionDenied, match="closed"):
        save_feedback(learner, event, rating=5, comment="")
    assert not EventFeedback.objects.exists()


def test_saving_twice_keeps_one_row_and_the_latest_answer(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Changed mind")
    _attend(staff, event, learner)

    save_feedback(learner, event, rating=3, comment="  Fine  ")
    save_feedback(learner, event, rating=5, comment="Better than I thought")

    row = EventFeedback.objects.get(event=event, user=learner)
    assert row.rating == 5
    assert row.comment == "Better than I thought"
    status = feedback_status(learner, event)
    assert status.rating == 5 and status.comment == "Better than I thought"


def test_the_comment_is_stripped_and_limited_to_500_characters(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Length limits")
    _attend(staff, event, learner)

    save_feedback(learner, event, rating=4, comment="   " + "a" * 500 + "   ")
    assert len(EventFeedback.objects.get(event=event, user=learner).comment) == 500

    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=4, comment="a" * 501)
    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=4, comment="   " + "a" * 501)


@pytest.mark.parametrize("rating", [0, 6, -1, True, False])
def test_ratings_outside_one_to_five_are_refused(
    staff: User, club: Organization, learner: User, rating: Any
) -> None:
    event = _ended_event(staff, club, f"Rating {rating!r}")
    _attend(staff, event, learner)

    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=rating, comment="")
    assert not EventFeedback.objects.exists()


def test_feedback_stays_visible_after_the_window_closes(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Rated then closed", ended_days_ago=20)
    _attend(staff, event, learner)
    EventFeedback.objects.create(event=event, user=learner, rating=4, comment="Good")

    status = feedback_status(learner, event)

    assert status.can_give is False
    assert status.rating == 4
    assert status.comment == "Good"


def test_officers_and_staff_see_the_summary_and_others_do_not(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Who sees it")
    member = User.objects.create_user(email="fb-member@example.edu")
    create_membership_for_staff(staff, club, member)
    host_officer = User.objects.create_user(email="fb-host-officer@example.edu")
    host_membership = create_membership_for_staff(staff, club, host_officer)
    appoint_officer(staff, host_membership, title="President")
    partner = create_organization(staff, slug="fb-partner", name="Partner Club")
    co_officer = User.objects.create_user(email="fb-co-officer@example.edu")
    co_membership = create_membership_for_staff(staff, partner, co_officer)
    appoint_officer(staff, co_membership, title="Treasurer")
    add_co_host(staff, event, partner)
    outsider = User.objects.create_user(email="fb-outsider@example.edu")

    assert feedback_summary(staff, event)["response_count"] == 0
    assert feedback_summary(host_officer, event)["response_count"] == 0
    assert feedback_summary(co_officer, event)["response_count"] == 0
    with pytest.raises(PermissionDenied):
        feedback_summary(member, event)
    with pytest.raises(PermissionDenied):
        feedback_summary(learner, event)
    with pytest.raises(PermissionDenied):
        feedback_summary(outsider, event)


@pytest.mark.parametrize(("answers", "shown"), [(4, False), (5, True)])
def test_results_appear_only_from_five_responses(
    staff: User, club: Organization, answers: int, shown: bool
) -> None:
    event = _ended_event(staff, club, f"Threshold {answers}")
    for index, person in enumerate(_peers(answers, prefix=f"fb-t{answers}")):
        _attend(staff, event, person)
        save_feedback(person, event, rating=(index % 5) + 1, comment=f"Note {index}")

    summary = feedback_summary(staff, event)

    assert summary["response_count"] == answers
    assert summary["minimum_shown"] == 5
    if shown:
        assert summary["average"] is not None
        assert summary["distribution"] is not None
        assert summary["comments"] is not None
        assert sum(summary["distribution"].values()) == answers
    else:
        assert summary["average"] is None
        assert summary["distribution"] is None
        assert summary["comments"] is None


def test_managers_see_live_results_from_the_moment_the_event_ends(
    staff: User,
    club: Organization,
    president: User,
    learner: User,
    clock: Callable[[datetime], None],
) -> None:
    event = _ended_event(staff, club, "Live results")
    people = [*_peers(4), learner]
    for person in people:
        _attend(staff, event, person)

    clock(event.ends_at - timedelta(microseconds=1))
    for viewer in (president, staff):
        with pytest.raises(ValidationError, match="once the event has ended"):
            feedback_summary(viewer, event)

    # From the end on, each answer shows at once. Fewer than five give their number only.
    clock(event.ends_at)
    for count, person in enumerate(people, start=1):
        save_feedback(person, event, rating=2, comment=f"Note {count}")
        assert json.loads(_summary_bytes(president, event)) == {
            "response_count": count,
            "minimum_shown": 5,
            "average": 2.0 if count == 5 else None,
            "distribution": {"1": 0, "2": 5, "3": 0, "4": 0, "5": 0} if count == 5 else None,
            "comments": [f"Note {n}" for n in range(1, 6)] if count == 5 else None,
        }

    save_feedback(learner, event, rating=5, comment="Changed my mind")
    for viewer in (president, staff):
        assert "Changed my mind" in json.loads(_summary_bytes(viewer, event))["comments"]


def test_moving_the_end_into_the_future_hides_the_results_until_it_has_passed(
    staff: User, club: Organization, president: User, clock: Callable[[datetime], None]
) -> None:
    event, people = _rated_event(staff, club, "Not over after all")
    before = _summary_bytes(president, event)

    new_end = timezone.now() + timedelta(days=3)
    _move_end(president, event, new_end)

    for viewer in (president, staff):
        refused = APIClient().get(_summary_url(event), **auth_header_for_user(viewer))
        assert refused.status_code == 400
        # Not even the number of answers is given away.
        assert "response_count" not in refused.json()
    # Nobody can answer either. The 14 days start again when the event has ended again.
    assert feedback_status(people[0], event).can_give is False
    clock(new_end)
    assert _summary_bytes(president, event) == before
    assert feedback_status(people[0], event).can_give is True
    assert feedback_status(people[0], event).closes_at == new_end + timedelta(days=14)


def test_moving_the_end_two_weeks_back_closes_feedback_and_keeps_the_results(
    staff: User, club: Organization, president: User
) -> None:
    event, people = _rated_event(staff, club, "Closed early")
    before = _summary_bytes(president, event)

    _move_end(president, event, timezone.now() - timedelta(days=14))

    assert feedback_status(people[0], event).can_give is False
    assert _summary_bytes(president, event) == before


def test_the_summary_is_anonymous_and_its_comments_are_sorted(
    staff: User, club: Organization
) -> None:
    event = _ended_event(staff, club, "Anonymous summary")
    people = _peers(6, prefix="fb-anon")
    ratings = [5, 4, 4, 3, 5, 2]
    comments = ["zebra bus", "Apple pie", "", "mango", "banana", "Cherry"]
    for person, rating, text in zip(people, ratings, comments, strict=True):
        _attend(staff, event, person)
        save_feedback(person, event, rating=rating, comment=text)

    summary = feedback_summary(staff, event)

    assert summary["average"] == 3.8
    assert summary["distribution"] == {"1": 0, "2": 1, "3": 1, "4": 2, "5": 2}
    assert summary["comments"] == ["Apple pie", "banana", "Cherry", "mango", "zebra bus"]
    payload = json.dumps(summary)
    for person in people:
        assert person.email not in payload
        assert person.display_name not in payload
        assert str(person.pk) not in payload
    assert str(event.pk) not in payload


def test_an_answer_stays_in_the_results_when_its_author_takes_office_later(
    staff: User, club: Organization
) -> None:
    event, people = _rated_event(staff, club, "Rated, then took office")

    appoint_officer(staff, create_membership_for_staff(staff, club, people[0]), title="Secretary")

    # They can no longer change the answer, but the one they gave as a student still counts.
    assert feedback_status(people[0], event).can_give is False
    assert feedback_summary(staff, event)["response_count"] == len(people)


def test_co_host_and_officer_changes_do_not_change_the_results(
    staff: User, club: Organization, president: User
) -> None:
    event, people = _rated_event(staff, club, "Co-host swap")
    partner = create_organization(staff, slug="fb-swap-partner", name="Swap Partner")
    appoint_officer(
        staff, create_membership_for_staff(staff, partner, people[0]), title="Treasurer"
    )
    member = create_membership_for_staff(staff, club, people[1])
    before = _summary_bytes(president, event)

    add_co_host(president, event, partner)
    assert _summary_bytes(president, event) == before
    remove_co_host(president, event, partner)
    assert _summary_bytes(president, event) == before

    officer = appoint_officer(staff, member, title="Secretary")
    assert _summary_bytes(president, event) == before
    remove_officer_role(staff, officer)
    assert _summary_bytes(president, event) == before


def test_officers_of_the_host_or_a_co_host_cannot_rate_the_event(
    staff: User, club: Organization
) -> None:
    event = _ended_event(staff, club, "Officers refused")
    partner = create_organization(staff, slug="fb-refused-partner", name="Refused Partner")
    add_co_host(staff, event, partner)
    EventHost.objects.update(created_at=event.starts_at)
    host_officer = User.objects.create_user(email="fb-refused-host@example.edu")
    co_officer = User.objects.create_user(email="fb-refused-co@example.edu")
    appoint_officer(
        staff, create_membership_for_staff(staff, club, host_officer), title="President"
    )
    appoint_officer(
        staff, create_membership_for_staff(staff, partner, co_officer), title="Treasurer"
    )
    for officer in (host_officer, co_officer):
        _attend(staff, event, officer)
        assert feedback_status(officer, event).can_give is False
        with pytest.raises(ValidationError, match="Officers of the hosting or co-hosting club"):
            save_feedback(officer, event, rating=4, comment="")

    assert not EventFeedback.objects.filter(event=event).exists()


def test_a_co_host_added_after_the_event_stops_nobody_from_answering(
    staff: User, club: Organization, president: User, learner: User
) -> None:
    event = _ended_event(staff, club, "Late co-host")
    _attend(staff, event, learner)
    partner = create_organization(staff, slug="fb-late-partner", name="Late Partner")
    appoint_officer(staff, create_membership_for_staff(staff, partner, learner), title="Treasurer")

    add_co_host(president, event, partner)

    assert feedback_status(learner, event).can_give is True
    save_feedback(learner, event, rating=2, comment="")


def test_staff_who_hold_no_office_may_rate_and_are_counted(staff: User, club: Organization) -> None:
    event = _ended_event(staff, club, "Staff student")
    _attend(staff, event, staff)

    assert feedback_status(staff, event).can_give is True
    save_feedback(staff, event, rating=2, comment="")

    assert EventFeedback.objects.filter(event=event, user=staff, rating=2).exists()


def test_voiding_most_check_ins_does_not_narrow_the_results(
    staff: User, club: Organization, president: User
) -> None:
    event, _people = _rated_event(staff, club, "Void most")
    before = _summary_bytes(president, event)

    for row in Attendance.objects.filter(registration__event=event)[:5]:
        void_attendance(president, row)

    assert _summary_bytes(president, event) == before


def test_cancelling_an_ended_event_does_not_change_the_results(
    staff: User, club: Organization, president: User
) -> None:
    event, _people = _rated_event(staff, club, "Cancelled afterwards")
    before = _summary_bytes(president, event)

    cancel_event(president, event)

    assert _summary_bytes(president, event) == before


@pytest.mark.parametrize(
    "order",
    [
        ("void", "move"),
        ("void", "move", "restore"),
        ("void", "restore", "move"),
        ("move", "void"),
        ("move", "void", "restore"),
    ],
)
@pytest.mark.parametrize(
    "moved_by",
    [
        pytest.param(timedelta(days=-3), id="earlier"),
        # Later, but already over. An earlier void then falls before the end.
        pytest.param(timedelta(minutes=-1), id="later"),
        # The event runs again, so the check-in can be voided before the new end.
        pytest.param(timedelta(hours=5), id="into the future"),
    ],
)
def test_a_rating_stays_whatever_happens_to_its_check_in_and_the_end(
    staff: User,
    club: Organization,
    president: User,
    clock: Callable[[datetime], None],
    order: tuple[str, ...],
    moved_by: timedelta,
) -> None:
    event, people = _rated_event(staff, club, "Any order")
    attendance = Attendance.objects.get(registration__event=event, registration__user=people[0])
    before = _summary_bytes(president, event)

    now = timezone.now()
    for step in order:
        now += timedelta(hours=1)
        clock(now)
        if step == "void":
            void_attendance(president, attendance)
        elif step == "restore":
            restore_attendance(president, attendance)
        else:
            _move_end(president, event, now + moved_by)
        if event.ends_at <= now:
            assert _summary_bytes(president, event) == before

    clock(max(now, event.ends_at))
    assert _summary_bytes(president, event) == before


def test_feedback_is_exported_and_erased_with_the_account(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Exported feedback")
    _attend(staff, event, learner)
    save_feedback(learner, event, rating=4, comment="Useful")

    exported = export_user_data(learner)["event_feedback"]

    assert exported == [
        {
            "event_id": str(event.pk),
            "event_title": "Exported feedback",
            "rating": 4,
            "comment": "Useful",
            "created_at": exported[0]["created_at"],
            "updated_at": exported[0]["updated_at"],
        }
    ]

    erase_user(learner, reason="fb_test")

    assert not EventFeedback.objects.filter(user=learner).exists()
    assert export_user_data(learner)["event_feedback"] == []


@pytest.mark.django_db(transaction=True)
def test_an_answer_that_cannot_be_audited_is_not_deleted(
    staff: User, club: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    event, _people = _rated_event(staff, club, "Audit is away")
    before = EventFeedback.objects.count()

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("no audit")

    monkeypatch.setattr("engage.feedback.services.record", fail)
    with pytest.raises(RuntimeError):
        delete_feedback(staff, EventFeedback.objects.filter(event=event))

    assert EventFeedback.objects.count() == before > 0


@pytest.mark.parametrize("bulk", [False, True])
def test_staff_deletes_are_audited_without_the_student_or_the_answer(
    admin_client: Client, staff: User, club: Organization, president: User, bulk: bool
) -> None:
    event, _people = _rated_event(staff, club, "Abusive answers")
    rows = list(EventFeedback.objects.filter(event=event)[: 2 if bulk else 1])
    if bulk:
        response = admin_client.post(
            reverse("admin:feedback_eventfeedback_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [str(row.pk) for row in rows],
                "post": "yes",
            },
        )
    else:
        response = admin_client.post(
            reverse("admin:feedback_eventfeedback_delete", args=[rows[0].pk]), {"post": "yes"}
        )

    assert response.status_code == 302
    assert not EventFeedback.objects.filter(pk__in=[row.pk for row in rows]).exists()
    audit = AuditEvent.objects.filter(action="feedback.deleted")
    assert len(audit) == len(rows)
    for entry in audit:
        assert (entry.object_type, entry.object_id) == ("events.event", str(event.pk))
        assert entry.changes == {}
        assert entry.actor is not None and entry.actor.email == "admin@example.com"
    # The admin's own history outlives the row too, so it must not keep the rating either.
    assert {entry.object_repr for entry in LogEntry.objects.all()} == {
        f"event feedback {row.pk}" for row in rows
    }

    # Club activity does not tell officers that an answer was removed.
    activity = f"/api/v1/organizations/{club.pk}/audit-events/"
    officer_view = APIClient().get(activity, **auth_header_for_user(president))
    staff_view = APIClient().get(activity, **auth_header_for_user(staff))
    assert "feedback.deleted" not in officer_view.content.decode()
    assert "feedback.deleted" in staff_view.content.decode()


@pytest.mark.django_db(transaction=True)
def test_concurrent_saves_leave_one_row(
    staff: User, club: Organization, learner: User, race: Any
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    event = _ended_event(staff, club, "Raced feedback")
    _attend(staff, event, learner)

    outcomes = race(
        lambda: save_feedback(learner, event, rating=3, comment="first"),
        lambda: save_feedback(learner, event, rating=5, comment="second"),
    )

    assert outcomes == [None, None]
    assert EventFeedback.objects.filter(event=event, user=learner).count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_void_at_the_same_moment_does_not_lose_the_rating(
    staff: User, club: Organization, president: User, learner: User, race: Any
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    event = _ended_event(staff, club, "Raced void")
    _attend(staff, event, learner)
    attendance = Attendance.objects.get(registration__user=learner)

    outcomes = race(
        lambda: save_feedback(learner, event, rating=3, comment=""),
        lambda: void_attendance(president, attendance),
    )

    assert outcomes == [None, None]
    assert feedback_summary(president, event)["response_count"] == 1


@pytest.mark.django_db(transaction=True)
def test_moving_the_end_at_the_same_moment_keeps_or_refuses_the_whole_rating(
    staff: User,
    club: Organization,
    president: User,
    learner: User,
    clock: Callable[[datetime], None],
    race: Any,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    event = _ended_event(staff, club, "Raced move")
    _attend(staff, event, learner)
    new_end = timezone.now() + timedelta(hours=1)

    saved, moved = race(
        lambda: save_feedback(learner, event, rating=3, comment=""),
        lambda: update_event(president, event, ends_at=new_end),
    )

    assert moved is None
    # The event row is locked for both, so the rating came before the move or was too early.
    assert saved is None or isinstance(saved, ValidationError)
    event.refresh_from_db()
    clock(new_end)
    assert feedback_summary(president, event)["response_count"] == (1 if saved is None else 0)


def _feedback_url(event: Event) -> str:
    """Return the student feedback action for an event."""
    return f"/api/v1/events/{event.pk}/feedback/"


def _summary_url(event: Event) -> str:
    """Return the officer summary action for an event."""
    return f"/api/v1/events/{event.pk}/feedback-summary/"


@pytest.mark.django_db
def test_api_student_reads_and_sends_feedback(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "API feedback")
    _attend(staff, event, learner)
    headers = auth_header_for_user(learner)
    api = APIClient()

    before = api.get(_feedback_url(event), **headers)
    sent = api.put(
        _feedback_url(event), {"rating": 4, "comment": " Useful "}, format="json", **headers
    )
    after = api.get(_feedback_url(event), **headers)

    assert before.status_code == 200
    assert before.json()["can_give"] is True
    assert before.json()["rating"] is None
    assert sent.status_code == 200
    assert sent.json()["rating"] == 4
    assert sent.json()["comment"] == "Useful"
    assert after.json()["rating"] == 4


@pytest.mark.django_db
def test_api_refuses_feedback_from_a_student_who_did_not_check_in(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "No check-in API")
    Registration.objects.create(event=event, user=learner, status=Registration.Status.REGISTERED)
    headers = auth_header_for_user(learner)

    response = APIClient().put(
        _feedback_url(event), {"rating": 5, "comment": ""}, format="json", **headers
    )

    assert response.status_code == 400
    assert WINDOW_REFUSAL in json.dumps(response.json())
    assert not EventFeedback.objects.exists()


@pytest.mark.django_db
def test_api_everyone_who_attended_can_rate_an_event_hidden_from_them_later(
    staff: User, club: Organization, president: User
) -> None:
    event = _ended_event(staff, club, "Hidden from the crowd")
    members = _peers(2, prefix="fb-member")
    removed_members = _peers(3, prefix="fb-removed")
    for person in [*members, *removed_members]:
        create_membership_for_staff(staff, club, person)
        _attend(staff, event, person)
    api = APIClient()
    officer = auth_header_for_user(president)

    narrowed = api.patch(
        f"/api/v1/events/{event.pk}/", {"audience": "member"}, format="json", **officer
    )
    removed = [
        api.post(
            f"/api/v1/organizations/{club.slug}/remove-member/",
            {"user_id": str(person.pk)},
            format="json",
            **officer,
        ).status_code
        for person in removed_members
    ]
    assert narrowed.status_code == 200
    assert removed == [200, 200, 200]

    for person in [*members, *removed_members]:
        headers = auth_header_for_user(person)
        assert api.get(_feedback_url(event), **headers).json()["can_give"] is True
        sent = api.put(_feedback_url(event), {"rating": 4, "comment": ""}, format="json", **headers)
        assert sent.status_code == 200
    # The feedback endpoint opens nothing else about the event to the people it was hidden from.
    hidden_from = auth_header_for_user(removed_members[0])
    assert api.get(f"/api/v1/events/{event.pk}/", **hidden_from).status_code == 404
    assert api.get(_summary_url(event), **hidden_from).status_code == 404

    assert feedback_summary(president, event)["response_count"] == 5


@pytest.mark.django_db
def test_api_a_hidden_event_answers_only_people_who_attended_or_answered(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Members only")
    Event.objects.filter(pk=event.pk).update(audience=Event.Audience.MEMBER)
    stranger, registered, voided_early, voided_late, answered = _peers(5, prefix="fb-hidden")
    Registration.objects.create(event=event, user=registered)
    for person, voided_at in (
        (voided_early, event.ends_at - timedelta(minutes=1)),
        (voided_late, event.ends_at + timedelta(minutes=1)),
        (answered, event.ends_at - timedelta(minutes=1)),
        (learner, None),
    ):
        _attend(staff, event, person)
        Attendance.objects.filter(registration__user=person).update(voided_at=voided_at)
    # They answered before an officer moved the end past the void of their check-in.
    EventFeedback.objects.create(event=event, user=answered, rating=2)
    api = APIClient()

    def ask(person: User, event_id: object) -> list[tuple[int, bytes]]:
        url = f"/api/v1/events/{event_id}/feedback/"
        headers = auth_header_for_user(person)
        read = api.get(url, **headers)
        sent = api.put(url, {"rating": 4, "comment": ""}, format="json", **headers)
        return [(read.status_code, read.content), (sent.status_code, sent.content)]

    # The answer is the same as for an event that does not exist, so it confirms nothing.
    for person in (stranger, registered, voided_early):
        answers = ask(person, event.pk)
        assert [code for code, _body in answers] == [404, 404]
        assert answers == ask(person, uuid4())
    for person in (voided_late, answered, learner):
        assert [code for code, _body in ask(person, event.pk)] == [200, 200]
    # An archived club's events are closed to everyone, as before.
    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.ARCHIVED)
    assert [code for code, _body in ask(learner, event.pk)] == [404, 404]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "body",
    [
        {"rating": 0, "comment": ""},
        {"rating": 6, "comment": ""},
        {"rating": True, "comment": ""},
        {"rating": 4, "comment": "a" * 501},
    ],
)
def test_api_refuses_bad_ratings_and_long_comments(
    staff: User, club: Organization, learner: User, body: dict[str, Any]
) -> None:
    event = _ended_event(staff, club, "Bad input API")
    _attend(staff, event, learner)
    headers = auth_header_for_user(learner)

    response = APIClient().put(_feedback_url(event), body, format="json", **headers)

    assert response.status_code == 400
    assert not EventFeedback.objects.exists()


@pytest.mark.django_db
def test_api_summary_is_for_managers_and_names_nobody(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "API summary")
    member = User.objects.create_user(email="fb-api-member@example.edu")
    create_membership_for_staff(staff, club, member)
    host_officer = User.objects.create_user(email="fb-api-officer@example.edu")
    appoint_officer(
        staff,
        create_membership_for_staff(staff, club, host_officer),
        title="President",
    )
    people = _peers(5, prefix="fb-api-peer")
    for person in people:
        _attend(staff, event, person)
        save_feedback(person, event, rating=5, comment="Great night")
    api = APIClient()

    officer = api.get(_summary_url(event), **auth_header_for_user(host_officer))
    staff_view = api.get(_summary_url(event), **auth_header_for_user(staff))
    denied = api.get(_summary_url(event), **auth_header_for_user(member))

    assert officer.status_code == 200
    assert staff_view.status_code == 200
    assert denied.status_code == 403
    body = officer.json()
    assert body["response_count"] == 5
    assert body["average"] == 5.0
    assert body["distribution"] == {"1": 0, "2": 0, "3": 0, "4": 0, "5": 5}
    assert body["comments"] == ["Great night"] * 5
    assert set(body) == {
        "response_count",
        "minimum_shown",
        "average",
        "distribution",
        "comments",
    }
    payload = json.dumps(body)
    for person in people:
        assert person.email not in payload


@pytest.mark.django_db
def test_api_tokens_and_anonymous_visitors_cannot_reach_feedback(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Token refused")
    _attend(staff, event, learner)
    _token, raw = issue_api_token(staff, name="Events reader", scopes=[ApiScope.READ_EVENTS])
    bearer = {"HTTP_AUTHORIZATION": f"Bearer {raw}"}
    api = APIClient()

    assert api.get(_feedback_url(event), **bearer).status_code == 403
    assert (
        api.put(
            _feedback_url(event), {"rating": 4, "comment": ""}, format="json", **bearer
        ).status_code
        == 403
    )
    assert api.get(_summary_url(event), **bearer).status_code == 403
    assert not EventFeedback.objects.exists()

    anonymous = APIClient()
    assert anonymous.get(_feedback_url(event)).status_code in (401, 403)
    assert anonymous.get(_summary_url(event)).status_code in (401, 403)

"""Post-event feedback: who may rate, saving, the officer summary and its privacy."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.events.models import Attendance, Event, Registration
from engage.events.services import (
    add_co_host,
    cancel_event,
    create_event,
    publish_event,
)
from engage.feedback.models import EventFeedback
from engage.feedback.services import feedback_status, feedback_summary, save_feedback
from engage.organizations.models import Organization
from engage.organizations.services import (
    appoint_officer,
    create_membership_for_staff,
    create_organization,
)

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


def _attend(staff: User, event: Event, user: User, *, voided: bool = False) -> Registration:
    """Give a person a registration and a check-in on the event, optionally voided."""
    registration = Registration.objects.create(
        event=event, user=user, status=Registration.Status.REGISTERED
    )
    now = timezone.now()
    Attendance.objects.create(
        registration=registration,
        checked_in_at=now,
        checked_in_by=staff,
        voided_at=now if voided else None,
        voided_by=staff if voided else None,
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


def test_a_voided_check_in_cannot_give_feedback(
    staff: User, club: Organization, learner: User
) -> None:
    event = _ended_event(staff, club, "Voided check-in")
    _attend(staff, event, learner, voided=True)

    assert feedback_status(learner, event).can_give is False
    with pytest.raises(ValidationError):
        save_feedback(learner, event, rating=4, comment="")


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

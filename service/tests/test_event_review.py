"""Staff review of events waiting for approval: the queue, decisions, notices and permissions."""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import export_user_data
from engage.audit.models import AuditEvent
from engage.events.models import Event, EventQuestion, EventReview, EventSeries
from engage.events.services import (
    NEW_EVENT_FANOUT_JOB,
    add_co_host,
    add_event_question,
    create_event,
    create_event_series,
    delete_event_question,
    publish_event,
    publish_event_series,
    remove_co_host,
    review_event,
    update_event_question,
)
from engage.jobs.models import Job
from engage.notifications.models import Notification, NotificationKind
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_organization

QUEUE = "/api/v1/events/review-queue/"


@pytest.fixture
def staff(db: Any) -> User:
    """A campus staff reviewer."""
    return User.objects.create_user(
        email="review-staff@example.edu", display_name="Reviewer", is_staff=True
    )


@pytest.fixture
def other_staff(db: Any) -> User:
    """A second reviewer, for the race test."""
    return User.objects.create_user(
        email="review-staff-2@example.edu", display_name="Reviewer two", is_staff=True
    )


@pytest.fixture
def club(staff: User) -> Organization:
    """A listed club."""
    return create_organization(staff, slug="review-club", name="Review Club")


@pytest.fixture
def officer(club: Organization) -> User:
    """An officer of the club."""
    user = User.objects.create_user(email="review-officer@example.edu", display_name="Officer")
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    return user


@pytest.fixture
def member(club: Organization) -> User:
    """A member of the club who is not an officer."""
    user = User.objects.create_user(email="review-member@example.edu", display_name="Member")
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.MEMBER,
    )
    return user


@pytest.fixture
def waiting(settings: Any, club: Organization, officer: User) -> Event:
    """A campus event an officer published under approval, so it waits for review."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    start = timezone.now() + timedelta(days=4)
    event = create_event(
        officer,
        club,
        title="Robotics showcase",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        audience=Event.Audience.CAMPUS,
    )
    publish_event(officer, event)
    event.refresh_from_db()
    assert event.status == Event.Status.PENDING_REVIEW
    return event


def _client(user: User) -> APIClient:
    """Return an API client signed in as ``user``."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _seen_at(event: Event) -> datetime:
    """Return the event's current ``updated_at``, as a reviewer who has just loaded it sees it."""
    event.refresh_from_db()
    return event.updated_at


def _review(client: APIClient, event: Event, decision: str, comment: str = "") -> Any:
    """Post a review decision for ``event``, on the version the reviewer currently sees."""
    return client.post(
        f"/api/v1/events/{event.pk}/review/",
        {
            "decision": decision,
            "comment": comment,
            "expected_updated_at": _seen_at(event).isoformat(),
        },
        format="json",
    )


def _fanout_jobs() -> int:
    """Count queued new-event notices."""
    return Job.objects.filter(kind=NEW_EVENT_FANOUT_JOB).count()


def _queue_stamp(client: APIClient, event: Event) -> str:
    """Return the ``updated_at`` the review queue shows for ``event``, as the reviewer saw it."""
    rows = client.get(QUEUE).json()
    return next(row["updated_at"] for row in rows if row["id"] == str(event.pk))


def _review_as_seen(client: APIClient, event: Event, decision: str, seen: str) -> Any:
    """Post a decision made from a queue row whose ``updated_at`` was ``seen``."""
    return client.post(
        f"/api/v1/events/{event.pk}/review/",
        {"decision": decision, "comment": "", "expected_updated_at": seen},
        format="json",
    )


def _review_notices(user: User) -> list[Notification]:
    """Return the review decisions told to ``user``, newest first."""
    return list(
        Notification.objects.filter(user=user, kind=NotificationKind.EVENT_REVIEW).order_by(
            "-created_at"
        )
    )


def test_only_staff_can_see_the_queue_or_decide(
    waiting: Event, officer: User, member: User
) -> None:
    """Officers and members get 403 on the queue and on decisions; anonymous callers are refused."""
    assert _client(officer).get(QUEUE).status_code == 403
    assert _client(member).get(QUEUE).status_code == 403
    assert APIClient().get(QUEUE).status_code in (401, 403)
    assert _review(_client(officer), waiting, "approved").status_code == 403
    assert _review(_client(member), waiting, "approved").status_code == 403
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.PENDING_REVIEW
    assert EventReview.objects.count() == 0


def test_an_officer_withdraws_a_waiting_event_and_resubmits_it(
    officer: User, waiting: Event
) -> None:
    """Withdrawing takes the event back to draft with no decision recorded, so it can be resent."""
    client = _client(officer)

    response = client.post(f"/api/v1/events/{waiting.pk}/withdraw/")

    assert response.status_code == 200
    assert response.json()["status"] == "draft"
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.DRAFT
    assert EventReview.objects.count() == 0
    resubmitted = client.post(f"/api/v1/events/{waiting.pk}/publish/")
    assert resubmitted.json()["status"] == "pending_review"


def test_withdrawing_still_works_once_approval_is_switched_off(
    settings: Any, officer: User, waiting: Event
) -> None:
    """A waiting event is never stuck: turning approval off does not block the withdrawal."""
    settings.ENGAGE_EVENT_APPROVAL = "none"

    response = _client(officer).post(f"/api/v1/events/{waiting.pk}/withdraw/")

    assert response.status_code == 200
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.DRAFT


def test_only_a_waiting_event_can_be_withdrawn(
    staff: User, officer: User, member: User, waiting: Event
) -> None:
    """Members never see a waiting event, and a published or draft one cannot be withdrawn."""
    assert _client(member).post(f"/api/v1/events/{waiting.pk}/withdraw/").status_code == 404

    review_event(
        staff,
        waiting,
        decision=EventReview.Decision.APPROVED,
        expected_updated_at=_seen_at(waiting),
    )
    refused = _client(officer).post(f"/api/v1/events/{waiting.pk}/withdraw/")
    assert refused.status_code == 400
    assert "waiting for review" in str(refused.json())
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.PUBLISHED


def test_an_edit_made_after_the_queue_loaded_blocks_the_approval(
    staff: User, officer: User, waiting: Event
) -> None:
    """Staff approve what they saw. An officer's edit since the queue loaded must be reloaded."""
    seen = _queue_stamp(_client(staff), waiting)
    edit = _client(officer).patch(
        f"/api/v1/events/{waiting.pk}/", {"title": "Something else"}, format="json"
    )
    assert edit.status_code == 200

    stale = _review_as_seen(_client(staff), waiting, "approved", seen)

    assert stale.status_code == 400
    assert "This event changed since you opened it. Reload the queue." in str(stale.json())
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.PENDING_REVIEW
    assert waiting.title == "Something else"
    assert EventReview.objects.count() == 0

    fresh = _queue_stamp(_client(staff), waiting)
    approved = _review_as_seen(_client(staff), waiting, "approved", fresh)
    assert approved.status_code == 200
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.PUBLISHED


def test_a_co_host_change_after_the_queue_loaded_blocks_the_approval(
    staff: User, officer: User, waiting: Event
) -> None:
    """Adding or removing a co-host changes what staff approve, so an older stamp is refused."""
    co_club = create_organization(staff, slug="review-co-club", name="Review Co-host")
    for change in (
        lambda: add_co_host(officer, waiting, co_club),
        lambda: remove_co_host(officer, waiting, co_club),
    ):
        seen = _queue_stamp(_client(staff), waiting)
        change()

        stale = _review_as_seen(_client(staff), waiting, "approved", seen)

        assert stale.status_code == 400
        assert "This event changed since you opened it. Reload the queue." in str(stale.json())
        waiting.refresh_from_db()
        assert waiting.status == Event.Status.PENDING_REVIEW
    assert EventReview.objects.count() == 0

    fresh = _queue_stamp(_client(staff), waiting)
    approved = _review_as_seen(_client(staff), waiting, "approved", fresh)
    assert approved.status_code == 200


def test_a_question_change_after_the_queue_loaded_blocks_the_approval(
    staff: User, officer: User, waiting: Event
) -> None:
    """Adding, editing or removing an RSVP question makes an older stamp stale."""
    question = add_event_question(
        officer, waiting, kind=EventQuestion.Kind.SHORT_TEXT, label="Dietary needs?"
    )
    for change in (
        lambda: add_event_question(
            officer, waiting, kind=EventQuestion.Kind.SHORT_TEXT, label="Bringing a laptop?"
        ),
        lambda: update_event_question(officer, question, label="Any dietary needs?"),
        lambda: delete_event_question(officer, question),
    ):
        seen = _queue_stamp(_client(staff), waiting)
        change()

        stale = _review_as_seen(_client(staff), waiting, "approved", seen)

        assert stale.status_code == 400
        assert "This event changed since you opened it. Reload the queue." in str(stale.json())
        waiting.refresh_from_db()
        assert waiting.status == Event.Status.PENDING_REVIEW
    assert EventReview.objects.count() == 0


def test_a_review_must_say_which_version_was_seen(staff: User, waiting: Event) -> None:
    """Without the queue's stamp the decision is refused, so nothing is approved blind."""
    response = _client(staff).post(
        f"/api/v1/events/{waiting.pk}/review/",
        {"decision": "approved", "comment": ""},
        format="json",
    )

    assert response.status_code == 400
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.PENDING_REVIEW


def test_queue_lists_only_events_waiting_for_review(
    staff: User, waiting: Event, club: Organization
) -> None:
    """The staff queue holds events waiting for review and nothing that is already live."""
    start = timezone.now() + timedelta(days=9)
    live = publish_event(
        staff,
        create_event(
            staff, club, title="Already live", starts_at=start, ends_at=start + timedelta(hours=1)
        ),
    )

    response = _client(staff).get(QUEUE)

    assert response.status_code == 200
    ids = {row["id"] for row in response.json()}
    assert str(waiting.pk) in ids
    assert str(live.pk) not in ids


def test_review_queue_names_the_co_hosts_and_leaves_out_archived_clubs(
    staff: User, officer: User, club: Organization, waiting: Event
) -> None:
    """A reviewer sees who else runs a waiting event, and an archived club's event is not queued."""
    co = create_organization(staff, slug="co-club", name="Co Club")
    added = _client(officer).post(
        f"/api/v1/events/{waiting.pk}/co-hosts/",
        {"organization": str(co.pk)},
        format="json",
    )
    assert added.status_code == 200

    row = next(item for item in _client(staff).get(QUEUE).json() if item["id"] == str(waiting.pk))
    assert [club_row["name"] for club_row in row["co_hosts"]] == ["Co Club"]

    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.ARCHIVED)
    queued = {item["id"] for item in _client(staff).get(QUEUE).json()}
    assert str(waiting.pk) not in queued


def test_approval_publishes_once_tells_the_officers_and_is_audited(
    staff: User, officer: User, member: User, waiting: Event
) -> None:
    """Approve publishes through the publish path, queues one notice and tells the officers."""
    response = _review(_client(staff), waiting, "approved", " Looks good. ")

    assert response.status_code == 200
    assert response.json()["status"] == Event.Status.PUBLISHED
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.PUBLISHED
    review = EventReview.objects.get(event=waiting)
    assert review.reviewer == staff
    assert review.decision == EventReview.Decision.APPROVED
    assert review.comment == "Looks good."
    assert _fanout_jobs() == 1
    assert [n.title for n in _review_notices(officer)] == ["Approved: Robotics showcase"]
    assert _review_notices(member) == []
    assert AuditEvent.objects.filter(action="event.review_approved", object_id=waiting.pk).exists()


def test_approving_again_is_refused_and_queues_nothing_more(
    staff: User, officer: User, waiting: Event
) -> None:
    """A second decision on a live event is refused, so the notice is never sent twice."""
    _review(_client(staff), waiting, "approved")

    again = _review(_client(staff), waiting, "approved")

    assert again.status_code == 400
    assert EventReview.objects.filter(event=waiting).count() == 1
    assert _fanout_jobs() == 1
    assert len(_review_notices(officer)) == 1


def test_changes_requested_returns_the_event_to_draft_with_the_comment(
    staff: User, officer: User, member: User, waiting: Event
) -> None:
    """Changes requested sends the event back to draft, tells the officers and shows the comment."""
    refused = _review(_client(staff), waiting, "changes_requested", "   ")
    assert refused.status_code == 400
    assert "comment" in refused.json()

    response = _review(
        _client(staff), waiting, "changes_requested", "Add the room number to the location."
    )

    assert response.status_code == 200
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.DRAFT
    assert _fanout_jobs() == 0
    notices = _review_notices(officer)
    assert len(notices) == 1
    assert notices[0].title == "Changes requested: Robotics showcase"
    assert "Add the room number to the location." in notices[0].body
    assert AuditEvent.objects.filter(
        action="event.review_changes_requested", object_id=waiting.pk
    ).exists()

    detail = _client(officer).get(f"/api/v1/events/{waiting.pk}/").json()
    assert detail["latest_review"]["decision"] == "changes_requested"
    assert detail["latest_review"]["comment"] == "Add the room number to the location."
    assert _client(member).get(f"/api/v1/events/{waiting.pk}/").status_code == 404

    republished = _client(officer).post(f"/api/v1/events/{waiting.pk}/publish/")
    assert republished.json()["status"] == Event.Status.PENDING_REVIEW


def test_review_refuses_unknown_decisions_and_long_comments(staff: User, waiting: Event) -> None:
    """Only the two decisions are accepted, and the comment has a length limit."""
    assert _review(_client(staff), waiting, "maybe").status_code == 400
    assert _review(_client(staff), waiting, "approved", "x" * 2001).status_code == 400
    waiting.refresh_from_db()
    assert waiting.status == Event.Status.PENDING_REVIEW


def test_a_published_event_cannot_be_reviewed(staff: User, club: Organization) -> None:
    """Only events waiting for review can be decided on."""
    start = timezone.now() + timedelta(days=5)
    live = publish_event(
        staff,
        create_event(
            staff, club, title="Live", starts_at=start, ends_at=start + timedelta(hours=1)
        ),
    )

    with pytest.raises(ValidationError, match="not waiting for review"):
        review_event(
            staff, live, decision=EventReview.Decision.APPROVED, expected_updated_at=_seen_at(live)
        )


def test_the_reviewer_is_part_of_the_privacy_export(staff: User, waiting: Event) -> None:
    """A reviewer's decisions appear in their own personal data export."""
    review = review_event(
        staff,
        waiting,
        decision=EventReview.Decision.APPROVED,
        expected_updated_at=_seen_at(waiting),
    )

    exported = export_user_data(staff)

    assert str(review.pk) in exported["acted_references"]["event_reviews"]


@pytest.mark.django_db(transaction=True)
def test_concurrent_approvals_record_one_decision_and_queue_one_notice(
    staff: User, other_staff: User, officer: User, waiting: Event, race: Any
) -> None:
    """Two reviewers approving at once: one decision lands, the other is refused, one notice."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")

    seen = _seen_at(waiting)
    outcomes = race(
        partial(
            review_event,
            staff,
            waiting,
            decision=EventReview.Decision.APPROVED,
            expected_updated_at=seen,
        ),
        partial(
            review_event,
            other_staff,
            waiting,
            decision=EventReview.Decision.APPROVED,
            expected_updated_at=seen,
        ),
    )

    assert sum(outcome is None for outcome in outcomes) == 1
    assert all(isinstance(o, ValidationError) for o in outcomes if o is not None)
    assert EventReview.objects.filter(event=waiting).count() == 1
    assert _fanout_jobs() == 1
    assert len(_review_notices(officer)) == 1


def _next_tuesday() -> Any:
    """Return 18:00 UTC on the first Tuesday at least two days from now, for a weekly series."""
    day = timezone.now() + timedelta(days=2)
    while day.weekday() != 1:
        day += timedelta(days=1)
    return day.replace(hour=18, minute=0, second=0, microsecond=0)


@pytest.fixture
def waiting_series(settings: Any, club: Organization, officer: User) -> EventSeries:
    """A four-date weekly series an officer published under approval, so every date waits."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    start = _next_tuesday()
    series = create_event_series(
        officer,
        club,
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        title="Weekly review",
        event_timezone="UTC",
    )
    publish_event_series(officer, series)
    return series


def test_a_series_date_sent_back_is_resubmitted_on_its_own(
    staff: User, officer: User, waiting_series: EventSeries
) -> None:
    """Publish all dates does nothing once the series is live, so the date is resubmitted alone."""
    first = Event.objects.filter(series=waiting_series).order_by("starts_at").first()
    assert first is not None
    review_event(
        staff,
        first,
        decision=EventReview.Decision.CHANGES_REQUESTED,
        comment="Fix the room.",
        expected_updated_at=_seen_at(first),
    )
    first.refresh_from_db()
    assert first.status == Event.Status.DRAFT

    publish_event_series(officer, waiting_series)
    first.refresh_from_db()
    assert first.status == Event.Status.DRAFT

    publish_event(officer, first)
    first.refresh_from_db()
    assert first.status == Event.Status.PENDING_REVIEW


def test_approving_several_dates_of_a_series_queues_one_notice(
    staff: User, waiting_series: EventSeries
) -> None:
    """Members hear about a series once, from the first date approved, not once per date."""
    first, second, *_ = Event.objects.filter(series=waiting_series).order_by("starts_at")

    review_event(
        staff, first, decision=EventReview.Decision.APPROVED, expected_updated_at=_seen_at(first)
    )
    review_event(
        staff, second, decision=EventReview.Decision.APPROVED, expected_updated_at=_seen_at(second)
    )

    for date in (first, second):
        date.refresh_from_db()
        assert date.status == Event.Status.PUBLISHED
    assert EventReview.objects.filter(event__series=waiting_series).count() == 2
    assert _fanout_jobs() == 1

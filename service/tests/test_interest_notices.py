"""Interested notices: people who marked an event Interested hear when it is cancelled or moved."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.models import Event, RecordSource, Registration
from engage.events.services import (
    _notify_interested,
    cancel_event,
    cancel_registration,
    create_event,
    create_event_series,
    mark_event_interest,
    publish_event,
    register_for_event,
    update_event,
    update_event_series_template,
)
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.notifications.services import set_channel_preference
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_membership_for_staff, create_organization
from test_api import auth_header_for_user

KIND = NotificationKind.INTERESTED_EVENT_CHANGED


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user who runs events."""
    return User.objects.create_user(email="ni-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """The hosting club."""
    return create_organization(staff, slug="ni-club", name="Notice Club")


def _published(staff: User, club: Organization, title: str, **overrides: Any) -> Event:
    """Create and publish an event three days out, in Room 1."""
    start = timezone.now() + timedelta(days=3)
    draft = create_event(
        staff,
        club,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        location="Room 1",
        **overrides,
    )
    return publish_event(staff, draft)


def _person(email: str) -> User:
    """Create a student with the given address."""
    return User.objects.create_user(email=email)


def _interest_notices(user: User) -> list[Notification]:
    """The Interested notices in a person's inbox."""
    return list(Notification.objects.filter(user=user, kind=KIND))


def _interest_emails(user: User) -> list[OutboundEmail]:
    """The Interested notice emails queued for a person."""
    return list(OutboundEmail.objects.filter(user=user, kind=KIND))


def _move(staff: User, event: Event) -> Event:
    """Change the room of a published event, which is a place change."""
    return update_event(staff, event, location="Room 9")


@pytest.mark.django_db
def test_an_interested_non_registrant_hears_about_a_time_change(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Moved talk")
    learner = _person("ni-learner@example.edu")
    mark_event_interest(learner, event)

    start = event.starts_at + timedelta(hours=1)
    update_event(staff, event, starts_at=start, ends_at=start + timedelta(hours=2))

    [notice] = _interest_notices(learner)
    assert notice.title == "Time or place changed: Moved talk"
    assert notice.url == f"/events/{event.pk}"
    assert notice.event_id == event.pk
    [email] = _interest_emails(learner)
    assert email.subject == "Moved talk: time or place changed"


@pytest.mark.django_db
def test_a_description_change_alone_sends_no_interest_notice(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Same time")
    learner = _person("ni-describe@example.edu")
    mark_event_interest(learner, event)

    update_event(staff, event, description="Bring a laptop.")

    assert _interest_notices(learner) == []
    assert _interest_emails(learner) == []


@pytest.mark.django_db
def test_a_join_link_change_alone_sends_no_interest_notice(staff: User, club: Organization) -> None:
    event = _published(staff, club, "Link talk")
    registrant = _person("ni-link-registrant@example.edu")
    register_for_event(event, registrant)
    learner = _person("ni-link-learner@example.edu")
    mark_event_interest(learner, event)

    update_event(staff, event, online_url="https://meet.example.org/link-talk")

    [notice] = Notification.objects.filter(user=registrant, kind=NotificationKind.EVENT_UPDATED)
    assert notice.title == "New join link: Link talk"
    assert _interest_notices(learner) == []
    assert _interest_emails(learner) == []


@pytest.mark.django_db
def test_a_time_change_notifies_both_the_registrant_and_the_interested_person(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Both moved")
    registrant = _person("ni-moved-registrant@example.edu")
    register_for_event(event, registrant)
    learner = _person("ni-moved-learner@example.edu")
    mark_event_interest(learner, event)

    start = event.starts_at + timedelta(hours=1)
    update_event(staff, event, starts_at=start, ends_at=start + timedelta(hours=2))

    [registrant_notice] = Notification.objects.filter(
        user=registrant, kind=NotificationKind.EVENT_UPDATED
    )
    assert registrant_notice.title == "Time or place changed: Both moved"
    [interest_notice] = _interest_notices(learner)
    assert interest_notice.title == "Time or place changed: Both moved"


@pytest.mark.django_db
def test_a_join_link_change_to_all_events_in_a_series_sends_no_interest_notice(
    staff: User, club: Organization
) -> None:
    start = timezone.now() + timedelta(days=3)
    series = create_event_series(
        staff,
        club,
        rrule="FREQ=DAILY;COUNT=2",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        title="Weekly link",
        event_timezone="UTC",
        audience=Event.Audience.CAMPUS,
    )
    drafts = Event.objects.filter(series=series).order_by("starts_at")
    first, *_rest = [publish_event(staff, row) for row in drafts]
    registrant = _person("ni-series-registrant@example.edu")
    register_for_event(first, registrant)
    learner = _person("ni-series-learner@example.edu")
    mark_event_interest(learner, first)

    update_event_series_template(staff, series, online_url="https://meet.example.org/weekly")

    [notice] = Notification.objects.filter(user=registrant, kind=NotificationKind.EVENT_UPDATED)
    assert notice.title == "New join link: Weekly link"
    assert _interest_notices(learner) == []
    assert _interest_emails(learner) == []


@pytest.mark.django_db
def test_nobody_hears_about_the_cancellation_of_an_imported_event(
    staff: User, club: Organization
) -> None:
    """Staff cancel it to correct the record, sometimes for thousands of people."""
    event = _published(staff, club, "Old talk")
    learner, registrant = _person("ni-old-a@example.edu"), _person("ni-old-b@example.edu")
    mark_event_interest(learner, event)
    register_for_event(event, registrant)
    Event.objects.filter(pk=event.pk).update(
        source=RecordSource.IMPORTED,
        starts_at=timezone.now() - timedelta(days=2),
        ends_at=timezone.now() - timedelta(days=1),
    )
    told = Notification.objects.count(), OutboundEmail.objects.count()

    cancel_event(staff, event)

    assert (Notification.objects.count(), OutboundEmail.objects.count()) == told
    assert Registration.objects.get(user=registrant).status == Registration.Status.CANCELLED


@pytest.mark.django_db
def test_an_interested_non_registrant_hears_about_a_cancellation(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Cancelled talk")
    learner = _person("ni-cancel@example.edu")
    mark_event_interest(learner, event)

    cancel_event(staff, event)

    [notice] = _interest_notices(learner)
    assert notice.title == "Cancelled talk has been cancelled"
    assert notice.url == "/events"
    local_day = event.starts_at.strftime("%a %d %b %Y")
    assert f"Cancelled talk on {local_day} has been cancelled." in notice.body
    [email] = _interest_emails(learner)
    assert email.subject == "Cancelled talk: event cancelled"


@pytest.mark.django_db
def test_a_registrant_who_is_also_interested_gets_only_the_registrant_notice(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Both marks")
    learner = _person("ni-both@example.edu")
    register_for_event(event, learner)
    mark_event_interest(learner, event)

    _move(staff, event)

    assert _interest_notices(learner) == []
    assert (
        Notification.objects.filter(user=learner, kind=NotificationKind.EVENT_UPDATED).count() == 1
    )


@pytest.mark.django_db
def test_a_registrant_who_is_also_interested_gets_only_the_cancellation_notice(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Both on cancel")
    learner = _person("ni-both-cancel@example.edu")
    register_for_event(event, learner)
    mark_event_interest(learner, event)

    cancel_event(staff, event)

    assert _interest_notices(learner) == []
    assert (
        Notification.objects.filter(user=learner, kind=NotificationKind.EVENT_CANCELLED).count()
        == 1
    )


@pytest.mark.django_db
def test_cancelling_an_event_that_has_ended_sends_no_interest_notice(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Ended talk")
    registrant = _person("ni-ended-registrant@example.edu")
    register_for_event(event, registrant)
    learner = _person("ni-ended-learner@example.edu")
    mark_event_interest(learner, event)
    # The event ends after people signed up and marked interest, and only then is it cancelled.
    ended = timezone.now() - timedelta(hours=3)
    Event.objects.filter(pk=event.pk).update(starts_at=ended, ends_at=ended + timedelta(hours=1))

    cancel_event(staff, event)

    assert _interest_notices(learner) == []
    assert _interest_emails(learner) == []
    assert (
        Notification.objects.filter(user=registrant, kind=NotificationKind.EVENT_CANCELLED).count()
        == 1
    )


@pytest.mark.django_db
def test_a_person_who_withdrew_their_place_still_hears_about_a_change(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Withdrew first")
    learner = _person("ni-withdrew@example.edu")
    registration = register_for_event(event, learner)
    mark_event_interest(learner, event)
    cancel_registration(learner, registration)

    _move(staff, event)

    assert len(_interest_notices(learner)) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("status", [Registration.Status.WAITLISTED, Registration.Status.OFFERED])
def test_a_waiting_person_with_an_interest_mark_hears_about_a_change(
    staff: User, club: Organization, status: str
) -> None:
    # The registrant notice reaches only people with a seat, so a waitlisted or offered person
    # with an Interested mark hears about the change from the Interested notice.
    event = _published(staff, club, "Full room", capacity=1, waitlist_enabled=True)
    seated = _person("ni-seated@example.edu")
    waiting = _person("ni-waiting@example.edu")
    register_for_event(event, seated)
    queued = register_for_event(event, waiting)
    assert queued.status in Registration.WAITING_STATUSES
    Registration.objects.filter(pk=queued.pk).update(status=status)
    mark_event_interest(waiting, event)

    _move(staff, event)

    [notice] = _interest_notices(waiting)
    assert notice.title == "Time or place changed: Full room"
    assert _interest_notices(seated) == []
    assert (
        Notification.objects.filter(user=seated, kind=NotificationKind.EVENT_UPDATED).count() == 1
    )


@pytest.mark.django_db
def test_a_waitlisted_person_with_an_interest_mark_is_told_about_a_cancellation_once(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Full cancel", capacity=1, waitlist_enabled=True)
    seated = _person("ni-cancel-seated@example.edu")
    waiting = _person("ni-cancel-waiting@example.edu")
    register_for_event(event, seated)
    queued = register_for_event(event, waiting)
    assert queued.status in Registration.WAITING_STATUSES
    mark_event_interest(waiting, event)

    cancel_event(staff, event)

    assert _interest_notices(waiting) == []
    assert (
        Notification.objects.filter(user=waiting, kind=NotificationKind.EVENT_CANCELLED).count()
        == 1
    )


@pytest.mark.django_db
def test_on_a_members_only_event_only_club_members_hear(staff: User, club: Organization) -> None:
    event = _published(staff, club, "Members supper", audience=Event.Audience.MEMBER)
    member = _person("ni-member@example.edu")
    create_membership_for_staff(staff, club, member)
    # A member can mark the event, then leave. A non-member cannot see a members-only event at all.
    former = _person("ni-former@example.edu")
    create_membership_for_staff(staff, club, former)
    for person in (member, former):
        mark_event_interest(person, event)
    Membership.objects.filter(organization=club, user=former).update(state=Membership.State.LEFT)

    _move(staff, event)

    assert len(_interest_notices(member)) == 1
    assert _interest_notices(former) == []


@pytest.mark.django_db
def test_on_an_unlisted_club_event_only_club_members_hear_about_a_change(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Quiet talk")
    member = _person("ni-unlisted-member@example.edu")
    create_membership_for_staff(staff, club, member)
    outsider = _person("ni-unlisted-outsider@example.edu")
    for person in (member, outsider):
        mark_event_interest(person, event)
    Organization.objects.filter(pk=club.pk).update(visibility=Organization.Visibility.UNLISTED)

    _move(staff, event)

    assert len(_interest_notices(member)) == 1
    assert _interest_notices(outsider) == []


@pytest.mark.django_db
def test_on_an_unlisted_club_event_a_cancellation_reaches_only_club_members(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Quiet cancel")
    member = _person("ni-unlisted-cancel-member@example.edu")
    create_membership_for_staff(staff, club, member)
    outsider = _person("ni-unlisted-cancel-outsider@example.edu")
    for person in (member, outsider):
        mark_event_interest(person, event)
    Organization.objects.filter(pk=club.pk).update(visibility=Organization.Visibility.UNLISTED)

    cancel_event(staff, event)

    assert len(_interest_notices(member)) == 1
    assert _interest_notices(outsider) == []


@pytest.mark.django_db
def test_a_change_notice_is_not_sent_once_the_hosting_club_is_not_active(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Lapsed club")
    learner = _person("ni-lapsed@example.edu")
    mark_event_interest(learner, event)
    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.INACTIVE)
    event = Event.objects.select_related("organization").get(pk=event.pk)

    _notify_interested(event, cancelled=False, already_told=())

    assert _interest_notices(learner) == []


@pytest.mark.django_db
def test_with_the_preference_off_there_is_no_inbox_row_and_no_email(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Quiet mode")
    learner = _person("ni-quiet@example.edu")
    mark_event_interest(learner, event)
    set_channel_preference(learner, KIND, email=False, in_app=False)

    _move(staff, event)

    assert _interest_notices(learner) == []
    assert _interest_emails(learner) == []


@pytest.mark.django_db
def test_inactive_and_erased_people_hear_nothing(staff: User, club: Organization) -> None:
    event = _published(staff, club, "Closed accounts")
    inactive = _person("ni-inactive@example.edu")
    erased = _person("ni-erased@example.edu")
    active = _person("ni-active@example.edu")
    for person in (inactive, erased, active):
        mark_event_interest(person, event)
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    erased.deleted_at = timezone.now()
    erased.save(update_fields=["deleted_at"])

    _move(staff, event)

    assert _interest_notices(inactive) == []
    assert _interest_notices(erased) == []
    assert len(_interest_notices(active)) == 1


@pytest.mark.django_db
def test_a_change_to_a_draft_sends_nothing(staff: User, club: Organization) -> None:
    start = timezone.now() + timedelta(days=5)
    draft = create_event(
        staff, club, title="Still a draft", starts_at=start, ends_at=start + timedelta(hours=1)
    )
    mark_event_interest(staff, draft)

    update_event(staff, draft, location="Elsewhere")

    assert _interest_notices(staff) == []
    assert _interest_emails(staff) == []


@pytest.mark.django_db
def test_the_preferences_api_lists_the_new_kind_as_optional(
    staff: User, club: Organization
) -> None:
    learner = _person("ni-prefs@example.edu")

    response = APIClient().get(
        "/api/v1/me/notification-preferences/", **auth_header_for_user(learner)
    )

    rows = {row["kind"]: row for row in response.json()["preferences"]}
    assert rows[KIND]["transactional"] is False
    assert rows[KIND]["title"] == "Changes to events you marked interested"
    assert rows[KIND]["email"] is True and rows[KIND]["in_app"] is True

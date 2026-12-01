"""Tests for in-app notifications, channel preferences, reminders, and one-click unsubscribe."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core import mail, signing
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.events.models import Event, Registration
from engage.events.services import (
    NEW_EVENT_FANOUT_JOB,
    cancel_event,
    cancel_registration,
    create_event,
    deliver_new_event_fanout,
    publish_event,
    register_for_event,
    set_event_capacity,
    update_event,
)
from engage.jobs import worker as worker_module
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.notifications.models import (
    Notification,
    NotificationKind,
    NotificationPreference,
    OutboundEmail,
    ReminderDispatch,
    ReminderOffset,
)
from engage.notifications.services import (
    REMINDER_BATCH_SIZE,
    TRANSACTIONAL_KINDS,
    InvalidUnsubscribeTokenError,
    dispatch_due_reminders,
    list_channel_preferences,
    notify,
    process_next_outbound_email,
    queue_email,
    set_channel_preference,
    unsubscribe_kind_for_token,
    unsubscribe_token,
)
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    appoint_officer,
    approve_membership,
    create_membership_for_staff,
    create_organization,
    leave_membership,
)
from test_api import auth_header_for_user

NON_TRANSACTIONAL = sorted(set(NotificationKind.values) - TRANSACTIONAL_KINDS)
PUBLIC_BASE = "https://engage.example.edu"


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user who creates clubs and events."""
    return User.objects.create_user(email="c5-staff@example.edu", is_staff=True)


@pytest.fixture
def api_client() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def club(staff: User) -> Organization:
    """An active club."""
    return create_organization(staff, slug="c5-club", name="C5 Club")


def _published_event(
    staff: User,
    club: Organization,
    *,
    starts_in: timedelta = timedelta(days=3),
    title: str = "Mixer",
) -> Event:
    """Create and publish an event starting ``starts_in`` from now."""
    start = timezone.now() + starts_in
    event = create_event(
        staff, club, title=title, starts_at=start, ends_at=start + timedelta(hours=1)
    )
    published = publish_event(staff, event)
    run_pending_jobs()
    return published


def _member(staff: User, club: Organization, email: str, **kwargs: Any) -> User:
    """Create an active member of ``club``."""
    user = User.objects.create_user(email=email)
    create_membership_for_staff(staff, club, user, **kwargs)
    return user


def _inbox(user: User, kind: str) -> list[Notification]:
    """Return the user's inbox rows of one kind."""
    return list(Notification.objects.filter(user=user, kind=kind))


def _mail_for(user: User, kind: str) -> list[OutboundEmail]:
    """Return the user's outbound emails of one kind."""
    return list(OutboundEmail.objects.filter(user=user, kind=kind))


# ---------------------------------------------------------------------------
# notify() and channel preferences
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("kind", NON_TRANSACTIONAL)
def test_each_kind_honours_in_app_preference(kind: str) -> None:
    user = User.objects.create_user(email="pref-inapp@example.edu")
    set_channel_preference(user, kind, in_app=False)

    notify(user, kind, title="T", body="B", url="/x")

    assert Notification.objects.filter(user=user).count() == 0
    assert len(_mail_for(user, kind)) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("kind", NON_TRANSACTIONAL)
def test_each_kind_honours_email_preference(kind: str) -> None:
    user = User.objects.create_user(email="pref-email@example.edu")
    set_channel_preference(user, kind, email=False)

    notify(user, kind, title="T", body="B", url="/x")

    assert len(_inbox(user, kind)) == 1
    assert _mail_for(user, kind) == []


@pytest.mark.django_db
@pytest.mark.parametrize("kind", sorted(TRANSACTIONAL_KINDS))
def test_transactional_kinds_always_email_even_with_a_stored_opt_out(kind: str) -> None:
    user = User.objects.create_user(email="tx@example.edu")
    NotificationPreference.objects.create(user=user, kind=kind, email=False, in_app=True)

    notify(user, kind, title="T", body="B", url="/x")

    [queued] = _mail_for(user, kind)
    assert queued.headers == {}
    assert len(_inbox(user, kind)) == 1


@pytest.mark.django_db
def test_non_transactional_email_carries_one_click_unsubscribe_headers(settings: Any) -> None:
    settings.ENGAGE_PUBLIC_BASE_URL = PUBLIC_BASE
    user = User.objects.create_user(email="headers@example.edu")

    notify(user, NotificationKind.NEW_EVENT, title="T", body="B", url="/x")
    [queued] = _mail_for(user, NotificationKind.NEW_EVENT)

    assert queued.headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    link = queued.headers["List-Unsubscribe"]
    assert link.startswith(f"<{PUBLIC_BASE}/unsubscribe/") and link.endswith("/>")

    process_next_outbound_email("c5-test")
    [message] = mail.outbox
    assert message.extra_headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert message.extra_headers["List-Unsubscribe"] == link


@pytest.mark.django_db
def test_notify_rejects_unknown_kind() -> None:
    user = User.objects.create_user(email="unknown@example.edu")
    with pytest.raises(ValueError):
        notify(user, "not_a_kind", title="T", body="B", url="/x")


@pytest.mark.django_db
def test_turning_off_email_for_transactional_kind_is_refused() -> None:
    user = User.objects.create_user(email="refuse@example.edu")
    with pytest.raises(ValidationError):
        set_channel_preference(user, NotificationKind.REGISTRATION_CONFIRMED, email=False)
    assert not NotificationPreference.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_preference_row_exists_only_while_it_differs_from_default() -> None:
    user = User.objects.create_user(email="rows@example.edu")
    kind = NotificationKind.NEW_EVENT

    set_channel_preference(user, kind, email=False)
    assert NotificationPreference.objects.filter(user=user, kind=kind, email=False).exists()

    set_channel_preference(user, kind, email=True)
    assert not NotificationPreference.objects.filter(user=user, kind=kind).exists()


# ---------------------------------------------------------------------------
# Event and membership flows
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_registration_confirmation_and_cancellation_email_even_with_opt_out(
    staff: User, club: Organization
) -> None:
    learner = User.objects.create_user(email="rsvp@example.edu")
    NotificationPreference.objects.create(
        user=learner, kind=NotificationKind.REGISTRATION_CONFIRMED, email=False
    )
    event = _published_event(staff, club)

    registration = register_for_event(event, learner)
    cancel_registration(learner, registration)

    assert len(_mail_for(learner, NotificationKind.REGISTRATION_CONFIRMED)) == 1
    assert len(_mail_for(learner, NotificationKind.REGISTRATION_CANCELLED)) == 1
    assert len(_inbox(learner, NotificationKind.REGISTRATION_CONFIRMED)) == 1
    confirmed = _mail_for(learner, NotificationKind.REGISTRATION_CONFIRMED)[0]
    assert confirmed.subject == "Mixer: registration confirmed"
    assert confirmed.text.endswith("— registration confirmed.")


@pytest.mark.django_db
def test_cancelling_an_event_notifies_registrants_transactionally(
    staff: User, club: Organization
) -> None:
    learner = User.objects.create_user(email="cancelled@example.edu")
    event = _published_event(staff, club)
    register_for_event(event, learner)
    OutboundEmail.objects.all().delete()

    cancel_event(staff, event)

    assert len(_inbox(learner, NotificationKind.EVENT_CANCELLED)) == 1
    [queued] = _mail_for(learner, NotificationKind.EVENT_CANCELLED)
    assert queued.subject == "Mixer: event cancelled"
    assert queued.headers == {}


@pytest.mark.django_db
def test_time_or_place_change_notifies_registrants_but_other_edits_do_not(
    staff: User, club: Organization
) -> None:
    learner = User.objects.create_user(email="moved@example.edu")
    event = _published_event(staff, club)
    register_for_event(event, learner)
    OutboundEmail.objects.all().delete()

    update_event(staff, event, title="Mixer (renamed)")
    set_event_capacity(staff, event, 50)
    assert _inbox(learner, NotificationKind.EVENT_UPDATED) == []
    assert _mail_for(learner, NotificationKind.EVENT_UPDATED) == []

    update_event(staff, event, location="Room 4")
    assert len(_inbox(learner, NotificationKind.EVENT_UPDATED)) == 1
    [queued] = _mail_for(learner, NotificationKind.EVENT_UPDATED)
    assert queued.subject == "Mixer (renamed): time or place changed"


@pytest.mark.django_db
def test_time_change_to_a_draft_event_does_not_notify(staff: User, club: Organization) -> None:
    event = create_event(
        staff,
        club,
        title="Draft",
        starts_at=timezone.now() + timedelta(days=2),
        ends_at=timezone.now() + timedelta(days=2, hours=1),
    )
    update_event(staff, event, location="Room 9")
    assert not Notification.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()


@pytest.mark.django_db
def test_publishing_notifies_active_members_except_the_actor(
    staff: User, club: Organization
) -> None:
    active = _member(staff, club, "active@example.edu")
    pending_user = User.objects.create_user(email="pending@example.edu")
    create_membership_for_staff(staff, club, pending_user, state=Membership.State.PENDING)
    start = timezone.now() + timedelta(days=4)
    draft = create_event(
        staff, club, title="Hike", starts_at=start, ends_at=start + timedelta(hours=2)
    )

    publish_event(staff, draft)
    run_pending_jobs()

    assert len(_inbox(active, NotificationKind.NEW_EVENT)) == 1
    assert _inbox(pending_user, NotificationKind.NEW_EVENT) == []
    assert _inbox(staff, NotificationKind.NEW_EVENT) == []


@pytest.mark.django_db
def test_new_event_email_respects_the_member_preference(staff: User, club: Organization) -> None:
    member = _member(staff, club, "quiet@example.edu")
    set_channel_preference(member, NotificationKind.NEW_EVENT, email=False)

    _published_event(staff, club, title="Quiet event")

    assert len(_inbox(member, NotificationKind.NEW_EVENT)) == 1
    assert _mail_for(member, NotificationKind.NEW_EVENT) == []


@pytest.mark.django_db
def test_publish_queues_the_new_event_notice_until_the_job_runs(
    staff: User, club: Organization
) -> None:
    member = _member(staff, club, "queued-c5@example.edu")
    start = timezone.now() + timedelta(days=4)
    draft = create_event(
        staff, club, title="Queued", starts_at=start, ends_at=start + timedelta(hours=2)
    )

    publish_event(staff, draft)

    assert _inbox(member, NotificationKind.NEW_EVENT) == []
    assert (
        Job.objects.filter(
            kind=NEW_EVENT_FANOUT_JOB, dedupe_key=f"event-published:{draft.pk}"
        ).count()
        == 1
    )
    assert run_pending_jobs() == 1
    assert len(_inbox(member, NotificationKind.NEW_EVENT)) == 1


@pytest.mark.django_db
def test_new_event_notice_skips_a_member_who_left_before_the_job_runs(
    staff: User, club: Organization
) -> None:
    leaver = _member(staff, club, "leaver-c5@example.edu")
    stayer = _member(staff, club, "stayer-c5@example.edu")
    start = timezone.now() + timedelta(days=4)
    draft = create_event(
        staff, club, title="Left", starts_at=start, ends_at=start + timedelta(hours=2)
    )
    publish_event(staff, draft)
    leave_membership(leaver, Membership.objects.get(organization=club, user=leaver))

    run_pending_jobs()

    assert _inbox(leaver, NotificationKind.NEW_EVENT) == []
    assert len(_inbox(stayer, NotificationKind.NEW_EVENT)) == 1


@pytest.mark.django_db
def test_rerunning_the_new_event_handler_writes_one_inbox_row_and_one_email(
    staff: User, club: Organization
) -> None:
    member = _member(staff, club, "rerun-c5@example.edu")
    start = timezone.now() + timedelta(days=4)
    draft = create_event(
        staff, club, title="Rerun", starts_at=start, ends_at=start + timedelta(hours=2)
    )
    publish_event(staff, draft)
    payload = {"event_id": str(draft.pk), "actor_id": str(staff.pk)}

    deliver_new_event_fanout(payload)
    deliver_new_event_fanout(payload)

    assert len(_inbox(member, NotificationKind.NEW_EVENT)) == 1
    assert len(_mail_for(member, NotificationKind.NEW_EVENT)) == 1


@pytest.mark.django_db
def test_queue_email_collapses_line_breaks_in_the_subject() -> None:
    queued = queue_email(
        recipient="header@example.edu", subject="Hello\r\nBcc: other@example.edu\n", body="B"
    )

    assert queued is not None
    assert queued.subject == "Hello Bcc: other@example.edu"


@pytest.mark.django_db
def test_membership_approval_creates_an_inbox_row(staff: User, club: Organization) -> None:
    applicant = User.objects.create_user(email="applicant@example.edu")
    membership = create_membership_for_staff(staff, club, applicant, state=Membership.State.PENDING)

    approve_membership(staff, membership)

    [row] = _inbox(applicant, NotificationKind.MEMBERSHIP_UPDATE)
    assert row.url == f"/clubs/{club.slug}"
    assert row.organization_id == club.pk


@pytest.mark.django_db
def test_officer_appointment_notifies_the_member(staff: User, club: Organization) -> None:
    member = _member(staff, club, "officer@example.edu")
    membership = Membership.objects.get(organization=club, user=member)

    appoint_officer(staff, membership, title="Treasurer")

    [row] = _inbox(member, NotificationKind.OFFICER_APPOINTED)
    assert row.body == f"You are now an officer of {club.name} (Treasurer)."
    assert len(_mail_for(member, NotificationKind.OFFICER_APPOINTED)) == 1


# ---------------------------------------------------------------------------
# Reminders
# ---------------------------------------------------------------------------


def _registered(staff: User, club: Organization, email: str, starts_at: datetime) -> Registration:
    """Register a new learner for a published event that starts at ``starts_at``."""
    start = starts_at
    event = create_event(
        staff, club, title="Reminder event", starts_at=start, ends_at=start + timedelta(hours=1)
    )
    publish_event(staff, event)
    learner = User.objects.create_user(email=email)
    return register_for_event(event, learner)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("starts_in", "offset"),
    [
        (timedelta(hours=24), ReminderOffset.H24),
        (timedelta(hours=23, minutes=59), ReminderOffset.H24),
        (timedelta(hours=1, minutes=1), ReminderOffset.H24),
        (timedelta(hours=1), ReminderOffset.H1),
        (timedelta(minutes=59), ReminderOffset.H1),
        (timedelta(minutes=1), ReminderOffset.H1),
        (timedelta(hours=24, minutes=1), None),
    ],
)
def test_reminder_windows_use_absolute_time(
    staff: User,
    club: Organization,
    starts_in: timedelta,
    offset: ReminderOffset | None,
) -> None:
    now = timezone.now()
    registration = _registered(
        staff, club, f"win-{starts_in.total_seconds():.0f}@example.edu", now + starts_in
    )

    sent = dispatch_due_reminders(now=now)

    assert sent == (0 if offset is None else 1)
    dispatched = ReminderDispatch.objects.filter(registration=registration)
    assert list(dispatched.values_list("offset", flat=True)) == ([] if offset is None else [offset])


def _crowd(staff: User, club: Organization, starts_at: datetime, count: int) -> Event:
    """Publish one event and register ``count`` new learners for it."""
    event = create_event(
        staff,
        club,
        title="Crowded event",
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=1),
    )
    publish_event(staff, event)
    for index in range(count):
        learner = User.objects.create_user(email=f"crowd-{index}-{event.pk}@example.edu")
        Registration.objects.create(
            event=event, user=learner, status=Registration.Status.REGISTERED
        )
    return event


@pytest.mark.django_db
def test_day_before_reminder_is_sent_for_an_event_six_hours_away(
    staff: User, club: Organization
) -> None:
    now = timezone.now()
    registration = _registered(staff, club, "six-hours@example.edu", now + timedelta(hours=6))

    assert dispatch_due_reminders(now=now) == 1

    assert ReminderDispatch.objects.filter(
        registration=registration, offset=ReminderOffset.H24
    ).exists()
    [row] = _inbox(registration.user, NotificationKind.REMINDER_24H)
    assert row.title == "Reminder event starts in 6 hours"


@pytest.mark.django_db
def test_reminder_is_caught_up_after_the_worker_was_down(staff: User, club: Organization) -> None:
    """A worker that was down through the old 5-minute slot still sends the reminder."""
    start = timezone.now() + timedelta(hours=20)
    registration = _registered(staff, club, "gap@example.edu", start)

    assert dispatch_due_reminders(now=start - timedelta(hours=10)) == 1

    [row] = _inbox(registration.user, NotificationKind.REMINDER_24H)
    assert row.title == "Reminder event starts in 10 hours"


@pytest.mark.django_db
def test_every_registrant_gets_a_reminder_in_one_call_past_the_batch_size(
    staff: User, club: Organization
) -> None:
    now = timezone.now()
    event = _crowd(staff, club, now + timedelta(hours=6), REMINDER_BATCH_SIZE + 1)

    assert dispatch_due_reminders(now=now) == REMINDER_BATCH_SIZE + 1

    assert ReminderDispatch.objects.filter(
        registration__event=event, offset=ReminderOffset.H24
    ).count() == (REMINDER_BATCH_SIZE + 1)


@pytest.mark.django_db
def test_one_call_keeps_batching_until_nothing_is_due(
    monkeypatch: pytest.MonkeyPatch, staff: User, club: Organization
) -> None:
    monkeypatch.setattr("engage.notifications.services.REMINDER_BATCH_SIZE", 2)
    now = timezone.now()
    event = _crowd(staff, club, now + timedelta(hours=6), 5)

    assert dispatch_due_reminders(now=now) == 5
    assert ReminderDispatch.objects.filter(registration__event=event).count() == 5


@pytest.mark.django_db
def test_a_registration_with_the_one_hour_reminder_never_gets_the_day_before_one(
    staff: User, club: Organization
) -> None:
    now = timezone.now()
    registration = _registered(staff, club, "guard@example.edu", now + timedelta(hours=6))
    ReminderDispatch.objects.create(
        registration=registration, offset=ReminderOffset.H1, sent_at=now
    )

    assert dispatch_due_reminders(now=now) == 0

    assert not ReminderDispatch.objects.filter(
        registration=registration, offset=ReminderOffset.H24
    ).exists()


@pytest.mark.django_db
def test_reminder_is_sent_once_and_written_to_the_inbox(staff: User, club: Organization) -> None:
    now = timezone.now()
    registration = _registered(staff, club, "once@example.edu", now + timedelta(hours=24))

    assert dispatch_due_reminders(now=now) == 1
    assert dispatch_due_reminders(now=now + timedelta(minutes=1)) == 0

    assert ReminderDispatch.objects.filter(registration=registration).count() == 1
    assert len(_inbox(registration.user, NotificationKind.REMINDER_24H)) == 1
    assert len(_mail_for(registration.user, NotificationKind.REMINDER_24H)) == 1


@pytest.mark.django_db
def test_reminder_skips_cancelled_registrations_and_unpublished_events(
    staff: User, club: Organization
) -> None:
    now = timezone.now()
    cancelled = _registered(staff, club, "gone@example.edu", now + timedelta(minutes=58))
    cancel_registration(cancelled.user, cancelled)

    start = now + timedelta(minutes=58)
    draft = create_event(
        staff, club, title="Draft soon", starts_at=start, ends_at=start + timedelta(hours=1)
    )
    draft_reg_user = User.objects.create_user(email="draft-soon@example.edu")
    Registration.objects.create(event=draft, user=draft_reg_user)

    assert dispatch_due_reminders(now=now) == 0
    assert not ReminderDispatch.objects.exists()


@pytest.mark.django_db
def test_reminder_dispatch_is_recorded_even_when_every_channel_is_off(
    staff: User, club: Organization
) -> None:
    now = timezone.now()
    registration = _registered(staff, club, "silent@example.edu", now + timedelta(minutes=58))
    set_channel_preference(
        registration.user, NotificationKind.REMINDER_1H, email=False, in_app=False
    )

    assert dispatch_due_reminders(now=now) == 1

    assert ReminderDispatch.objects.filter(registration=registration).exists()
    reminder = NotificationKind.REMINDER_1H
    assert not Notification.objects.filter(user=registration.user, kind=reminder).exists()
    assert not OutboundEmail.objects.filter(user=registration.user, kind=reminder).exists()


@pytest.mark.django_db
def test_rescheduling_an_event_sends_its_reminder_again(staff: User, club: Organization) -> None:
    now = timezone.now()
    registration = _registered(staff, club, "moved@example.edu", now + timedelta(hours=6))
    assert dispatch_due_reminders(now=now) == 1

    update_event(
        staff,
        registration.event,
        starts_at=now + timedelta(hours=20),
        ends_at=now + timedelta(hours=21),
    )

    assert dispatch_due_reminders(now=now) == 1
    assert len(_inbox(registration.user, NotificationKind.REMINDER_24H)) == 2


@pytest.mark.django_db
def test_cancelling_and_registering_again_sends_the_reminder_again(
    staff: User, club: Organization
) -> None:
    now = timezone.now()
    registration = _registered(staff, club, "again@example.edu", now + timedelta(hours=6))
    learner = registration.user
    assert dispatch_due_reminders(now=now) == 1
    cancel_registration(learner, registration)

    register_for_event(registration.event, learner)

    assert dispatch_due_reminders(now=now) == 1
    assert len(_inbox(learner, NotificationKind.REMINDER_24H)) == 2


@pytest.mark.django_db
def test_a_stale_dispatch_on_a_cancelled_row_does_not_block_the_next_reminder(
    staff: User, club: Organization
) -> None:
    """A dispatch written after a cancel (a race with the worker) must not block a re-register."""
    now = timezone.now()
    registration = _registered(staff, club, "stale@example.edu", now + timedelta(hours=6))
    learner = registration.user
    cancel_registration(learner, registration)
    ReminderDispatch.objects.create(
        registration=registration, offset=ReminderOffset.H24, sent_at=now
    )

    register_for_event(registration.event, learner)

    assert dispatch_due_reminders(now=now) == 1


@pytest.mark.django_db(transaction=True)
def test_postgres_two_workers_send_each_reminder_once(
    race: Any, staff: User, club: Organization
) -> None:
    """Two workers race for one due reminder: exactly one writes the dispatch and inbox row."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    now = timezone.now()
    registration = _registered(staff, club, "race@example.edu", now + timedelta(hours=24))
    results: list[int] = []

    def worker() -> None:
        results.append(dispatch_due_reminders(now=now))

    outcomes = race(worker, worker)

    assert outcomes == [None, None]
    assert sum(results) == 1
    assert ReminderDispatch.objects.filter(registration=registration).count() == 1
    reminder = NotificationKind.REMINDER_24H
    assert Notification.objects.filter(user=registration.user, kind=reminder).count() == 1
    assert OutboundEmail.objects.filter(user=registration.user, kind=reminder).count() == 1


@pytest.mark.django_db
def test_worker_recovery_loop_runs_the_reminder_step(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(worker_module, "recover_hung_jobs", lambda: calls.append("jobs") or 0)
    monkeypatch.setattr(
        worker_module, "recover_hung_outbound_emails", lambda: calls.append("emails") or 0
    )
    monkeypatch.setattr(
        worker_module, "recover_hung_ags_score_jobs", lambda: calls.append("ags") or 0
    )
    monkeypatch.setattr(worker_module, "enqueue_due", lambda: calls.append("enqueue") or [])
    monkeypatch.setattr(
        worker_module, "dispatch_due_reminders", lambda: calls.append("reminders") or 0
    )

    assert worker_module.recover_and_enqueue() == []

    assert calls[-1] == "reminders"


# ---------------------------------------------------------------------------
# One-click unsubscribe
# ---------------------------------------------------------------------------


def _unsubscribe_token_from_header(user: User, kind: str) -> str:
    """Send one non-transactional email and return the token from its List-Unsubscribe header."""
    notify(user, kind, title="T", body="B", url="/x")
    [queued] = _mail_for(user, kind)
    link = queued.headers["List-Unsubscribe"].strip("<>")
    return link.split("/unsubscribe/", 1)[1].rstrip("/")


@pytest.mark.django_db
def test_one_click_unsubscribe_turns_off_email_for_that_kind_only() -> None:
    user = User.objects.create_user(email="one-click@example.edu")
    token = _unsubscribe_token_from_header(user, NotificationKind.NEW_EVENT)
    client = Client(enforce_csrf_checks=True)

    response = client.post(f"/unsubscribe/{token}/")

    assert response.status_code == 200
    pref = NotificationPreference.objects.get(user=user, kind=NotificationKind.NEW_EVENT)
    assert pref.email is False and pref.in_app is True
    assert NotificationPreference.objects.filter(user=user).count() == 1


@pytest.mark.django_db
def test_get_shows_a_confirmation_and_changes_nothing() -> None:
    user = User.objects.create_user(email="scanner@example.edu")
    token = unsubscribe_token(user, NotificationKind.NEW_EVENT)

    response = Client().get(f"/unsubscribe/{token}/")

    assert response.status_code == 200
    assert b"Turn off" in response.content
    assert b"scanner@example.edu" not in response.content
    assert not NotificationPreference.objects.filter(user=user).exists()
    assert response["Referrer-Policy"] == "no-referrer"


@pytest.mark.django_db
def test_token_cannot_change_another_user_or_another_kind() -> None:
    owner = User.objects.create_user(email="owner@example.edu")
    other = User.objects.create_user(email="other@example.edu")
    token = unsubscribe_token(owner, NotificationKind.NEW_EVENT)

    Client().post(f"/unsubscribe/{token}/")

    assert NotificationPreference.objects.get(user=owner).email is False
    assert not NotificationPreference.objects.filter(user=other).exists()
    assert not NotificationPreference.objects.filter(
        user=owner, kind=NotificationKind.MEMBERSHIP_UPDATE
    ).exists()


@pytest.mark.django_db
def test_forged_or_tampered_tokens_are_not_found() -> None:
    user = User.objects.create_user(email="forged@example.edu")
    token = unsubscribe_token(user, NotificationKind.NEW_EVENT)
    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
    forged = signing.dumps({"u": str(user.pk), "k": "new_event"}, salt="someone.else")

    client = Client()
    for bad in (tampered, forged, "not-a-token"):
        assert client.post(f"/unsubscribe/{bad}/").status_code == 404
    assert not NotificationPreference.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_transactional_kind_tokens_are_refused() -> None:
    user = User.objects.create_user(email="tx-token@example.edu")
    forged = signing.dumps(
        {"u": str(user.pk), "k": NotificationKind.REGISTRATION_CONFIRMED},
        salt="engage.notifications.unsubscribe",
    )

    assert Client().post(f"/unsubscribe/{forged}/").status_code == 404
    with pytest.raises(InvalidUnsubscribeTokenError):
        unsubscribe_kind_for_token(forged)


@pytest.mark.django_db
def test_erased_account_token_is_refused() -> None:
    user = User.objects.create_user(email="erased-token@example.edu")
    token = unsubscribe_token(user, NotificationKind.NEW_EVENT)
    erase_user(user, reason="c5-test")

    assert Client().post(f"/unsubscribe/{token}/").status_code == 404


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_notifications_are_paginated_scoped_and_filterable_by_unread(
    api_client: APIClient,
) -> None:
    me = User.objects.create_user(email="api-me@example.edu")
    other = User.objects.create_user(email="api-other@example.edu")
    read = Notification.objects.create(
        user=me, kind=NotificationKind.NEW_EVENT, title="Read one", read_at=timezone.now()
    )
    unread = Notification.objects.create(
        user=me, kind=NotificationKind.NEW_EVENT, title="Unread one"
    )
    Notification.objects.create(user=other, kind=NotificationKind.NEW_EVENT, title="Not mine")
    headers = auth_header_for_user(me)

    everything = api_client.get("/api/v1/me/notifications/", **headers).json()
    unread_only = api_client.get("/api/v1/me/notifications/?unread=1", **headers).json()

    assert everything["count"] == 2
    assert {row["title"] for row in everything["results"]} == {"Read one", "Unread one"}
    assert unread_only["count"] == 1
    assert [row["id"] for row in unread_only["results"]] == [str(unread.pk)]
    assert read.pk != unread.pk


@pytest.mark.django_db
def test_mark_read_by_ids_ignores_other_users_and_all_marks_only_own(
    api_client: APIClient,
) -> None:
    me = User.objects.create_user(email="mark-me@example.edu")
    other = User.objects.create_user(email="mark-other@example.edu")
    mine = Notification.objects.create(user=me, kind=NotificationKind.NEW_EVENT, title="Mine")
    theirs = Notification.objects.create(
        user=other, kind=NotificationKind.NEW_EVENT, title="Theirs"
    )
    headers = auth_header_for_user(me)

    by_id = api_client.post(
        "/api/v1/me/notifications/read/",
        {"ids": [str(mine.pk), str(theirs.pk)]},
        format="json",
        **headers,
    )
    assert by_id.status_code == 200
    assert by_id.json() == {"updated": 1}
    theirs.refresh_from_db()
    assert theirs.read_at is None

    more = Notification.objects.create(user=me, kind=NotificationKind.NEW_EVENT, title="More")
    everything = api_client.post(
        "/api/v1/me/notifications/read/", {"all": True}, format="json", **headers
    )
    assert everything.json() == {"updated": 1}
    more.refresh_from_db()
    assert more.read_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize("body", [{}, {"all": True, "ids": []}, {"ids": ["not-a-uuid"]}])
def test_mark_read_rejects_ambiguous_or_invalid_bodies(
    api_client: APIClient, body: dict[str, Any]
) -> None:
    me = User.objects.create_user(email="bad-read@example.edu")
    response = api_client.post(
        "/api/v1/me/notifications/read/", body, format="json", **auth_header_for_user(me)
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_notification_endpoints_require_sign_in(api_client: APIClient) -> None:
    assert api_client.get("/api/v1/me/notifications/").status_code in {401, 403}
    assert api_client.post("/api/v1/me/notifications/read/", {"all": True}).status_code in {
        401,
        403,
    }
    assert api_client.get("/api/v1/me/notification-preferences/").status_code in {401, 403}


@pytest.mark.django_db
def test_preferences_list_every_kind_with_plain_titles_and_locked_transactional_email(
    api_client: APIClient,
) -> None:
    me = User.objects.create_user(email="prefs-list@example.edu")

    response = api_client.get(
        "/api/v1/me/notification-preferences/", **auth_header_for_user(me)
    ).json()

    rows = {row["kind"]: row for row in response["preferences"]}
    assert set(rows) == set(NotificationKind.values)
    assert rows[NotificationKind.REGISTRATION_CONFIRMED]["transactional"] is True
    assert rows[NotificationKind.REGISTRATION_CONFIRMED]["email"] is True
    assert rows[NotificationKind.NEW_EVENT]["title"] == NotificationKind.NEW_EVENT.label
    assert all(row["email"] and row["in_app"] for row in rows.values())


@pytest.mark.django_db
def test_preferences_patch_stores_changes_and_returns_the_table(api_client: APIClient) -> None:
    me = User.objects.create_user(email="prefs-patch@example.edu")
    headers = auth_header_for_user(me)

    response = api_client.patch(
        "/api/v1/me/notification-preferences/",
        {
            "preferences": [
                {"kind": "new_event", "email": False},
                {"kind": "reminder_24h", "in_app": False},
            ]
        },
        format="json",
        **headers,
    )

    assert response.status_code == 200
    rows = {row["kind"]: row for row in response.json()["preferences"]}
    assert rows["new_event"]["email"] is False and rows["new_event"]["in_app"] is True
    assert rows["reminder_24h"]["in_app"] is False
    assert NotificationPreference.objects.filter(user=me).count() == 2

    api_client.patch(
        "/api/v1/me/notification-preferences/",
        {"preferences": [{"kind": "new_event", "email": True}]},
        format="json",
        **headers,
    )
    assert not NotificationPreference.objects.filter(user=me, kind="new_event").exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "change",
    [
        {"preferences": [{"kind": "registration_confirmed", "email": False}]},
        {"preferences": [{"kind": "no_such_kind", "email": False}]},
        {"preferences": [{"kind": "new_event"}]},
        {"preferences": []},
    ],
)
def test_preferences_patch_rejects_invalid_changes(
    api_client: APIClient, change: dict[str, Any]
) -> None:
    me = User.objects.create_user(email="prefs-bad@example.edu")

    response = api_client.patch(
        "/api/v1/me/notification-preferences/", change, format="json", **auth_header_for_user(me)
    )

    assert response.status_code == 400
    assert not NotificationPreference.objects.filter(user=me).exists()


@pytest.mark.django_db
def test_list_channel_preferences_defaults_are_on(staff: User) -> None:
    user = User.objects.create_user(email="defaults@example.edu")
    rows = {row["kind"]: row for row in list_channel_preferences(user)}
    assert all(row["email"] is True and row["in_app"] is True for row in rows.values())


# ---------------------------------------------------------------------------
# Privacy export, erasure, and retention
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_export_includes_notifications_preferences_and_reminders(
    staff: User, club: Organization
) -> None:
    now = timezone.now()
    registration = _registered(staff, club, "export@example.edu", now + timedelta(hours=24))
    dispatch_due_reminders(now=now)
    set_channel_preference(registration.user, NotificationKind.NEW_EVENT, email=False)

    data = export_user_data(registration.user)

    assert any(row["kind"] == NotificationKind.REMINDER_24H for row in data["notifications"])
    assert data["notification_preferences"] == [
        {
            "kind": NotificationKind.NEW_EVENT,
            "email": False,
            "in_app": True,
            "push": True,
            "updated_at": data["notification_preferences"][0]["updated_at"],
        }
    ]
    [dispatch] = data["reminder_dispatches"]
    assert dispatch["offset"] == ReminderOffset.H24
    assert "unsubscribe" not in str(data).lower()


@pytest.mark.django_db
def test_erasure_deletes_notifications_preferences_and_reminders(
    staff: User, club: Organization
) -> None:
    now = timezone.now()
    registration = _registered(staff, club, "erase-c5@example.edu", now + timedelta(hours=24))
    user = registration.user
    dispatch_due_reminders(now=now)
    set_channel_preference(user, NotificationKind.NEW_EVENT, email=False)
    assert Notification.objects.filter(user=user).exists()

    erase_user(user, reason="c5-test")

    assert not Notification.objects.filter(user=user).exists()
    assert not NotificationPreference.objects.filter(user=user).exists()
    assert not ReminderDispatch.objects.filter(registration__user=user).exists()


@pytest.mark.django_db
def test_purge_removes_notifications_older_than_180_days() -> None:
    user = User.objects.create_user(email="purge-c5@example.edu")
    old = Notification.objects.create(user=user, kind=NotificationKind.NEW_EVENT, title="Old")
    recent = Notification.objects.create(user=user, kind=NotificationKind.NEW_EVENT, title="Recent")
    Notification.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=181))
    Notification.objects.filter(pk=recent.pk).update(
        created_at=timezone.now() - timedelta(days=179)
    )

    call_command("engage_purge_expired")

    assert not Notification.objects.filter(pk=old.pk).exists()
    assert Notification.objects.filter(pk=recent.pk).exists()
    assert get_user_model().objects.filter(pk=user.pk).exists()

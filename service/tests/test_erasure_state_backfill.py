"""Backfill of memberships and seats for accounts erased before the erasure fix."""

from __future__ import annotations

import importlib
from datetime import timedelta
from types import ModuleType

import pytest
from django.apps import apps as global_apps
from django.db import migrations
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.events.models import Attendance, Event, Registration
from engage.notifications.models import OutboundEmail
from engage.organizations.models import Membership, Organization

MIGRATION_MODULE = "engage.accounts.migrations.0004_backfill_erased_account_state"
SUMMARY_ACTION = "user.erasure_backfilled"


def _migration_module() -> ModuleType:
    """Import the migration module, so its callable can be run against the live models."""
    return importlib.import_module(MIGRATION_MODULE)


def _run_backfill() -> None:
    """Run the backfill against the current model registry, as the migration would."""
    _migration_module().backfill_erased_account_state(global_apps, None)


def _erased_before_fix(email: str) -> User:
    """Create an account in the state that erasure left behind before the fix.

    The row is tombstoned (``deleted_at`` set, inactive) but keeps its memberships and seats.
    """
    user = User.objects.create_user(email=email, display_name="Erased")
    User.objects.filter(pk=user.pk).update(is_active=False, deleted_at=timezone.now())
    user.refresh_from_db()
    return user


def _event(club: Organization, staff: User, *, starts_in: timedelta) -> Event:
    """Create a published event that starts ``starts_in`` from now."""
    starts_at = timezone.now() + starts_in
    return Event.objects.create(
        organization=club,
        title="Backfill event",
        status=Event.Status.PUBLISHED,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=2),
        creator=staff,
    )


@pytest.fixture
def club_and_staff() -> tuple[Organization, User]:
    """Return a club and the staff user who created it."""
    staff = User.objects.create_user(email="backfill-staff@example.edu", is_staff=True)
    club = Organization.objects.create(slug="backfill-club", name="Backfill Club", created_by=staff)
    return club, staff


@pytest.mark.django_db
def test_backfill_ends_open_memberships_and_demotes_officers(
    club_and_staff: tuple[Organization, User],
) -> None:
    """Active and pending memberships become LEFT as a member, and removed or left rows stay put."""
    club, _ = club_and_staff
    officer = _erased_before_fix("backfill-officer@example.edu")
    pending = _erased_before_fix("backfill-pending@example.edu")
    removed = _erased_before_fix("backfill-removed@example.edu")
    left = _erased_before_fix("backfill-left@example.edu")
    officer_membership = Membership.objects.create(
        organization=club,
        user=officer,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="Chair",
    )
    pending_membership = Membership.objects.create(
        organization=club,
        user=pending,
        role=Membership.Role.MEMBER,
        state=Membership.State.PENDING,
    )
    # The database only allows officers to be active, so a removed row is a member.
    removed_membership = Membership.objects.create(
        organization=club,
        user=removed,
        role=Membership.Role.MEMBER,
        state=Membership.State.REMOVED,
    )
    left_membership = Membership.objects.create(
        organization=club,
        user=left,
        role=Membership.Role.MEMBER,
        state=Membership.State.LEFT,
    )

    _run_backfill()

    officer_membership.refresh_from_db()
    assert officer_membership.state == Membership.State.LEFT
    assert officer_membership.role == Membership.Role.MEMBER
    assert officer_membership.officer_title == ""
    assert officer_membership.role_changed_at is not None
    assert officer_membership.role_changed_by_id is None

    pending_membership.refresh_from_db()
    assert pending_membership.state == Membership.State.LEFT
    assert pending_membership.role == Membership.Role.MEMBER

    removed_membership.refresh_from_db()
    assert removed_membership.state == Membership.State.REMOVED
    assert removed_membership.role == Membership.Role.MEMBER

    left_membership.refresh_from_db()
    assert left_membership.state == Membership.State.LEFT


@pytest.mark.django_db
def test_backfill_cancels_future_seats_unless_they_have_live_attendance(
    club_and_staff: tuple[Organization, User],
) -> None:
    """A future seat is cancelled, unless it has live attendance. Past seats are kept."""
    club, staff = club_and_staff
    user = _erased_before_fix("backfill-seats@example.edu")
    future_open = _event(club, staff, starts_in=timedelta(days=3))
    future_checked_in = _event(club, staff, starts_in=timedelta(days=4))
    future_voided = _event(club, staff, starts_in=timedelta(days=5))
    past = _event(club, staff, starts_in=-timedelta(days=2))
    open_seat = Registration.objects.create(event=future_open, user=user)
    checked_in_seat = Registration.objects.create(event=future_checked_in, user=user)
    voided_seat = Registration.objects.create(event=future_voided, user=user)
    past_seat = Registration.objects.create(event=past, user=user)
    Attendance.objects.create(registration=checked_in_seat, checked_in_at=timezone.now())
    Attendance.objects.create(
        registration=voided_seat, checked_in_at=timezone.now(), voided_at=timezone.now()
    )

    _run_backfill()

    open_seat.refresh_from_db()
    assert open_seat.status == Registration.Status.CANCELLED
    assert open_seat.cancelled_at is not None
    assert open_seat.cancelled_by_id is None

    voided_seat.refresh_from_db()
    assert voided_seat.status == Registration.Status.CANCELLED

    checked_in_seat.refresh_from_db()
    assert checked_in_seat.status == Registration.Status.REGISTERED
    assert Attendance.objects.filter(registration=checked_in_seat, voided_at__isnull=True).exists()

    past_seat.refresh_from_db()
    assert past_seat.status == Registration.Status.REGISTERED


@pytest.mark.django_db
def test_backfill_leaves_live_accounts_and_their_rows_untouched(
    club_and_staff: tuple[Organization, User],
) -> None:
    """A user who was never erased keeps the officer role and the future seat."""
    club, staff = club_and_staff
    live = User.objects.create_user(email="backfill-live@example.edu")
    live_membership = Membership.objects.create(
        organization=club,
        user=live,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="Treasurer",
    )
    live_seat = Registration.objects.create(
        event=_event(club, staff, starts_in=timedelta(days=3)), user=live
    )

    _run_backfill()

    live_membership.refresh_from_db()
    assert live_membership.state == Membership.State.ACTIVE
    assert live_membership.role == Membership.Role.OFFICER
    assert live_membership.officer_title == "Treasurer"
    live_seat.refresh_from_db()
    assert live_seat.status == Registration.Status.REGISTERED


@pytest.mark.django_db
def test_backfill_queues_no_email(club_and_staff: tuple[Organization, User]) -> None:
    """Releasing state for an erased account sends nothing to the account's address."""
    club, staff = club_and_staff
    user = _erased_before_fix("backfill-quiet@example.edu")
    Membership.objects.create(
        organization=club,
        user=user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    Registration.objects.create(event=_event(club, staff, starts_in=timedelta(days=3)), user=user)
    emails_before = OutboundEmail.objects.count()

    _run_backfill()

    assert OutboundEmail.objects.count() == emails_before


@pytest.mark.django_db
def test_backfill_is_idempotent_and_writes_one_summary_audit_row(
    club_and_staff: tuple[Organization, User],
) -> None:
    """A rerun changes nothing and writes no second audit row, so a repeat is safe."""
    club, staff = club_and_staff
    user = _erased_before_fix("backfill-rerun@example.edu")
    membership = Membership.objects.create(
        organization=club,
        user=user,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="Secretary",
    )
    seat = Registration.objects.create(
        event=_event(club, staff, starts_in=timedelta(days=3)), user=user
    )

    _run_backfill()
    membership.refresh_from_db()
    seat.refresh_from_db()
    first_changed_at = membership.role_changed_at
    assert AuditEvent.objects.filter(action=SUMMARY_ACTION).count() == 1

    _run_backfill()

    membership.refresh_from_db()
    seat.refresh_from_db()
    assert membership.state == Membership.State.LEFT
    assert membership.role_changed_at == first_changed_at
    assert seat.status == Registration.Status.CANCELLED
    summaries = list(AuditEvent.objects.filter(action=SUMMARY_ACTION))
    assert len(summaries) == 1
    assert summaries[0].actor_id is None
    assert summaries[0].object_id == "accounts.0004_backfill_erased_account_state"
    assert summaries[0].changes == {
        "memberships_left": 1,
        "officers_demoted": 1,
        "registrations_cancelled": 1,
        "reason": "erased_before_erasure_state_release",
    }


@pytest.mark.django_db
def test_backfill_writes_no_audit_row_when_nothing_is_erased() -> None:
    """A database with no erased accounts is left alone, with no summary row."""
    User.objects.create_user(email="backfill-nothing@example.edu")

    _run_backfill()

    assert not AuditEvent.objects.filter(action=SUMMARY_ACTION).exists()


def test_backfill_reverse_is_a_noop() -> None:
    """Reversing the migration keeps the released state, since the old state cannot be restored."""
    operation = _migration_module().Migration.operations[0]
    assert isinstance(operation, migrations.RunPython)
    assert operation.reverse_code is migrations.RunPython.noop

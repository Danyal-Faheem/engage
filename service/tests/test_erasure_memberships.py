"""Erasure effects on club memberships and event registrations."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.audit.models import AuditEvent
from engage.events.models import Attendance, Event, Registration
from engage.events.services import register_for_event
from engage.notifications.models import OutboundEmail
from engage.organizations.models import Membership, Organization


@pytest.mark.django_db
def test_erasure_ends_memberships_demotes_officer_and_frees_future_seats() -> None:
    """Erasure leaves every open membership, demotes officers, and cancels future seats.

    Past registrations and attendance stay untouched, a future registration that is already
    checked in stays, and no email is queued to the erased user.
    """
    now = timezone.now()
    staff = User.objects.create_user(
        email="staff-erase@example.edu", display_name="Staff", is_staff=True
    )
    erased = User.objects.create_user(
        email="leaver-erase@example.edu", display_name="Leaver", password="test-password-123"
    )
    other = User.objects.create_user(email="other-erase@example.edu", display_name="Other")

    club = Organization.objects.create(slug="erase-club", name="Erase Club", created_by=staff)
    pending_club = Organization.objects.create(
        slug="erase-pending", name="Pending Club", created_by=staff
    )
    member_club = Organization.objects.create(
        slug="erase-member", name="Member Club", created_by=staff
    )
    officer = Membership.objects.create(
        organization=club,
        user=erased,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="Treasurer",
    )
    pending = Membership.objects.create(
        organization=pending_club,
        user=erased,
        role=Membership.Role.MEMBER,
        state=Membership.State.PENDING,
    )
    member = Membership.objects.create(
        organization=member_club,
        user=erased,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )

    seat_event = Event.objects.create(
        organization=club,
        title="Seat event",
        status=Event.Status.PUBLISHED,
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=2),
        capacity=1,
        creator=staff,
    )
    soon_event = Event.objects.create(
        organization=club,
        title="Starting soon",
        status=Event.Status.PUBLISHED,
        starts_at=now + timedelta(minutes=10),
        ends_at=now + timedelta(hours=2),
        creator=staff,
    )
    past_event = Event.objects.create(
        organization=club,
        title="Last week",
        status=Event.Status.PUBLISHED,
        starts_at=now - timedelta(days=7),
        ends_at=now - timedelta(days=7) + timedelta(hours=2),
        creator=staff,
    )
    cancelled_event = Event.objects.create(
        organization=club,
        title="Earlier cancellation",
        status=Event.Status.PUBLISHED,
        starts_at=now + timedelta(days=3),
        ends_at=now + timedelta(days=3, hours=2),
        creator=staff,
    )

    seat_reg = Registration.objects.create(event=seat_event, user=erased)
    soon_reg = Registration.objects.create(event=soon_event, user=erased)
    Attendance.objects.create(registration=soon_reg, checked_in_at=now)
    past_reg = Registration.objects.create(event=past_event, user=erased)
    past_attendance = Attendance.objects.create(
        registration=past_reg, checked_in_at=now - timedelta(days=7)
    )
    prior_cancel = Registration.objects.create(
        event=cancelled_event,
        user=erased,
        status=Registration.Status.CANCELLED,
        cancelled_by=staff,
        cancelled_at=now,
    )

    with pytest.raises(ValidationError, match="full"):
        register_for_event(seat_event, other)

    emails_before = OutboundEmail.objects.count()
    erase_user(erased, requested_by=staff, reason="gdpr_request")

    assert OutboundEmail.objects.count() == emails_before
    assert not OutboundEmail.objects.filter(to="leaver-erase@example.edu").exists()

    officer.refresh_from_db()
    assert officer.state == Membership.State.LEFT
    assert officer.role == Membership.Role.MEMBER
    assert officer.officer_title == ""
    assert officer.role_changed_by_id == staff.pk
    assert officer.role_changed_at is not None

    pending.refresh_from_db()
    assert pending.state == Membership.State.LEFT
    assert pending.role_changed_by_id is None

    member.refresh_from_db()
    assert member.state == Membership.State.LEFT

    seat_reg.refresh_from_db()
    assert seat_reg.status == Registration.Status.CANCELLED
    assert seat_reg.cancelled_by_id == staff.pk
    assert seat_reg.cancelled_at is not None

    soon_reg.refresh_from_db()
    assert soon_reg.status == Registration.Status.REGISTERED
    assert Attendance.objects.get(registration=soon_reg).voided_at is None

    past_reg.refresh_from_db()
    assert past_reg.status == Registration.Status.REGISTERED
    past_attendance.refresh_from_db()
    assert past_attendance.voided_at is None
    assert past_attendance.checked_in_at is not None

    prior_cancel.refresh_from_db()
    assert prior_cancel.cancelled_by_id == staff.pk

    assert register_for_event(seat_event, other).status == Registration.Status.REGISTERED

    for membership in (officer, pending, member):
        audit = AuditEvent.objects.filter(action="membership.left", object_id=str(membership.pk))
        assert audit.count() == 1
        assert audit.get().changes["reason"] == "user_erased"
    officer_audit = AuditEvent.objects.get(action="membership.left", object_id=str(officer.pk))
    assert officer_audit.changes["role"] == ["officer", "member"]
    assert officer_audit.actor_id == staff.pk

    cancel_audit = AuditEvent.objects.filter(
        action="registration.cancelled", object_id=str(seat_reg.pk)
    )
    assert cancel_audit.count() == 1
    assert cancel_audit.get().actor_id == staff.pk
    assert not AuditEvent.objects.filter(
        action="registration.cancelled", object_id=str(soon_reg.pk)
    ).exists()


@pytest.mark.django_db
def test_erasure_without_requester_records_system_actor() -> None:
    """A CLI erasure with no requester cancels seats and leaves no acting user behind."""
    now = timezone.now()
    staff = User.objects.create_user(email="staff-cli@example.edu", display_name="Staff")
    erased = User.objects.create_user(email="cli-erase@example.edu", display_name="CLI")
    club = Organization.objects.create(slug="cli-club", name="CLI Club", created_by=staff)
    officer = Membership.objects.create(
        organization=club,
        user=erased,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )
    event = Event.objects.create(
        organization=club,
        title="Cli event",
        status=Event.Status.PUBLISHED,
        starts_at=now + timedelta(days=2),
        ends_at=now + timedelta(days=2, hours=1),
        creator=staff,
    )
    registration = Registration.objects.create(event=event, user=erased)

    erase_user(erased, reason="cli")

    officer.refresh_from_db()
    assert officer.state == Membership.State.LEFT
    assert officer.role_changed_by_id is None
    registration.refresh_from_db()
    assert registration.status == Registration.Status.CANCELLED
    assert registration.cancelled_by_id is None
    audit = AuditEvent.objects.get(action="membership.left", object_id=str(officer.pk))
    assert audit.actor_id is None
    assert audit.actor_kind == AuditEvent.ActorKind.SYSTEM

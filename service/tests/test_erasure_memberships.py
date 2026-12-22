"""Erasure effects on club memberships and event registrations."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from functools import partial
from io import StringIO
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import connection
from django.db.models.query import QuerySet
from django.db.models.signals import post_save
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from engage.accounts import privacy
from engage.accounts.models import User
from engage.accounts.privacy import erase_own_account, erase_user
from engage.audit.models import AuditEvent
from engage.events.models import Attendance, Event, Registration
from engage.events.services import register_for_event, self_check_in, update_event
from engage.notifications.models import OutboundEmail
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    admin_update_membership,
    appoint_officer,
    approve_membership,
    create_membership_for_staff,
    leave_membership,
    remove_member,
    request_membership,
    restore_membership,
)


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
    viewer = Client()
    viewer.force_login(other)
    seat_url = f"/api/v1/events/{seat_event.pk}/"
    assert viewer.get(seat_url).json()["spots_left"] == 0

    queued: list[OutboundEmail] = []

    def capture(
        sender: type[OutboundEmail], instance: OutboundEmail, created: bool, **kwargs: object
    ) -> None:
        if created:
            queued.append(instance)

    # Every email path creates an OutboundEmail row, so a row created during erasure is an email,
    # whichever module queued it. Erasure deletes the erased user's rows after the fact, so counting
    # rows afterwards would prove nothing.
    post_save.connect(capture, sender=OutboundEmail, weak=False)
    try:
        erase_user(erased, requested_by=staff, reason="gdpr_request")
    finally:
        post_save.disconnect(capture, sender=OutboundEmail)
    assert queued == []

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

    assert viewer.get(seat_url).json()["spots_left"] == 1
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


def _leader(organization: Organization, user: User) -> Membership:
    """Make ``user`` an active officer of ``organization``."""
    return Membership.objects.create(
        organization=organization,
        user=user,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="President",
    )


SOLE_OFFICER_MESSAGE = (
    "You are the only officer of {clubs}. Appoint another officer or ask campus staff "
    "before deleting your account."
)


@pytest.mark.django_db
def test_self_service_erasure_refused_for_sole_officer_and_names_every_live_club() -> None:
    """The sole officer of two live clubs is refused, the message names both, and nothing changes.

    A club that is archived does not count, so its sole officer is not what blocks erasure.
    """
    staff = User.objects.create_user(
        email="staff-guard@example.edu", display_name="Staff", is_staff=True
    )
    officer = User.objects.create_user(
        email="sole-guard@example.edu", display_name="Sole", password="test-password-123"
    )
    chess = Organization.objects.create(slug="chess-guard", name="Chess Club", created_by=staff)
    robotics = Organization.objects.create(
        slug="robotics-guard", name="Robotics Club", created_by=staff
    )
    archived = Organization.objects.create(slug="old-guard", name="Old Club", created_by=staff)
    _leader(chess, officer)
    _leader(robotics, officer)
    _leader(archived, officer)
    Organization.objects.filter(pk=archived.pk).update(status=Organization.Status.ARCHIVED)

    client = Client()
    client.force_login(officer)
    res = client.post(
        "/api/v1/me/delete/",
        data=json.dumps({"confirmation": "DELETE"}),
        content_type="application/json",
    )

    assert res.status_code == 400
    assert res.json() == [SOLE_OFFICER_MESSAGE.format(clubs="Chess Club, Robotics Club")]
    officer.refresh_from_db()
    assert officer.deleted_at is None
    assert officer.is_active is True
    assert (
        Membership.objects.filter(
            user=officer, state=Membership.State.ACTIVE, role=Membership.Role.OFFICER
        ).count()
        == 3
    )


@pytest.mark.django_db
def test_self_service_erasure_allowed_with_co_officer_and_remaining_officer_cannot_leave() -> None:
    """With a co-officer, erasure succeeds, and the remaining officer is then the last one."""
    staff = User.objects.create_user(
        email="staff-co@example.edu", display_name="Staff", is_staff=True
    )
    leaving = User.objects.create_user(
        email="co-leaving@example.edu", display_name="Leaving", password="test-password-123"
    )
    remaining = User.objects.create_user(email="co-remaining@example.edu", display_name="Remaining")
    club = Organization.objects.create(slug="co-club", name="Co Club", created_by=staff)
    _leader(club, leaving)
    remaining_membership = _leader(club, remaining)

    client = Client()
    client.force_login(leaving)
    res = client.post(
        "/api/v1/me/delete/",
        data=json.dumps({"confirmation": "DELETE"}),
        content_type="application/json",
    )

    assert res.status_code == 200
    assert res.json() == {"status": "erased"}
    leaving_membership = Membership.objects.get(organization=club, user=leaving)
    assert leaving_membership.state == Membership.State.LEFT
    assert leaving_membership.role == Membership.Role.MEMBER
    with pytest.raises(ValidationError, match="Cannot leave as the last active officer"):
        leave_membership(remaining, remaining_membership)


@pytest.mark.django_db
def test_officer_quorum_ignores_erased_accounts_that_still_hold_an_active_row() -> None:
    """An erased account whose officer row is still ACTIVE does not count toward quorum.

    Rows left behind before this change are simulated by deactivating the account directly.
    """
    staff = User.objects.create_user(
        email="staff-legacy@example.edu", display_name="Staff", is_staff=True
    )
    survivor = User.objects.create_user(
        email="legacy-survivor@example.edu", display_name="Survivor", password="test-password-123"
    )
    legacy = User.objects.create_user(email="legacy-erased@example.edu", display_name="Legacy")
    club = Organization.objects.create(slug="legacy-club", name="Quorum Club", created_by=staff)
    survivor_membership = _leader(club, survivor)
    _leader(club, legacy)
    User.objects.filter(pk=legacy.pk).update(is_active=False, deleted_at=timezone.now())

    with pytest.raises(ValidationError, match="Cannot leave as the last active officer"):
        leave_membership(survivor, survivor_membership)

    client = Client()
    client.force_login(survivor)
    res = client.post(
        "/api/v1/me/delete/",
        data=json.dumps({"confirmation": "DELETE"}),
        content_type="application/json",
    )
    assert res.status_code == 400
    assert res.json() == [SOLE_OFFICER_MESSAGE.format(clubs="Quorum Club")]


@pytest.mark.django_db
def test_admin_action_erases_sole_officer_without_officer_check(
    admin_client: Client, admin_user: User
) -> None:
    """The Django Admin erasure action is staff erasure, so the sole-officer rule does not apply."""
    sole = User.objects.create_user(email="admin-sole@example.edu", display_name="Admin Sole")
    club = Organization.objects.create(
        slug="admin-sole-club", name="Admin Sole Club", created_by=admin_user
    )
    sole_membership = _leader(club, sole)

    res = admin_client.post(
        reverse("admin:accounts_user_changelist"),
        {"action": "erase_selected_users", "_selected_action": [str(sole.pk)]},
        follow=True,
    )

    assert res.status_code == 200
    assert b"Erased and anonymized 1 user account(s)." in res.content
    sole.refresh_from_db()
    assert sole.deleted_at is not None
    sole_membership.refresh_from_db()
    assert sole_membership.state == Membership.State.LEFT


@pytest.mark.django_db
def test_staff_erasure_of_sole_officer_proceeds_and_leaves_club_without_officer() -> None:
    """Campus staff can erase a sole officer through the CLI; the club is left for staff to fix."""
    staff = User.objects.create_user(
        email="staff-cli-sole@example.edu", display_name="Staff", is_staff=True
    )
    sole = User.objects.create_user(email="sole-cli@example.edu", display_name="Sole")
    club = Organization.objects.create(slug="cli-sole", name="Sole Club", created_by=staff)
    sole_membership = _leader(club, sole)

    call_command(
        "engage_erase_user",
        email="sole-cli@example.edu",
        reason="gdpr",
        yes=True,
        stdout=StringIO(),
    )

    sole.refresh_from_db()
    assert sole.deleted_at is not None
    sole_membership.refresh_from_db()
    assert sole_membership.state == Membership.State.LEFT
    assert not Membership.objects.filter(
        organization=club, role=Membership.Role.OFFICER, state=Membership.State.ACTIVE
    ).exists()


def _assert_documented_lock_order(locked: list[str]) -> None:
    """Assert the whole lock sequence follows User, Event, Organization, Membership, Registration.

    The import tables come last: an import locks the club before its own rows too.

    The User row may be taken again later in the same transaction, for example by the officer
    check, so only the first lock of each model is compared. An Event lock must never come after an
    Organization lock, because event services lock an event before its club. The full sequence is
    checked, not a prefix, so a later scan that re-locks events fails the test.

    Args:
        locked: Model names in the order their select_for_update calls ran.
    """
    assert locked[0] == "User", locked
    assert list(dict.fromkeys(locked)) == [
        "User",
        "Event",
        "Organization",
        "Membership",
        "Registration",
        "ImportedRecord",
        "ImportRow",
    ], locked
    first_organization = locked.index("Organization")
    assert "Event" not in locked[first_organization:], locked


@pytest.mark.django_db
def test_erasure_locks_user_then_events_then_organizations(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both erasure entry points lock the User, then the Events, then the Organizations.

    Event services lock an event together with its organization, so an erasure that locked a
    club before the events could wait on a registration holding the event while that registration
    waits on the club. Recording the lock calls pins the order without relying on timing.
    """
    staff = User.objects.create_user(email="order-staff@example.edu", is_staff=True)
    club = Organization.objects.create(slug="order-club", name="Order Club", created_by=staff)
    now = timezone.now()
    users = [
        User.objects.create_user(email=f"order-erased-{index}@example.edu") for index in range(2)
    ]
    for user in users:
        Membership.objects.create(
            organization=club, user=user, role=Membership.Role.MEMBER, state=Membership.State.ACTIVE
        )
        event = Event.objects.create(
            organization=club,
            title="Order event",
            status=Event.Status.PUBLISHED,
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=2),
            creator=staff,
        )
        Registration.objects.create(event=event, user=user)

    locked: list[str] = []
    original = QuerySet.select_for_update

    def record(self: QuerySet, *args: Any, **kwargs: Any) -> QuerySet:
        locked.append(self.model.__name__)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", record)
    erase_own_account(users[0])
    _assert_documented_lock_order(locked)

    locked.clear()
    erase_user(users[1], reason="gdpr_request")
    _assert_documented_lock_order(locked)


@pytest.mark.django_db(transaction=True)
def test_concurrent_erasure_and_club_writes_do_not_deadlock(race: Any) -> None:
    """Erasure racing a registration or an event cancellation in the same club never deadlocks.

    Every round uses a fresh club. The erased user is an ordinary member with a future seat. In
    alternate rounds another learner registers, or an officer cancels the event. Both calls must
    succeed, since a database deadlock surfaces as an error outcome. The erased user then holds no
    live seat and no open membership, and the other writer's effect is kept.
    """
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    staff = User.objects.create_user(email="race-staff@example.edu", is_staff=True)
    for index in range(6):
        now = timezone.now()
        club = Organization.objects.create(
            slug=f"race-erase-{index}", name=f"Race erase {index}", created_by=staff
        )
        officer = User.objects.create_user(email=f"race-officer-{index}@example.edu")
        erased = User.objects.create_user(email=f"race-erased-{index}@example.edu")
        Membership.objects.create(
            organization=club,
            user=officer,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
            officer_title="Chair",
        )
        Membership.objects.create(
            organization=club,
            user=erased,
            role=Membership.Role.MEMBER,
            state=Membership.State.ACTIVE,
        )
        event = Event.objects.create(
            organization=club,
            title="Race event",
            status=Event.Status.PUBLISHED,
            starts_at=now + timedelta(days=2),
            ends_at=now + timedelta(days=2, hours=2),
            creator=staff,
        )
        Registration.objects.create(event=event, user=erased)

        if index % 2 == 0:
            learner = User.objects.create_user(email=f"race-learner-{index}@example.edu")
            outcomes = race(
                partial(erase_own_account, erased),
                partial(register_for_event, event, learner),
            )
        else:
            learner = None
            outcomes = race(
                partial(erase_own_account, erased),
                partial(update_event, staff, event, status=Event.Status.CANCELLED),
            )

        assert outcomes == [None, None], outcomes
        erased.refresh_from_db()
        assert erased.deleted_at is not None
        assert not Registration.objects.filter(
            user=erased, status=Registration.Status.REGISTERED
        ).exists()
        assert not Membership.objects.filter(
            user=erased, state__in=[Membership.State.ACTIVE, Membership.State.PENDING]
        ).exists()
        if learner is None:
            event.refresh_from_db()
            assert event.status == Event.Status.CANCELLED
        else:
            assert Registration.objects.get(event=event, user=learner).status == (
                Registration.Status.REGISTERED
            )


@pytest.mark.django_db
def test_stale_copy_of_an_erased_user_cannot_register_join_or_check_in() -> None:
    """Writes refuse the account from the locked row, not from a copy loaded before erasure.

    The copy still reads as active, so only the row locked inside each write shows the erasure.
    """
    staff = User.objects.create_user(email="stale-staff@example.edu", is_staff=True)
    club = Organization.objects.create(
        slug="stale-club",
        name="Stale Club",
        created_by=staff,
        membership_policy=Organization.MembershipPolicy.OPEN,
    )
    now = timezone.now()
    event = Event.objects.create(
        organization=club,
        title="Stale event",
        status=Event.Status.PUBLISHED,
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=2),
        creator=staff,
    )
    learner = User.objects.create_user(email="stale-learner@example.edu")
    stale = User.objects.get(pk=learner.pk)
    erase_user(User.objects.get(pk=learner.pk), reason="gdpr_request")
    assert stale.is_active is True

    with pytest.raises(PermissionDenied):
        register_for_event(event, stale)
    with pytest.raises(PermissionDenied):
        request_membership(club, stale)
    with pytest.raises(PermissionDenied):
        self_check_in(stale, event, "0000")

    assert not Registration.objects.filter(user=learner).exists()
    assert not Membership.objects.filter(user=learner).exists()


def _member_of(organization: Organization, user: User, state: str) -> Membership:
    """Create an ordinary member row for ``user`` in ``state``."""
    return Membership.objects.create(
        organization=organization, user=user, role=Membership.Role.MEMBER, state=state
    )


@pytest.mark.django_db
def test_restore_refuses_an_erased_member_read_before_erasure() -> None:
    """A removed member whose account was erased cannot be restored, even from a stale copy.

    Erasure leaves a REMOVED row as it is, so the club row is still restorable. The copy still
    reads the account as active, so only the user row locked inside the restore shows the erasure.
    """
    staff = User.objects.create_user(email="restore-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(email="restore-erased@example.edu", display_name="Former")
    club = Organization.objects.create(slug="restore-club", name="Restore Club", created_by=staff)
    removed = remove_member(staff, _member_of(club, learner, Membership.State.ACTIVE))
    stale = Membership.objects.select_related("user").get(pk=removed.pk)
    erase_user(User.objects.get(pk=learner.pk), reason="gdpr_request")
    assert stale.user.is_active is True

    with pytest.raises(PermissionDenied):
        restore_membership(staff, stale)

    assert Membership.objects.get(pk=removed.pk).state == Membership.State.REMOVED


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("role", "state"),
    [
        pytest.param(Membership.Role.MEMBER, Membership.State.ACTIVE, id="restore-member"),
        pytest.param(Membership.Role.OFFICER, Membership.State.ACTIVE, id="restore-officer"),
    ],
)
def test_admin_update_refuses_to_restore_a_deactivated_member(role: str, state: str) -> None:
    """Staff cannot restore a deactivated account into a club, as a member or as an officer."""
    staff = User.objects.create_user(email="admin-restore-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(
        email="admin-restore-inactive@example.edu", display_name="Inactive"
    )
    club = Organization.objects.create(slug="admin-restore", name="Admin Restore", created_by=staff)
    removed = remove_member(staff, _member_of(club, learner, Membership.State.ACTIVE))
    User.objects.filter(pk=learner.pk).update(is_active=False)

    with pytest.raises(PermissionDenied):
        admin_update_membership(staff, removed, role=role, state=state, officer_title="President")

    row = Membership.objects.get(pk=removed.pk)
    assert row.state == Membership.State.REMOVED
    assert row.role == Membership.Role.MEMBER


@pytest.mark.django_db
def test_sole_officer_of_an_inactive_club_cannot_erase_their_own_account() -> None:
    """An inactive club still has its people and its renewal, so its sole officer stays."""
    staff = User.objects.create_user(email="inactive-guard-staff@example.edu", is_staff=True)
    officer = User.objects.create_user(
        email="inactive-guard@example.edu", display_name="Lapsed", password="test-password-123"
    )
    club = Organization.objects.create(slug="lapsed-guard", name="Lapsed Club", created_by=staff)
    _leader(club, officer)
    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.INACTIVE)

    client = Client()
    client.force_login(officer)
    res = client.post(
        "/api/v1/me/delete/",
        data=json.dumps({"confirmation": "DELETE"}),
        content_type="application/json",
    )

    assert res.status_code == 400
    assert res.json() == [SOLE_OFFICER_MESSAGE.format(clubs="Lapsed Club")]
    officer.refresh_from_db()
    assert officer.deleted_at is None


@pytest.mark.django_db
def test_appoint_officer_refuses_a_deactivated_member() -> None:
    """A deactivated account that still holds an active row cannot be made an officer."""
    staff = User.objects.create_user(email="appoint-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(email="appoint-inactive@example.edu", display_name="Idle")
    club = Organization.objects.create(slug="appoint-club", name="Appoint Club", created_by=staff)
    membership = _member_of(club, learner, Membership.State.ACTIVE)
    User.objects.filter(pk=learner.pk).update(is_active=False)

    with pytest.raises(PermissionDenied):
        appoint_officer(staff, membership, title="President")

    assert Membership.objects.get(pk=membership.pk).role == Membership.Role.MEMBER


@pytest.mark.django_db
def test_approve_refuses_a_pending_request_from_an_erased_account() -> None:
    """Erasure ends a pending request, so approving a stale copy of it must not reinstate it."""
    staff = User.objects.create_user(email="approve-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(email="approve-erased@example.edu", display_name="Gone")
    club = Organization.objects.create(slug="approve-club", name="Approve Club", created_by=staff)
    pending = _member_of(club, learner, Membership.State.PENDING)
    stale = Membership.objects.select_related("user").get(pk=pending.pk)
    erase_user(User.objects.get(pk=learner.pk), reason="gdpr_request")

    with pytest.raises(PermissionDenied):
        approve_membership(staff, stale)

    assert Membership.objects.get(pk=pending.pk).state == Membership.State.LEFT


@pytest.mark.django_db
def test_staff_cannot_create_a_membership_for_an_erased_account() -> None:
    """Staff cannot create an active membership for an account read before it was erased."""
    staff = User.objects.create_user(email="create-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(email="create-erased@example.edu", display_name="Gone")
    club = Organization.objects.create(slug="create-club", name="Create Club", created_by=staff)
    stale = User.objects.get(pk=learner.pk)
    erase_user(User.objects.get(pk=learner.pk), reason="gdpr_request")

    with pytest.raises(PermissionDenied):
        create_membership_for_staff(staff, club, stale)

    assert not Membership.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_removing_a_deactivated_member_still_goes_through() -> None:
    """The closed-account refusal covers grants only, so staff can still take a member out."""
    staff = User.objects.create_user(email="remove-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(email="remove-inactive@example.edu", display_name="Idle")
    club = Organization.objects.create(slug="remove-club", name="Remove Club", created_by=staff)
    membership = _member_of(club, learner, Membership.State.ACTIVE)
    User.objects.filter(pk=learner.pk).update(is_active=False)

    updated = admin_update_membership(
        staff,
        membership,
        role=Membership.Role.MEMBER,
        state=Membership.State.REMOVED,
    )

    assert updated.state == Membership.State.REMOVED


@pytest.mark.django_db
def test_admin_update_locks_the_user_row_before_the_club(monkeypatch: pytest.MonkeyPatch) -> None:
    """The member's User row is locked before the club rows, the documented order.

    The restore path takes the club rows. If the update locked the club first, the restore's user
    lock would come after it, the reverse of the order erasure uses, and the two could deadlock.
    """
    staff = User.objects.create_user(email="order-admin-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(email="order-admin-member@example.edu")
    club = Organization.objects.create(slug="order-admin", name="Order Admin", created_by=staff)
    membership = remove_member(staff, _member_of(club, learner, Membership.State.ACTIVE))

    locked: list[str] = []
    original = QuerySet.select_for_update

    def record(self: QuerySet, *args: Any, **kwargs: Any) -> QuerySet:
        locked.append(self.model.__name__)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", record)
    admin_update_membership(
        staff, membership, role=Membership.Role.MEMBER, state=Membership.State.ACTIVE
    )

    assert locked[0] == "User", locked
    assert locked.index("Organization") > locked.index("User"), locked


@pytest.mark.django_db(transaction=True)
def test_concurrent_erasure_and_a_seat_or_join_elsewhere_leave_nothing_open(race: Any) -> None:
    """An erased user who registers or joins another club at once keeps no seat or membership.

    Erasure and the write both take the user row first. The write either commits before erasure
    reads its scope, so erasure cancels the seat or ends the membership, or it waits and is refused
    with PermissionDenied. Even rounds register for an event, and odd rounds request membership.
    """
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    staff = User.objects.create_user(email="cross-race-staff@example.edu", is_staff=True)
    for index in range(6):
        now = timezone.now()
        home = Organization.objects.create(
            slug=f"cross-home-{index}", name=f"Cross home {index}", created_by=staff
        )
        other = Organization.objects.create(
            slug=f"cross-other-{index}",
            name=f"Cross other {index}",
            created_by=staff,
            membership_policy=Organization.MembershipPolicy.OPEN,
        )
        erased = User.objects.create_user(email=f"cross-erased-{index}@example.edu")
        Membership.objects.create(
            organization=home,
            user=erased,
            role=Membership.Role.MEMBER,
            state=Membership.State.ACTIVE,
        )
        event = Event.objects.create(
            organization=other,
            title="Cross event",
            status=Event.Status.PUBLISHED,
            starts_at=now + timedelta(days=2),
            ends_at=now + timedelta(days=2, hours=2),
            creator=staff,
        )
        if index % 2 == 0:
            write = partial(register_for_event, event, erased)
        else:
            write = partial(request_membership, other, erased)

        outcomes = race(partial(erase_own_account, erased), write)

        assert outcomes[0] is None, outcomes
        assert outcomes[1] is None or isinstance(outcomes[1], PermissionDenied), outcomes
        erased.refresh_from_db()
        assert erased.deleted_at is not None
        assert not Registration.objects.filter(
            user=erased, status=Registration.Status.REGISTERED
        ).exists()
        assert not Membership.objects.filter(
            user=erased, state__in=[Membership.State.ACTIVE, Membership.State.PENDING]
        ).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("write", ["register", "join"])
def test_write_started_during_erasure_waits_and_is_refused(
    monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    """A seat or membership that starts while erasure holds the user row waits, then is refused.

    The writer starts from inside erasure, after the cancel scan and before the commit, so the
    timing is fixed and the race does not depend on scheduling. Without the user row lock the
    writer would commit unseen by erasure, and its seat or membership would survive.
    """
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    staff = User.objects.create_user(email=f"mid-staff-{write}@example.edu", is_staff=True)
    club = Organization.objects.create(
        slug=f"mid-club-{write}",
        name=f"Mid club {write}",
        created_by=staff,
        membership_policy=Organization.MembershipPolicy.OPEN,
    )
    now = timezone.now()
    event = Event.objects.create(
        organization=club,
        title="Mid event",
        status=Event.Status.PUBLISHED,
        starts_at=now + timedelta(days=2),
        ends_at=now + timedelta(days=2, hours=2),
        creator=staff,
    )
    learner = User.objects.create_user(email=f"mid-learner-{write}@example.edu")
    outcomes: list[BaseException | None] = []

    def attempt() -> None:
        try:
            if write == "register":
                register_for_event(event, User.objects.get(pk=learner.pk))
            else:
                request_membership(club, User.objects.get(pk=learner.pk))
            outcomes.append(None)
        except Exception as exc:
            outcomes.append(exc)
        finally:
            connection.close()

    writer = threading.Thread(target=attempt)
    original_cancel = privacy._cancel_future_registrations_for_erasure

    def cancel_then_write(user: User, *, actor: User | None, now: datetime) -> int:
        changed = original_cancel(user, actor=actor, now=now)
        writer.start()
        writer.join(timeout=2)
        return changed

    monkeypatch.setattr(privacy, "_cancel_future_registrations_for_erasure", cancel_then_write)
    erase_user(learner, reason="gdpr_request")
    writer.join()

    assert len(outcomes) == 1
    assert isinstance(outcomes[0], PermissionDenied), outcomes
    assert not Registration.objects.filter(
        user=learner, status=Registration.Status.REGISTERED
    ).exists()
    assert not Membership.objects.filter(
        user=learner, state__in=[Membership.State.ACTIVE, Membership.State.PENDING]
    ).exists()

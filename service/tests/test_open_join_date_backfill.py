"""Backfill of join dates for open-club memberships that were left before the date was recorded."""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from types import ModuleType
from typing import Any

import pytest
from django.apps import apps as global_apps

from engage.accounts.models import User
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    approve_membership,
    create_organization,
    leave_membership,
    request_membership,
)

MIGRATION_MODULE = "engage.organizations.migrations.0013_backfill_open_club_join_dates"
JOINED_AT = datetime(2026, 9, 1, 12, tzinfo=UTC)


def _migration_module() -> ModuleType:
    """Import the migration module, so its callable can be run against the live models."""
    return importlib.import_module(MIGRATION_MODULE)


def _run_backfill() -> None:
    """Run the backfill against the current model registry, as the migration would."""
    _migration_module().backfill_open_club_join_dates(global_apps, None)


def _left_before_the_fix(
    staff: User, organization: Organization, user: User, *, approved: bool = False
) -> Membership:
    """Join a club, leave it, and drop the join date the way the old code left the row.

    Args:
        staff: Campus staff user who approves a request.
        organization: The club the student joins.
        user: The student.
        approved: Whether the student is approved before leaving, as an approval club needs.

    Returns:
        The membership, in the left state with no join date unless it was approved.
    """
    membership = request_membership(organization, user)
    if approved:
        membership = approve_membership(staff, membership)
    membership = leave_membership(user, membership)
    Membership.objects.filter(pk=membership.pk).update(
        created_at=JOINED_AT, decision_at=membership.decision_at if approved else None
    )
    membership.refresh_from_db()
    return membership


@pytest.fixture
def staff(db: Any) -> User:
    """Return a campus staff user who creates the clubs."""
    return User.objects.create_user(
        email="join-backfill-staff@example.edu", display_name="Staff", is_staff=True
    )


@pytest.mark.django_db
def test_open_club_leavers_get_their_join_day_from_creation(staff: User) -> None:
    """An open club left before the fix gets the day it was joined, and nothing else changes."""
    chess = create_organization(
        staff,
        slug="chess",
        name="Chess",
        membership_policy=Organization.MembershipPolicy.OPEN,
    )
    film = create_organization(
        staff,
        slug="film",
        name="Film",
        membership_policy=Organization.MembershipPolicy.APPROVAL,
    )
    open_leaver = User.objects.create_user(email="join-open@example.edu", display_name="Open")
    withdrawn = User.objects.create_user(email="join-withdrawn@example.edu", display_name="W")
    approved_leaver = User.objects.create_user(email="join-approved@example.edu", display_name="A")
    never_audited = User.objects.create_user(email="join-legacy@example.edu", display_name="L")

    left_open = _left_before_the_fix(staff, chess, open_leaver)
    left_withdrawn = _left_before_the_fix(staff, film, withdrawn)
    left_approved = _left_before_the_fix(staff, film, approved_leaver, approved=True)
    legacy = Membership.objects.create(
        organization=chess,
        user=never_audited,
        state=Membership.State.LEFT,
        created_at=JOINED_AT,
    )
    approved_at = left_approved.decision_at

    _run_backfill()

    left_open.refresh_from_db()
    assert left_open.decision_at == JOINED_AT
    left_withdrawn.refresh_from_db()
    assert left_withdrawn.decision_at is None
    left_approved.refresh_from_db()
    assert left_approved.decision_at == approved_at
    legacy.refresh_from_db()
    assert legacy.decision_at is None


@pytest.mark.django_db
def test_backfill_is_idempotent(staff: User) -> None:
    """A second run finds nothing to change, and a dated row keeps its date."""
    chess = create_organization(
        staff,
        slug="chess-again",
        name="Chess again",
        membership_policy=Organization.MembershipPolicy.OPEN,
    )
    learner = User.objects.create_user(email="join-again@example.edu", display_name="Again")
    membership = _left_before_the_fix(staff, chess, learner)

    _run_backfill()
    _run_backfill()

    membership.refresh_from_db()
    assert membership.decision_at == JOINED_AT

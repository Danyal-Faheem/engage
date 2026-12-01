"""Badges and personal data: the export lists the awards and erasure deletes them."""

from __future__ import annotations

from typing import Any

import pytest

from badge_support import earn_badge
from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.badges.models import BadgeAward, BadgeClass
from engage.badges.services import revoke_badge_award
from engage.organizations.models import Organization
from engage.organizations.services import create_organization


@pytest.fixture
def learner(db: Any) -> User:
    """Return the student who earns badges."""
    return User.objects.create_user(email="badge-api@example.edu", display_name="Ada Lovelace")


@pytest.fixture
def club(db: Any) -> Organization:
    """Return a club that issues a badge."""
    staff = User.objects.create_user(email="badge-api-staff@example.edu", is_staff=True)
    return create_organization(staff, slug="robotics", name="Robotics")


@pytest.fixture
def staff_user(db: Any) -> User:
    """Return a staff user who revokes awards in these tests."""
    return User.objects.create_user(
        email="badge-admin-revoke@example.edu", is_staff=True, is_superuser=True
    )


@pytest.mark.django_db
def test_export_lists_badges_and_erasure_deletes_them(
    learner: User, club: Organization, staff_user: User
) -> None:
    """The export lists the student's awards, revoked ones included. Erasure deletes the awards."""
    earn_badge(learner, name="Exported", issuer=club)
    revoked = earn_badge(learner, name="Revoked")
    revoke_badge_award(staff_user, revoked)
    authored = BadgeClass.objects.create(
        name="Authored", rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, created_by=learner
    )

    payload = export_user_data(learner)

    rows = {row["badge_name"]: row for row in payload["badge_awards"]}
    assert set(rows) == {"Exported", "Revoked"}
    assert rows["Exported"]["issuer_organization_id"] == str(club.pk)
    assert rows["Exported"]["revoked_at"] is None
    assert rows["Revoked"]["revoked_at"] is not None
    assert payload["acted_references"]["badge_classes_created"] == [str(authored.pk)]

    erase_user(learner, reason="gdpr_transient")

    assert not BadgeAward.objects.filter(user=learner).exists()
    authored.refresh_from_db()
    assert authored.created_by_id == learner.pk  # The tombstoned account row is kept.

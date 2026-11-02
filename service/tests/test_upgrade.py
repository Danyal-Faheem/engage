"""Model defaults the upgrade relies on, and the upgrade checker's count comparison.

The end-to-end upgrade from the pre-Stage 6 baseline runs in service/scripts/verify_upgrade.py,
because pytest always builds a fresh test database and cannot see upgraded data.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from engage.accounts.models import User
from engage.organizations.models import Membership, Organization

UPGRADE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_upgrade.py"


def _load_upgrade_script() -> ModuleType:
    """Import the standalone upgrade checker from its file path.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location("verify_upgrade", UPGRADE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclasses look up their module in sys.modules while the class body is executed.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.django_db
def test_upgrade_model_field_defaults() -> None:
    """Verify that new fields on Organization, Membership, and User have correct defaults."""
    user = User.objects.create_user(email="upgrade_test_user@campus.edu")
    assert user.share_course_signals is True

    user.refresh_from_db()
    assert user.share_course_signals is True

    org = Organization.objects.create(
        slug="upgrade-test-org",
        name="Upgrade Test Organization",
    )
    assert org.kind == Organization.Kind.CLUB
    assert org.kind == "club"

    org.refresh_from_db()
    assert org.kind == Organization.Kind.CLUB

    membership = Membership.objects.create(
        organization=org,
        user=user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    assert membership.origin == Membership.Origin.MANUAL
    assert membership.origin == "manual"

    membership.refresh_from_db()
    assert membership.origin == Membership.Origin.MANUAL


@pytest.mark.django_db
def test_upgrade_explicit_values_override_defaults() -> None:
    """Verify that course_space, sync origin, and disabled signals persist accurately."""
    user = User.objects.create_user(
        email="privacy_conscious_user@campus.edu",
        share_course_signals=False,
    )
    assert user.share_course_signals is False
    user.refresh_from_db()
    assert user.share_course_signals is False

    course_space = Organization.objects.create(
        slug="course-cs101-space",
        name="CS101 Course Space",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.UNLISTED,
    )
    assert course_space.kind == Organization.Kind.COURSE_SPACE
    course_space.refresh_from_db()
    assert course_space.kind == Organization.Kind.COURSE_SPACE

    sync_membership = Membership.objects.create(
        organization=course_space,
        user=user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
        origin=Membership.Origin.SYNC,
    )
    assert sync_membership.origin == Membership.Origin.SYNC
    sync_membership.refresh_from_db()
    assert sync_membership.origin == Membership.Origin.SYNC


def test_upgrade_count_comparison_reports_loss_and_gain() -> None:
    """A dropped row, an added row and a missing table must each be reported."""
    upgrade = _load_upgrade_script()
    before = {"users": 3, "memberships": 5, "events": 2}

    assert upgrade.find_count_changes(before, dict(before)) == []
    assert upgrade.find_count_changes(before, {**before, "memberships": 0}) == [
        "memberships: 5 before, 0 after"
    ]
    assert upgrade.find_count_changes(before, {**before, "events": 3}) == [
        "events: 2 before, 3 after"
    ]
    assert upgrade.find_count_changes(before, {"users": 3, "memberships": 5}) == [
        "events: 2 before, None after"
    ]

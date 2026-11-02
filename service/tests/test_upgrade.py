"""Tests verifying upgrade safety and backward compatibility from v0.1.0 data structures."""

from __future__ import annotations

import uuid

import pytest
from django.core.management import call_command
from django.test import override_settings

from engage.accounts.models import User
from engage.events.models import Attendance, CalendarFeedToken, Event, Registration
from engage.identity.models import LoginProvider
from engage.organizations.models import Membership, Organization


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


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_upgrade_seeded_v01_data_compatibility() -> None:
    """Assert all seeded v0.1 data structures survive unchanged with new defaults applied.

    This test runs either after a live upgrade migration of seeded v0.1.0 data, or seeds
    demo data cleanly to verify all models satisfy post-upgrade invariants.
    """
    if not User.objects.filter(email="learner@campus.edu").exists():
        call_command("engage_seed_demo", flush=True)

    # 1. Assert all existing Users survived and have share_course_signals=True
    learner = User.objects.get(email="learner@campus.edu")
    officer = User.objects.get(email="officer@campus.edu")
    admin_user = User.objects.get(email="admin@campus.edu")

    assert learner.display_name == "Jane Student"
    assert learner.share_course_signals is True
    assert officer.display_name == "Alex Officer"
    assert officer.share_course_signals is True
    assert admin_user.display_name == "Dean Smith"
    assert admin_user.share_course_signals is True

    # 2. Assert all existing Organizations survived and have kind="club"
    robotics = Organization.objects.get(slug="robotics-society")
    assert robotics.name == "Robotics & Autonomous Systems Society"
    assert robotics.kind == Organization.Kind.CLUB
    assert robotics.membership_policy == Organization.MembershipPolicy.OPEN

    culinary = Organization.objects.get(slug="culinary-guild")
    assert culinary.name == "Campus Culinary & Fermentation Guild"
    assert culinary.kind == Organization.Kind.CLUB
    assert culinary.membership_policy == Organization.MembershipPolicy.APPROVAL

    # Ensure EVERY organization in the system has a valid kind
    valid_kinds = [k[0] for k in Organization.Kind.choices]
    assert not Organization.objects.exclude(kind__in=valid_kinds).exists()
    assert Organization.objects.filter(kind=Organization.Kind.CLUB).count() >= 2

    # 3. Assert all existing Memberships survived and have origin="manual"
    for membership in Membership.objects.all():
        assert membership.origin == Membership.Origin.MANUAL

    officer_robotics = Membership.objects.get(organization=robotics, user=officer)
    assert officer_robotics.role == Membership.Role.OFFICER
    assert officer_robotics.state == Membership.State.ACTIVE
    assert officer_robotics.origin == Membership.Origin.MANUAL

    # 4. Assert Events, Registrations, and Attendance survived intact
    rover_event = Event.objects.get(organization=robotics, title="Autonomous Rover Showcase")
    assert rover_event.checkin_pin == "482913"

    reg1 = Registration.objects.get(event=rover_event, user=learner)
    assert reg1.status == Registration.Status.REGISTERED

    past_event = Event.objects.get(organization=robotics, title="ROS2 Navigation Workshop")
    reg3 = Registration.objects.get(event=past_event, user=learner)
    att3 = Attendance.objects.get(registration=reg3)
    assert att3.checked_in_at is not None

    # 5. Assert CalendarFeedTokens and LoginProviders survived intact
    assert CalendarFeedToken.objects.filter(user=learner, revoked_at__isnull=True).exists()
    provider = LoginProvider.objects.get(id=uuid.UUID("00000000-0000-4000-a000-000000000001"))
    assert provider.name == "Campus edX"
    assert provider.kind == "openedx"

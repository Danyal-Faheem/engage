"""Badges in the staff admin: revoking awards, creating badges and the issuer choices."""

from __future__ import annotations

from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from badge_support import earn_badge
from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.badges.models import BadgeAward, BadgeClass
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


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_admin_revoke_action_sets_revoked_at_and_audits(
    admin_client: Client, admin_user: User, learner: User
) -> None:
    """The admin revoke action sets revoked_at and writes one audit row per revoked award."""
    award = earn_badge(learner, name="Admin revoke")

    response = admin_client.post(
        reverse("admin:badges_badgeaward_changelist"),
        {"action": "revoke_selected", "_selected_action": [str(award.pk)]},
    )

    assert response.status_code == 302
    award.refresh_from_db()
    assert award.revoked_at is not None
    audit = AuditEvent.objects.get(action="badge_award.revoked", object_id=str(award.pk))
    assert audit.actor == admin_user
    assert audit.changes == {"badge": "Admin revoke"}


@pytest.mark.django_db
def test_view_only_staff_cannot_revoke_awards(client: Client, learner: User) -> None:
    """A staff user who may only view awards cannot run the revoke action on them."""
    award = earn_badge(learner, name="View only")
    viewer = User.objects.create_user(email="badge-viewer@example.edu", is_staff=True)
    viewer.user_permissions.add(
        Permission.objects.get(codename="view_badgeaward", content_type__app_label="badges")
    )
    client.force_login(viewer)

    client.post(
        reverse("admin:badges_badgeaward_changelist"),
        {"action": "revoke_selected", "_selected_action": [str(award.pk)]},
    )

    award.refresh_from_db()
    assert award.revoked_at is None
    assert not AuditEvent.objects.filter(action="badge_award.revoked").exists()


@pytest.mark.django_db
def test_admin_awards_cannot_be_added_or_deleted(admin_client: Client, learner: User) -> None:
    """Awards come only from the evaluator and are revoked, never deleted or added by hand."""
    award = earn_badge(learner, name="Protected")

    assert admin_client.get(reverse("admin:badges_badgeaward_add")).status_code == 403
    response = admin_client.post(
        reverse("admin:badges_badgeaward_delete", args=[award.pk]), {"post": "yes"}
    )
    assert response.status_code == 403
    assert BadgeAward.objects.filter(pk=award.pk).exists()


@pytest.mark.django_db
def test_admin_creates_a_badge_with_its_creator_and_an_audit_row(
    admin_client: Client, admin_user: User
) -> None:
    """Staff create a badge in the admin, and the service records who made it."""
    response = admin_client.post(
        reverse("admin:badges_badgeclass_add"),
        {
            "name": "Campus regular",
            "description": "Came back",
            "rule_type": BadgeClass.RuleType.ATTENDED_EVENTS,
            "rule_count": "3",
            "rule_category": "",
            "active": "on",
        },
    )

    assert response.status_code == 302
    badge = BadgeClass.objects.get(name="Campus regular")
    assert badge.created_by == admin_user
    assert badge.issuer is None
    assert AuditEvent.objects.filter(action="badge_class.created", object_id=str(badge.pk)).exists()


@pytest.mark.django_db
def test_admin_issuer_choices_are_clubs_only(admin_client: Client, admin_user: User) -> None:
    """A course space never appears as a badge issuer, so its rule cannot match nobody quietly."""
    create_organization(admin_user, slug="chess", name="Chess")
    Organization.objects.create(
        slug="bio-101",
        name="Biology 101",
        kind=Organization.Kind.COURSE_SPACE,
        created_by=admin_user,
    )

    response = admin_client.get(reverse("admin:badges_badgeclass_add"))

    issuers = response.context["adminform"].form.fields["issuer"].queryset
    assert [org.slug for org in issuers] == ["chess"]


@pytest.mark.django_db
def test_admin_refuses_a_course_space_as_issuer(admin_client: Client, admin_user: User) -> None:
    """A course space posted as the issuer is refused by the form, and nothing is saved."""
    course = Organization.objects.create(
        slug="bio-102",
        name="Biology 102",
        kind=Organization.Kind.COURSE_SPACE,
        created_by=admin_user,
    )

    response = admin_client.post(
        reverse("admin:badges_badgeclass_add"),
        {
            "name": "Lab regular",
            "rule_type": BadgeClass.RuleType.ATTENDED_EVENTS,
            "rule_count": "1",
            "issuer": str(course.pk),
            "active": "on",
        },
    )

    assert response.status_code == 200
    assert not BadgeClass.objects.filter(name="Lab regular").exists()

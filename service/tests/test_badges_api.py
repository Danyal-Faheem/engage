"""Badges over HTTP: my badges and the badge section of the private and shared records."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from badge_support import earn_badge
from engage.accounts.models import User
from engage.badges.models import BadgeAward, BadgeClass
from engage.badges.services import revoke_badge_award
from engage.events.services import (
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
)
from engage.media.models import MediaAsset
from engage.organizations.models import Organization
from engage.organizations.services import create_organization, create_record_share

MY_BADGES_PATH = "/api/v1/me/badges/"
MY_RECORD_PATH = "/api/v1/me/record/"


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


@pytest.fixture
def signed_in(learner: User) -> APIClient:
    """Return an API client signed in as the learner."""
    client = APIClient()
    client.force_authenticate(user=learner)
    return client


@pytest.mark.django_db
def test_my_badges_requires_sign_in(learner: User) -> None:
    """The badges list needs a signed-in student."""
    assert APIClient().get(MY_BADGES_PATH).status_code == 403


@pytest.mark.django_db
def test_my_badges_lists_only_the_callers_live_awards(
    signed_in: APIClient, learner: User, club: Organization, staff_user: User
) -> None:
    """Revoked awards and other students' awards are never listed."""
    live = earn_badge(learner, name="Robot regular", issuer=club)
    revoked = earn_badge(learner, name="Old badge")
    revoke_badge_award(staff_user, revoked)
    other = User.objects.create_user(email="someone-else@example.edu")
    earn_badge(other, name="Not yours")

    response = signed_in.get(MY_BADGES_PATH)

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body] == [str(live.pk)]
    assert body[0]["name"] == "Robot regular"
    assert body[0]["description"] == "About Robot regular"
    assert body[0]["issuer_name"] == "Robotics"
    assert body[0]["image_url"] is None
    assert body[0]["awarded_at"]
    assert response["Cache-Control"] == "private, no-cache, no-store, must-revalidate"


@pytest.mark.django_db
def test_campus_badge_is_issued_by_the_campus_name(signed_in: APIClient, learner: User) -> None:
    """A campus-wide badge shows the campus name as its issuer."""
    earn_badge(learner, name="Campus regular")

    body = signed_in.get(MY_BADGES_PATH).json()

    assert body[0]["issuer_name"] == settings.ENGAGE_BRAND_NAME


@pytest.mark.django_db
def test_badge_image_is_the_stored_logo_url(
    signed_in: APIClient, learner: User, club: Organization
) -> None:
    """A badge with an image shows the URL that the logo is served from."""
    asset = MediaAsset.objects.create(
        kind=MediaAsset.Kind.ORG_LOGO,
        organization=club,
        file=f"{'e' * 64}.webp",
        content_type="image/webp",
        width=10,
        height=10,
        bytes=100,
        sha256="e" * 64,
    )
    award = earn_badge(learner, name="Logo badge")
    BadgeClass.objects.filter(pk=award.badge_id).update(image=asset)

    body = signed_in.get(MY_BADGES_PATH).json()

    assert body[0]["image_url"] == asset.url
    assert body[0]["image_url"].startswith("/media/")


@pytest.mark.django_db
def test_private_record_shows_live_badges_and_not_revoked_ones(
    signed_in: APIClient, learner: User, club: Organization, staff_user: User
) -> None:
    """The student's own record lists the live badges, oldest first, and never the revoked ones."""
    first = earn_badge(learner, name="First", issuer=club)
    BadgeAward.objects.filter(pk=first.pk).update(awarded_at=datetime(2026, 9, 1, 12, tzinfo=UTC))
    second = earn_badge(learner, name="Second")
    BadgeAward.objects.filter(pk=second.pk).update(awarded_at=datetime(2026, 10, 1, tzinfo=UTC))
    gone = earn_badge(learner, name="Gone")
    revoke_badge_award(staff_user, gone)

    body = signed_in.get(MY_RECORD_PATH).json()

    assert [badge["name"] for badge in body["badges"]] == ["First", "Second"]
    assert body["badges"][0] == {
        "id": str(first.pk),
        "name": "First",
        "description": "About First",
        "image_url": None,
        "issuer_name": "Robotics",
        "awarded_on": "2026-09-01",
    }


@pytest.mark.django_db
def test_record_badges_carry_a_distinct_id_for_each_award(
    signed_in: APIClient, learner: User, club: Organization
) -> None:
    """Two awards with the same name, issuer and day get different ids for a list key."""
    first = earn_badge(learner, name="Twin", issuer=club)
    second = earn_badge(learner, name="Twin", issuer=club)

    body = signed_in.get(MY_RECORD_PATH).json()

    ids = sorted(badge["id"] for badge in body["badges"])
    assert ids == sorted([str(first.pk), str(second.pk)])


@pytest.mark.django_db
def test_shared_record_shows_live_badges_without_sign_in(
    learner: User, club: Organization, staff_user: User
) -> None:
    """A shared record carries the same live badges, and a revoked badge is absent.

    A shared record shows a badge only beside activity that earns it, so the learner has a check-in.
    """
    cache.clear()
    soon = timezone.now() + timedelta(hours=1)
    event = create_event(
        staff_user, club, title="Workshop", starts_at=soon, ends_at=soon + timedelta(hours=1)
    )
    publish_event(staff_user, event)
    check_in_registration(
        staff_user, register_for_event(event, learner), checked_in_at=timezone.now()
    )
    earn_badge(learner, name="Visible", issuer=club)
    gone = earn_badge(learner, name="Hidden")
    revoke_badge_award(staff_user, gone)
    raw_token, _ = create_record_share(learner, expires_in_days=30)

    response = APIClient().get(f"/api/v1/record/{raw_token}/")

    assert response.status_code == 200
    body = response.json()
    assert [badge["name"] for badge in body["badges"]] == ["Visible"]
    assert body["badges"][0]["issuer_name"] == "Robotics"
    assert "Hidden" not in response.content.decode()


@pytest.mark.django_db
def test_my_record_with_no_badges_still_returns_an_empty_list(
    signed_in: APIClient, learner: User
) -> None:
    """A student with no badges gets an empty list, not a missing key."""
    body = signed_in.get(MY_RECORD_PATH).json()

    assert body["badges"] == []

"""API tests for club and course space announcements: the feed, posting, editing and removal."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.organizations.models import Announcement, Membership, Organization
from engage.organizations.services import (
    ANNOUNCEMENT_DAILY_LIMIT,
    create_membership_for_staff,
    create_organization,
)
from test_api import auth_header_for_user


@pytest.fixture
def api() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user."""
    return User.objects.create_user(email="c6-api-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """An active, listed club."""
    return create_organization(staff, slug="c6-api-club", name="C6 API Club")


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    """An officer of the club."""
    user = User.objects.create_user(email="c6-api-officer@example.edu")
    create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)
    return user


@pytest.fixture
def member(staff: User, club: Organization) -> User:
    """An ordinary member of the club."""
    user = User.objects.create_user(email="c6-api-member@example.edu")
    create_membership_for_staff(staff, club, user)
    return user


def _feed_url(club: Organization) -> str:
    """Return the announcements collection URL for a club."""
    return f"/api/v1/organizations/{club.pk}/announcements/"


def _post_update(api: APIClient, user: User, club: Organization, **overrides: Any) -> Any:
    """Post an update through the API as a user and return the response."""
    payload = {"title": "Welcome back", "body": "Meeting moved to Room 4."}
    payload.update(overrides)
    return api.post(_feed_url(club), payload, format="json", **auth_header_for_user(user))


@pytest.mark.django_db
def test_members_see_all_members_updates_and_officers_see_officer_only_ones_too(
    api: APIClient, officer: User, member: User, club: Organization
) -> None:
    created = _post_update(api, officer, club, title="Open to all")
    assert created.status_code == 201
    body = created.json()
    assert body["title"] == "Open to all"
    assert body["author_name"] == officer.display_name
    assert body["can_edit"] is True and body["can_remove"] is True
    _post_update(api, officer, club, title="Officers only", audience="officers")

    member_feed = api.get(_feed_url(club), **auth_header_for_user(member)).json()
    assert [row["title"] for row in member_feed] == ["Open to all"]
    assert member_feed[0]["can_edit"] is False and member_feed[0]["can_remove"] is False

    officer_titles = [
        row["title"] for row in api.get(_feed_url(club), **auth_header_for_user(officer)).json()
    ]
    assert sorted(officer_titles) == ["Officers only", "Open to all"]


@pytest.mark.django_db
def test_non_members_get_an_empty_feed_and_anonymous_callers_are_refused(
    api: APIClient, officer: User, club: Organization
) -> None:
    _post_update(api, officer, club)
    outsider = User.objects.create_user(email="c6-api-outsider@example.edu")

    response = api.get(_feed_url(club), **auth_header_for_user(outsider))
    assert response.status_code == 200
    assert response.json() == []
    assert api.get(_feed_url(club)).status_code in (401, 403)


@pytest.mark.django_db
def test_members_cannot_post_and_bad_text_is_a_validation_error(
    api: APIClient, officer: User, member: User, club: Organization
) -> None:
    assert _post_update(api, member, club).status_code == 403

    blank_title = _post_update(api, officer, club, title="   ")
    assert blank_title.status_code == 400
    too_long = _post_update(api, officer, club, body="x" * 5001)
    assert too_long.status_code == 400
    assert not Announcement.objects.exists()


@pytest.mark.django_db
def test_the_daily_limit_is_a_clear_400(api: APIClient, officer: User, club: Organization) -> None:
    for index in range(ANNOUNCEMENT_DAILY_LIMIT):
        assert _post_update(api, officer, club, title=f"Update {index}").status_code == 201

    response = _post_update(api, officer, club, title="One too many")

    assert response.status_code == 400
    assert "updates in the last 24 hours" in str(response.json())


@pytest.mark.django_db
def test_only_the_author_can_edit_and_only_within_24_hours(
    api: APIClient, staff: User, officer: User, club: Organization
) -> None:
    other = User.objects.create_user(email="c6-api-other@example.edu")
    create_membership_for_staff(staff, club, other, role=Membership.Role.OFFICER)
    post_id = _post_update(api, officer, club).json()["id"]
    url = f"{_feed_url(club)}{post_id}/"

    assert (
        api.patch(
            url, {"title": "Mine now"}, format="json", **auth_header_for_user(other)
        ).status_code
        == 403
    )
    edited = api.patch(
        url, {"title": "Edited title"}, format="json", **auth_header_for_user(officer)
    )
    assert edited.status_code == 200
    assert edited.json()["title"] == "Edited title"
    assert edited.json()["edited_at"] is not None

    Announcement.objects.filter(pk=post_id).update(
        published_at=timezone.now() - timedelta(hours=25)
    )
    late = api.patch(url, {"title": "Too late"}, format="json", **auth_header_for_user(officer))
    assert late.status_code == 400


@pytest.mark.django_db
def test_removal_hides_the_update_for_everyone(
    api: APIClient, officer: User, member: User, club: Organization
) -> None:
    post_id = _post_update(api, officer, club).json()["id"]
    remove_url = f"{_feed_url(club)}{post_id}/remove/"

    assert api.post(remove_url, **auth_header_for_user(member)).status_code == 403
    removed = api.post(remove_url, **auth_header_for_user(officer))

    assert removed.status_code == 200
    assert removed.json()["can_remove"] is False
    assert api.get(_feed_url(club), **auth_header_for_user(member)).json() == []
    assert api.get(_feed_url(club), **auth_header_for_user(officer)).json() == []


@pytest.mark.django_db
def test_club_can_be_addressed_by_slug_and_unknown_clubs_are_404(
    api: APIClient, officer: User, club: Organization
) -> None:
    _post_update(api, officer, club)

    by_slug = api.get(
        f"/api/v1/organizations/{club.slug}/announcements/", **auth_header_for_user(officer)
    )
    assert by_slug.status_code == 200
    assert len(by_slug.json()) == 1

    missing = api.get(
        "/api/v1/organizations/no-such-club/announcements/", **auth_header_for_user(officer)
    )
    assert missing.status_code == 404

"""API tests for content reports: filing, the 404 rule, the per-account budget, the staff queue and
resolution, and the hidden flag on the club feed."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.moderation.models import ContentReport
from engage.moderation.services import report_content, resolve_content_reports
from engage.organizations.models import Announcement, Membership, Organization
from engage.organizations.services import (
    create_membership_for_staff,
    create_organization,
    post_announcement,
)
from test_api import auth_header_for_user

REPORTS_URL = "/api/v1/content-reports/"


@pytest.fixture
def api() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff."""
    return User.objects.create_user(email="cr-api-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """A listed club."""
    return create_organization(staff, slug="cr-api-club", name="CR API Club")


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    """A club officer who posts an update."""
    user = User.objects.create_user(email="cr-api-officer@example.edu")
    create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)
    return user


@pytest.fixture
def member(staff: User, club: Organization) -> User:
    """An ordinary member."""
    user = User.objects.create_user(email="cr-api-member@example.edu")
    create_membership_for_staff(staff, club, user)
    return user


@pytest.fixture
def outsider(db: None) -> User:
    """A signed-in student with no membership."""
    return User.objects.create_user(email="cr-api-outsider@example.edu")


@pytest.fixture
def update(officer: User, club: Organization) -> Announcement:
    """An all-members update."""
    return post_announcement(officer, club, title="Field day", body="Bring boots.")


def _file(api: APIClient, user: User, target_type: str, target_id: Any, **extra: Any) -> Any:
    """File a report through the API as a user."""
    payload = {"target_type": target_type, "target_id": str(target_id), "reason": "spam"}
    payload.update(extra)
    return api.post(REPORTS_URL, payload, format="json", **auth_header_for_user(user))


@pytest.mark.django_db
def test_member_files_a_report_and_gets_back_only_its_own_fields(
    api: APIClient, member: User, update: Announcement
) -> None:
    response = _file(
        api, member, "announcement", update.pk, reason="harassment", details="Rude to people."
    )

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "target_type", "target_id", "reason", "status", "created_at"}
    assert body["status"] == "open"
    assert ContentReport.objects.get(pk=body["id"]).details == "Rude to people."


@pytest.mark.django_db
def test_a_missing_item_and_one_the_caller_cannot_see_get_the_same_404(
    api: APIClient, outsider: User, update: Announcement
) -> None:
    hidden = _file(api, outsider, "announcement", update.pk)
    missing = _file(api, outsider, "announcement", uuid.uuid4())

    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()
    assert not ContentReport.objects.exists()


@pytest.mark.django_db
def test_a_second_open_report_is_a_clear_400(
    api: APIClient, member: User, update: Announcement
) -> None:
    assert _file(api, member, "announcement", update.pk).status_code == 201

    response = _file(api, member, "announcement", update.pk)

    assert response.status_code == 400
    assert "already reported" in str(response.json())


@pytest.mark.django_db
def test_filing_is_budgeted_per_account_at_ten_an_hour(
    api: APIClient, member: User, outsider: User
) -> None:
    missing = uuid.uuid4()
    # Each attempt is a 404 for an item that does not exist. The budget still counts it.
    for _ in range(10):
        assert _file(api, member, "organization", missing).status_code == 404

    throttled = _file(api, member, "organization", missing)

    assert throttled.status_code == 429
    # Another account has its own budget, and the staff queue is not counted against it.
    assert _file(api, outsider, "organization", missing).status_code == 404
    queue = api.get(REPORTS_URL, **auth_header_for_user(member))
    assert queue.status_code == 403


@pytest.mark.django_db
def test_staff_queue_is_staff_only(api: APIClient, member: User, staff: User) -> None:
    assert api.get(REPORTS_URL, **auth_header_for_user(member)).status_code == 403
    response = api.get(REPORTS_URL, **auth_header_for_user(staff))

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.django_db
def test_staff_queue_query_count_does_not_grow_with_the_number_of_items(
    api: APIClient, staff: User, club: Organization, officer: User, member: User
) -> None:
    def queue_queries() -> int:
        with CaptureQueriesContext(connection) as context:
            response = api.get(REPORTS_URL, **auth_header_for_user(staff))
        assert response.status_code == 200
        return len(context.captured_queries)

    # One item of each kind, so every bulk load in the queue runs in both measurements.
    one = post_announcement(officer, club, title="One", body="Text.")
    report_content(member, ContentReport.TargetType.ANNOUNCEMENT, one.pk, reason="spam")
    report_content(member, ContentReport.TargetType.ORGANIZATION, club.pk, reason="spam")
    queue_queries()  # Warm the per-process caches first, so the first request is not counted.
    single = queue_queries()

    # Stay under the club's daily posting limit of five updates.
    for index in range(3):
        update = post_announcement(officer, club, title=f"Many {index}", body="Text.")
        report_content(member, ContentReport.TargetType.ANNOUNCEMENT, update.pk, reason="spam")
    many = queue_queries()

    assert many == single


@pytest.mark.django_db
def test_resolve_is_staff_only_validates_the_action_and_returns_the_count(
    api: APIClient, member: User, staff: User, club: Organization, update: Announcement
) -> None:
    report_id = report_content(
        member, ContentReport.TargetType.ANNOUNCEMENT, update.pk, reason="spam"
    ).pk
    url = f"{REPORTS_URL}{report_id}/resolve/"

    denied = api.post(url, {"action": "dismiss"}, format="json", **auth_header_for_user(member))
    bad = api.post(url, {"action": "vaporize"}, format="json", **auth_header_for_user(staff))
    unknown = api.post(
        f"{REPORTS_URL}{uuid.uuid4()}/resolve/",
        {"action": "dismiss"},
        format="json",
        **auth_header_for_user(staff),
    )
    done = api.post(
        url, {"action": "dismiss", "note": "Fine."}, format="json", **auth_header_for_user(staff)
    )

    assert denied.status_code == 403
    assert bad.status_code == 400
    assert unknown.status_code == 404
    assert done.status_code == 200
    assert done.json() == {"resolved": 1}
    assert ContentReport.objects.get(pk=report_id).status == ContentReport.Status.DISMISSED


@pytest.mark.django_db
def test_the_club_feed_hides_pending_updates_from_members_and_flags_them_for_managers(
    api: APIClient,
    staff: User,
    club: Organization,
    officer: User,
    member: User,
    update: Announcement,
) -> None:
    second = User.objects.create_user(email="cr-api-second@example.edu")
    create_membership_for_staff(staff, club, second)
    for reporter in [member, second, officer]:
        report_content(reporter, ContentReport.TargetType.ANNOUNCEMENT, update.pk, reason="spam")
    feed_url = f"/api/v1/organizations/{club.pk}/announcements/"

    member_feed = api.get(feed_url, **auth_header_for_user(member)).json()
    manager_feed = api.get(feed_url, **auth_header_for_user(officer)).json()

    assert member_feed == []
    assert [row["id"] for row in manager_feed] == [str(update.pk)]
    assert manager_feed[0]["hidden_pending_review"] is True


@pytest.mark.django_db
def test_officers_cannot_read_staff_review_in_the_club_audit_log(
    api: APIClient,
    staff: User,
    club: Organization,
    officer: User,
    member: User,
    update: Announcement,
) -> None:
    second = User.objects.create_user(email="cr-api-audit-second@example.edu")
    create_membership_for_staff(staff, club, second)
    reports = [
        report_content(reporter, ContentReport.TargetType.ANNOUNCEMENT, update.pk, reason="spam")
        for reporter in [member, second, officer]
    ]
    resolve_content_reports(
        staff, reports[-1], action=ContentReport.ResolveAction.DISMISS, note="Staff only note."
    )
    audit_url = f"/api/v1/organizations/{club.pk}/audit-events/"

    officer_rows = api.get(audit_url, **auth_header_for_user(officer)).json()["results"]
    officer_actions = {row["action"] for row in officer_rows}
    assert "announcement.posted" in officer_actions
    assert "content_report.resolved" not in officer_actions
    assert "announcement.hidden_pending_review" not in officer_actions
    assert "Staff only note." not in str(officer_rows)

    staff_rows = api.get(audit_url, **auth_header_for_user(staff)).json()["results"]
    staff_actions = {row["action"] for row in staff_rows}
    assert {"content_report.resolved", "announcement.hidden_pending_review"} <= staff_actions

"""Club registration over the API: applications, founders, staff review, renewals and visibility."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.notifications.models import Notification, NotificationKind
from engage.organizations.models import (
    Membership,
    Organization,
    OrganizationApplication,
    Term,
)
from engage.organizations.services import (
    add_application_founder,
    confirm_application_founder,
    create_club_application,
    create_membership_for_staff,
    create_organization,
    lapse_clubs_without_renewal,
    open_renewal_window_if_due,
    renewal_grace_ends_on,
    submit_club_application,
)
from test_api import auth_header_for_user


@pytest.fixture
def api() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff who review applications and renewals."""
    return User.objects.create_user(email="d2a-staff@example.edu", is_staff=True)


@pytest.fixture
def student(db: None) -> User:
    """A student who starts a club."""
    return User.objects.create_user(email="d2a-student@example.edu", display_name="Sam Student")


@pytest.fixture
def founders(db: None) -> list[User]:
    """Two students who become founders."""
    return [
        User.objects.create_user(email=f"d2a-founder{i}@example.edu", display_name=f"Founder {i}")
        for i in range(2)
    ]


def _as(user: User) -> dict[str, str]:
    """Return the request headers that sign a test client in as a user."""
    return auth_header_for_user(user)


def _ready_application(student: User, founders: list[User]) -> OrganizationApplication:
    """Create a draft with a purpose and two confirmed founders, ready to submit."""
    application = create_club_application(
        student, name="Robotics Club", slug="robotics-club", purpose="Build robots."
    )
    for founder in founders:
        add_application_founder(student, application, email=founder.email or "")
        confirm_application_founder(founder, application)
    return application


@pytest.mark.django_db
def test_signed_out_callers_cannot_use_applications(api: APIClient) -> None:
    response = api.get("/api/v1/applications/")

    assert response.status_code in {401, 403}


@pytest.mark.django_db
def test_a_student_starts_a_draft_and_sees_themselves_as_the_submitter(
    api: APIClient, student: User
) -> None:
    response = api.post(
        "/api/v1/applications/",
        {"proposed_name": "Film Club", "proposed_slug": "film-club", "purpose": "Watch films."},
        format="json",
        **_as(student),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "draft"
    assert body["is_submitter"] is True
    assert body["can_edit"] is True
    assert body["minimum_founders"] == 3
    assert body["confirmed_founder_count"] == 1
    assert body["founders"][0]["display_name"] == "Sam Student"
    assert body["founders"][0]["is_me"] is True
    assert "email" not in body["founders"][0]


@pytest.mark.django_db
def test_a_duplicate_name_is_a_400_with_a_plain_message(
    api: APIClient, student: User, staff: User
) -> None:
    create_organization(staff, slug="film-club", name="Film Club")

    response = api.post(
        "/api/v1/applications/",
        {"proposed_name": "film club", "proposed_slug": "film-society"},
        format="json",
        **_as(student),
    )

    assert response.status_code == 400
    assert "already exists" in str(response.json())


@pytest.mark.django_db
def test_staff_only_setting_is_a_403_for_students(
    settings: Any, api: APIClient, student: User
) -> None:
    settings.ENGAGE_CLUB_APPLICATIONS = "staff_only"

    response = api.post(
        "/api/v1/applications/",
        {"proposed_name": "Nope", "proposed_slug": "nope"},
        format="json",
        **_as(student),
    )

    assert response.status_code == 403


@pytest.mark.django_db
def test_strangers_get_a_404_for_someone_elses_draft_but_founders_can_read_it(
    api: APIClient, student: User, founders: list[User]
) -> None:
    stranger = User.objects.create_user(email="d2a-stranger@example.edu")
    application = create_club_application(student, name="Chess", slug="chess-api")
    add_application_founder(student, application, email=founders[0].email or "")
    url = f"/api/v1/applications/{application.pk}/"

    assert api.get(url, **_as(stranger)).status_code == 404
    assert api.get(url, **_as(student)).status_code == 200
    founder_view = api.get(url, **_as(founders[0]))
    assert founder_view.status_code == 200
    assert founder_view.json()["can_confirm"] is True
    assert (
        api.patch(url, {"purpose": "Hijack"}, format="json", **_as(founders[0])).status_code == 403
    )


@pytest.mark.django_db
def test_the_list_shows_staff_everything_and_others_only_their_own(
    api: APIClient, student: User, founders: list[User], staff: User
) -> None:
    mine = create_club_application(student, name="Mine", slug="mine-club")
    theirs = create_club_application(founders[1], name="Theirs", slug="theirs-club")

    own = api.get("/api/v1/applications/", **_as(student)).json()["results"]
    assert [row["id"] for row in own] == [str(mine.pk)]

    everything = api.get("/api/v1/applications/", **_as(staff)).json()["results"]
    assert {row["id"] for row in everything} == {str(mine.pk), str(theirs.pk)}


@pytest.mark.django_db
def test_a_founder_confirms_and_submission_reports_what_is_missing(
    api: APIClient, student: User, founders: list[User]
) -> None:
    application = create_club_application(
        student, name="Debate", slug="debate-api", purpose="Argue well."
    )
    add_application_founder(student, application, email=founders[0].email or "")
    url = f"/api/v1/applications/{application.pk}"

    refused = api.post(f"{url}/submit/", **_as(student))
    assert refused.status_code == 400
    assert "1 confirmed so far" in str(refused.json())

    confirmed = api.post(f"{url}/confirm/", **_as(founders[0]))
    assert confirmed.status_code == 200
    assert confirmed.json()["confirmed_founder_count"] == 2
    assert confirmed.json()["can_confirm"] is False


@pytest.mark.django_db
def test_adding_an_unknown_email_is_a_400_and_adding_a_founder_notifies_them(
    api: APIClient, student: User, founders: list[User]
) -> None:
    application = create_club_application(student, name="Opera", slug="opera-api")
    url = f"/api/v1/applications/{application.pk}/founders/"

    unknown = api.post(url, {"email": "nobody@example.edu"}, format="json", **_as(student))
    assert unknown.status_code == 400

    added = api.post(url, {"email": founders[0].email}, format="json", **_as(student))
    assert added.status_code == 201
    assert Notification.objects.filter(
        user=founders[0], kind=NotificationKind.CLUB_APPLICATION
    ).exists()


@pytest.mark.django_db
def test_only_staff_can_review_and_a_decline_needs_a_comment(
    api: APIClient, student: User, founders: list[User], staff: User
) -> None:
    application = _ready_application(student, founders)
    submit_club_application(student, application)
    url = f"/api/v1/applications/{application.pk}/review/"

    assert api.post(url, {"decision": "approve"}, format="json", **_as(student)).status_code == 403
    assert (
        api.post(url, {"decision": "approve"}, format="json", **_as(founders[0])).status_code == 403
    )

    bare = api.post(url, {"decision": "decline"}, format="json", **_as(staff))
    assert bare.status_code == 400

    changes = api.post(
        url,
        {"decision": "request_changes", "comment": "Say who the advisor is."},
        format="json",
        **_as(staff),
    )
    assert changes.status_code == 200
    assert changes.json()["status"] == "changes_requested"
    assert changes.json()["review_comment"] == "Say who the advisor is."


@pytest.mark.django_db
def test_the_staff_queue_filters_by_status_and_approval_returns_the_club(
    api: APIClient, student: User, founders: list[User], staff: User
) -> None:
    application = _ready_application(student, founders)
    submit_club_application(student, application)

    queue = api.get("/api/v1/applications/?status=submitted", **_as(staff)).json()["results"]
    assert [row["id"] for row in queue] == [str(application.pk)]
    assert queue[0]["can_review"] is True

    approved = api.post(
        f"/api/v1/applications/{application.pk}/review/",
        {"decision": "approve"},
        format="json",
        **_as(staff),
    ).json()
    assert approved["status"] == "approved"
    assert approved["club_slug"] == "robotics-club"
    assert api.get("/api/v1/organizations/robotics-club/", **_as(student)).status_code == 200


@pytest.mark.django_db
def test_auth_me_says_whether_the_user_may_start_a_club(
    settings: Any, api: APIClient, student: User, staff: User
) -> None:
    assert api.get("/api/v1/auth/me/", **_as(student)).json()["can_start_club"] is True

    settings.ENGAGE_CLUB_APPLICATIONS = "staff_only"
    assert api.get("/api/v1/auth/me/", **_as(student)).json()["can_start_club"] is False
    assert api.get("/api/v1/auth/me/", **_as(staff)).json()["can_start_club"] is True


@pytest.fixture
def renewing_club(staff: User, student: User) -> Organization:
    """A club with one officer and a current term whose renewal window is open."""
    today = timezone.localdate()
    Term.objects.create(
        name="Winter 2027", starts_on=today - timedelta(days=5), ends_on=today + timedelta(days=60)
    )
    club = create_organization(staff, slug="renewing-club", name="Renewing Club")
    Organization.objects.filter(pk=club.pk).update(created_at=timezone.now() - timedelta(days=60))
    create_membership_for_staff(staff, club, student, role=Membership.Role.OFFICER)
    open_renewal_window_if_due()
    club.refresh_from_db()
    return club


@pytest.mark.django_db
def test_an_officer_sees_the_renewal_and_submits_it_once(
    api: APIClient, renewing_club: Organization, student: User
) -> None:
    url = f"/api/v1/organizations/{renewing_club.slug}/renewal/"

    before = api.get(url, **_as(student)).json()
    assert before["window_open"] is True
    assert before["can_submit"] is True
    assert before["renewal"] is None

    refused = api.post(url, {"officers_confirmed": False}, format="json", **_as(student))
    assert refused.status_code == 400

    submitted = api.post(url, {"officers_confirmed": True}, format="json", **_as(student)).json()
    assert submitted["renewal"]["status"] == "submitted"
    assert submitted["can_submit"] is False


@pytest.mark.django_db
def test_renewal_status_is_hidden_from_strangers(
    api: APIClient, renewing_club: Organization
) -> None:
    stranger = User.objects.create_user(email="d2a-nosy@example.edu")

    response = api.get(f"/api/v1/organizations/{renewing_club.slug}/renewal/", **_as(stranger))

    assert response.status_code == 403


@pytest.mark.django_db
def test_the_renewal_queue_is_for_staff_and_approval_is_recorded(
    api: APIClient, renewing_club: Organization, student: User, staff: User
) -> None:
    api.post(
        f"/api/v1/organizations/{renewing_club.slug}/renewal/",
        {"officers_confirmed": True},
        format="json",
        **_as(student),
    )

    assert api.get("/api/v1/renewals/", **_as(student)).status_code == 403
    queue = api.get("/api/v1/renewals/", **_as(staff)).json()["results"]
    assert len(queue) == 1
    assert queue[0]["organization"]["slug"] == "renewing-club"

    decided = api.post(
        f"/api/v1/renewals/{queue[0]['id']}/review/",
        {"decision": "approve"},
        format="json",
        **_as(staff),
    )
    assert decided.status_code == 200
    assert decided.json()["status"] == "approved"


@pytest.mark.django_db
def test_an_inactive_club_leaves_the_directory_but_its_officer_can_open_and_renew_it(
    api: APIClient, renewing_club: Organization, student: User, staff: User
) -> None:
    term = Term.objects.get(name="Winter 2027")
    ends_on = renewal_grace_ends_on(term)
    assert ends_on is not None
    lapse_clubs_without_renewal(today=ends_on + timedelta(days=1))
    renewing_club.refresh_from_db()
    assert renewing_club.status == Organization.Status.INACTIVE

    directory = api.get("/api/v1/organizations/", **_as(student)).json()["results"]
    assert "renewing-club" not in {row["slug"] for row in directory}

    outsider = User.objects.create_user(email="d2a-outsider@example.edu")
    url = f"/api/v1/organizations/{renewing_club.slug}/"
    assert api.get(url, **_as(outsider)).status_code == 404
    assert api.get(url, **_as(student)).status_code == 200
    assert api.get(url, **_as(staff)).status_code == 200
    renewal = api.get(f"{url}renewal/", **_as(student)).json()
    assert renewal["club_status"] == "inactive"
    assert renewal["can_submit"] is True
    assert Membership.objects.filter(organization=renewing_club, user=student).exists()


@pytest.mark.django_db
def test_only_campus_staff_reactivate_an_inactive_club_over_the_api(
    api: APIClient, renewing_club: Organization, student: User, staff: User
) -> None:
    term = Term.objects.get(name="Winter 2027")
    ends_on = renewal_grace_ends_on(term)
    assert ends_on is not None
    lapse_clubs_without_renewal(today=ends_on + timedelta(days=1))
    url = f"/api/v1/organizations/{renewing_club.slug}/reactivate/"
    outsider = User.objects.create_user(email="d2a-outsider-react@example.edu")

    assert api.post(url, **_as(outsider)).status_code == 404
    assert api.post(url, **_as(student)).status_code == 403
    renewing_club.refresh_from_db()
    assert renewing_club.status == Organization.Status.INACTIVE

    response = api.post(url, **_as(staff))
    assert response.status_code == 200
    assert response.json()["status"] == "active"
    renewing_club.refresh_from_db()
    assert renewing_club.status == Organization.Status.ACTIVE

    assert api.post(url, **_as(staff)).status_code == 400


@pytest.mark.django_db
def test_adding_founders_is_throttled_per_student(api: APIClient, student: User) -> None:
    """A student may send thirty founder requests an hour. Refused requests count too."""
    application = create_club_application(
        student, name="Throttle Club", slug="throttle-club", purpose="Yes."
    )
    url = f"/api/v1/applications/{application.pk}/founders/"
    body = {"email": "nobody@example.edu"}

    statuses = [api.post(url, body, format="json", **_as(student)).status_code for _ in range(30)]
    assert statuses == [400] * 30
    assert api.post(url, body, format="json", **_as(student)).status_code == 429

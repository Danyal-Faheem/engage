"""Tests for peer organization recommendations and user privacy preferences."""

from __future__ import annotations

from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.connectors.models import (
    Connector,
    Course,
    Enrollment,
    ExternalUser,
    Program,
)
from engage.identity.models import LoginProvider
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    create_membership_for_staff,
    create_organization,
    ensure_space,
    leave_membership,
    recommended_organizations_for,
)


@pytest.fixture
def api_client() -> APIClient:
    """Fixture providing an unauthenticated APIClient."""
    return APIClient()


@pytest.fixture
def staff_user(db: Any) -> User:
    """Fixture providing a campus staff user."""
    return User.objects.create_user(
        email="staff@campus.edu",
        display_name="Staff Admin",
        is_staff=True,
    )


@pytest.fixture
def viewer_user(db: Any) -> User:
    """Fixture providing the viewer user."""
    return User.objects.create_user(
        email="viewer@campus.edu",
        display_name="Viewer Learner",
        is_staff=False,
    )


@pytest.fixture
def login_provider(db: Any, monkeypatch: pytest.MonkeyPatch) -> LoginProvider:
    """Fixture providing a LoginProvider."""
    monkeypatch.setenv("LMS_SECRET_ENV", "secret-val")
    return LoginProvider.objects.create(
        kind="openedx",
        name="LMS Provider",
        base_url="https://lms.example.edu",
        client_id="oauth-client",
        client_secret_env="LMS_SECRET_ENV",
    )


@pytest.fixture
def connector(login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch) -> Connector:
    """Fixture providing an LMS Connector."""
    monkeypatch.setenv("ENGAGE_CONNECTOR_SECRET", "super-secret")
    return Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Test LMS",
        login_provider=login_provider,
        base_url="https://lms.example.edu",
        internal_base_url="http://lms:8000",
        client_id="conn-client",
        client_secret_env="ENGAGE_CONNECTOR_SECRET",
    )


@pytest.fixture
def course_a(connector: Connector) -> Course:
    """Fixture providing tracked Course A."""
    return Course.objects.create(
        connector=connector,
        external_id="course-v1:Engage+CS101+Demo",
        title="Intro to Computer Science",
        short_code="CS101",
        tracked=True,
    )


@pytest.fixture
def course_b(connector: Connector) -> Course:
    """Fixture providing tracked Course B."""
    return Course.objects.create(
        connector=connector,
        external_id="course-v1:Engage+MATH201+Demo",
        title="Linear Algebra",
        short_code="MATH201",
        tracked=True,
    )


def _enroll(
    connector: Connector, course: Course, user: User, *, is_active: bool = True
) -> Enrollment:
    """Helper to link and actively enroll a user in a course."""
    ext_user, _ = ExternalUser.objects.get_or_create(
        connector=connector,
        external_user_id=f"ext_{user.id}",
        defaults={"username": f"user_{user.id}", "user": user},
    )
    if ext_user.user != user:
        ext_user.user = user
        ext_user.save(update_fields=["user"])

    enrollment, _ = Enrollment.objects.get_or_create(
        course=course,
        external_user=ext_user,
        defaults={"role": Enrollment.Role.LEARNER, "is_active": is_active},
    )
    if enrollment.is_active != is_active:
        enrollment.is_active = is_active
        enrollment.save(update_fields=["is_active"])
    return enrollment


@pytest.mark.django_db
def test_threshold_and_peer_buckets(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
) -> None:
    """Verify minimum peer threshold (<3 not shown) and count buckets (3+, 5+, 10+)."""
    # Enroll viewer in course_a
    _enroll(connector, course_a, viewer_user)

    # Create 4 clubs
    club_low = create_organization(staff_user, slug="club-low", name="Club Low")
    club_3 = create_organization(staff_user, slug="club-3", name="Club 3")
    club_5 = create_organization(staff_user, slug="club-5", name="Club 5")
    club_10 = create_organization(staff_user, slug="club-10", name="Club 10")

    # Create 12 peer users
    peers: list[User] = []
    for i in range(12):
        p = User.objects.create_user(email=f"peer_{i}@campus.edu", display_name=f"Peer {i}")
        _enroll(connector, course_a, p)
        peers.append(p)

    # club_low: 2 peers (< 3)
    for p in peers[:2]:
        create_membership_for_staff(staff_user, club_low, p, state=Membership.State.ACTIVE)

    # club_3: 3 peers (bucket "3+")
    for p in peers[:3]:
        create_membership_for_staff(staff_user, club_3, p, state=Membership.State.ACTIVE)

    # club_5: 6 peers (bucket "5+")
    for p in peers[:6]:
        create_membership_for_staff(staff_user, club_5, p, state=Membership.State.ACTIVE)

    # club_10: 11 peers (bucket "10+")
    for p in peers[:11]:
        create_membership_for_staff(staff_user, club_10, p, state=Membership.State.ACTIVE)

    recommendations = recommended_organizations_for(viewer_user)
    org_ids = [rec["organization"].id for rec in recommendations]

    # club_low should NOT be in recommendations
    assert club_low.id not in org_ids

    # club_10, club_5, club_3 should be in recommendations
    assert club_10.id in org_ids
    assert club_5.id in org_ids
    assert club_3.id in org_ids

    by_id = {rec["organization"].id: rec for rec in recommendations}
    assert by_id[club_10.id]["peer_bucket"] == "10+"
    assert by_id[club_10.id]["reason"] == "course"

    assert by_id[club_5.id]["peer_bucket"] == "5+"
    assert by_id[club_5.id]["reason"] == "course"

    assert by_id[club_3.id]["peer_bucket"] == "3+"
    assert by_id[club_3.id]["reason"] == "course"

    # Verify descending order by score (11, 6, 3)
    assert org_ids == [club_10.id, club_5.id, club_3.id]


@pytest.mark.django_db
def test_opt_out_user_not_counted_as_peer(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
) -> None:
    """Verify that users with share_course_signals=False are not counted as peers."""
    _enroll(connector, course_a, viewer_user)

    club = create_organization(staff_user, slug="board-games", name="Board Games")

    # Create 3 peers
    peer1 = User.objects.create_user(email="p1@campus.edu", display_name="P1")
    peer2 = User.objects.create_user(email="p2@campus.edu", display_name="P2")
    peer3 = User.objects.create_user(
        email="p3@campus.edu", display_name="P3", share_course_signals=False
    )

    for p in [peer1, peer2, peer3]:
        _enroll(connector, course_a, p)
        create_membership_for_staff(staff_user, club, p, state=Membership.State.ACTIVE)

    # Because peer3 has share_course_signals=False, effective peer count is 2 (< 3)
    recs = recommended_organizations_for(viewer_user)
    assert len(recs) == 0

    # If peer3 opts back in, club becomes eligible (3 peers -> "3+")
    peer3.share_course_signals = True
    peer3.save(update_fields=["share_course_signals"])

    recs = recommended_organizations_for(viewer_user)
    assert len(recs) == 1
    assert recs[0]["organization"].id == club.id
    assert recs[0]["peer_bucket"] == "3+"


@pytest.mark.django_db
def test_candidate_filters(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
) -> None:
    """Verify unlisted orgs, spaces, closed clubs, and archived orgs are never recommended."""
    _enroll(connector, course_a, viewer_user)

    # 4 candidate orgs of different kinds/policies
    club_valid = create_organization(
        staff_user, slug="valid-club", name="Valid Club", kind=Organization.Kind.CLUB
    )
    club_closed = create_organization(
        staff_user,
        slug="closed-club",
        name="Closed Club",
        membership_policy=Organization.MembershipPolicy.CLOSED,
    )
    club_unlisted = create_organization(
        staff_user,
        slug="unlisted-club",
        name="Unlisted Club",
        visibility=Organization.Visibility.UNLISTED,
    )
    course_space = ensure_space(course_a)

    club_archived = create_organization(staff_user, slug="archived-club", name="Archived Club")

    # 3 peers join all of them
    for i in range(3):
        p = User.objects.create_user(email=f"peer_f_{i}@campus.edu", display_name=f"Peer F {i}")
        _enroll(connector, course_a, p)
        for org in [club_valid, club_closed, club_unlisted, course_space, club_archived]:
            create_membership_for_staff(staff_user, org, p, state=Membership.State.ACTIVE)

    # Archive the club after memberships are established
    club_archived.status = Organization.Status.ARCHIVED
    club_archived.save(update_fields=["status"])

    recs = recommended_organizations_for(viewer_user)
    rec_ids = [r["organization"].id for r in recs]

    assert club_valid.id in rec_ids
    assert club_closed.id not in rec_ids
    assert club_unlisted.id not in rec_ids
    assert course_space.id not in rec_ids
    assert club_archived.id not in rec_ids


@pytest.mark.django_db
def test_viewer_own_clubs_excluded(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
) -> None:
    """Verify clubs where viewer is already an active member are excluded."""
    _enroll(connector, course_a, viewer_user)
    club = create_organization(staff_user, slug="robotics", name="Robotics Club")

    # 4 peers join robotics
    for i in range(4):
        p = User.objects.create_user(email=f"p_rob_{i}@campus.edu", display_name=f"Peer Rob {i}")
        _enroll(connector, course_a, p)
        create_membership_for_staff(staff_user, club, p, state=Membership.State.ACTIVE)

    # Viewer joins robotics as ACTIVE
    m_viewer = create_membership_for_staff(
        staff_user, club, viewer_user, state=Membership.State.ACTIVE
    )

    recs = recommended_organizations_for(viewer_user)
    assert len(recs) == 0

    # Viewer leaves club -> now eligible
    leave_membership(viewer_user, m_viewer)
    recs = recommended_organizations_for(viewer_user)
    assert len(recs) == 1
    assert recs[0]["organization"].id == club.id


@pytest.mark.django_db
def test_peer_in_unrelated_course_does_not_count(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
    course_b: Course,
) -> None:
    """Verify that peers in unrelated courses viewer is not enrolled in do not count."""
    # Viewer is only in course_a
    _enroll(connector, course_a, viewer_user)

    club = create_organization(staff_user, slug="ai-club", name="AI Club")

    # 2 peers in course_a (shared with viewer)
    for i in range(2):
        p = User.objects.create_user(email=f"shared_{i}@campus.edu", display_name=f"Shared {i}")
        _enroll(connector, course_a, p)
        create_membership_for_staff(staff_user, club, p, state=Membership.State.ACTIVE)

    # 3 peers in course_b (NOT shared with viewer)
    for i in range(3):
        p = User.objects.create_user(
            email=f"unrelated_{i}@campus.edu", display_name=f"Unrelated {i}"
        )
        _enroll(connector, course_b, p)
        create_membership_for_staff(staff_user, club, p, state=Membership.State.ACTIVE)

    # Total peers in course_a is only 2 (< 3)
    recs = recommended_organizations_for(viewer_user)
    assert len(recs) == 0


@pytest.mark.django_db
def test_program_sharing_reason(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
    course_b: Course,
) -> None:
    """Verify reason is 'program' when connection is via shared program without direct course."""
    # Create a program containing Course A and Course B
    program = Program.objects.create(name="Computer Science BS")
    program.courses.add(course_a, course_b)

    # Viewer is enrolled in Course A only
    _enroll(connector, course_a, viewer_user)

    club = create_organization(staff_user, slug="algo-club", name="Algorithms Club")

    # 3 peers enrolled in Course B only (sharing Program with viewer, but not direct Course)
    for i in range(3):
        p = User.objects.create_user(
            email=f"prog_peer_{i}@campus.edu", display_name=f"Prog Peer {i}"
        )
        _enroll(connector, course_b, p)
        create_membership_for_staff(staff_user, club, p, state=Membership.State.ACTIVE)

    recs = recommended_organizations_for(viewer_user)
    assert len(recs) == 1
    assert recs[0]["organization"].id == club.id
    assert recs[0]["peer_bucket"] == "3+"
    assert recs[0]["reason"] == "program"


@pytest.mark.django_db
def test_constant_queries_recommendations(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
    django_assert_num_queries: Any,
) -> None:
    """Verify that recommended_organizations_for executes a constant number of queries."""
    _enroll(connector, course_a, viewer_user)

    # Setup 1 club with 3 peers
    club1 = create_organization(staff_user, slug="scale-club-1", name="Scale Club 1")
    for i in range(3):
        p = User.objects.create_user(email=f"scale_peer_{i}@campus.edu", display_name=f"Peer {i}")
        _enroll(connector, course_a, p)
        create_membership_for_staff(staff_user, club1, p, state=Membership.State.ACTIVE)

    # Constant SQL queries (3 queries) expected for recommendations
    with django_assert_num_queries(3):
        recs = recommended_organizations_for(viewer_user)
        assert len(recs) == 1

    # Add 5 more clubs and 15 more peers
    for c_idx in range(2, 7):
        club = create_organization(
            staff_user, slug=f"scale-club-{c_idx}", name=f"Scale Club {c_idx}"
        )
        for p_idx in range(3):
            p = User.objects.create_user(
                email=f"more_peer_{c_idx}_{p_idx}@campus.edu", display_name="Peer"
            )
            _enroll(connector, course_a, p)
            create_membership_for_staff(staff_user, club, p, state=Membership.State.ACTIVE)

    # Must still execute exactly 3 queries regardless of candidate club volume!
    with django_assert_num_queries(3):
        recs = recommended_organizations_for(viewer_user)
        assert len(recs) == 6


@pytest.mark.django_db
def test_recommendations_and_preferences_api(
    api_client: APIClient,
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
) -> None:
    """Verify GET /api/v1/me/recommendations/ and PATCH /api/v1/me/preferences/ endpoints."""
    # 1. Recommendations endpoint
    rec_url = "/api/v1/me/recommendations/"

    # Anonymous -> 403
    resp_anon = api_client.get(rec_url)
    assert resp_anon.status_code == status.HTTP_403_FORBIDDEN

    # Authenticated with 0 recommendations
    api_client.force_authenticate(user=viewer_user)
    resp_empty = api_client.get(rec_url)
    assert resp_empty.status_code == status.HTTP_200_OK
    assert resp_empty.json() == []

    # Enroll viewer and peers
    _enroll(connector, course_a, viewer_user)
    club = create_organization(staff_user, slug="hackathon-club", name="Hackathon Club")
    for i in range(4):
        p = User.objects.create_user(email=f"hacker_{i}@campus.edu", display_name=f"Hacker {i}")
        _enroll(connector, course_a, p)
        create_membership_for_staff(staff_user, club, p, state=Membership.State.ACTIVE)

    resp_data = api_client.get(rec_url)
    assert resp_data.status_code == status.HTTP_200_OK
    data = resp_data.json()
    assert len(data) == 1
    assert data[0]["organization"]["slug"] == "hackathon-club"
    assert data[0]["peer_bucket"] == "3+"
    assert data[0]["reason"] == "course"

    # 2. Preferences endpoint
    pref_url = "/api/v1/me/preferences/"

    # Anonymous -> 403
    api_client.force_authenticate(user=None)
    resp_pref_anon = api_client.get(pref_url)
    assert resp_pref_anon.status_code == status.HTTP_403_FORBIDDEN

    resp_pref_patch_anon = api_client.patch(pref_url, {"share_course_signals": False})
    assert resp_pref_patch_anon.status_code == status.HTTP_403_FORBIDDEN

    # Authenticated GET -> current preference
    api_client.force_authenticate(user=viewer_user)
    resp_pref_get = api_client.get(pref_url)
    assert resp_pref_get.status_code == status.HTTP_200_OK
    assert resp_pref_get.json() == {"share_course_signals": True}

    # Authenticated PATCH -> update preference to False
    resp_pref_patch = api_client.patch(pref_url, {"share_course_signals": False})
    assert resp_pref_patch.status_code == status.HTTP_200_OK
    assert resp_pref_patch.json() == {"share_course_signals": False}

    viewer_user.refresh_from_db()
    assert viewer_user.share_course_signals is False

    # Authenticated PATCH back to True
    resp_pref_patch2 = api_client.patch(pref_url, {"share_course_signals": True})
    assert resp_pref_patch2.status_code == status.HTTP_200_OK
    assert resp_pref_patch2.json() == {"share_course_signals": True}

    viewer_user.refresh_from_db()
    assert viewer_user.share_course_signals is True

    # Authenticated PATCH with empty payload (partial=True verification)
    resp_pref_empty = api_client.patch(pref_url, {})
    assert resp_pref_empty.status_code == status.HTTP_200_OK
    assert resp_pref_empty.json() == {"share_course_signals": True}


@pytest.mark.django_db
def test_k_anonymity_reason_classification(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
    course_b: Course,
) -> None:
    """Verify that when course peers < 3 but total peers >= 3, reason is 'program'."""
    program = Program.objects.create(name="Engineering BS")
    program.courses.add(course_a, course_b)

    # Viewer enrolled only in Course A
    _enroll(connector, course_a, viewer_user)

    club = create_organization(staff_user, slug="stem-club", name="STEM Club")

    # 2 peers enrolled in Course A (shared direct course with viewer)
    course_peer1 = User.objects.create_user(email="cp1@campus.edu", display_name="CP 1")
    course_peer2 = User.objects.create_user(email="cp2@campus.edu", display_name="CP 2")
    _enroll(connector, course_a, course_peer1)
    _enroll(connector, course_a, course_peer2)
    create_membership_for_staff(staff_user, club, course_peer1, state=Membership.State.ACTIVE)
    create_membership_for_staff(staff_user, club, course_peer2, state=Membership.State.ACTIVE)

    # 2 peers enrolled in Course B (shared program only with viewer)
    prog_peer1 = User.objects.create_user(email="pp1@campus.edu", display_name="PP 1")
    prog_peer2 = User.objects.create_user(email="pp2@campus.edu", display_name="PP 2")
    _enroll(connector, course_b, prog_peer1)
    _enroll(connector, course_b, prog_peer2)
    create_membership_for_staff(staff_user, club, prog_peer1, state=Membership.State.ACTIVE)
    create_membership_for_staff(staff_user, club, prog_peer2, state=Membership.State.ACTIVE)

    # Total peers in club = 4 (>= 3 threshold), but course peers = 2 (< 3 threshold)
    recs = recommended_organizations_for(viewer_user)
    assert len(recs) == 1
    assert recs[0]["organization"].id == club.id
    assert recs[0]["peer_bucket"] == "3+"
    # K-anonymity protects the 2 course peers by classifying reason as "program"
    assert recs[0]["reason"] == "program"

    # Now add a 3rd peer to Course A (course peers reaches 3 >= 3)
    course_peer3 = User.objects.create_user(email="cp3@campus.edu", display_name="CP 3")
    _enroll(connector, course_a, course_peer3)
    create_membership_for_staff(staff_user, club, course_peer3, state=Membership.State.ACTIVE)

    recs_updated = recommended_organizations_for(viewer_user)
    assert len(recs_updated) == 1
    assert recs_updated[0]["peer_bucket"] == "5+"  # 5 total peers
    assert recs_updated[0]["reason"] == "course"  # Course peers satisfies k-anonymity (>= 3)


@pytest.mark.django_db
def test_no_subquery_in_filter(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
) -> None:
    """Verify recommendation queries do not generate subqueries in FILTER clauses."""
    _enroll(connector, course_a, viewer_user)

    club = create_organization(staff_user, slug="sql-club", name="SQL Club")
    for i in range(3):
        p = User.objects.create_user(email=f"sql_p_{i}@campus.edu", display_name=f"SQL {i}")
        _enroll(connector, course_a, p)
        create_membership_for_staff(staff_user, club, p, state=Membership.State.ACTIVE)

    with CaptureQueriesContext(connection) as queries:
        recs = recommended_organizations_for(viewer_user)
        assert len(recs) == 1

    for q in queries.captured_queries:
        sql = q["sql"].upper()
        assert "FILTER (" not in sql
        assert "FILTER(WHERE" not in sql


@pytest.mark.django_db
def test_recommendations_exclude_untracked_and_handed_over_course_enrollments(
    staff_user: User,
    viewer_user: User,
    connector: Connector,
    course_a: Course,
    course_b: Course,
) -> None:
    """Peers enrolled only in untracked (e.g. handed-over NRPS) courses are excluded."""
    untracked_course = Course.objects.create(
        connector=connector,
        external_id="course-untracked-1",
        title="Detached NRPS Course",
        short_code="DET1",
        tracked=False,
    )
    program = Program.objects.create(name="Shared Program")
    program.courses.add(untracked_course, course_b)

    _enroll(connector, course_a, viewer_user)
    _enroll(connector, untracked_course, viewer_user)

    club = create_organization(staff_user, slug="untracked-club", name="Untracked Club")
    for i in range(3):
        peer = User.objects.create_user(email=f"ut_peer_{i}@campus.edu", display_name=f"UT {i}")
        _enroll(connector, untracked_course, peer)
        _enroll(connector, course_b, peer)
        create_membership_for_staff(staff_user, club, peer, state=Membership.State.ACTIVE)

    assert recommended_organizations_for(viewer_user) == []

    # Even if viewer has another tracked course in the program, peers only in untracked course_b
    # must not count.
    course_b.tracked = False
    course_b.save(update_fields=["tracked"])
    program.courses.add(course_a)
    assert recommended_organizations_for(viewer_user) == []

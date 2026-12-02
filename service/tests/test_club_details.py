"""Club details: meeting time, links and the members-only group chat link."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.api.serializers import PublicOrganizationSerializer
from engage.audit.models import AuditEvent
from engage.events.models import Event
from engage.events.services import create_event, publish_event
from engage.integrations.models import ApiScope
from engage.integrations.services import issue_api_token
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    CLUB_LINKS_MESSAGE,
    create_membership_for_staff,
    update_organization,
)

CHAT_URL = "https://chat.example.org/robotics-society"
BUILD_LOG = {"label": "Build log", "url": "https://robotics.example.org/build-log"}
CLUB_PATH = "/api/v1/organizations/robotics-club/"
LIST_PATH = "/api/v1/organizations/"

REFUSED_LINKS = [
    pytest.param([{"label": "Site", "url": "http://robotics.example.org"}], id="http"),
    pytest.param([{"label": "Site", "url": "https://example.org/a b"}], id="space-in-url"),
    pytest.param([{"label": "Site", "url": "https://intranet/x"}], id="dotless-host"),
    pytest.param([{"label": "Site", "url": "https://my_club.example.org/"}], id="underscore-host"),
    pytest.param([{"label": "Site", "url": "javascript:alert(1)"}], id="javascript"),
    pytest.param([{"label": "Site", "url": "https://example.org/" + "a" * 490}], id="url-long"),
    pytest.param([{"label": "x" * 41, "url": "https://example.org"}], id="label-41"),
    pytest.param([{"label": "   ", "url": "https://example.org"}], id="blank-label"),
    pytest.param([{"label": "\u200b", "url": "https://example.org"}], id="zero-width-label"),
    pytest.param([{"label": "Build\u202elog", "url": "https://example.org"}], id="bidi-label"),
    pytest.param([{"label": "Build\nlog", "url": "https://example.org"}], id="newline-label"),
    pytest.param([{"label": "Site"}], id="missing-url"),
    pytest.param([{"label": "Site", "url": "https://example.org", "extra": 1}], id="extra-key"),
    pytest.param([BUILD_LOG] * 4, id="four-links"),
    pytest.param("https://example.org", id="not-a-list"),
]


@pytest.fixture
def staff(db: None) -> User:
    return User.objects.create_user(email="staff@example.edu", display_name="Staff", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    return Organization.objects.create(
        slug="robotics-club",
        name="Robotics Club",
        status=Organization.Status.ACTIVE,
        visibility=Organization.Visibility.LISTED,
        membership_policy=Organization.MembershipPolicy.OPEN,
        created_by=staff,
    )


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    user = User.objects.create_user(email="officer@example.edu", display_name="Officer")
    create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)
    return user


def _with_membership(staff: User, club: Organization, email: str, state: str | None) -> User:
    """Create a user, with a membership in the given state unless the state is None.

    Args:
        staff: Campus staff user who records the membership.
        club: The club the membership belongs to.
        email: Email of the new user.
        state: Membership state, or None for a user with no membership.

    Returns:
        The new user.
    """
    user = User.objects.create_user(email=email, display_name=email.split("@")[0])
    if state is not None:
        Membership.objects.create(organization=club, user=user, state=state)
    return user


@pytest.fixture
def member(staff: User, club: Organization) -> User:
    return _with_membership(staff, club, "member@example.edu", Membership.State.ACTIVE)


@pytest.fixture
def outsider(db: None) -> User:
    return User.objects.create_user(email="outsider@example.edu", display_name="Outsider")


@pytest.fixture
def club_with_details(officer: User, club: Organization) -> Organization:
    update_organization(
        officer,
        club,
        meeting_info="Tuesdays, 6 pm, Lab 101",
        links=[BUILD_LOG],
        member_chat_url=CHAT_URL,
    )
    club.refresh_from_db()
    return club


@pytest.mark.django_db
def test_officer_saves_links_trimmed_and_clears_them(officer: User, club: Organization) -> None:
    update_organization(
        officer,
        club,
        links=[{"label": "  Build log ", "url": " https://robotics.example.org/build-log "}],
    )
    club.refresh_from_db()
    assert club.links == [BUILD_LOG]

    update_organization(officer, club, links=[])
    club.refresh_from_db()
    assert club.links == []


@pytest.mark.django_db
def test_three_links_are_the_most_a_club_can_show(officer: User, club: Organization) -> None:
    three = [{"label": f"Link {n}", "url": f"https://example.org/{n}"} for n in range(3)]
    update_organization(officer, club, links=three)
    club.refresh_from_db()
    assert club.links == three


@pytest.mark.django_db
@pytest.mark.parametrize("links", REFUSED_LINKS)
def test_service_refuses_bad_links_with_one_message(
    officer: User, club: Organization, links: Any
) -> None:
    with pytest.raises(ValidationError) as caught:
        update_organization(officer, club, links=links)
    assert caught.value.message_dict == {"links": [CLUB_LINKS_MESSAGE]}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "value",
    [
        "http://chat.example.org/x",
        "javascript:alert(1)",
        "chat",
        "https://chat.example.org/a b",
        "https://intranet/x",
        "https://my_club.example.org/",
    ],
)
def test_group_chat_link_must_be_https(officer: User, club: Organization, value: str) -> None:
    with pytest.raises(ValidationError) as caught:
        update_organization(officer, club, member_chat_url=value)
    assert caught.value.message_dict == {
        "member_chat_url": ["Check this link. It must be a full https:// address with no spaces."]
    }


@pytest.mark.django_db
def test_blank_group_chat_link_clears_it_and_meeting_time_has_a_limit(
    officer: User, club_with_details: Organization
) -> None:
    update_organization(officer, club_with_details, member_chat_url="  ")
    club_with_details.refresh_from_db()
    assert club_with_details.member_chat_url == ""

    with pytest.raises(ValidationError):
        update_organization(officer, club_with_details, meeting_info="x" * 161)


@pytest.mark.django_db
@pytest.mark.parametrize("state", [Membership.State.PENDING, Membership.State.DECLINED])
def test_only_active_officers_and_staff_edit_club_details(
    staff: User, club: Organization, officer: User, member: User, state: str
) -> None:
    """Members, requesters and outsiders are refused. Staff and officers may edit."""
    for user in (member, _with_membership(staff, club, "pending@example.edu", state)):
        with pytest.raises(PermissionDenied):
            update_organization(user, club, meeting_info="Fridays")
    with pytest.raises(PermissionDenied):
        update_organization(
            User.objects.create_user(email="none@example.edu", display_name="None"),
            club,
            links=[BUILD_LOG],
        )
    update_organization(officer, club, meeting_info="Fridays")
    update_organization(staff, club, member_chat_url=CHAT_URL)
    club.refresh_from_db()
    assert club.meeting_info == "Fridays"
    assert club.member_chat_url == CHAT_URL


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (Membership.State.ACTIVE, CHAT_URL),
        (Membership.State.PENDING, None),
        (Membership.State.DECLINED, None),
        (Membership.State.LEFT, None),
        (Membership.State.REMOVED, None),
        (None, None),
    ],
)
def test_group_chat_link_is_for_active_members_only(
    staff: User, club_with_details: Organization, state: str | None, expected: str | None
) -> None:
    viewer = _with_membership(staff, club_with_details, f"{state}@example.edu", state)
    client = APIClient()
    client.force_authenticate(viewer)

    body = client.get(CLUB_PATH).json()

    assert body["member_chat_url"] == expected
    assert body["meeting_info"] == "Tuesdays, 6 pm, Lab 101"
    assert body["links"] == [BUILD_LOG]


@pytest.mark.django_db
def test_officer_and_staff_see_the_chat_link_without_membership(
    staff: User, officer: User, club_with_details: Organization
) -> None:
    for viewer in (officer, staff):
        client = APIClient()
        client.force_authenticate(viewer)
        assert client.get(CLUB_PATH).json()["member_chat_url"] == CHAT_URL


@pytest.mark.django_db
def test_list_rows_show_meeting_time_but_not_links_or_chat(
    outsider: User, club_with_details: Organization
) -> None:
    client = APIClient()
    client.force_authenticate(outsider)

    rows = client.get(LIST_PATH).json()["results"]
    row = next(item for item in rows if item["slug"] == "robotics-club")

    assert row["meeting_info"] == "Tuesdays, 6 pm, Lab 101"
    assert "links" not in row
    assert "member_chat_url" not in row


@pytest.mark.django_db
def test_token_payload_is_unchanged_and_never_has_the_new_fields(
    staff: User, club_with_details: Organization
) -> None:
    _, raw = issue_api_token(staff, name="Reporting", scopes=[ApiScope.READ_ORGANIZATIONS])
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    public_keys = set(PublicOrganizationSerializer.Meta.fields)

    detail = client.get(CLUB_PATH).json()
    listed = client.get(LIST_PATH).json()["results"]

    assert set(detail) == public_keys
    assert all(set(row) == public_keys for row in listed)
    for body in [detail, *listed]:
        assert "links" not in body
        assert "member_chat_url" not in body
        assert "meeting_info" not in body


@pytest.mark.django_db
def test_patch_endpoint_saves_details_and_refuses_bad_ones(
    officer: User, member: User, club: Organization
) -> None:
    client = APIClient()
    client.force_authenticate(officer)

    saved = client.patch(
        CLUB_PATH,
        {"meeting_info": "Fridays", "links": [BUILD_LOG], "member_chat_url": CHAT_URL},
        format="json",
    )
    assert saved.status_code == 200, saved.content
    assert saved.json()["links"] == [BUILD_LOG]
    assert saved.json()["member_chat_url"] == CHAT_URL

    cleared = client.patch(CLUB_PATH, {"member_chat_url": ""}, format="json")
    assert cleared.status_code == 200
    assert cleared.json()["member_chat_url"] is None

    four = client.patch(CLUB_PATH, {"links": [BUILD_LOG] * 4}, format="json")
    assert four.status_code == 400
    assert four.json() == {"links": [CLUB_LINKS_MESSAGE]}

    long_label = client.patch(
        CLUB_PATH,
        {"links": [{"label": "x" * 41, "url": "https://example.org"}]},
        format="json",
    )
    assert long_label.status_code == 400
    assert long_label.json() == {"links": [CLUB_LINKS_MESSAGE]}

    http = client.patch(
        CLUB_PATH, {"links": [{"label": "Site", "url": "http://example.org"}]}, format="json"
    )
    assert http.status_code == 400
    assert http.json()["links"] == [CLUB_LINKS_MESSAGE]

    http_chat = client.patch(
        CLUB_PATH, {"member_chat_url": "http://chat.example.org"}, format="json"
    )
    assert http_chat.status_code == 400
    assert "member_chat_url" in http_chat.json()

    member_client = APIClient()
    member_client.force_authenticate(member)
    refused = member_client.patch(CLUB_PATH, {"meeting_info": "Mondays"}, format="json")
    assert refused.status_code == 403
    club.refresh_from_db()
    assert club.meeting_info == "Fridays"


@pytest.mark.django_db
def test_admin_shows_club_details_read_only_and_ignores_posted_values(
    admin_client: Client, club_with_details: Organization
) -> None:
    """Officers edit the meeting time, links and chat link in the app, so admin only shows them."""
    url = reverse("admin:organizations_organization_change", args=[club_with_details.pk])
    page = admin_client.get(url)

    assert page.status_code == 200
    form = page.context["adminform"].form
    assert not {"meeting_info", "links", "member_chat_url"} & set(form.fields)
    assert "Tuesdays, 6 pm, Lab 101" in page.content.decode()

    data = {name: form.initial.get(name) or "" for name in form.fields}
    data.update(
        meeting_info="Edited in admin",
        links="[]",
        member_chat_url="https://admin.example.org/chat",
    )
    saved = admin_client.post(url, data)

    assert saved.status_code == 302
    club_with_details.refresh_from_db()
    assert club_with_details.meeting_info == "Tuesdays, 6 pm, Lab 101"
    assert club_with_details.links == [BUILD_LOG]
    assert club_with_details.member_chat_url == CHAT_URL


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        pytest.param([{"label": "x"}], [], id="missing-url"),
        pytest.param(
            [{"label": 3, "url": "https://example.org"}, BUILD_LOG], [BUILD_LOG], id="text"
        ),
        pytest.param({"label": "Site", "url": "https://example.org"}, [], id="dict-not-list"),
        pytest.param("https://example.org", [], id="string-not-list"),
    ],
)
def test_club_page_loads_when_stored_links_are_malformed(
    staff: User, club: Organization, stored: Any, shown: list[dict[str, str]]
) -> None:
    """An old or hand-edited row must not fail the club page. Only well-formed links are shown."""
    Organization.objects.filter(pk=club.pk).update(links=stored)
    client = APIClient()
    client.force_authenticate(staff)

    response = client.get(CLUB_PATH)

    assert response.status_code == 200
    assert response.json()["links"] == shown


@pytest.mark.django_db
def test_api_refuses_a_link_with_an_extra_key_instead_of_dropping_it(
    officer: User, club: Organization
) -> None:
    """An extra key is refused, so the officer learns the link was not saved."""
    client = APIClient()
    client.force_authenticate(officer)

    response = client.patch(
        CLUB_PATH,
        {"links": [{"label": "Site", "url": "https://example.org", "icon": "star"}]},
        format="json",
    )

    assert response.status_code == 400
    assert response.json() == {"links": [CLUB_LINKS_MESSAGE]}
    club.refresh_from_db()
    assert club.links == []


@pytest.mark.django_db
def test_each_change_to_the_group_chat_link_is_audited(officer: User, club: Organization) -> None:
    """A changed chat link is recorded with its old and new value. Other saves are not."""
    update_organization(officer, club, member_chat_url=CHAT_URL)
    update_organization(officer, club, meeting_info="Fridays")
    update_organization(officer, club, member_chat_url=CHAT_URL)
    update_organization(officer, club, member_chat_url="https://chat.example.org/new")

    events = AuditEvent.objects.filter(
        action="organization.chat_link_changed", object_id=str(club.pk)
    ).order_by("at")
    assert [event.changes for event in events] == [
        {"member_chat_url": ["", CHAT_URL]},
        {"member_chat_url": [CHAT_URL, "https://chat.example.org/new"]},
    ]
    assert all(event.actor_id == officer.pk for event in events)


@pytest.mark.django_db
def test_checklist_query_lists_published_events_still_to_come_latest_first(
    officer: User, club: Organization
) -> None:
    """The checklist reads the first row of this query. It must be the latest-starting published
    event that has not ended, so a row that starts in the future proves one is scheduled."""
    now = timezone.now()
    for title, days in (("Soon", 2), ("Later", 9)):
        start = now + timedelta(days=days)
        event = create_event(
            officer, club, title=title, starts_at=start, ends_at=start + timedelta(hours=2)
        )
        publish_event(officer, event)
    start = now + timedelta(days=20)
    create_event(officer, club, title="Draft", starts_at=start, ends_at=start + timedelta(hours=2))
    Event.objects.create(
        organization=club,
        title="Running",
        status=Event.Status.PUBLISHED,
        starts_at=now - timedelta(hours=1),
        ends_at=now + timedelta(hours=3),
        creator=officer,
    )
    Event.objects.create(
        organization=club,
        title="Ended",
        status=Event.Status.PUBLISHED,
        starts_at=now - timedelta(days=3),
        ends_at=now - timedelta(days=3) + timedelta(hours=2),
        creator=officer,
    )
    client = APIClient()
    client.force_authenticate(officer)

    response = client.get(
        "/api/v1/events/",
        {
            "tab": "upcoming",
            "organization": str(club.pk),
            "status": "published",
            "ordering": "-starts_at",
        },
    )

    assert response.status_code == 200
    assert [row["title"] for row in response.json()["results"]] == ["Later", "Soon", "Running"]

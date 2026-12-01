"""Co-hosting: a second club runs an event with the hosting club, and what each may do."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.events.models import Event, EventHost
from engage.events.services import (
    NEW_EVENT_FANOUT_JOB,
    cancel_event,
    check_in_registration,
    create_event,
    deliver_new_event_fanout,
    publish_event,
    register_for_event,
)
from engage.jobs.models import Job
from engage.notifications.models import Notification, NotificationKind
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_organization


@pytest.fixture
def staff(db: Any) -> User:
    """A campus staff member."""
    return User.objects.create_user(
        email="cohost-staff@example.edu", display_name="Staff", is_staff=True
    )


@pytest.fixture
def host_club(staff: User) -> Organization:
    """The club that owns the events."""
    return create_organization(staff, slug="host-club", name="Host Club")


@pytest.fixture
def co_club(staff: User) -> Organization:
    """The club that is asked to co-host."""
    return create_organization(staff, slug="co-club", name="Co Club")


def _membership(user: User, club: Organization, role: str) -> User:
    """Make ``user`` an active member or officer of ``club``."""
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=role,
    )
    return user


@pytest.fixture
def host_officer(host_club: Organization) -> User:
    """An officer of the hosting club."""
    user = User.objects.create_user(email="cohost-host-officer@example.edu", display_name="Host")
    return _membership(user, host_club, Membership.Role.OFFICER)


@pytest.fixture
def co_officer(co_club: Organization) -> User:
    """An officer of the co-host club."""
    user = User.objects.create_user(email="cohost-co-officer@example.edu", display_name="Co")
    return _membership(user, co_club, Membership.Role.OFFICER)


@pytest.fixture
def co_member(co_club: Organization) -> User:
    """A member of the co-host club who is not an officer."""
    user = User.objects.create_user(email="cohost-co-member@example.edu", display_name="Co member")
    return _membership(user, co_club, Membership.Role.MEMBER)


@pytest.fixture
def host_member(host_club: Organization) -> User:
    """A member of the hosting club who is not an officer."""
    user = User.objects.create_user(email="cohost-host-member@example.edu", display_name="Member")
    return _membership(user, host_club, Membership.Role.MEMBER)


@pytest.fixture
def learner(db: Any) -> User:
    """A student with no club ties."""
    return User.objects.create_user(email="cohost-learner@example.edu", display_name="Learner")


def _client(user: User) -> APIClient:
    """Return an API client signed in as ``user``."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _live_event(
    host_officer: User,
    host_club: Organization,
    *,
    audience: str = Event.Audience.CAMPUS,
    title: str = "Hack night",
) -> Event:
    """Create and publish a campus or members-only event for the hosting club."""
    start = timezone.now() + timedelta(days=3)
    event = create_event(
        host_officer,
        host_club,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        audience=audience,
    )
    return publish_event(host_officer, event)


def _rows(response: Any) -> list[dict[str, Any]]:
    """Return the rows of a list response, paginated or not."""
    data = response.json()
    return data["results"] if isinstance(data, dict) else data


def _add(client: APIClient, event: Event, club: Organization) -> Any:
    """Ask for ``club`` to be added as a co-host."""
    return client.post(
        f"/api/v1/events/{event.pk}/co-hosts/",
        {"organization": str(club.pk)},
        format="json",
    )


def test_host_officer_adds_and_removes_a_co_host_and_both_clubs_list_the_event(
    host_officer: User, host_club: Organization, co_club: Organization, learner: User
) -> None:
    """A co-host shows in the detail and on both clubs' lists, and both changes are audited."""
    event = _live_event(host_officer, host_club)
    client = _client(host_officer)

    added = _add(client, event, co_club)

    assert added.status_code == 200
    assert [c["id"] for c in added.json()["co_hosts"]] == [str(co_club.pk)]
    assert AuditEvent.objects.filter(action="event.co_host_added", object_id=event.pk).exists()
    for club in (host_club, co_club):
        listed = _rows(_client(learner).get(f"/api/v1/events/?organization={club.pk}"))
        assert str(event.pk) in {row["id"] for row in listed}

    removed = client.delete(
        f"/api/v1/events/{event.pk}/co-hosts/",
        {"organization": str(co_club.pk)},
        format="json",
    )

    assert removed.status_code == 200
    assert removed.json()["co_hosts"] == []
    assert not EventHost.objects.filter(event=event).exists()
    assert AuditEvent.objects.filter(action="event.co_host_removed", object_id=event.pk).exists()


def test_co_host_officer_can_run_the_event_but_not_cancel_or_change_its_hosts(
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_officer: User,
    learner: User,
) -> None:
    """Co-host officers edit, check people in and see the roster; cancelling stays with the host."""
    event = _live_event(host_officer, host_club)
    assert _add(_client(host_officer), event, co_club).status_code == 200
    registration = register_for_event(event, learner)
    client = _client(co_officer)

    detail = client.get(f"/api/v1/events/{event.pk}/").json()
    assert detail["can_manage"] is True
    assert detail["is_host_manager"] is False
    assert detail["checkin_pin"] != ""

    edited = client.patch(f"/api/v1/events/{event.pk}/", {"title": "Hack night 2"}, format="json")
    assert edited.status_code == 200
    roster = client.get(f"/api/v1/events/{event.pk}/registrations/")
    assert roster.status_code == 200
    assert [row["user"]["id"] for row in roster.json()] == [str(learner.pk)]
    check_in_registration(co_officer, registration)
    assert client.post(f"/api/v1/events/{event.pk}/cancel/").status_code == 403
    assert _add(client, event, host_club).status_code == 403
    assert (
        client.delete(
            f"/api/v1/events/{event.pk}/co-hosts/",
            {"organization": str(co_club.pk)},
            format="json",
        ).status_code
        == 403
    )
    event.refresh_from_db()
    assert event.status == Event.Status.PUBLISHED


def test_host_officer_can_cancel_and_the_co_host_cannot(
    host_officer: User, host_club: Organization, co_club: Organization, co_officer: User
) -> None:
    """Cancelling a co-hosted event is the hosting club's decision alone."""
    event = _live_event(host_officer, host_club)
    _add(_client(host_officer), event, co_club)

    with pytest.raises(PermissionDenied, match="Only the hosting club"):
        cancel_event(co_officer, event)
    cancelled = _client(host_officer).post(f"/api/v1/events/{event.pk}/cancel/")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == Event.Status.CANCELLED


def test_removed_co_host_officers_lose_the_ability_to_run_the_event(
    host_officer: User, host_club: Organization, co_club: Organization, co_officer: User
) -> None:
    """Taking a co-host off ends its officers' access at once."""
    event = _live_event(host_officer, host_club)
    _add(_client(host_officer), event, co_club)
    client = _client(host_officer)
    client.delete(
        f"/api/v1/events/{event.pk}/co-hosts/", {"organization": str(co_club.pk)}, format="json"
    )

    response = _client(co_officer).patch(
        f"/api/v1/events/{event.pk}/", {"title": "Mine now"}, format="json"
    )

    assert response.status_code == 403


def test_non_officer_members_of_a_co_host_cannot_manage_the_event(
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_member: User,
    host_member: User,
) -> None:
    """Being a member of a co-host club is not enough to run the event."""
    event = _live_event(host_officer, host_club)
    _add(_client(host_officer), event, co_club)
    client = _client(co_member)

    assert (
        client.patch(f"/api/v1/events/{event.pk}/", {"title": "x"}, format="json").status_code
        == 403
    )
    assert client.get(f"/api/v1/events/{event.pk}/registrations/").status_code == 403
    assert _add(client, event, host_club).status_code == 403


def test_members_only_events_stay_with_the_hosting_clubs_members(
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_member: User,
    host_member: User,
) -> None:
    """A members-only event is visible to its hosting club's members, not to a co-host's."""
    event = _live_event(host_officer, host_club, audience=Event.Audience.MEMBER, title="Members")
    _add(_client(host_officer), event, co_club)

    assert _client(co_member).get(f"/api/v1/events/{event.pk}/").status_code == 404
    assert _client(host_member).get(f"/api/v1/events/{event.pk}/").status_code == 200


def test_waiting_co_hosted_event_is_visible_to_co_host_officers_only(
    settings: Any,
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_officer: User,
    co_member: User,
    learner: User,
) -> None:
    """Under approval a waiting event shows to co-host officers and not to the co-host's members."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    start = timezone.now() + timedelta(days=3)
    event = create_event(
        host_officer,
        host_club,
        title="Waiting co-host",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        audience=Event.Audience.CAMPUS,
    )
    publish_event(host_officer, event)
    _add(_client(host_officer), event, co_club)

    assert _client(co_officer).get(f"/api/v1/events/{event.pk}/").status_code == 200
    assert str(event.pk) in {row["id"] for row in _rows(_client(co_officer).get("/api/v1/events/"))}
    for outsider in (co_member, learner):
        assert _client(outsider).get(f"/api/v1/events/{event.pk}/").status_code == 404


@pytest.mark.parametrize(
    ("audience", "host_visibility"),
    [
        (Event.Audience.MEMBER, Organization.Visibility.LISTED),
        (Event.Audience.CAMPUS, Organization.Visibility.UNLISTED),
    ],
)
def test_co_host_officers_keep_running_a_published_event(
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_officer: User,
    audience: str,
    host_visibility: str,
) -> None:
    """Once published, a co-host's officers still see the event, its roster and its check-in.

    A members-only event, and a campus event of an unlisted host, are both outside what the
    co-host's own members can see. The co-host's officers run them all the same.
    """
    Organization.objects.filter(pk=host_club.pk).update(visibility=host_visibility)
    event = _live_event(host_officer, host_club, audience=audience)
    _add(_client(host_officer), event, co_club)
    client = _client(co_officer)

    assert client.get(f"/api/v1/events/{event.pk}/").status_code == 200
    assert str(event.pk) in {row["id"] for row in _rows(client.get("/api/v1/events/"))}
    assert client.get(f"/api/v1/events/{event.pk}/registrations/").status_code == 200
    assert client.get(f"/api/v1/events/{event.pk}/checkin-display/").status_code == 200


def test_an_unlisted_co_host_is_named_only_to_people_who_can_see_that_club(
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_member: User,
    learner: User,
) -> None:
    """Event detail names an unlisted or archived co-host only to its own members and managers."""
    event = _live_event(host_officer, host_club)
    _add(_client(host_officer), event, co_club)
    Organization.objects.filter(pk=co_club.pk).update(visibility=Organization.Visibility.UNLISTED)

    def named(user: User) -> list[str]:
        response = _client(user).get(f"/api/v1/events/{event.pk}/")
        assert response.status_code == 200
        return [club["name"] for club in response.json()["co_hosts"]]

    assert named(learner) == []
    assert named(co_member) == ["Co Club"]
    assert named(host_officer) == ["Co Club"]

    Organization.objects.filter(pk=co_club.pk).update(
        visibility=Organization.Visibility.LISTED, status=Organization.Status.ARCHIVED
    )
    assert named(learner) == []


def test_co_host_members_hear_about_a_campus_event_once(
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_member: User,
    host_member: User,
    learner: User,
) -> None:
    """Members of both clubs get the new-event notice once; a student of neither gets none."""
    _add(_client(host_officer), _live_event(host_officer, host_club), co_club)
    event = Event.objects.get(title="Hack night")
    dual = User.objects.create_user(email="cohost-both@example.edu", display_name="Both")
    _membership(dual, host_club, Membership.Role.MEMBER)
    _membership(dual, co_club, Membership.Role.MEMBER)
    payload = {"event_id": str(event.pk), "actor_id": str(host_officer.pk)}

    deliver_new_event_fanout(payload)
    deliver_new_event_fanout(payload)

    def notices(user: User) -> int:
        return Notification.objects.filter(
            user=user, kind=NotificationKind.NEW_EVENT, event=event
        ).count()

    assert notices(co_member) == 1
    assert notices(host_member) == 1
    assert notices(dual) == 1
    assert notices(learner) == 0


def test_co_host_members_are_not_told_about_a_members_only_event(
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_member: User,
) -> None:
    """A members-only event is hidden from a co-host's members, so they are not notified of it."""
    event = _live_event(host_officer, host_club, audience=Event.Audience.MEMBER, title="Private")
    _add(_client(host_officer), event, co_club)

    deliver_new_event_fanout({"event_id": str(event.pk), "actor_id": str(host_officer.pk)})

    assert not Notification.objects.filter(user=co_member, event=event).exists()


def test_co_host_members_are_not_told_about_a_campus_event_from_an_unlisted_host(
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_member: User,
    host_member: User,
) -> None:
    """An unlisted host's campus event reaches its own members, not a co-host's members."""
    Organization.objects.filter(pk=host_club.pk).update(visibility=Organization.Visibility.UNLISTED)
    event = _live_event(host_officer, host_club, title="Quiet hack night")
    _add(_client(host_officer), event, co_club)

    deliver_new_event_fanout({"event_id": str(event.pk), "actor_id": str(host_officer.pk)})

    assert not Notification.objects.filter(user=co_member, event=event).exists()
    assert Notification.objects.filter(user=host_member, event=event).exists()


def test_co_host_officers_hear_the_review_decision(
    settings: Any,
    staff: User,
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
    co_officer: User,
) -> None:
    """A co-host's officers are among the people told when staff decide on a waiting event."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    start = timezone.now() + timedelta(days=3)
    event = create_event(
        host_officer,
        host_club,
        title="Reviewed co-host",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        audience=Event.Audience.CAMPUS,
    )
    publish_event(host_officer, event)
    _add(_client(host_officer), event, co_club)

    event.refresh_from_db()
    _client(staff).post(
        f"/api/v1/events/{event.pk}/review/",
        {"decision": "approved", "expected_updated_at": event.updated_at.isoformat()},
        format="json",
    )

    assert (
        Notification.objects.filter(
            user=co_officer, kind=NotificationKind.EVENT_REVIEW, event=event
        ).count()
        == 1
    )
    assert Job.objects.filter(kind=NEW_EVENT_FANOUT_JOB).count() == 1


def test_co_host_rules_refuse_bad_clubs_and_finished_events(
    staff: User,
    host_officer: User,
    host_club: Organization,
    co_club: Organization,
) -> None:
    """A co-host must be an active club other than the host, listed once, on a live event."""
    event = _live_event(host_officer, host_club)
    client = _client(host_officer)
    unknown = "00000000-0000-4000-8000-000000000000"

    assert _add(client, event, host_club).status_code == 400
    assert (
        client.post(
            f"/api/v1/events/{event.pk}/co-hosts/", {"organization": unknown}, format="json"
        ).status_code
        == 400
    )

    archived = create_organization(staff, slug="archived-club", name="Archived Club")
    Organization.objects.filter(pk=archived.pk).update(status=Organization.Status.ARCHIVED)
    assert _add(client, event, archived).status_code == 400

    assert _add(client, event, co_club).status_code == 200
    assert _add(client, event, co_club).status_code == 400
    assert (
        client.delete(
            f"/api/v1/events/{event.pk}/co-hosts/",
            {"organization": str(archived.pk)},
            format="json",
        ).status_code
        == 400
    )

    client.post(f"/api/v1/events/{event.pk}/cancel/")
    assert _add(client, event, archived).status_code == 400


def test_the_event_itself_still_cannot_be_deleted(
    host_officer: User, host_club: Organization
) -> None:
    """The co-host route allows POST and DELETE on its own path only; the event stays put."""
    event = _live_event(host_officer, host_club)

    response = _client(host_officer).delete(f"/api/v1/events/{event.pk}/")

    assert response.status_code == 405
    assert Event.objects.filter(pk=event.pk).exists()


def test_course_spaces_and_unlisted_clubs_cannot_be_co_hosts(
    staff: User,
    host_officer: User,
    host_club: Organization,
) -> None:
    """Only a club the hosting officer can see may co-host. Course spaces never may."""
    event = _live_event(host_officer, host_club)
    client = _client(host_officer)
    course_space = Organization.objects.create(
        slug="cs101",
        name="CS101",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.LISTED,
    )
    unlisted = create_organization(staff, slug="secret-club", name="Secret Club")
    Organization.objects.filter(pk=unlisted.pk).update(visibility=Organization.Visibility.UNLISTED)

    for refused in (course_space, unlisted):
        response = _add(client, event, refused)
        assert response.status_code == 400
        assert "organization" in response.json()
    assert not EventHost.objects.filter(event=event).exists()

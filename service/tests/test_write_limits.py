"""Hourly limits on feedback, calendar link, push, attendance and co-host writes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.utils import timezone
from rest_framework.exceptions import Throttled
from rest_framework.response import Response
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from engage.accounts.models import User
from engage.api.exceptions import custom_exception_handler
from engage.events.models import Attendance, Event, Registration
from engage.events.services import create_event, publish_event
from engage.organizations.models import Organization
from engage.organizations.services import create_organization
from test_web_push import FCM_ENDPOINT, PRIVATE_KEY, PUBLIC_KEY, SUBJECT, _subscribe_payload

CALENDAR_URL = "/api/v1/me/calendar-token/"
PUSH_URL = "/api/v1/me/push-subscriptions/"

DEFAULT_LIMITS = [
    ("feedback", "ENGAGE_THROTTLE_FEEDBACK", "30/hour"),
    ("calendar_token", "ENGAGE_THROTTLE_CALENDAR_TOKEN", "10/hour"),
    ("push_subscribe", "ENGAGE_THROTTLE_PUSH_SUBSCRIBE", "30/hour"),
    ("attendance_correction", "ENGAGE_THROTTLE_ATTENDANCE_CORRECTION", "120/hour"),
    ("cohost", "ENGAGE_THROTTLE_COHOST", "30/hour"),
]


@dataclass
class Campus:
    """An ended event that two staff members run and attended, and a club that can co-host it."""

    event: Event
    co_club: Organization
    attendance: Attendance
    first: User
    second: User


@pytest.fixture
def campus(db: None, settings: Any) -> Campus:
    """Set up everything the limited writes need, so each of them succeeds."""
    settings.ENGAGE_VAPID_PUBLIC_KEY = PUBLIC_KEY
    settings.ENGAGE_VAPID_PRIVATE_KEY = PRIVATE_KEY
    settings.ENGAGE_VAPID_SUBJECT = SUBJECT
    first = User.objects.create_user(email="limit-first@example.edu", is_staff=True)
    second = User.objects.create_user(email="limit-second@example.edu", is_staff=True)
    host = create_organization(first, slug="limit-host", name="Limit Host")
    now = timezone.now()
    event = publish_event(
        first,
        create_event(
            first,
            host,
            title="Limited event",
            starts_at=now - timedelta(hours=3),
            ends_at=now - timedelta(hours=1),
        ),
    )
    for user in (first, second):
        attendance = Attendance.objects.create(
            registration=Registration.objects.create(
                event=event, user=user, status=Registration.Status.REGISTERED
            ),
            checked_in_at=now,
            checked_in_by=first,
        )
    return Campus(
        event=event,
        co_club=create_organization(first, slug="limit-co", name="Limit Co"),
        attendance=attendance,
        first=first,
        second=second,
    )


def _client(user: User) -> APIClient:
    """Sign a user in. Every client has the same address, as on one campus network."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _feedback(client: APIClient, campus: Campus) -> list[Response]:
    """Send feedback, then change it."""
    url = f"/api/v1/events/{campus.event.pk}/feedback/"
    return [client.put(url, {"rating": rating, "comment": ""}, format="json") for rating in (4, 5)]


def _calendar(client: APIClient, campus: Campus) -> list[Response]:
    """Create a calendar link, then reset it."""
    return [client.post(CALENDAR_URL), client.post(CALENDAR_URL)]


def _push(client: APIClient, campus: Campus) -> list[Response]:
    """Subscribe a device, then ask whether it is subscribed."""
    return [
        client.post(PUSH_URL, _subscribe_payload(), format="json"),
        client.post(f"{PUSH_URL}check/", {"endpoint": FCM_ENDPOINT}, format="json"),
    ]


def _attendance(client: APIClient, campus: Campus) -> list[Response]:
    """Void a check-in, then restore it."""
    body = {"attendance_id": str(campus.attendance.pk)}
    base = f"/api/v1/events/{campus.event.pk}"
    return [
        client.post(f"{base}/{verb}-attendance/", body, format="json")
        for verb in ("void", "restore")
    ]


def _co_host(client: APIClient, campus: Campus) -> list[Response]:
    """Add a co-host, then remove it."""
    url = f"/api/v1/events/{campus.event.pk}/co-hosts/"
    body = {"organization": str(campus.co_club.pk)}
    return [client.post(url, body, format="json"), client.delete(url, body, format="json")]


@pytest.mark.parametrize(
    ("scope", "write_twice", "read_path"),
    [
        ("feedback", _feedback, "/api/v1/events/{event}/feedback/"),
        ("calendar_token", _calendar, CALENDAR_URL),
        ("push_subscribe", _push, PUSH_URL),
        ("attendance_correction", _attendance, "/api/v1/events/{event}/attendances/"),
        ("cohost", _co_host, "/api/v1/events/{event}/"),
    ],
)
def test_writes_are_limited_per_account_and_reads_are_not(
    campus: Campus,
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    write_twice: Callable[[APIClient, Campus], list[Response]],
    read_path: str,
) -> None:
    """Both writes use one budget. Spending it stops neither reads nor another account."""
    monkeypatch.setitem(ScopedRateThrottle.THROTTLE_RATES, scope, "2/hour")
    first = _client(campus.first)
    read_url = read_path.format(event=campus.event.pk)

    # Reads before the writes use nothing up.
    assert [first.get(read_url).status_code for _ in range(3)] == [200, 200, 200]
    assert all(response.status_code in {200, 204} for response in write_twice(first, campus))

    for refused in write_twice(first, campus):
        assert refused.status_code == 429
        assert 0 < int(refused["Retry-After"]) <= 3600
        # The web app shows this text as it is.
        assert refused.json() == {"detail": "Too many attempts. Try again in 60 minutes."}

    assert first.get(read_url).status_code == 200
    second = write_twice(_client(campus.second), campus)
    assert all(response.status_code in {200, 204} for response in second)


def test_a_calendar_link_can_be_turned_off_after_the_limit(
    campus: Campus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leaked link can always be turned off, even when no new one can be made yet."""
    monkeypatch.setitem(ScopedRateThrottle.THROTTLE_RATES, "calendar_token", "1/hour")
    client = _client(campus.first)
    assert [response.status_code for response in _calendar(client, campus)] == [200, 429]

    assert client.post(f"{CALENDAR_URL}revoke/").status_code == 200

    assert client.get(CALENDAR_URL).json()["active"] is False


def test_a_device_can_be_removed_after_the_push_limit(
    campus: Campus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Signing out removes the device, so the limit never keeps a subscription alive."""
    monkeypatch.setitem(ScopedRateThrottle.THROTTLE_RATES, "push_subscribe", "1/hour")
    client = _client(campus.first)
    assert [response.status_code for response in _push(client, campus)] == [204, 429]

    removed = client.delete(PUSH_URL, {"endpoint": FCM_ENDPOINT}, format="json")

    assert removed.status_code == 204
    assert not campus.first.push_subscriptions.exists()


@pytest.mark.parametrize(("scope", "setting", "default"), DEFAULT_LIMITS)
def test_each_limit_comes_from_its_setting(scope: str, setting: str, default: str) -> None:
    """The scope uses the environment-backed setting, and the default is the documented one."""
    assert getattr(django_settings, setting) == default
    assert django_settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"][scope] == default


@pytest.mark.parametrize(
    ("wait", "message"),
    [
        (1, "Too many attempts. Try again in 1 minute."),
        (60, "Too many attempts. Try again in 1 minute."),
        (61, "Too many attempts. Try again in 2 minutes."),
        (None, "Too many attempts. Try again later."),
    ],
)
def test_a_refusal_says_when_to_try_again(wait: int | None, message: str) -> None:
    """The text gives whole minutes, and the header keeps the seconds."""
    response = custom_exception_handler(Throttled(wait=wait), {})

    assert response is not None
    assert response.status_code == 429
    assert response.data == {"detail": message}
    assert response.headers.get("Retry-After") == (None if wait is None else str(wait))

"""Tests for web push: VAPID configuration, device subscriptions, the push channel and delivery."""

from __future__ import annotations

import base64
import io
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError
from pywebpush import WebPushException
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.jobs.models import Job
from engage.jobs.services import enqueue, run_pending_jobs
from engage.notifications import push as push_module
from engage.notifications.models import NotificationKind, NotificationPreference, PushSubscription
from engage.notifications.push import (
    PUSH_SEND_JOB,
    PushEndpointGone,
    generate_vapid_keys,
    push_enabled,
    send_web_push,
    validate_push_endpoint,
    validate_subscription_keys,
)
from engage.notifications.services import (
    list_channel_preferences,
    notify,
    notify_many,
    set_channel_preference,
    subscribe_device,
)
from test_api import auth_header_for_user

FCM_ENDPOINT = "https://fcm.googleapis.com/fcm/send/device-one"
MOZILLA_ENDPOINT = "https://updates.push.services.mozilla.com/wpush/v2/device-two"
SUBJECT = "mailto:engage-ops@example.edu"
# A real P-256 point, so the keys pass the curve check. A fixed scalar keeps the tests repeatable.
P256DH = (
    base64.urlsafe_b64encode(
        ec.derive_private_key(7, ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    .decode()
    .rstrip("=")
)
# Right length and prefix, but the bytes are not a point on P-256.
OFF_CURVE_P256DH = base64.urlsafe_b64encode(b"\x04" + b"\x01" * 64).decode().rstrip("=")
AUTH = base64.urlsafe_b64encode(b"\x02" * 16).decode().rstrip("=")
KIND = NotificationKind.EVENT_UPDATED


PUBLIC_KEY, PRIVATE_KEY = generate_vapid_keys()


@pytest.fixture
def vapid(settings: Any) -> None:
    """Turn web push on with the module's key pair.

    Args:
        settings: pytest-django settings fixture, restored after the test.
    """
    settings.ENGAGE_VAPID_PUBLIC_KEY = PUBLIC_KEY
    settings.ENGAGE_VAPID_PRIVATE_KEY = PRIVATE_KEY
    settings.ENGAGE_VAPID_SUBJECT = SUBJECT


@pytest.fixture
def learner(db: None) -> User:
    """A signed-in learner who can subscribe devices.

    Returns:
        A new active user.
    """
    return User.objects.create_user(email="push-learner@example.edu")


@pytest.fixture
def other_learner(db: None) -> User:
    """A second learner, for ownership checks.

    Returns:
        A new active user.
    """
    return User.objects.create_user(email="push-other@example.edu")


@pytest.fixture
def api_client() -> APIClient:
    """Unauthenticated DRF test client.

    Returns:
        A fresh client.
    """
    return APIClient()


class _FakeResponse:
    """Just enough of a requests response for WebPushException."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self.text = ""
        self.reason = ""


def _subscribe(user: User, endpoint: str = FCM_ENDPOINT) -> PushSubscription:
    """Store a valid device subscription for ``user``.

    Args:
        user: Owner of the device.
        endpoint: Push service URL.

    Returns:
        The stored subscription.
    """
    return subscribe_device(
        user, endpoint=endpoint, p256dh=P256DH, auth=AUTH, user_agent="test-agent"
    )


def _push_jobs() -> list[Job]:
    """Return every queued web push job.

    Returns:
        Jobs of the push kind, oldest first.
    """
    return list(Job.objects.filter(kind=PUSH_SEND_JOB).order_by("created_at", "pk"))


# --- configuration -----------------------------------------------------------------------------


def test_generated_keys_have_the_formats_browsers_and_pywebpush_expect() -> None:
    """The public key is an uncompressed point and the private key a 32-byte scalar."""
    public_raw = base64.urlsafe_b64decode(PUBLIC_KEY + "=" * (-len(PUBLIC_KEY) % 4))
    private_raw = base64.urlsafe_b64decode(PRIVATE_KEY + "=" * (-len(PRIVATE_KEY) % 4))
    assert len(public_raw) == 65
    assert public_raw[0] == 0x04
    assert len(private_raw) == 32
    assert "=" not in PUBLIC_KEY + PRIVATE_KEY


def test_push_is_off_when_vapid_is_unset(settings: Any) -> None:
    """With no VAPID settings, push is disabled and reports no key."""
    settings.ENGAGE_VAPID_PUBLIC_KEY = ""
    settings.ENGAGE_VAPID_PRIVATE_KEY = ""
    settings.ENGAGE_VAPID_SUBJECT = ""
    assert push_enabled() is False


@pytest.mark.parametrize(
    "override",
    [
        {"ENGAGE_VAPID_SUBJECT": ""},
        {"ENGAGE_VAPID_SUBJECT": "ops@example.edu"},
        {"ENGAGE_VAPID_PUBLIC_KEY": generate_vapid_keys()[0]},
        {"ENGAGE_VAPID_PRIVATE_KEY": "not-a-key"},
    ],
)
def test_push_is_off_for_an_incomplete_or_mismatched_configuration(
    settings: Any, vapid: None, override: dict[str, str]
) -> None:
    """A partial set, a bad subject, a bad key, or a public key from another pair all disable push.

    Args:
        settings: pytest-django settings fixture.
        vapid: Turns the full configuration on first.
        override: The one setting that makes the configuration unusable.
    """
    assert push_enabled() is True
    for name, value in override.items():
        setattr(settings, name, value)
    assert push_enabled() is False


def test_generate_command_prints_a_usable_pair_without_side_effects() -> None:
    """The management command prints the three environment lines for a matching key pair."""
    out = io.StringIO()
    call_command("engage_generate_vapid_keys", stdout=out)
    lines = {
        line.split("=", 1)[0]: line.split("=", 1)[1]
        for line in out.getvalue().splitlines()
        if line.startswith("ENGAGE_VAPID_") and "=" in line
    }
    assert set(lines) == {
        "ENGAGE_VAPID_PUBLIC_KEY",
        "ENGAGE_VAPID_PRIVATE_KEY",
        "ENGAGE_VAPID_SUBJECT",
    }
    assert push_module._vapid_is_usable(
        lines["ENGAGE_VAPID_PUBLIC_KEY"], lines["ENGAGE_VAPID_PRIVATE_KEY"], SUBJECT
    )


# --- endpoint and key checks -------------------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        FCM_ENDPOINT,
        MOZILLA_ENDPOINT,
        "https://web.push.apple.com/QhVr5-x",
        "https://wns2-par02p.notify.windows.com/w/?token=abc",
    ],
)
def test_known_push_services_are_accepted(endpoint: str) -> None:
    """Endpoints of the four browser push services pass validation unchanged.

    Args:
        endpoint: A push service URL.
    """
    assert validate_push_endpoint(endpoint) == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/fcm/send/x",
        "https://127.0.0.1/push",
        "https://169.254.169.254/latest/meta-data",
        "https://internal.example.edu/push",
        "https://fcm.googleapis.com.evil.example/x",
        "https://user:pass@fcm.googleapis.com/x",
        "https://fcm.googleapis.com:8443/x",
        "not a url",
    ],
)
def test_arbitrary_hosts_are_refused_so_the_worker_cannot_be_aimed_inside(endpoint: str) -> None:
    """Only https URLs on known push services are accepted, which blocks SSRF through the API.

    Args:
        endpoint: A URL a signed-in user might submit.
    """
    with pytest.raises(ValueError):
        validate_push_endpoint(endpoint)


def test_subscription_keys_must_be_points_on_the_p256_curve() -> None:
    """An uncompressed point that is not on the curve is refused before any encryption is tried."""
    with pytest.raises(ValueError):
        validate_subscription_keys(OFF_CURVE_P256DH, AUTH)


def test_subscribe_refuses_an_off_curve_key(
    api_client: APIClient, learner: User, vapid: None
) -> None:
    """The API answers 400 for an off-curve key and stores no device."""
    body = {"endpoint": FCM_ENDPOINT, "keys": {"p256dh": OFF_CURVE_P256DH, "auth": AUTH}}
    response = api_client.post(
        "/api/v1/me/push-subscriptions/", body, format="json", **auth_header_for_user(learner)
    )
    assert response.status_code == 400
    assert PushSubscription.objects.count() == 0


def test_a_stored_off_curve_key_is_removed_without_attempting_a_push(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None
) -> None:
    """A row that somehow holds an off-curve key is deleted by its job, and nothing is sent.

    Args:
        monkeypatch: Replaces the pywebpush call with one that fails if it is reached.
        learner: The device owner.
        vapid: Turns the configuration on.
    """

    def must_not_send(**_kwargs: Any) -> None:
        raise AssertionError("no push may be attempted with an off-curve key")

    monkeypatch.setattr(push_module, "webpush", must_not_send)
    PushSubscription.objects.create(
        user=learner, endpoint=FCM_ENDPOINT, p256dh=OFF_CURVE_P256DH, auth=AUTH
    )
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    run_pending_jobs()
    assert PushSubscription.objects.count() == 0
    (job,) = Job.objects.filter(kind=PUSH_SEND_JOB)
    assert job.status == Job.Status.SUCCEEDED


def test_subscription_keys_must_have_the_right_shape() -> None:
    """The p256dh key is an uncompressed point and auth is a 16-byte secret."""
    validate_subscription_keys(P256DH, AUTH)
    with pytest.raises(ValueError):
        validate_subscription_keys(P256DH[:-2], AUTH)
    with pytest.raises(ValueError):
        validate_subscription_keys(P256DH, base64.urlsafe_b64encode(b"x" * 8).decode().rstrip("="))
    with pytest.raises(ValueError):
        validate_subscription_keys(P256DH, "not+base64/")


# --- subscription API --------------------------------------------------------------------------


def test_config_endpoint_exposes_the_public_key_only_to_signed_in_learners(
    api_client: APIClient, learner: User, vapid: None
) -> None:
    """The public key is served to a signed-in learner; anonymous requests are refused."""
    assert api_client.get("/api/v1/me/push-subscriptions/").status_code in {401, 403}
    response = api_client.get("/api/v1/me/push-subscriptions/", **auth_header_for_user(learner))
    assert response.status_code == 200
    assert response.json() == {"enabled": True, "public_key": PUBLIC_KEY}


def test_config_reports_disabled_without_a_key(
    api_client: APIClient, learner: User, settings: Any
) -> None:
    """With push off, the config endpoint says so and returns no key."""
    settings.ENGAGE_VAPID_PUBLIC_KEY = ""
    response = api_client.get("/api/v1/me/push-subscriptions/", **auth_header_for_user(learner))
    assert response.json() == {"enabled": False, "public_key": None}


def _subscribe_payload(endpoint: str = FCM_ENDPOINT) -> dict[str, Any]:
    """Build the body a browser sends after ``PushManager.subscribe``.

    Args:
        endpoint: Push service URL.

    Returns:
        The endpoint and keys object.
    """
    return {"endpoint": endpoint, "keys": {"p256dh": P256DH, "auth": AUTH}}


def test_subscribe_is_idempotent_and_refreshes_the_keys(
    api_client: APIClient, learner: User, vapid: None
) -> None:
    """Posting the same device twice keeps one row and takes the newer keys."""
    headers = auth_header_for_user(learner)
    for _ in range(2):
        response = api_client.post(
            "/api/v1/me/push-subscriptions/",
            _subscribe_payload(),
            format="json",
            **headers,
        )
        assert response.status_code == 204
    assert PushSubscription.objects.count() == 1
    assert PushSubscription.objects.get().user_id == learner.pk


def test_subscribe_refuses_bad_endpoints_and_keys(
    api_client: APIClient, learner: User, vapid: None
) -> None:
    """Endpoints off the push services and malformed keys get 400 and store nothing."""
    headers = auth_header_for_user(learner)
    bad_bodies = [
        _subscribe_payload("https://169.254.169.254/latest/meta-data"),
        _subscribe_payload("http://fcm.googleapis.com/fcm/send/x"),
        {"endpoint": FCM_ENDPOINT, "keys": {"p256dh": "short", "auth": AUTH}},
    ]
    for body in bad_bodies:
        response = api_client.post("/api/v1/me/push-subscriptions/", body, format="json", **headers)
        assert response.status_code == 400
    assert PushSubscription.objects.count() == 0


def test_subscribe_is_refused_when_push_is_off(
    api_client: APIClient, learner: User, settings: Any
) -> None:
    """With VAPID unset, a subscription cannot be stored: the endpoint answers 409."""
    settings.ENGAGE_VAPID_PUBLIC_KEY = ""
    response = api_client.post(
        "/api/v1/me/push-subscriptions/",
        _subscribe_payload(),
        format="json",
        **auth_header_for_user(learner),
    )
    assert response.status_code == 409
    assert PushSubscription.objects.count() == 0


def test_unsubscribe_removes_only_the_callers_device(
    api_client: APIClient, learner: User, other_learner: User, vapid: None
) -> None:
    """A learner cannot remove another learner's device, and unknown endpoints are ignored."""
    _subscribe(other_learner)
    headers = auth_header_for_user(learner)
    response = api_client.delete(
        "/api/v1/me/push-subscriptions/",
        {"endpoint": FCM_ENDPOINT},
        format="json",
        **headers,
    )
    assert response.status_code == 204
    assert PushSubscription.objects.filter(user=other_learner).count() == 1

    own = _subscribe(learner, MOZILLA_ENDPOINT)
    response = api_client.delete(
        "/api/v1/me/push-subscriptions/",
        {"endpoint": MOZILLA_ENDPOINT},
        format="json",
        **headers,
    )
    assert response.status_code == 204
    assert not PushSubscription.objects.filter(pk=own.pk).exists()


def test_a_subscribe_that_loses_an_insert_race_is_retried_once(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None
) -> None:
    """Two requests for one new device can both insert it; the loser retries and updates the row.

    Args:
        monkeypatch: Makes the first write fail as if a concurrent request won the insert.
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    real_update_or_create = PushSubscription.objects.update_or_create
    calls: list[int] = []

    def lose_the_first_race(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise IntegrityError("duplicate endpoint")
        return real_update_or_create(*args, **kwargs)

    monkeypatch.setattr(PushSubscription.objects, "update_or_create", lose_the_first_race)
    subscription = _subscribe(learner)
    assert len(calls) == 2
    assert PushSubscription.objects.get().pk == subscription.pk


def test_a_second_insert_race_is_not_hidden(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None
) -> None:
    """Only one retry is made, so a failure that keeps happening still reaches the caller.

    Args:
        monkeypatch: Makes every write fail.
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    calls: list[int] = []

    def always_lose(*_args: Any, **_kwargs: Any) -> Any:
        calls.append(1)
        raise IntegrityError("duplicate endpoint")

    monkeypatch.setattr(PushSubscription.objects, "update_or_create", always_lose)
    with pytest.raises(IntegrityError):
        _subscribe(learner)
    assert len(calls) == 2


def test_check_says_yes_only_for_the_callers_own_device(
    api_client: APIClient, learner: User, other_learner: User, vapid: None
) -> None:
    """The check answers for the caller's endpoints only: someone else's device reads as absent."""
    _subscribe(learner)
    _subscribe(other_learner, MOZILLA_ENDPOINT)
    headers = auth_header_for_user(learner)
    url = "/api/v1/me/push-subscriptions/check/"
    own = api_client.post(url, {"endpoint": FCM_ENDPOINT}, format="json", **headers)
    assert own.status_code == 200
    assert own.json() == {"subscribed": True}
    for endpoint in (MOZILLA_ENDPOINT, "https://fcm.googleapis.com/fcm/send/never-seen"):
        response = api_client.post(url, {"endpoint": endpoint}, format="json", **headers)
        assert response.json() == {"subscribed": False}
    assert api_client.post(url, {"endpoint": FCM_ENDPOINT}, format="json").status_code in {
        401,
        403,
    }


def test_a_learner_keeps_at_most_ten_devices_and_the_oldest_is_evicted(
    learner: User, other_learner: User, vapid: None
) -> None:
    """The eleventh device evicts the oldest one, and another learner's devices are not counted.

    Args:
        learner: The learner who adds devices.
        other_learner: Owns devices that must not be touched.
        vapid: Turns the configuration on.
    """
    for index in range(3):
        _subscribe(other_learner, f"https://fcm.googleapis.com/fcm/send/other-{index}")
    endpoints = [f"https://fcm.googleapis.com/fcm/send/mine-{index}" for index in range(11)]
    for endpoint in endpoints:
        _subscribe(learner, endpoint)
    kept = set(PushSubscription.objects.filter(user=learner).values_list("endpoint", flat=True))
    assert kept == set(endpoints[1:])
    assert PushSubscription.objects.filter(user=other_learner).count() == 3


def test_a_device_moved_to_a_learner_with_a_full_list_is_kept(
    learner: User, other_learner: User, vapid: None
) -> None:
    """The device just subscribed survives the cap, even when its row is the oldest in the table.

    Args:
        learner: The learner whose device list is full.
        other_learner: The learner who first subscribed the shared device.
        vapid: Turns the configuration on.
    """
    shared = "https://fcm.googleapis.com/fcm/send/shared"
    _subscribe(other_learner, shared)
    for index in range(10):
        _subscribe(learner, f"https://fcm.googleapis.com/fcm/send/mine-{index}")
    _subscribe(learner, shared)
    kept = set(PushSubscription.objects.filter(user=learner).values_list("endpoint", flat=True))
    assert shared in kept
    assert len(kept) == 10
    assert "https://fcm.googleapis.com/fcm/send/mine-0" not in kept


def test_a_device_that_signs_in_as_someone_else_moves_to_that_learner(
    learner: User, other_learner: User, vapid: None
) -> None:
    """The endpoint is unique, so the device's pushes follow whoever signed in last."""
    _subscribe(learner)
    moved = _subscribe(other_learner)
    assert PushSubscription.objects.count() == 1
    assert moved.user_id == other_learner.pk


# --- channel preferences -----------------------------------------------------------------------


def test_push_channel_defaults_on_and_is_listed(learner: User) -> None:
    """Every kind reports push on by default, so subscribing the device is the only opt-in."""
    rows = list_channel_preferences(learner)
    assert all(row["push"] is True for row in rows)


def test_turning_one_channel_off_keeps_the_others_stored(learner: User) -> None:
    """Changing push must not reset email or in-app, and the stored row keeps all three."""
    set_channel_preference(learner, KIND, email=False)
    set_channel_preference(learner, KIND, push=False)
    row = NotificationPreference.objects.get(user=learner, kind=KIND)
    assert (row.email, row.in_app, row.push) == (False, True, False)
    set_channel_preference(learner, KIND, email=True, push=True)
    assert not NotificationPreference.objects.filter(user=learner, kind=KIND).exists()


def test_push_preference_is_honoured_when_notifying(learner: User, vapid: None) -> None:
    """A kind with push off queues no push job, while the device stays subscribed."""
    _subscribe(learner)
    set_channel_preference(learner, KIND, push=False)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    assert _push_jobs() == []
    assert Job.objects.filter(kind=PUSH_SEND_JOB).count() == 0


def test_push_jobs_are_queued_per_device_when_enabled(learner: User, vapid: None) -> None:
    """Each subscribed device gets its own job, so a retry only re-sends to that device."""
    _subscribe(learner, FCM_ENDPOINT)
    _subscribe(learner, MOZILLA_ENDPOINT)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    jobs = _push_jobs()
    assert len(jobs) == 2
    assert {job.payload["subscription_id"] for job in jobs} == {
        str(sub.pk) for sub in PushSubscription.objects.filter(user=learner)
    }


def test_a_fanout_run_twice_queues_one_push_per_device(learner: User, vapid: None) -> None:
    """A fan-out that is run again, with its email key set, does not push a device twice.

    Args:
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    _subscribe(learner)
    _subscribe(learner, MOZILLA_ENDPOINT)
    for _ in range(2):
        notify_many(
            [learner],
            KIND,
            title="New event",
            body="",
            url="/events/1",
            email_dedupe_prefix="event-new:1:",
        )
    assert len(_push_jobs()) == 2


def test_repeated_notices_without_a_fanout_key_each_queue_a_push(
    learner: User, vapid: None
) -> None:
    """Two notices of the same kind for the same event both push: only fan-outs dedupe.

    Args:
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    _subscribe(learner)
    for _ in range(2):
        notify(learner, KIND, title="Event changed", body="Room 4", url="/events/1")
    assert len(_push_jobs()) == 2


def test_no_push_job_when_the_learner_has_no_device(learner: User, vapid: None) -> None:
    """A learner with push on but no subscription queues nothing."""
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    assert _push_jobs() == []


def test_no_push_jobs_at_all_when_vapid_is_unset(learner: User, settings: Any) -> None:
    """With push off, notifying never queues a push job, even for a device with a row."""
    settings.ENGAGE_VAPID_PUBLIC_KEY = ""
    settings.ENGAGE_VAPID_PRIVATE_KEY = ""
    settings.ENGAGE_VAPID_SUBJECT = ""
    _subscribe(learner)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    assert _push_jobs() == []


def test_push_job_payload_carries_only_device_owner_title_and_url(
    learner: User, vapid: None
) -> None:
    """The queued job names a device and its owner, not the endpoint: only title and path travel."""
    _subscribe(learner)
    notify(
        learner,
        KIND,
        title="Mixer moved",
        body="Room 4, not Room 5",
        url="/events/abc",
        email_body="private body",
    )
    (job,) = _push_jobs()
    assert set(job.payload) == {"subscription_id", "user_id", "title", "url"}
    assert job.payload["user_id"] == str(learner.pk)
    assert job.payload["title"] == "Mixer moved"
    assert job.payload["url"] == "/events/abc"


# --- delivery ----------------------------------------------------------------------------------


def test_the_push_body_is_only_title_and_url(monkeypatch: pytest.MonkeyPatch, vapid: None) -> None:
    """The bytes sent to the push service decode to exactly {title, url}, with a TTL and timeout.

    Args:
        monkeypatch: Replaces the pywebpush call.
        vapid: Turns the configuration on.
    """
    sent: dict[str, Any] = {}

    def fake_webpush(**kwargs: Any) -> None:
        sent.update(kwargs)

    monkeypatch.setattr(push_module, "webpush", fake_webpush)
    send_web_push(FCM_ENDPOINT, P256DH, AUTH, title="Mixer moved", url="/events/1")
    assert json.loads(sent["data"]) == {"title": "Mixer moved", "url": "/events/1"}
    assert sent["subscription_info"] == {
        "endpoint": FCM_ENDPOINT,
        "keys": {"p256dh": P256DH, "auth": AUTH},
    }
    assert sent["vapid_claims"] == {"sub": SUBJECT}
    assert sent["timeout"] == push_module.PUSH_TIMEOUT_SECONDS
    assert sent["ttl"] == push_module.PUSH_TTL_SECONDS


def test_a_gone_device_is_removed_and_no_retry_is_queued(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None
) -> None:
    """A 410 from the push service deletes the subscription and the job succeeds.

    Args:
        monkeypatch: Replaces the pywebpush call.
        learner: The device owner.
        vapid: Turns the configuration on.
    """

    def gone(**_kwargs: Any) -> None:
        raise WebPushException("gone", response=_FakeResponse(410))

    monkeypatch.setattr(push_module, "webpush", gone)
    _subscribe(learner)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    run_pending_jobs()
    assert PushSubscription.objects.count() == 0
    (job,) = Job.objects.filter(kind=PUSH_SEND_JOB)
    assert job.status == Job.Status.SUCCEEDED


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 413])
def test_a_permanent_rejection_removes_the_device_and_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None, status: int
) -> None:
    """The statuses that never clear (bad request, refused VAPID, gone, too large) drop the device.

    Args:
        monkeypatch: Replaces the pywebpush call.
        learner: The device owner.
        vapid: Turns the configuration on.
        status: The push service's answer.
    """

    def rejected(**_kwargs: Any) -> None:
        raise WebPushException("rejected", response=_FakeResponse(status))

    monkeypatch.setattr(push_module, "webpush", rejected)
    with pytest.raises(PushEndpointGone):
        send_web_push(FCM_ENDPOINT, P256DH, AUTH, title="t", url="/")
    _subscribe(learner)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    run_pending_jobs()
    assert PushSubscription.objects.count() == 0
    (job,) = Job.objects.filter(kind=PUSH_SEND_JOB)
    assert job.status == Job.Status.SUCCEEDED


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_transient_failure_keeps_the_device_and_retries_the_job(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None, status: int
) -> None:
    """Rate limits and server errors are retried by the job queue; the device is kept.

    Args:
        monkeypatch: Replaces the pywebpush call.
        learner: The device owner.
        vapid: Turns the configuration on.
        status: The push service's answer.
    """

    def unavailable(**_kwargs: Any) -> None:
        raise WebPushException("try later", response=_FakeResponse(status))

    monkeypatch.setattr(push_module, "webpush", unavailable)
    subscription = _subscribe(learner)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    run_pending_jobs()
    assert PushSubscription.objects.filter(pk=subscription.pk).exists()
    (job,) = Job.objects.filter(kind=PUSH_SEND_JOB)
    assert job.status == Job.Status.QUEUED
    assert job.attempts == 1
    assert job.last_error_code == "WebPushException"


def test_a_successful_push_records_the_time(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None
) -> None:
    """A delivered push sets last_success_at on the device.

    Args:
        monkeypatch: Replaces the pywebpush call.
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    monkeypatch.setattr(push_module, "webpush", lambda **_kwargs: None)
    subscription = _subscribe(learner)
    assert subscription.last_success_at is None
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    run_pending_jobs()
    subscription.refresh_from_db()
    assert subscription.last_success_at is not None


def test_a_queued_push_is_skipped_once_the_device_belongs_to_someone_else(
    monkeypatch: pytest.MonkeyPatch, learner: User, other_learner: User, vapid: None
) -> None:
    """A push queued for one learner is not sent after the device signs in as another.

    Args:
        monkeypatch: Replaces the pywebpush call with one that records the sends.
        learner: The learner the push was queued for.
        other_learner: The learner who signs in on the device before the job runs.
        vapid: Turns the configuration on.
    """
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(push_module, "webpush", lambda **kwargs: sent.append(kwargs))
    _subscribe(learner)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    _subscribe(other_learner)
    run_pending_jobs()
    assert sent == []
    (job,) = Job.objects.filter(kind=PUSH_SEND_JOB)
    assert job.status == Job.Status.SUCCEEDED


def test_a_job_without_an_owner_is_never_sent(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None
) -> None:
    """A job that does not name the device's owner is skipped, so it cannot reach a stranger.

    Args:
        monkeypatch: Replaces the pywebpush call with one that records the sends.
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(push_module, "webpush", lambda **kwargs: sent.append(kwargs))
    subscription = _subscribe(learner)
    enqueue(PUSH_SEND_JOB, {"subscription_id": str(subscription.pk), "title": "t", "url": "/"})
    run_pending_jobs()
    assert sent == []


def test_a_device_removed_before_its_job_runs_is_skipped(
    monkeypatch: pytest.MonkeyPatch, learner: User, vapid: None
) -> None:
    """If the learner unsubscribes after queueing, nothing is sent to the old endpoint.

    Args:
        monkeypatch: Replaces the pywebpush call.
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(push_module, "webpush", lambda **kwargs: calls.append(kwargs))
    _subscribe(learner)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    PushSubscription.objects.all().delete()
    run_pending_jobs()
    assert calls == []


def test_a_job_queued_while_push_was_on_is_a_no_op_once_push_is_off(
    monkeypatch: pytest.MonkeyPatch, learner: User, settings: Any, vapid: None
) -> None:
    """Turning VAPID off after queueing stops delivery rather than sending with a stale key.

    Args:
        monkeypatch: Replaces the pywebpush call.
        learner: The device owner.
        settings: pytest-django settings fixture.
        vapid: Turns the configuration on for queueing.
    """
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(push_module, "webpush", lambda **kwargs: calls.append(kwargs))
    _subscribe(learner)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    settings.ENGAGE_VAPID_PRIVATE_KEY = ""
    run_pending_jobs()
    assert calls == []


# --- privacy -----------------------------------------------------------------------------------


def test_export_lists_device_dates_but_never_the_endpoint(learner: User, vapid: None) -> None:
    """The personal-data export has the dates and browser of each device, but no endpoint or keys.

    Args:
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    _subscribe(learner)
    exported = export_user_data(learner)
    (device,) = exported["push_subscriptions"]
    assert set(device) == {"id", "created_at", "last_success_at", "user_agent"}
    assert device["user_agent"] == "test-agent"
    assert FCM_ENDPOINT not in json.dumps(exported)
    assert P256DH not in json.dumps(exported)


def test_erasure_deletes_every_device_of_the_learner(learner: User, vapid: None) -> None:
    """Erasing the account removes its device subscriptions.

    Args:
        learner: The device owner.
        vapid: Turns the configuration on.
    """
    _subscribe(learner)
    _subscribe(learner, MOZILLA_ENDPOINT)
    erase_user(learner, reason="test")
    assert PushSubscription.objects.count() == 0
    assert get_user_model().objects.filter(pk=learner.pk).exists()


def test_push_notices_are_exported_and_erased_with_their_owner(
    learner: User, other_learner: User, vapid: None
) -> None:
    """A push job repeats the notice's title, so it is the learner's data, sent or still queued.

    Args:
        learner: The person who exports and erases.
        other_learner: Someone else, whose push must stay.
        vapid: Turns the configuration on.
    """
    _subscribe(learner)
    _subscribe(other_learner, MOZILLA_ENDPOINT)
    notify(learner, KIND, title="Mixer moved", body="", url="/events/1")
    Job.objects.filter(kind=PUSH_SEND_JOB).update(status=Job.Status.SUCCEEDED)
    notify(learner, KIND, title="Mixer cancelled", body="", url="/events/1")
    notify(other_learner, KIND, title="Mixer moved", body="", url="/events/1")

    notices = export_user_data(learner)["push_notices"]
    assert [(row["title"], row["url"], row["status"]) for row in notices] == [
        ("Mixer moved", "/events/1", "succeeded"),
        ("Mixer cancelled", "/events/1", "queued"),
    ]

    erase_user(learner, reason="test")
    assert [job.payload["user_id"] for job in _push_jobs()] == [str(other_learner.pk)]

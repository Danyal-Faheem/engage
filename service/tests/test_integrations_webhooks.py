"""Webhook endpoints: URL vetting, encrypted secrets, signed deliveries and auto-disable."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import socket
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from engage import http_guard, secret_store
from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.events.services import create_event, publish_event
from engage.http_guard import GuardedResponse
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.integrations.services import (
    WEBHOOK_DELIVER_JOB,
    create_webhook_endpoint,
    emit_webhook_event,
    set_webhook_active,
    sign_webhook_body,
)
from engage.jobs.models import Job
from engage.jobs.services import process_next_job
from engage.organizations.services import create_organization

PUBLIC_URL = "https://8.8.8.8/hook"
SIGNATURE_PATTERN = re.compile(r"^t=\d+,v1=[0-9a-f]{64}$")


@pytest.fixture
def staff(db: None) -> User:
    """Return a staff user who manages webhook endpoints."""
    return User.objects.create_user(
        email="staff-hooks@example.edu", display_name="Staff", is_staff=True
    )


def _endpoint(
    staff: User, *, events: list[str] | None = None, url: str = PUBLIC_URL
) -> tuple[WebhookEndpoint, str]:
    """Create an endpoint subscribed to ``event.published`` unless told otherwise.

    Args:
        staff: Staff user creating the endpoint.
        events: Subscribed event types.
        url: Delivery URL.

    Returns:
        The endpoint and its plaintext secret.
    """
    return create_webhook_endpoint(
        staff,
        name=f"Sink {WebhookEndpoint.objects.count() + 1}",
        url=url,
        events=[WebhookEventType.EVENT_PUBLISHED] if events is None else events,
    )


def _resolver(*addresses: str) -> Callable[..., list[tuple[Any, ...]]]:
    """Return a fake getaddrinfo that answers with the given addresses.

    Args:
        *addresses: IP addresses to return.

    Returns:
        A callable with the getaddrinfo signature.
    """

    def fake(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in addresses
        ]

    return fake


def _capture_guarded(monkeypatch: pytest.MonkeyPatch, status: int = 204) -> list[dict[str, Any]]:
    """Replace the outbound guard in the webhook module with a recorder.

    Args:
        monkeypatch: pytest monkeypatch fixture.
        status: Status code the fake receiver answers with.

    Returns:
        The list that receives one dict of call arguments per request.
    """
    calls: list[dict[str, Any]] = []

    def fake(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        calls.append({"method": method, "url": url, **kwargs})
        return GuardedResponse(status, b"", {})

    monkeypatch.setattr("engage.integrations.services.guarded_request", fake)
    return calls


def _drain(start: Any, steps: int = 200) -> None:
    """Run the job queue, one step per hour, so every retry comes due.

    Args:
        start: First reference instant.
        steps: Number of hourly steps.
    """
    current = start
    for _ in range(steps):
        process_next_job("webhook-test", now=current)
        current += timedelta(hours=1)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/hook",
        "https://localhost/hook",
        "https://10.0.0.5/hook",
        "https://169.254.169.254/latest",
        "https://[::1]/hook",
        "https://user:secret@8.8.8.8/hook",
        "https://8.8.8.8/hook#fragment",
        "ftp://8.8.8.8/hook",
    ],
)
def test_webhook_url_refuses_private_local_and_malformed_targets(staff: User, url: str) -> None:
    """Loopback, private, link-local, credential-bearing and non-web URLs are refused on save."""
    with pytest.raises(ValidationError):
        _endpoint(staff, url=url)
    assert not WebhookEndpoint.objects.exists()


@pytest.mark.django_db
def test_webhook_url_needs_https_outside_debug(staff: User, settings: Any) -> None:
    """Plain http is refused unless DEBUG allows it, and a public https address is accepted."""
    settings.DEBUG = False
    with pytest.raises(ValidationError):
        _endpoint(staff, url="http://8.8.8.8/hook")
    endpoint, _ = _endpoint(staff, url=PUBLIC_URL)
    assert endpoint.url == PUBLIC_URL


@pytest.mark.django_db
def test_webhook_url_dev_allowance_needs_debug_and_the_private_host_switch(
    staff: User, settings: Any
) -> None:
    """Under DEBUG, http is accepted but private addresses need ENGAGE_DR_ALLOW_PRIVATE_HOSTS."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False
    with pytest.raises(ValidationError):
        _endpoint(staff, url="http://127.0.0.1:8000/hook")

    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    endpoint, _ = _endpoint(staff, url="http://127.0.0.1:8000/hook")
    assert endpoint.url == "http://127.0.0.1:8000/hook"


@pytest.mark.django_db
def test_webhook_host_name_is_vetted_by_every_address_it_resolves_to(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name that resolves to a private address is refused, even if it also has a public one."""
    monkeypatch.setattr(http_guard.socket, "getaddrinfo", _resolver("10.1.2.3"))
    with pytest.raises(ValidationError):
        _endpoint(staff, url="https://hooks.example.edu/in")

    monkeypatch.setattr(http_guard.socket, "getaddrinfo", _resolver("8.8.8.8", "10.1.2.3"))
    with pytest.raises(ValidationError):
        _endpoint(staff, url="https://hooks.example.edu/in")

    monkeypatch.setattr(http_guard.socket, "getaddrinfo", _resolver("8.8.8.8"))
    endpoint, _ = _endpoint(staff, url="https://hooks.example.edu/in")
    assert endpoint.url == "https://hooks.example.edu/in"


@pytest.mark.django_db
def test_secret_is_returned_once_and_stored_encrypted(staff: User) -> None:
    """The plaintext secret is returned by the service only. The row and audit keep ciphertext."""
    endpoint, secret = _endpoint(staff)

    assert secret and secret not in endpoint.secret_encrypted
    assert secret_store.decrypt(endpoint.secret_encrypted) == secret
    assert secret not in json.dumps(
        [str(getattr(endpoint, field.name)) for field in WebhookEndpoint._meta.fields]
    )
    created = AuditEvent.objects.get(action="webhook.created", object_id=str(endpoint.pk))
    assert secret not in json.dumps(created.changes)
    assert created.changes["events"] == [WebhookEventType.EVENT_PUBLISHED]


@pytest.mark.django_db
def test_endpoint_is_not_created_without_a_secrets_key(staff: User, settings: Any) -> None:
    """With no ENGAGE_SECRETS_KEYS, an endpoint cannot hold a secret, so none is created."""
    settings.ENGAGE_SECRETS_KEYS = ()
    with pytest.raises(ValidationError):
        _endpoint(staff)
    assert not WebhookEndpoint.objects.exists()


@pytest.mark.django_db
def test_unknown_event_types_are_refused(staff: User) -> None:
    """Only the listed event types can be subscribed to."""
    with pytest.raises(ValidationError):
        _endpoint(staff, events=["registration.updated"])
    with pytest.raises(ValidationError):
        _endpoint(staff, events=[])


@pytest.mark.django_db
def test_emit_queues_one_delivery_per_active_subscribed_endpoint(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    """Unsubscribed and inactive endpoints get nothing. Each delivery carries a minimal body."""
    subscribed, _ = _endpoint(staff)
    other, _ = _endpoint(staff, events=[WebhookEventType.EVENT_UPDATED])
    paused, _ = _endpoint(staff)
    set_webhook_active(staff, paused, active=False)
    second, _ = _endpoint(staff)

    with django_capture_on_commit_callbacks(execute=True):
        emit_webhook_event(
            WebhookEventType.EVENT_PUBLISHED,
            object_id="event-1",
            data={"id": "event-1", "title": "Open day"},
        )

    jobs = list(Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).order_by("created_at"))
    assert sorted(job.payload["endpoint_id"] for job in jobs) == sorted(
        [str(subscribed.pk), str(second.pk)]
    )
    assert str(other.pk) not in {job.payload["endpoint_id"] for job in jobs}
    body = json.loads(jobs[0].payload["body"])
    assert set(body) == {"id", "type", "created_at", "data"}
    assert body["type"] == "event.published"
    assert body["data"] == {"id": "event-1", "title": "Open day"}
    by_endpoint = {job.payload["endpoint_id"]: job for job in jobs}
    assert by_endpoint[str(subscribed.pk)].dedupe_key.startswith(
        f"webhook:{subscribed.pk}:event.published:event-1:"
    )


@pytest.mark.django_db
def test_rolled_back_transition_queues_no_delivery(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    """A transition that rolls back announces nothing."""
    _endpoint(staff)

    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError), transaction.atomic():
            emit_webhook_event(
                WebhookEventType.EVENT_PUBLISHED, object_id="event-2", data={"id": "event-2"}
            )
            raise RuntimeError("rollback")

    assert not Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).exists()


@pytest.mark.django_db
def test_delivery_is_signed_over_the_exact_body(
    staff: User, monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    """The request carries the event, delivery and signature headers, and the signature matches."""
    endpoint, secret = _endpoint(staff)
    calls = _capture_guarded(monkeypatch)
    with django_capture_on_commit_callbacks(execute=True):
        emit_webhook_event(
            WebhookEventType.EVENT_PUBLISHED, object_id="event-3", data={"id": "event-3"}
        )
    job = Job.objects.get(kind=WEBHOOK_DELIVER_JOB)

    process_next_job("webhook-test")

    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "POST"
    assert call["url"] == PUBLIC_URL
    assert call["body"] == job.payload["body"].encode("utf-8")
    headers = call["headers"]
    assert headers["Engage-Event"] == "event.published"
    assert headers["Engage-Delivery"] == job.payload["delivery_id"]
    assert SIGNATURE_PATTERN.match(headers["Engage-Signature"])
    timestamp = int(headers["Engage-Signature"].split(",")[0].removeprefix("t="))
    assert headers["Engage-Signature"].split("v1=")[1] == sign_webhook_body(
        secret, call["body"], timestamp
    )
    assert call["timeout"] == (10.0, 10.0)
    assert call["total_deadline"] == 10.0
    assert str(endpoint.pk) == job.payload["endpoint_id"]


@pytest.mark.django_db
def test_success_resets_the_failure_count(
    staff: User, monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    """A 2xx answer clears the consecutive-failure count."""
    endpoint, _ = _endpoint(staff)
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(failure_count=4)
    _capture_guarded(monkeypatch, status=202)
    with django_capture_on_commit_callbacks(execute=True):
        emit_webhook_event(WebhookEventType.EVENT_PUBLISHED, object_id="e4", data={"id": "e4"})

    job = process_next_job("webhook-test")

    assert job is not None
    assert job.status == Job.Status.SUCCEEDED
    assert WebhookEndpoint.objects.get(pk=endpoint.pk).failure_count == 0


@pytest.mark.django_db
def test_failed_delivery_retries_then_counts_one_failure(
    staff: User, monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    """A non-2xx answer requeues the job. Only its final failure is counted against the endpoint."""
    endpoint, _ = _endpoint(staff)
    calls = _capture_guarded(monkeypatch, status=500)
    with django_capture_on_commit_callbacks(execute=True):
        emit_webhook_event(WebhookEventType.EVENT_PUBLISHED, object_id="e5", data={"id": "e5"})
    job = Job.objects.get(kind=WEBHOOK_DELIVER_JOB)

    first = process_next_job("webhook-test", now=timezone.now())

    assert first is not None
    assert first.status == Job.Status.QUEUED
    assert first.attempts == 1
    assert first.last_error_code == "WebhookDeliveryError"
    assert WebhookEndpoint.objects.get(pk=endpoint.pk).failure_count == 0

    _drain(timezone.now() + timedelta(hours=1))

    job.refresh_from_db()
    assert job.status == Job.Status.FAILED
    assert job.attempts == job.max_attempts
    assert len(calls) == job.max_attempts
    endpoint.refresh_from_db()
    assert endpoint.failure_count == 1
    assert endpoint.active is True


@pytest.mark.django_db
def test_ten_consecutive_failed_deliveries_disable_the_endpoint_once(
    staff: User, monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    """Nine failed deliveries leave the endpoint active. The tenth disables it, and audits once."""
    endpoint, _ = _endpoint(staff)
    _capture_guarded(monkeypatch, status=503)
    start = timezone.now()

    for index in range(9):
        with django_capture_on_commit_callbacks(execute=True):
            emit_webhook_event(
                WebhookEventType.EVENT_PUBLISHED, object_id=f"f{index}", data={"id": index}
            )
    _drain(start, steps=200)
    endpoint.refresh_from_db()
    assert endpoint.failure_count == 9
    assert endpoint.active is True
    assert endpoint.disabled_at is None

    with django_capture_on_commit_callbacks(execute=True):
        emit_webhook_event(WebhookEventType.EVENT_PUBLISHED, object_id="f9", data={"id": 9})
    _drain(start + timedelta(days=1), steps=200)

    endpoint.refresh_from_db()
    assert endpoint.failure_count == 10
    assert endpoint.active is False
    assert endpoint.disabled_at is not None
    disabled = AuditEvent.objects.filter(action="webhook.disabled", object_id=str(endpoint.pk))
    assert disabled.count() == 1
    assert disabled.get().changes["reason"] == "consecutive_failures"


@pytest.mark.django_db
def test_a_success_between_failures_restarts_the_count(
    staff: User, monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    """Failures must be consecutive: a delivery that succeeds resets the streak."""
    endpoint, _ = _endpoint(staff)
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(failure_count=9)
    _capture_guarded(monkeypatch, status=204)
    with django_capture_on_commit_callbacks(execute=True):
        emit_webhook_event(WebhookEventType.EVENT_PUBLISHED, object_id="ok", data={"id": "ok"})
    process_next_job("webhook-test")

    endpoint.refresh_from_db()
    assert endpoint.failure_count == 0
    assert endpoint.active is True


@pytest.mark.django_db
def test_disabled_or_deleted_endpoint_gets_no_request(
    staff: User, monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    """A delivery queued before the endpoint was disabled is dropped without a request."""
    paused, _ = _endpoint(staff)
    removed, _ = _endpoint(staff)
    calls = _capture_guarded(monkeypatch)
    with django_capture_on_commit_callbacks(execute=True):
        emit_webhook_event(WebhookEventType.EVENT_PUBLISHED, object_id="late", data={"id": "late"})
    set_webhook_active(staff, paused, active=False)
    removed.delete()

    jobs = [process_next_job("webhook-test") for _ in range(2)]

    assert calls == []
    assert all(job is not None and job.status == Job.Status.SUCCEEDED for job in jobs)


@pytest.mark.django_db
def test_enabling_an_endpoint_clears_its_failure_state(staff: User) -> None:
    """Re-enabling a disabled endpoint starts it with a clean failure count."""
    endpoint, _ = _endpoint(staff)
    set_webhook_active(staff, endpoint, active=False)
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(failure_count=10)
    endpoint.refresh_from_db()

    set_webhook_active(staff, endpoint, active=True)

    endpoint.refresh_from_db()
    assert endpoint.active is True
    assert endpoint.disabled_at is None
    assert endpoint.failure_count == 0


def test_signature_helper_is_hmac_sha256_over_timestamp_and_body() -> None:
    """The signature is HMAC-SHA256 of ``<t>.<body>`` keyed by the secret, in hex."""
    expected = hmac.new(b"s3cret", b'1700000000.{"a":1}', hashlib.sha256).hexdigest()
    assert sign_webhook_body("s3cret", b'{"a":1}', 1700000000) == expected


README_PATH = Path(__file__).resolve().parents[2] / "README.md"


def _readme_section() -> str:
    """Return the README section that documents API tokens and webhooks.

    Returns:
        The Markdown of that section.
    """
    text = README_PATH.read_text(encoding="utf-8")
    start = text.index("## API tokens and webhooks")
    return text[start : text.index("## Operations & Maintenance Runbook", start)]


def _readme_verifier() -> Callable[[str, str, bytes], bool]:
    """Load ``verify_engage_signature`` exactly as the README gives it.

    Returns:
        The verification function from the README's Python block.
    """
    block = re.search(r"```python\n(.*?)```", _readme_section(), re.DOTALL)
    assert block is not None
    namespace: dict[str, Any] = {}
    exec(compile(block.group(1), str(README_PATH), "exec"), namespace)  # noqa: S102
    verifier: Callable[[str, str, bytes], bool] = namespace["verify_engage_signature"]
    return verifier


@pytest.mark.django_db
def test_readme_snippet_verifies_a_real_delivery_and_rejects_forgeries(
    staff: User,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """The README's verifier accepts the signed delivery, and refuses tampering and stale stamps."""
    verify = _readme_verifier()
    _, secret = _endpoint(staff)
    calls = _capture_guarded(monkeypatch)
    with django_capture_on_commit_callbacks(execute=True):
        emit_webhook_event(
            WebhookEventType.EVENT_PUBLISHED, object_id="sig-1", data={"id": "sig-1"}
        )
    process_next_job("webhook-test")
    body = calls[0]["body"]
    header = calls[0]["headers"]["Engage-Signature"]

    assert verify(secret, header, body) is True
    assert verify(secret, header, body + b" ") is False
    assert verify("another-secret", header, body) is False
    assert verify(secret, header.replace("v1=", "v1=00"), body) is False
    assert verify(secret, "garbage", body) is False
    assert verify(secret, "", body) is False

    stale = int(time.time()) - 3600
    stale_header = f"t={stale},v1={sign_webhook_body(secret, body, stale)}"
    assert verify(secret, stale_header, body) is False


@pytest.mark.django_db
def test_a_failing_endpoint_query_after_commit_does_not_break_the_request(
    staff: User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """Queuing deliveries runs after the commit, so a database error must not reach the request.

    The change has already been saved. The failure is logged and the caller carries on.
    """
    _endpoint(staff, events=[WebhookEventType.EVENT_PUBLISHED])

    def broken_query(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(WebhookEndpoint.objects, "filter", broken_query)
    with caplog.at_level("WARNING", logger="engage.integrations.services"):
        with django_capture_on_commit_callbacks(execute=True):
            emit_webhook_event(
                WebhookEventType.EVENT_PUBLISHED, object_id="after-commit", data={"id": "x"}
            )

    assert "not queued" in caplog.text


def test_readme_tells_receivers_to_deduplicate_on_the_signed_body_id() -> None:
    """The Engage-Delivery header is not signed, so duplicates are told apart by the body's id."""
    section = _readme_section()
    header_line = next(line for line in section.splitlines() if "`Engage-Delivery`" in line)

    assert "not signed" in header_line
    assert "deduplicate on the `id` in the signed body" in section


def test_readme_documents_every_event_type() -> None:
    """Each subscribable event type appears by name in the README section."""
    section = _readme_section()

    for event_type in WebhookEventType.values:
        assert f"`{event_type}`" in section


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["missing", "wrong"])
def test_a_secret_the_store_cannot_open_is_retried_and_never_counts_toward_disabling(
    staff: User,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Callable[..., Any],
    mode: str,
) -> None:
    """A missing or wrong ENGAGE_SECRETS_KEYS is an operator problem, not a receiver's failure.

    Ten deliveries that cannot be signed leave the endpoint active, with no failure counted and no
    request sent to the receiver.
    """
    endpoint, _ = _endpoint(staff, events=[WebhookEventType.EVENT_PUBLISHED])
    calls = _capture_guarded(monkeypatch)
    club = create_organization(staff, slug=f"key-{mode}-club", name="Key Club")
    start = timezone.now() + timedelta(days=2)
    for index in range(10):
        event = create_event(
            staff,
            club,
            title=f"Talk {index}",
            starts_at=start + timedelta(hours=index),
            ends_at=start + timedelta(hours=index, minutes=30),
        )
        with django_capture_on_commit_callbacks(execute=True):
            publish_event(staff, event)
    assert Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).count() == 10

    settings.ENGAGE_SECRETS_KEYS = () if mode == "missing" else (secret_store.generate_key(),)
    _drain(timezone.now() + timedelta(days=1))

    endpoint.refresh_from_db()
    assert endpoint.active is True
    assert endpoint.failure_count == 0
    assert calls == []
    codes = set(
        Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).values_list("last_error_code", flat=True)
    )
    assert codes == {"WebhookSecretUnavailableError"}

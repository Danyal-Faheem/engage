"""Django admin for API tokens and webhook endpoints: one-time secrets, validation and audit."""

from __future__ import annotations

import hashlib
import re
from typing import Any

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.messages import get_messages
from django.contrib.messages.storage.cookie import CookieStorage
from django.test import Client
from django.urls import reverse

from engage import secret_store
from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.integrations.models import ApiToken, WebhookEndpoint
from engage.integrations.services import find_api_token

TOKEN_PATTERN = re.compile(r"eng_[A-Za-z0-9_-]{43}")
# A signing secret is token_urlsafe(32): 43 URL-safe characters, shown in the input value.
SECRET_PATTERN = re.compile(r'value="([A-Za-z0-9_-]{43})"')


@pytest.fixture
def admin_client(db: None) -> Client:
    """Return a client logged in as a superuser.

    Returns:
        A test client with an admin session.
    """
    user: User = User.objects.create_superuser(email="admin-int@example.edu", password="x" * 12)
    client = Client()
    client.force_login(user)
    return client


def _queued_text(response: Any) -> str:
    """Return the text of every message the response carries, queued or in the messages cookie.

    Args:
        response: The HTTP response.

    Returns:
        The message text, joined, or an empty string when there are no messages.
    """
    texts = [str(message) for message in get_messages(response.wsgi_request)]
    cookie = response.cookies.get("messages")
    if cookie is not None:
        texts.append(str(CookieStorage(response.wsgi_request)._decode(cookie.value)))
    return " ".join(texts)


def _assert_one_time_page(response: Any) -> None:
    """Check that a one-time secret page is uncacheable and sends no Referer.

    Args:
        response: The response that shows a secret.
    """
    assert response.status_code == 200
    assert response["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response["Cache-Control"]


@pytest.mark.django_db
def test_admin_issues_a_token_and_shows_the_plaintext_once(admin_client: Client) -> None:
    """The plaintext appears once, on an uncacheable page. It never enters the messages."""
    add_url = reverse("admin:integrations_apitoken_add")
    assert admin_client.get(add_url).status_code == 200
    changelist_url = reverse("admin:integrations_apitoken_changelist")

    response = admin_client.post(
        add_url, {"name": "Dashboard", "scopes": ["read:events"], "expires_at": ""}
    )

    _assert_one_time_page(response)
    token = ApiToken.objects.get(name="Dashboard")
    shown = response.content.decode()
    raw_matches = TOKEN_PATTERN.findall(shown)
    assert len(raw_matches) == 1
    raw = raw_matches[0]
    assert shown.count(raw) == 1
    assert raw not in _queued_text(response)
    assert token.token_hash == hashlib.sha256(raw.encode("utf-8")).hexdigest()
    assert find_api_token(raw) == token
    assert token.created_by is not None and token.created_by.email == "admin-int@example.edu"
    assert raw not in str(LogEntry.objects.values_list("change_message", flat=True))
    assert AuditEvent.objects.filter(action="api_token.created").count() == 1

    later = admin_client.get(changelist_url).content.decode()
    assert "Dashboard" in later
    assert raw not in later


@pytest.mark.django_db
def test_admin_refuses_an_unknown_scope(admin_client: Client) -> None:
    """A write scope is not offered, so a POST that names one is refused without saving."""
    response = admin_client.post(
        reverse("admin:integrations_apitoken_add"),
        {"name": "Writer", "scopes": ["write:events"], "expires_at": ""},
    )

    assert response.status_code == 200
    assert not ApiToken.objects.exists()


@pytest.mark.django_db
def test_admin_revokes_selected_tokens(admin_client: Client) -> None:
    """The revoke action turns a token off, and records it once in the audit log."""
    from engage.integrations.services import issue_api_token

    staff = User.objects.get(email="admin-int@example.edu")
    token, raw = issue_api_token(staff, name="Retire me", scopes=["read:events"])

    admin_client.post(
        reverse("admin:integrations_apitoken_changelist"),
        {"action": "revoke_tokens", "_selected_action": [str(token.pk)]},
    )

    token.refresh_from_db()
    assert token.revoked_at is not None
    assert find_api_token(raw) is None
    assert (
        AuditEvent.objects.filter(action="api_token.revoked", object_id=str(token.pk)).count() == 1
    )


@pytest.mark.django_db
def test_admin_token_cannot_be_deleted(admin_client: Client) -> None:
    """Deletion is not offered for tokens, so their history stays."""
    from engage.integrations.services import issue_api_token

    staff = User.objects.get(email="admin-int@example.edu")
    token, _ = issue_api_token(staff, name="Keep", scopes=["read:events"])

    response = admin_client.get(reverse("admin:integrations_apitoken_delete", args=[token.pk]))

    assert response.status_code == 403


@pytest.mark.django_db
def test_admin_creates_a_webhook_endpoint_with_an_encrypted_secret_shown_once(
    admin_client: Client,
) -> None:
    """A new endpoint stores an encrypted secret, and the admin shows the plaintext once."""
    response = admin_client.post(
        reverse("admin:integrations_webhookendpoint_add"),
        {
            "name": "Campus sink",
            "url": "https://8.8.8.8/hook",
            "events": ["event.published"],
            "active": "on",
        },
    )

    _assert_one_time_page(response)
    endpoint = WebhookEndpoint.objects.get(name="Campus sink")
    shown = response.content.decode()
    (secret,) = SECRET_PATTERN.findall(shown)
    assert shown.count(secret) == 1
    assert secret_store.decrypt(endpoint.secret_encrypted) == secret
    assert secret not in _queued_text(response)
    assert endpoint.events == ["event.published"]
    assert AuditEvent.objects.filter(action="webhook.created", object_id=str(endpoint.pk)).exists()
    assert secret not in str(LogEntry.objects.values_list("change_message", flat=True))
    later = admin_client.get(reverse("admin:integrations_webhookendpoint_changelist"))
    assert secret not in later.content.decode()


@pytest.mark.django_db
def test_admin_refuses_a_private_webhook_url(admin_client: Client) -> None:
    """The outbound guard refuses a loopback URL on the form, and nothing is saved."""
    response = admin_client.post(
        reverse("admin:integrations_webhookendpoint_add"),
        {
            "name": "Local",
            "url": "https://127.0.0.1/hook",
            "events": ["event.published"],
            "active": "on",
        },
    )

    assert response.status_code == 200
    assert b"public address" in response.content
    assert not WebhookEndpoint.objects.exists()


@pytest.mark.django_db
def test_admin_disables_and_enables_endpoints_with_audit(admin_client: Client) -> None:
    """Disabling and enabling are actions that write one audit row each, and the URL stays fixed."""
    from engage.integrations.services import create_webhook_endpoint

    staff = User.objects.get(email="admin-int@example.edu")
    endpoint, _ = create_webhook_endpoint(
        staff, name="Toggle", url="https://8.8.8.8/hook", events=["event.published"]
    )
    changelist = reverse("admin:integrations_webhookendpoint_changelist")

    admin_client.post(
        changelist, {"action": "disable_endpoints", "_selected_action": [str(endpoint.pk)]}
    )
    endpoint.refresh_from_db()
    assert endpoint.active is False
    assert endpoint.disabled_at is not None
    assert (
        AuditEvent.objects.filter(action="webhook.disabled", object_id=str(endpoint.pk)).count()
        == 1
    )

    admin_client.post(
        changelist, {"action": "enable_endpoints", "_selected_action": [str(endpoint.pk)]}
    )
    endpoint.refresh_from_db()
    assert endpoint.active is True
    assert endpoint.disabled_at is None

    edit = admin_client.post(
        reverse("admin:integrations_webhookendpoint_change", args=[endpoint.pk]),
        {"name": "Renamed", "events": ["event.published", "event.cancelled"]},
    )
    assert edit.status_code == 302
    endpoint.refresh_from_db()
    assert endpoint.name == "Renamed"
    assert endpoint.url == "https://8.8.8.8/hook"


@pytest.mark.django_db
def test_admin_pages_need_staff_rights(db: None) -> None:
    """An anonymous visitor is sent to the login page, not shown the admin."""
    response = Client().get(reverse("admin:integrations_apitoken_changelist"))

    assert response.status_code == 302
    assert "login" in response["Location"]

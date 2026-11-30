"""Tests for SSO rate limits: failure-only budgets on callback and SAML ACS, and login initiate."""

from __future__ import annotations

import hashlib
import uuid
from unittest.mock import patch

import pytest
from django.conf import settings
from django.http import HttpResponse, HttpResponseRedirect
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse

from engage.identity.adapters.base import Profile
from engage.identity.adapters.openedx import OpenEdxOAuthAdapter
from engage.identity.models import LoginProvider, OAuthAttempt
from engage.identity.views import _with_failure_budget
from engage.project.ratelimit import rate_limit_exhausted


@pytest.fixture
def login_provider(db: None) -> LoginProvider:
    """Provide an enabled Open edX login provider.

    Returns:
        The saved LoginProvider.
    """
    return LoginProvider.objects.create(
        kind="openedx",
        name="Open edX Campus",
        base_url="https://lms.example.edu",
        client_id="engage-client-id",
        client_secret_env="TEST_SECRET_ENV",
        enabled=True,
    )


def _callback_url(provider: LoginProvider) -> str:
    """Return the OAuth callback URL for a provider.

    Args:
        provider: The login provider.

    Returns:
        Relative callback URL without a query string.
    """
    return reverse("identity:callback", kwargs={"provider_id": provider.id})


def _start_attempt(client: Client, provider: LoginProvider, state: str) -> str:
    """Start a login and pin the newest unconsumed attempt to a known state.

    Args:
        client: Test client to start the login with.
        provider: The login provider.
        state: Plain-text state value the callback will present.

    Returns:
        Callback URL carrying a valid code and the pinned state.
    """
    client.get(reverse("identity:login", kwargs={"provider_id": provider.id}))
    attempt = (
        OAuthAttempt.objects.filter(provider=provider, consumed_at__isnull=True)
        .order_by("-created_at")
        .first()
    )
    assert attempt is not None
    attempt.state_hash = hashlib.sha256(state.encode()).hexdigest()
    attempt.save(update_fields=["state_hash"])
    return f"{_callback_url(provider)}?code=auth-code&state={state}"


def _sign_in(client: Client, provider: LoginProvider, index: int) -> HttpResponse:
    """Complete one successful OAuth sign-in for a distinct learner.

    Args:
        client: Test client.
        provider: The login provider.
        index: Learner index, used to make identities and states unique.

    Returns:
        The callback response (a redirect on success).
    """
    url = _start_attempt(client, provider, f"state-{index}")
    profile = Profile(
        external_user_id=f"edx-{index}",
        username=f"learner{index}",
        email=f"learner{index}@example.edu",
        name=f"Learner {index}",
    )
    with patch.object(OpenEdxOAuthAdapter, "exchange", return_value=profile):
        return client.get(url)


def _failed_callback(client: Client, provider: LoginProvider, **extra: str) -> HttpResponse:
    """Send a callback with an unknown state, which is a failed attempt.

    Args:
        client: Test client.
        provider: The login provider.
        **extra: Extra request metadata, such as ``REMOTE_ADDR``.

    Returns:
        The callback response.
    """
    url = f"{_callback_url(provider)}?code=x&state=unknown-{uuid.uuid4().hex}"
    return client.get(url, **extra)


@pytest.mark.django_db
def test_successful_callbacks_do_not_consume_the_failure_budget(
    client: Client, login_provider: LoginProvider
) -> None:
    """Four sign-ins against a 2/min budget all succeed; the budget still fits two failures."""
    with override_settings(ENGAGE_THROTTLE_AUTH_CALLBACK="2/min"):
        for index in range(4):
            client.logout()
            assert _sign_in(client, login_provider, index).status_code == 302

        assert _failed_callback(client, login_provider).status_code == 400
        assert _failed_callback(client, login_provider).status_code == 400
        refused = _failed_callback(client, login_provider)

    assert refused.status_code == 429
    assert int(refused["Retry-After"]) >= 1


@pytest.mark.django_db
def test_failed_callbacks_spend_the_budget_and_are_refused_next(
    client: Client, login_provider: LoginProvider
) -> None:
    """A single failed callback exhausts a 1/min budget and the next callback is refused."""
    with override_settings(ENGAGE_THROTTLE_AUTH_CALLBACK="1/min"):
        assert _failed_callback(client, login_provider).status_code == 400
        assert _failed_callback(client, login_provider).status_code == 429


@pytest.mark.django_db
def test_failures_from_one_ipv6_slash_64_share_the_callback_budget(
    client: Client, login_provider: LoginProvider
) -> None:
    """Two IPv6 addresses in one /64 share a budget; an address in another /64 does not."""
    with override_settings(ENGAGE_THROTTLE_AUTH_CALLBACK="1/min"):
        assert (
            _failed_callback(client, login_provider, REMOTE_ADDR="2001:db8:9:9::10").status_code
            == 400
        )
        assert (
            _failed_callback(
                client, login_provider, REMOTE_ADDR="2001:db8:9:9:ffff::20"
            ).status_code
            == 429
        )
        assert (
            _failed_callback(client, login_provider, REMOTE_ADDR="2001:db8:9:8::10").status_code
            == 400
        )


@pytest.mark.django_db
def test_server_errors_do_not_consume_the_saml_acs_budget(client: Client) -> None:
    """A misconfigured SAML provider answers 503 on every POST; those never spend the budget."""
    provider = LoginProvider.objects.create(kind="saml", name="Unconfigured SAML", enabled=True)
    url = reverse("identity:saml_acs", kwargs={"provider_id": provider.id})
    with override_settings(ENGAGE_THROTTLE_SAML_ACS="1/min"):
        for _ in range(3):
            assert client.post(url).status_code == 503


@pytest.mark.django_db
def test_unhandled_exception_counts_as_a_failure(
    client: Client, login_provider: LoginProvider
) -> None:
    """An exception raised while completing a callback spends the failure budget."""
    url = _start_attempt(client, login_provider, "state-boom")
    with override_settings(ENGAGE_THROTTLE_AUTH_CALLBACK="1/min"):
        with (
            patch.object(
                OpenEdxOAuthAdapter, "exchange", side_effect=RuntimeError("upstream exploded")
            ),
            pytest.raises(RuntimeError),
        ):
            client.get(url)
        refused = client.get(url)
    assert refused.status_code == 429


def test_redirects_do_not_consume_the_failure_budget() -> None:
    """A handler that returns a redirect (a completed sign-in) leaves the budget untouched."""
    request = RequestFactory().get("/", REMOTE_ADDR="198.51.100.77")
    with override_settings(ENGAGE_THROTTLE_SAML_ACS="1/min"):
        for _ in range(3):
            response = _with_failure_budget(
                request,
                scope="unit_redirect",
                setting_name="ENGAGE_THROTTLE_SAML_ACS",
                default_rate="1/min",
                handler=lambda: HttpResponseRedirect("/next/"),
            )
            assert response.status_code == 302
    assert rate_limit_exhausted("unit_redirect", "198.51.100.77", "1/min") == (False, 0)


def test_sso_throttle_defaults() -> None:
    """Login initiate allows 300/min per client; callback and SAML ACS allow 60 failures/min."""
    assert settings.ENGAGE_THROTTLE_AUTH_LOGIN == "300/min"
    assert settings.ENGAGE_THROTTLE_AUTH_CALLBACK == "60/min"
    assert settings.ENGAGE_THROTTLE_SAML_ACS == "60/min"

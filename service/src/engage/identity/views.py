"""HTTP views for OAuth2 provider listing, login initiation, callback, and logout."""

from __future__ import annotations

import hashlib
import logging
import uuid

from django.conf import settings
from django.contrib.auth import logout as auth_logout
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.clickjacking import xframe_options_deny
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods

from engage.identity.adapters import get_adapter
from engage.identity.adapters.base import OAuthExchangeError
from engage.identity.flows import (
    complete_provider_login,
    initiate_provider_login,
    render_identity_error,
)
from engage.identity.models import LoginProvider, OAuthAttempt
from engage.lti.models import LaunchGrant

logger = logging.getLogger(__name__)


@require_GET
@xframe_options_deny
def providers_list_view(request: HttpRequest) -> JsonResponse:
    """Return JSON list of enabled external login providers for the SPA login screen.

    Args:
        request: Incoming HTTP GET request.

    Returns:
        JsonResponse containing list of enabled providers.
    """
    providers = LoginProvider.objects.filter(enabled=True).values("id", "name", "kind")
    payload = [
        {
            "id": str(p["id"]),
            "name": p["name"],
            "kind": p["kind"],
        }
        for p in providers
    ]
    return JsonResponse(payload, safe=False)


@require_GET
@xframe_options_deny
def login_initiate_view(request: HttpRequest, provider_id: uuid.UUID) -> HttpResponse:
    """Initialize OAuth2/OIDC authorization flow and redirect to the provider.

    Args:
        request: Incoming HTTP GET request with optional ?next=/path.
        provider_id: UUID primary key of the LoginProvider.

    Returns:
        HTTP 302 redirect to the external provider authorization endpoint.
    """
    provider = LoginProvider.objects.filter(id=provider_id, enabled=True).first()
    if not provider:
        return render_identity_error(
            request,
            code="provider_disabled",
            detail="The requested authentication provider is not available.",
            status_code=404,
            title="Provider Not Available",
        )

    return initiate_provider_login(
        request,
        provider,
        next_path=request.GET.get("next", "/"),
        adapter_factory=get_adapter,
    )


@require_GET
@xframe_options_deny
def callback_view(request: HttpRequest, provider_id: uuid.UUID) -> HttpResponse:
    """Handle OAuth2/OIDC authorization code callback, verify state, and establish session.

    Args:
        request: Incoming HTTP GET callback with code and state parameters.
        provider_id: UUID primary key of the LoginProvider.

    Returns:
        HTTP redirect to next_path on success, or rendered error response.
    """
    provider = LoginProvider.objects.filter(id=provider_id, enabled=True).first()
    if not provider:
        return render_identity_error(
            request,
            code="provider_disabled",
            detail="The requested authentication provider is not available.",
            status_code=404,
            title="Provider Not Available",
        )

    if provider.kind == "saml":
        return render_identity_error(
            request,
            code="provider_not_implemented",
            detail="SAML 2.0 authentication support is pending Milestone 10.2.",
            status_code=501,
            title="SAML Sign-In Unavailable",
        )

    if request.GET.get("error"):
        error_type = request.GET.get("error", "unknown")
        error_msg = request.GET.get("error_description") or error_type
        logger.warning("Provider returned authorization error (%s): %s", error_type, error_msg)
        return render_identity_error(
            request,
            code="provider_error",
            detail="The identity provider refused or cancelled authentication. Please try again.",
            status_code=400,
            title="Authentication Refused by Provider",
        )

    state = request.GET.get("state", "").strip()
    code = request.GET.get("code", "").strip()
    if not state or not code:
        return render_identity_error(
            request,
            code="state_invalid",
            detail="Missing required authorization parameters.",
            status_code=400,
        )

    state_hash = hashlib.sha256(state.encode()).hexdigest()
    current_session_key = request.session.session_key
    if not current_session_key:
        return render_identity_error(
            request,
            code="state_invalid",
            detail="Your sign-in session expired or was already completed. Please try again.",
            status_code=400,
        )
    current_binding = hashlib.sha256(current_session_key.encode()).hexdigest()

    with transaction.atomic():
        attempt = (
            OAuthAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "pending_launch",
                "pending_launch__registration",
                "pending_launch__context",
            )
            .filter(state_hash=state_hash, provider_id=provider.id)
            .first()
        )

        if not attempt or not attempt.is_valid:
            logger.warning(
                "Rejected invalid or expired OAuth attempt: state_hash=%s", state_hash[:16]
            )
            return render_identity_error(
                request,
                code="state_invalid",
                detail="Your sign-in session expired or was already completed. Please try again.",
                status_code=400,
            )

        if not constant_time_compare(attempt.session_binding, current_binding):
            logger.warning("OAuth attempt session binding mismatch for provider=%s", provider.id)
            return render_identity_error(
                request,
                code="state_invalid",
                detail="Security check failed: session binding mismatch. Please try again.",
                status_code=400,
            )

        if attempt.pending_launch:
            if attempt.pending_launch.registration.login_provider_id != provider.pk:
                logger.warning(
                    "OAuth attempt pending launch provider mismatch: %s",
                    attempt.pending_launch_id,
                )
                return render_identity_error(
                    request,
                    code="state_invalid",
                    detail="The associated launch session does not match this provider.",
                    status_code=400,
                )
            if attempt.pending_launch.expires_at <= timezone.now():
                logger.warning(
                    "OAuth attempt linked to expired PendingLaunch: %s",
                    attempt.pending_launch_id,
                )
                return render_identity_error(
                    request,
                    code="state_invalid",
                    detail=(
                        "The associated launch session has expired. Please initiate sign-in again."
                    ),
                    status_code=400,
                )

        attempt.consumed_at = timezone.now()
        attempt.save(update_fields=["consumed_at"])

    redirect_uri = request.build_absolute_uri(
        reverse("identity:callback", kwargs={"provider_id": provider.id})
    )
    adapter = get_adapter(provider)
    try:
        if attempt.nonce:
            profile = adapter.exchange(
                code,
                attempt.code_verifier,
                redirect_uri,
                expected_nonce=attempt.nonce,
            )
        else:
            profile = adapter.exchange(code, attempt.code_verifier, redirect_uri)
    except OAuthExchangeError as exc:
        logger.warning("OAuth exchange error for provider=%s: %s", provider.id, exc)
        return render_identity_error(
            request,
            code="provider_error",
            detail="Failed to exchange authorization credentials with the provider.",
            status_code=400,
        )

    return complete_provider_login(
        request,
        provider,
        profile,
        next_path=attempt.next_path,
        pending_launch=attempt.pending_launch,
    )


@require_http_methods(["POST"])
@csrf_protect
@xframe_options_deny
def logout_view(request: HttpRequest) -> HttpResponse:
    """Log out current user, revoke active session LaunchGrants, and clear session.

    Args:
        request: Incoming HTTP POST request.

    Returns:
        JSON response or 204/redirect response.
    """
    if request.session.session_key:
        session_key_digest = hashlib.sha256(request.session.session_key.encode()).hexdigest()
        LaunchGrant.objects.filter(
            session_key=session_key_digest,
            revoked_at__isnull=True,
        ).update(revoked_at=timezone.now())

    auth_logout(request)

    if "application/json" in request.headers.get("Accept", "").lower():
        return JsonResponse({"detail": "Successfully logged out."}, status=200)

    redirect_url = getattr(settings, "LOGOUT_REDIRECT_URL", "/")
    return redirect(redirect_url)

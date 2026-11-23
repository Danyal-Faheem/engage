"""HTTP views for OAuth2 provider listing, login initiation, callback, and logout."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.clickjacking import xframe_options_deny
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods

from engage.connectors.services import note_launch
from engage.identity.adapters import get_adapter
from engage.identity.adapters.base import OAuthExchangeError
from engage.identity.models import LoginProvider, OAuthAttempt
from engage.identity.services import (
    IdentityConflictError,
    InactiveUserError,
    attach_lti_identity,
    resolve_provider_user,
)
from engage.lti.models import LaunchGrant
from engage.lti.services import issue_launch_grant

logger = logging.getLogger(__name__)


def _render_error(
    request: HttpRequest,
    code: str,
    detail: str,
    *,
    status_code: int = 400,
    title: str = "Sign-In Could Not Complete",
) -> HttpResponse:
    """Render consistent HTML or JSON error responses based on Accept header.

    Args:
        request: Incoming HTTP request.
        code: Stable machine-readable error code.
        detail: Human-readable error description.
        status_code: HTTP status code to return.
        title: User-facing title for the error page.

    Returns:
        HttpResponse with appropriate Content-Type and X-Frame-Options.
    """
    if "application/json" in request.headers.get("Accept", "").lower():
        return JsonResponse({"error": code, "detail": detail}, status=status_code)

    response = render(
        request,
        "identity/error.html",
        {
            "code": code,
            "detail": detail,
            "title": title,
            "retry_url": "/login",
        },
        status=status_code,
    )
    response["X-Frame-Options"] = "DENY"
    return response


def _is_safe_same_origin_path(path: str) -> bool:
    """Verify that a path is a safe same-origin path without scheme or authority.

    Args:
        path: Path string to inspect.

    Returns:
        True if safe same-origin relative path, False otherwise.
    """
    if not path or not path.startswith("/") or path.startswith(("//", "/\\")):
        return False
    if "\\" in path:
        return False
    return url_has_allowed_host_and_scheme(
        url=path,
        allowed_hosts=None,
        require_https=False,
    )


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
    """Initialize PKCE OAuth2 authorization flow and redirect to the provider.

    Args:
        request: Incoming HTTP GET request with optional ?next=/path.
        provider_id: UUID primary key of the LoginProvider.

    Returns:
        HTTP 302 redirect to the external provider authorization endpoint.
    """
    provider = LoginProvider.objects.filter(id=provider_id, enabled=True).first()
    if not provider:
        return _render_error(
            request,
            code="provider_disabled",
            detail="The requested authentication provider is not available.",
            status_code=404,
            title="Provider Not Available",
        )

    next_path = request.GET.get("next", "/")
    if not _is_safe_same_origin_path(next_path):
        next_path = "/"

    # Ensure a session exists and is marked modified so SessionMiddleware sets cookie
    if not request.session.session_key:
        request.session.save()
    request.session["_auth_init"] = timezone.now().isoformat()
    request.session.modified = True
    session_key = request.session.session_key
    if not session_key:
        return _render_error(
            request,
            code="server_error",
            detail="Session could not be initialized.",
            status_code=500,
        )
    session_binding = hashlib.sha256(session_key.encode()).hexdigest()

    adapter = get_adapter(provider)
    code_verifier = secrets.token_urlsafe(64)[:128] if adapter.uses_pkce else ""
    if code_verifier:
        verifier_digest = hashlib.sha256(code_verifier.encode()).digest()
        code_challenge = base64.urlsafe_b64encode(verifier_digest).decode().rstrip("=")
    else:
        code_challenge = ""

    # Generate cryptographic state
    state = secrets.token_hex(32)
    state_hash = hashlib.sha256(state.encode()).hexdigest()

    OAuthAttempt.objects.create(
        provider=provider,
        state_hash=state_hash,
        code_verifier=code_verifier,
        session_binding=session_binding,
        next_path=next_path,
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    redirect_uri = request.build_absolute_uri(
        reverse("identity:callback", kwargs={"provider_id": provider.id})
    )
    auth_url = adapter.authorize_url(state, code_challenge, redirect_uri)

    response = redirect(auth_url)
    response["X-Frame-Options"] = "DENY"
    return response


@require_GET
@xframe_options_deny
def callback_view(request: HttpRequest, provider_id: uuid.UUID) -> HttpResponse:
    """Handle OAuth2 authorization code callback, verify state, and establish session.

    Args:
        request: Incoming HTTP GET callback with code and state parameters.
        provider_id: UUID primary key of the LoginProvider.

    Returns:
        HTTP redirect to next_path on success, or rendered error response.
    """
    provider = LoginProvider.objects.filter(id=provider_id, enabled=True).first()
    if not provider:
        return _render_error(
            request,
            code="provider_disabled",
            detail="The requested authentication provider is not available.",
            status_code=404,
            title="Provider Not Available",
        )

    if request.GET.get("error"):
        error_type = request.GET.get("error", "unknown")
        error_msg = request.GET.get("error_description") or error_type
        logger.warning("Provider returned authorization error (%s): %s", error_type, error_msg)
        return _render_error(
            request,
            code="provider_error",
            detail="The identity provider refused or cancelled authentication. Please try again.",
            status_code=400,
            title="Authentication Refused by Provider",
        )

    state = request.GET.get("state", "").strip()
    code = request.GET.get("code", "").strip()
    if not state or not code:
        return _render_error(
            request,
            code="state_invalid",
            detail="Missing required authorization parameters.",
            status_code=400,
        )

    state_hash = hashlib.sha256(state.encode()).hexdigest()
    current_session_key = request.session.session_key
    if not current_session_key:
        return _render_error(
            request,
            code="state_invalid",
            detail="Your sign-in session expired or was already completed. Please try again.",
            status_code=400,
        )
    current_binding = hashlib.sha256(current_session_key.encode()).hexdigest()

    with transaction.atomic():
        attempt = (
            OAuthAttempt.objects.select_for_update(of=("self",))
            .select_related("pending_launch", "pending_launch__registration")
            .filter(state_hash=state_hash, provider_id=provider.id)
            .first()
        )

        if not attempt or not attempt.is_valid:
            logger.warning(
                "Rejected invalid or expired OAuth attempt: state_hash=%s", state_hash[:16]
            )
            return _render_error(
                request,
                code="state_invalid",
                detail="Your sign-in session expired or was already completed. Please try again.",
                status_code=400,
            )

        if not constant_time_compare(attempt.session_binding, current_binding):
            logger.warning("OAuth attempt session binding mismatch for provider=%s", provider.id)
            return _render_error(
                request,
                code="state_invalid",
                detail="Security check failed: session binding mismatch. Please try again.",
                status_code=400,
            )

        if attempt.pending_launch and (attempt.pending_launch.expires_at <= timezone.now()):
            logger.warning(
                "OAuth attempt linked to expired PendingLaunch: %s",
                attempt.pending_launch_id,
            )
            return _render_error(
                request,
                code="state_invalid",
                detail="The associated launch session has expired. Please initiate sign-in again.",
                status_code=400,
            )

        attempt.consumed_at = timezone.now()
        attempt.save(update_fields=["consumed_at"])

    # Perform code exchange
    redirect_uri = request.build_absolute_uri(
        reverse("identity:callback", kwargs={"provider_id": provider.id})
    )
    adapter = get_adapter(provider)
    try:
        profile = adapter.exchange(code, attempt.code_verifier, redirect_uri)
    except OAuthExchangeError as exc:
        logger.warning("OAuth exchange error for provider=%s: %s", provider.id, exc)
        return _render_error(
            request,
            code="provider_error",
            detail="Failed to exchange authorization credentials with the provider.",
            status_code=400,
        )

    # A Moodle launch subject and the local_oauth2 subject are the same Moodle user id. If they
    # differ, the person signing in is not the person who launched, so refuse before any account
    # is created or linked.
    if (
        attempt.pending_launch
        and provider.kind == "moodle"
        and profile.external_user_id != attempt.pending_launch.subject
    ):
        logger.warning("Moodle OAuth subject differs from the launch subject for %s", provider.id)
        return _render_error(
            request,
            code="identity_conflict",
            detail="The account you signed in with does not match the LMS user who launched.",
            status_code=409,
            title="Account Linking Conflict",
        )

    # Resolve user account
    try:
        user = resolve_provider_user(provider, profile)
    except InactiveUserError:
        return _render_error(
            request,
            code="user_inactive",
            detail="Your user account has been deactivated. Please contact an administrator.",
            status_code=403,
            title="Account Inactive",
        )

    # Attach pending LTI launch if linked to this attempt
    if attempt.pending_launch:
        if attempt.pending_launch.expires_at <= timezone.now():
            return _render_error(
                request,
                code="state_invalid",
                detail="The associated launch session has expired. Please initiate sign-in again.",
                status_code=400,
            )
        try:
            user = attach_lti_identity(attempt.pending_launch, user)
            attempt.pending_launch.consumed_at = timezone.now()
            attempt.pending_launch.save(update_fields=["consumed_at"])
            issue_launch_grant(request, attempt.pending_launch, user)
        except IdentityConflictError as exc:
            return _render_error(
                request,
                code="identity_conflict",
                detail=str(exc),
                status_code=409,
                title="Account Linking Conflict",
            )

        if attempt.pending_launch.context:
            note_launch(attempt.pending_launch.context, user=user)

        if (
            attempt.pending_launch.message_type == "LtiDeepLinkingRequest"
            or attempt.pending_launch.engage_target
        ):
            from engage.lti.services import resolve_post_launch_destination

            target_url = resolve_post_launch_destination(attempt.pending_launch, user)
        else:
            default_target = (
                f"/c/{attempt.pending_launch.context.id}/"
                if attempt.pending_launch.context
                else attempt.next_path
            )
            target_url = default_target

        if not _is_safe_same_origin_path(target_url):
            target_url = "/"

        response = redirect(target_url)
        response["X-Frame-Options"] = "DENY"
        return response

    # Establish session
    auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session.cycle_key()

    target_url = attempt.next_path if _is_safe_same_origin_path(attempt.next_path) else "/"
    response = redirect(target_url)
    response["X-Frame-Options"] = "DENY"
    return response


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

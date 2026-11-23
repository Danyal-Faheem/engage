"""Shared login initiation and completion seams for OAuth/OIDC and LTI flows."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
from collections.abc import Callable
from datetime import timedelta

from django.contrib.auth import login as auth_login
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from engage.connectors.services import note_launch
from engage.identity.adapters import get_adapter
from engage.identity.adapters.base import OAuthAdapter, OAuthExchangeError, Profile
from engage.identity.models import LoginProvider, OAuthAttempt
from engage.identity.services import (
    IdentityConflictError,
    InactiveUserError,
    attach_lti_identity,
    resolve_provider_user,
)
from engage.lti.models import PendingLaunch
from engage.lti.services import issue_launch_grant, resolve_post_launch_destination

logger = logging.getLogger(__name__)


def is_safe_same_origin_path(path: str) -> bool:
    """Verify that a path is a safe same-origin path without scheme or authority.

    Args:
        path: Path string to inspect.

    Returns:
        True if safe same-origin relative path within storage limits, False otherwise.
    """
    if (
        not path
        or len(path) > 512
        or not path.startswith("/")
        or path.startswith(("//", "/\\"))
        or "\\" in path
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path)
    ):
        return False
    return url_has_allowed_host_and_scheme(
        url=path,
        allowed_hosts=None,
        require_https=False,
    )


def render_identity_error(
    request: HttpRequest,
    code: str,
    detail: str,
    *,
    status_code: int = 400,
    title: str = "Sign-In Could Not Complete",
) -> HttpResponse:
    """Render consistent HTML or JSON error responses based on the Accept header.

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
        response: HttpResponse = JsonResponse({"error": code, "detail": detail}, status=status_code)
        response["X-Frame-Options"] = "DENY"
        return response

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


def _strip_control_chars(value: str) -> str:
    """Remove ASCII control characters that PostgreSQL rejects or headers cannot carry."""
    return "".join(ch for ch in value if ord(ch) >= 0x20 and ord(ch) != 0x7F)


def _sanitize_profile(profile: Profile) -> Profile | None:
    """Validate immutable external ID and normalize email/display_name before DB writes."""
    ext_id = profile.external_user_id
    if (
        not isinstance(ext_id, str)
        or not ext_id.strip()
        or len(ext_id) > 255
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in ext_id)
    ):
        return None

    email: str | None = None
    if isinstance(profile.email, str):
        candidate = profile.email.strip()
        if candidate and len(candidate) <= 254:
            try:
                validate_email(candidate)
                email = candidate
            except ValidationError:
                email = None

    username = _strip_control_chars(profile.username or "").strip()[:255]
    name = _strip_control_chars(profile.name or "").strip()[:255]
    return Profile(
        external_user_id=ext_id,
        username=username,
        email=email,
        name=name,
    )


def initiate_provider_login(
    request: HttpRequest,
    provider: LoginProvider,
    *,
    next_path: str = "/",
    pending_launch: PendingLaunch | None = None,
    adapter_factory: Callable[[LoginProvider], OAuthAdapter] = get_adapter,
) -> HttpResponse:
    """Initiate an authentication flow for an external LoginProvider.

    Args:
        request: Incoming HTTP request.
        provider: Enabled LoginProvider to authenticate with.
        next_path: Post-login redirect target (sanitized to same-origin path).
        pending_launch: Optional LTI PendingLaunch to bind after authentication.
        adapter_factory: Optional adapter factory override (for view-level test hooks).

    Returns:
        HTTP redirect to the external provider authorization endpoint, or error response.
    """
    if not provider.enabled:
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

    safe_next = next_path if is_safe_same_origin_path(next_path) else "/"

    if not request.session.session_key:
        request.session.save()
    request.session["_auth_init"] = timezone.now().isoformat()
    request.session.modified = True
    session_key = request.session.session_key
    if not session_key:
        return render_identity_error(
            request,
            code="server_error",
            detail="Session could not be initialized.",
            status_code=500,
        )
    session_binding = hashlib.sha256(session_key.encode()).hexdigest()

    adapter = adapter_factory(provider)
    code_verifier = secrets.token_urlsafe(64)[:128] if adapter.uses_pkce else ""
    if code_verifier:
        verifier_digest = hashlib.sha256(code_verifier.encode()).digest()
        code_challenge = base64.urlsafe_b64encode(verifier_digest).decode().rstrip("=")
    else:
        code_challenge = ""

    state = secrets.token_hex(32)
    state_hash = hashlib.sha256(state.encode()).hexdigest()
    nonce = secrets.token_urlsafe(32) if provider.kind == "oidc" else ""

    redirect_uri = request.build_absolute_uri(
        reverse("identity:callback", kwargs={"provider_id": provider.id})
    )
    try:
        auth_url = adapter.authorize_url(
            state,
            code_challenge,
            redirect_uri,
            nonce=nonce or None,
        )
    except OAuthExchangeError as exc:
        logger.warning("Failed to build authorize URL for provider=%s: %s", provider.id, exc)
        return render_identity_error(
            request,
            code="provider_error",
            detail="Unable to reach the identity provider to start sign-in.",
            status_code=400,
        )

    if pending_launch is not None:
        pending_launch.consumed_at = timezone.now()
        pending_launch.save(update_fields=["consumed_at"])

    OAuthAttempt.objects.create(
        provider=provider,
        state_hash=state_hash,
        code_verifier=code_verifier,
        nonce=nonce,
        session_binding=session_binding,
        pending_launch=pending_launch,
        next_path=safe_next,
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    if pending_launch is not None and pending_launch.context is not None:
        note_launch(pending_launch.context)

    response = redirect(auth_url)
    response["X-Frame-Options"] = "DENY"
    return response


def complete_provider_login(
    request: HttpRequest,
    provider: LoginProvider,
    profile: Profile,
    *,
    next_path: str = "/",
    pending_launch: PendingLaunch | None = None,
) -> HttpResponse:
    """Complete authentication after an external provider verifies the user.

    Args:
        request: Incoming HTTP request.
        provider: LoginProvider that verified the user.
        profile: Profile returned by the provider adapter.
        next_path: Fallback post-login redirect path when no LTI launch is attached.
        pending_launch: Optional PendingLaunch linked to the sign-in attempt.

    Returns:
        HTTP redirect to the target Engage path, or rendered error response.
    """
    sanitized_profile = _sanitize_profile(profile)
    if sanitized_profile is None:
        return render_identity_error(
            request,
            code="provider_error",
            detail="The identity provider returned an invalid user identifier.",
            status_code=400,
        )

    if pending_launch is not None:
        if pending_launch.registration.login_provider_id != provider.pk:
            return render_identity_error(
                request,
                code="state_invalid",
                detail="The associated launch session does not match this provider.",
                status_code=400,
            )
        if pending_launch.expires_at <= timezone.now():
            return render_identity_error(
                request,
                code="state_invalid",
                detail="The associated launch session has expired. Please initiate sign-in again.",
                status_code=400,
            )

    # A Moodle launch subject and the local_oauth2 subject are the same Moodle user id. If they
    # differ, the person signing in is not the person who launched, so refuse before any account
    # is created or linked.
    if (
        pending_launch is not None
        and provider.kind == "moodle"
        and sanitized_profile.external_user_id != pending_launch.subject
    ):
        logger.warning("Moodle OAuth subject differs from the launch subject for %s", provider.id)
        return render_identity_error(
            request,
            code="identity_conflict",
            detail="The account you signed in with does not match the LMS user who launched.",
            status_code=409,
            title="Account Linking Conflict",
        )

    try:
        user = resolve_provider_user(provider, sanitized_profile)
    except InactiveUserError:
        return render_identity_error(
            request,
            code="user_inactive",
            detail="Your user account has been deactivated. Please contact an administrator.",
            status_code=403,
            title="Account Inactive",
        )

    if pending_launch is not None:
        try:
            user = attach_lti_identity(pending_launch, user)
            pending_launch.consumed_at = timezone.now()
            pending_launch.save(update_fields=["consumed_at"])
            issue_launch_grant(request, pending_launch, user)
        except IdentityConflictError as exc:
            return render_identity_error(
                request,
                code="identity_conflict",
                detail=str(exc),
                status_code=409,
                title="Account Linking Conflict",
            )

        if pending_launch.context:
            note_launch(pending_launch.context, user=user)

        if pending_launch.message_type == "LtiDeepLinkingRequest" or pending_launch.engage_target:
            target_url = resolve_post_launch_destination(pending_launch, user)
        else:
            target_url = f"/c/{pending_launch.context.id}/" if pending_launch.context else next_path

        if not is_safe_same_origin_path(target_url):
            target_url = "/"

        response = redirect(target_url)
        response["X-Frame-Options"] = "DENY"
        return response

    auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session.cycle_key()

    target_url = next_path if is_safe_same_origin_path(next_path) else "/"
    response = redirect(target_url)
    response["X-Frame-Options"] = "DENY"
    return response

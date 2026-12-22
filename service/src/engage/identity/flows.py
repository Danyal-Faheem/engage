"""Shared login initiation and completion seams for OAuth/OIDC and LTI flows."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import login as auth_login
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import validate_email
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.http import url_has_allowed_host_and_scheme

from engage.accounts.models import User
from engage.connectors.services import note_launch
from engage.identity.adapters import get_adapter, verify_launch_subject
from engage.identity.adapters.base import OAuthAdapter, OAuthExchangeError, Profile
from engage.identity.models import LoginProvider, OAuthAttempt, SAMLAttempt, SAMLProviderConfig
from engage.identity.saml import SAMLConfigurationError, build_authn_request_redirect
from engage.identity.services import (
    IdentityConflictError,
    InactiveUserError,
    attach_lti_identity,
    is_adoptable_lti_orphan,
    resolve_provider_user,
)
from engage.lti.models import LTIIdentity, PendingLaunch
from engage.lti.services import (
    PublicUrlNotConfiguredError,
    append_correlation_binding,
    correlation_matches,
    issue_launch_grant,
    resolve_post_launch_destination,
)
from engage.project.observability import record_login_failure

logger = logging.getLogger(__name__)

SAML_FLOW_COOKIE_SECURE = "__Host-engage_saml_flow"
SAML_FLOW_COOKIE_INSECURE = "engage_saml_flow"
SAML_ATTEMPT_TTL = timedelta(minutes=5)


def _saml_cookie_secure(request: HttpRequest) -> bool:
    """Return whether the SAML flow-binding cookie must carry Secure and __Host- prefix."""
    allow_insecure = settings.DEBUG or getattr(settings, "ENGAGE_INSECURE_LOCAL", False)
    return request.is_secure() or not allow_insecure


def saml_flow_cookie_name(request: HttpRequest) -> str:
    """Return the active SAML flow-binding cookie name for the current request scheme."""
    return SAML_FLOW_COOKIE_SECURE if _saml_cookie_secure(request) else SAML_FLOW_COOKIE_INSECURE


def get_saml_flow_cookie(request: HttpRequest) -> str | None:
    """Read the SAML flow-binding cookie, preferring the strict __Host- cookie in HTTPS."""
    if _saml_cookie_secure(request):
        return request.COOKIES.get(SAML_FLOW_COOKIE_SECURE)
    return request.COOKIES.get(SAML_FLOW_COOKIE_INSECURE) or request.COOKIES.get(
        SAML_FLOW_COOKIE_SECURE
    )


def set_saml_flow_cookie(
    response: HttpResponse,
    request: HttpRequest,
    value: str,
    *,
    max_age: int | None = None,
) -> None:
    """Set or clear the SAML flow-binding cookie using Engage's secure cookie policy.

    Args:
        response: Outgoing HTTP response.
        request: Incoming HTTP request.
        value: Comma-separated binding value; empty string deletes the cookie.
        max_age: Cookie lifetime in seconds; defaults to ``SAML_ATTEMPT_TTL``.
    """
    secure = _saml_cookie_secure(request)
    cookie_name = SAML_FLOW_COOKIE_SECURE if secure else SAML_FLOW_COOKIE_INSECURE
    if not value:
        response.delete_cookie(cookie_name, path="/", samesite="None" if secure else "Lax")
        return
    ttl_seconds = max_age if max_age is not None else int(SAML_ATTEMPT_TTL.total_seconds())
    response.set_cookie(
        cookie_name,
        value,
        max_age=ttl_seconds,
        httponly=True,
        secure=secure,
        samesite="None" if secure else "Lax",
        path="/",
    )


def find_live_oauth_attempt(
    request: HttpRequest, provider_id: uuid.UUID, state: str
) -> OAuthAttempt | None:
    """Return the live OAuth attempt that this browser started for ``state``, without consuming it.

    The checks mirror ``_handle_callback``: the state hash and provider must match, the attempt
    must be unconsumed and unexpired, and its session binding must equal the caller's session.
    Nothing is locked or written. The callback handler still validates the attempt under its lock.

    Args:
        request: Incoming callback request carrying the browser's session cookie.
        provider_id: UUID of the provider named in the callback URL.
        state: Stripped ``state`` query parameter.

    Returns:
        The matching attempt, or ``None`` when the state is empty, the browser has no session, or
        no live attempt matches.
    """
    session_key = request.session.session_key
    if not state or not session_key:
        return None
    state_hash = hashlib.sha256(state.encode()).hexdigest()
    attempt = OAuthAttempt.objects.filter(state_hash=state_hash, provider_id=provider_id).first()
    if attempt is None or not attempt.is_valid:
        return None
    binding = hashlib.sha256(session_key.encode()).hexdigest()
    if not constant_time_compare(attempt.session_binding, binding):
        return None
    return attempt


def find_live_saml_attempt(
    request: HttpRequest, provider_id: uuid.UUID, relay_state: str
) -> SAMLAttempt | None:
    """Return the live SAML attempt for ``relay_state`` that this browser's flow cookie binds.

    Mirrors the RelayState and cookie checks in ``_handle_saml_acs`` without locking or writing.

    Args:
        request: Incoming ACS request carrying the browser's SAML flow cookie.
        provider_id: UUID of the provider named in the ACS URL.
        relay_state: Stripped ``RelayState`` form field.

    Returns:
        The matching attempt, or ``None`` when the RelayState is empty or no live attempt matches.
    """
    if not relay_state:
        return None
    relay_state_hash = hashlib.sha256(relay_state.encode("utf-8")).hexdigest()
    attempt = SAMLAttempt.objects.filter(
        relay_state_hash=relay_state_hash, provider_id=provider_id
    ).first()
    if attempt is None or not attempt.is_valid:
        return None
    if not correlation_matches(get_saml_flow_cookie(request), attempt.browser_binding_hash):
        return None
    return attempt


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
    title: str = "Sign-in could not complete",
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

    safe_next = next_path if is_safe_same_origin_path(next_path) else "/"

    if provider.kind == "saml":
        try:
            saml_config: SAMLProviderConfig = provider.saml_config
        except ObjectDoesNotExist:
            return render_identity_error(
                request,
                code="provider_not_configured",
                detail="SAML 2.0 configuration is missing for this provider.",
                status_code=503,
                title="SAML Sign-In Unavailable",
            )

        relay_state = secrets.token_urlsafe(32)
        relay_state_hash = hashlib.sha256(relay_state.encode("utf-8")).hexdigest()
        browser_binding = secrets.token_urlsafe(32)
        browser_binding_hash = hashlib.sha256(browser_binding.encode("utf-8")).hexdigest()

        try:
            auth_url, request_id = build_authn_request_redirect(
                saml_config,
                relay_state=relay_state,
            )
        except PublicUrlNotConfiguredError as exc:
            logger.warning("SAML initiation blocked for provider=%s: %s", provider.id, exc)
            return render_identity_error(
                request,
                code="public_url_not_configured",
                detail="Engage public base URL is not configured for SAML.",
                status_code=503,
                title="SAML Sign-In Unavailable",
            )
        except SAMLConfigurationError as exc:
            logger.warning("SAML configuration error for provider=%s: %s", provider.id, exc)
            return render_identity_error(
                request,
                code="provider_error",
                detail="Unable to initiate SAML sign-in due to provider configuration.",
                status_code=400,
                title="SAML Sign-In Unavailable",
            )

        if pending_launch is not None:
            pending_launch.consumed_at = timezone.now()
            pending_launch.save(update_fields=["consumed_at"])

        SAMLAttempt.objects.create(
            provider=provider,
            request_id=request_id,
            relay_state_hash=relay_state_hash,
            browser_binding_hash=browser_binding_hash,
            pending_launch=pending_launch,
            next_path=safe_next,
            expires_at=timezone.now() + SAML_ATTEMPT_TTL,
        )

        if pending_launch is not None and pending_launch.context is not None:
            note_launch(pending_launch.context)

        response = redirect(auth_url)
        response["X-Frame-Options"] = "DENY"
        response["Cache-Control"] = "no-store"
        updated_cookie = append_correlation_binding(
            get_saml_flow_cookie(request),
            browser_binding,
        )
        set_saml_flow_cookie(response, request, updated_cookie)
        return response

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


PENDING_LTI_LINK_SESSION_KEY = "_engage_pending_lti_link"


def complete_lti_session_login(
    request: HttpRequest,
    pending_launch: PendingLaunch,
    user: User,
    *,
    next_path: str = "/",
) -> HttpResponse:
    """Attach LTI identity, establish the session grant, and redirect to the launch target.

    Args:
        request: Incoming HTTP request.
        pending_launch: Validated PendingLaunch record to bind and consume.
        user: Resolved active Engage User account.
        next_path: Fallback destination path when no context or deep link target applies.

    Returns:
        HTTP redirect to the launch destination, or a 409 error response on identity conflict.
    """
    try:
        user = attach_lti_identity(pending_launch, user)
        if pending_launch.consumed_at is None:
            pending_launch.consumed_at = timezone.now()
            pending_launch.save(update_fields=["consumed_at"])
        issue_launch_grant(request, pending_launch, user)
    except IdentityConflictError as exc:
        login_provider = getattr(pending_launch.registration, "login_provider", None)
        record_login_failure(login_provider.kind if login_provider else "unknown")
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
        HTTP redirect to the target Engage path, confirmation screen, or rendered error response.
    """
    sanitized_profile = _sanitize_profile(profile)
    if sanitized_profile is None:
        record_login_failure(provider.kind)
        return render_identity_error(
            request,
            code="provider_error",
            detail="The identity provider returned an invalid user identifier.",
            status_code=400,
        )

    subject_check = "verified"
    if pending_launch is not None:
        if pending_launch.registration.login_provider_id != provider.pk:
            record_login_failure(provider.kind)
            return render_identity_error(
                request,
                code="state_invalid",
                detail="The associated launch session does not match this provider.",
                status_code=400,
            )
        if pending_launch.expires_at <= timezone.now():
            record_login_failure(provider.kind)
            return render_identity_error(
                request,
                code="state_invalid",
                detail="The associated launch session has expired. Please initiate sign-in again.",
                status_code=400,
            )
        subject_check = verify_launch_subject(provider, sanitized_profile, pending_launch)
        if subject_check == "mismatch":
            logger.warning(
                "External provider subject differs from LTI launch user for provider=%s",
                provider.id,
            )
            record_login_failure(provider.kind)
            return render_identity_error(
                request,
                code="identity_conflict",
                detail="The account you signed in with does not match the LMS user who launched.",
                status_code=409,
                title="Account Linking Conflict",
            )

    existing_lti: LTIIdentity | None = None
    if pending_launch is not None:
        existing_lti = (
            LTIIdentity.objects.select_related("user")
            .filter(registration=pending_launch.registration, subject=pending_launch.subject)
            .first()
        )
    # Such an account has no provider account, so it is never the one that signs in here.
    join_follows = existing_lti is not None and is_adoptable_lti_orphan(existing_lti)

    try:
        user = resolve_provider_user(provider, sanitized_profile, join_follows=join_follows)
    except InactiveUserError:
        record_login_failure(provider.kind)
        return render_identity_error(
            request,
            code="user_inactive",
            detail="Your user account has been deactivated. Please contact an administrator.",
            status_code=403,
            title="Account Inactive",
        )

    if pending_launch is not None:
        if subject_check == "confirm_required":
            if existing_lti is None or join_follows:
                confirm_token = secrets.token_urlsafe(32)
                safe_next = next_path if is_safe_same_origin_path(next_path) else "/"
                request.session[PENDING_LTI_LINK_SESSION_KEY] = {
                    "token": confirm_token,
                    "pending_launch_id": str(pending_launch.id),
                    "provider_id": str(provider.id),
                    "user_id": str(user.id),
                    "next_path": safe_next,
                    "expires_at": pending_launch.expires_at.isoformat(),
                }
                request.session.modified = True
                request.session.save()
                response = redirect(reverse("identity:confirm_link"))
                response["Cache-Control"] = "no-store"
                response["Pragma"] = "no-cache"
                response["X-Frame-Options"] = "DENY"
                response["Referrer-Policy"] = "no-referrer"
                return response

        return complete_lti_session_login(
            request,
            pending_launch,
            user,
            next_path=next_path,
        )

    auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session.cycle_key()

    target_url = next_path if is_safe_same_origin_path(next_path) else "/"
    response = redirect(target_url)
    response["X-Frame-Options"] = "DENY"
    return response

"""HTTP views for OAuth2/OIDC and SAML 2.0 provider listing, login flows, and logout."""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import logout as auth_logout
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import Model
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_deny
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from engage.accounts.models import User
from engage.identity.adapters import get_adapter
from engage.identity.adapters.base import OAuthExchangeError, Profile
from engage.identity.flows import (
    PENDING_LTI_LINK_SESSION_KEY,
    complete_lti_session_login,
    complete_provider_login,
    find_live_oauth_attempt,
    find_live_saml_attempt,
    get_saml_flow_cookie,
    initiate_provider_login,
    render_identity_error,
    set_saml_flow_cookie,
)
from engage.identity.models import LoginProvider, OAuthAttempt, SAMLAttempt, SAMLReplay
from engage.identity.saml import (
    MAX_SAML_RESPONSE_BYTES,
    SAMLConfigurationError,
    SAMLVerificationError,
    render_sp_metadata,
    verify_saml_response,
)
from engage.identity.services import is_adoptable_lti_orphan
from engage.lti.models import LaunchGrant, LTIIdentity, PendingLaunch
from engage.lti.services import (
    PublicUrlNotConfiguredError,
    correlation_matches,
    matching_correlation_value,
    remove_correlation_binding,
)
from engage.project.observability import record_login_failure
from engage.project.ratelimit import (
    check_rate_limit,
    rate_limit_client_key,
    rate_limit_exhausted,
    record_rate_limit_hit,
)

logger = logging.getLogger(__name__)

SAML_COMPLETION_TTL = timedelta(seconds=60)

# Requests each live sign-in attempt may make past an exhausted failure budget. A legitimate
# sign-in needs one, and the second allows a retry. Attempts are issued at the login rate, so
# this also bounds the bypass volume a single client can generate.
MATCHED_ATTEMPT_RATE = "2/hour"


def _rate_limited_response(request: HttpRequest, retry_after: int) -> HttpResponse:
    """Render the 429 response returned when an authentication rate limit is exhausted.

    Args:
        request: Incoming HTTP request.
        retry_after: Seconds until the limit window resets.

    Returns:
        Identity error response with status 429 and a ``Retry-After`` header.
    """
    response = render_identity_error(
        request,
        code="rate_limited",
        detail="Too many authentication requests. Please try again shortly.",
        status_code=429,
        title="Too Many Requests",
    )
    response["Retry-After"] = str(retry_after)
    return response


def _enforce_auth_rate_limit(
    request: HttpRequest, *, scope: str, setting_name: str, default_rate: str
) -> HttpResponse | None:
    """Consume one unit per request on an authentication endpoint (every request counts).

    Args:
        request: Incoming HTTP request.
        scope: Rate limit scope name.
        setting_name: Django setting holding the rate string.
        default_rate: Rate used when the setting is absent.

    Returns:
        ``None`` when the request may proceed, or a 429 response when the limit is exhausted.
    """
    rate = str(getattr(settings, setting_name, default_rate) or default_rate)
    allowed, retry_after = check_rate_limit(scope, rate_limit_client_key(request), rate)
    if allowed:
        return None
    return _rate_limited_response(request, retry_after)


def _with_failure_budget(
    request: HttpRequest,
    *,
    scope: str,
    setting_name: str,
    default_rate: str,
    handler: Callable[[], HttpResponse],
    find_live_attempt: Callable[[], Model | None] | None = None,
    idp_cancelled: bool = False,
) -> HttpResponse:
    """Run an SSO completion handler under a budget that counts only failed attempts.

    The budget is checked before the handler runs. Once it is spent, a request is refused unless it
    belongs to a live sign-in attempt bound to this browser (``find_live_attempt``). Such a request
    is admitted up to ``MATCHED_ATTEMPT_RATE`` per attempt, so one shared NAT cannot block a learner
    whose own sign-in is in progress. After the handler runs, a 4xx response or an unhandled
    exception counts as one failure, including a failure on a matched attempt. A 5xx response does
    not count, because it reflects a server-side fault rather than the client's attempt. Redirects
    (a completed sign-in) never count. An IdP cancellation (``idp_cancelled``) on a matched attempt
    does not count either.

    Args:
        request: Incoming HTTP request.
        scope: Rate limit scope name.
        setting_name: Django setting holding the failure budget rate string.
        default_rate: Failure budget used when the setting is absent.
        handler: Zero-argument callable that processes the request and returns its response.
        find_live_attempt: Optional read-only lookup returning the live attempt this request
            belongs to, or ``None``. It runs only when the budget is spent or the request is an
            IdP cancellation, and before the handler, which may consume the attempt.
        idp_cancelled: Whether the request reports that the identity provider cancelled sign-in.

    Returns:
        The handler's response, or a 429 response when the failure budget is spent and the request
        does not belong to a live attempt with allowance left.
    """
    rate = str(getattr(settings, setting_name, default_rate) or default_rate)
    key = rate_limit_client_key(request)
    exhausted, retry_after = rate_limit_exhausted(scope, key, rate)
    live_attempt: Model | None = None
    if find_live_attempt is not None and (exhausted or idp_cancelled):
        live_attempt = find_live_attempt()
    if exhausted:
        if live_attempt is None:
            return _rate_limited_response(request, retry_after)
        admitted, attempt_retry_after = check_rate_limit(
            f"{scope}_attempt", str(live_attempt.pk), MATCHED_ATTEMPT_RATE
        )
        if not admitted:
            return _rate_limited_response(request, attempt_retry_after)
    try:
        response = handler()
    except Exception:
        record_rate_limit_hit(scope, key, rate)
        raise
    cancelled_by_idp = idp_cancelled and live_attempt is not None
    if 400 <= response.status_code < 500 and not cancelled_by_idp:
        record_rate_limit_hit(scope, key, rate)
    return response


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
    limited = _enforce_auth_rate_limit(
        request,
        scope="auth_login",
        setting_name="ENGAGE_THROTTLE_AUTH_LOGIN",
        default_rate="300/min",
    )
    if limited is not None:
        return limited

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

    Only failed callbacks count toward ``ENGAGE_THROTTLE_AUTH_CALLBACK``; a sign-in that completes
    does not. Once the budget is spent, a callback still runs if its state belongs to a live attempt
    bound to this browser. See ``_with_failure_budget`` for what counts as a failure.

    Args:
        request: Incoming HTTP GET callback with code and state parameters.
        provider_id: UUID primary key of the LoginProvider.

    Returns:
        HTTP redirect to next_path on success, or rendered error response.
    """
    state = request.GET.get("state", "").strip()
    return _with_failure_budget(
        request,
        scope="auth_callback",
        setting_name="ENGAGE_THROTTLE_AUTH_CALLBACK",
        default_rate="60/min",
        handler=lambda: _handle_callback(request, provider_id),
        find_live_attempt=lambda: find_live_oauth_attempt(request, provider_id, state),
        idp_cancelled=bool(request.GET.get("error")),
    )


def _handle_callback(request: HttpRequest, provider_id: uuid.UUID) -> HttpResponse:
    """Verify the OAuth2/OIDC callback and establish the session. Called by ``callback_view``.

    Args:
        request: Incoming HTTP GET callback with code and state parameters.
        provider_id: UUID primary key of the LoginProvider.

    Returns:
        HTTP redirect to next_path on success, or rendered error response.
    """
    provider = LoginProvider.objects.filter(id=provider_id, enabled=True).first()
    if not provider:
        record_login_failure("unknown")
        return render_identity_error(
            request,
            code="provider_disabled",
            detail="The requested authentication provider is not available.",
            status_code=404,
            title="Provider Not Available",
        )

    if provider.kind == "saml":
        record_login_failure(provider.kind)
        return render_identity_error(
            request,
            code="invalid_callback",
            detail="SAML providers must use the Assertion Consumer Service endpoint.",
            status_code=400,
            title="Invalid SAML Callback",
        )

    if request.GET.get("error"):
        error_type = request.GET.get("error", "unknown")
        error_msg = request.GET.get("error_description") or error_type
        logger.warning("Provider returned authorization error (%s): %s", error_type, error_msg)
        record_login_failure(provider.kind)
        # A cancelled sign-in is over. Consuming its live attempt stops the same state from
        # being replayed as an uncounted request. Only a live match is written.
        cancelled = find_live_oauth_attempt(
            request, provider.id, request.GET.get("state", "").strip()
        )
        if cancelled is not None:
            OAuthAttempt.objects.filter(pk=cancelled.pk, consumed_at__isnull=True).update(
                consumed_at=timezone.now()
            )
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
        record_login_failure(provider.kind)
        return render_identity_error(
            request,
            code="state_invalid",
            detail="Missing required authorization parameters.",
            status_code=400,
        )

    state_hash = hashlib.sha256(state.encode()).hexdigest()
    current_session_key = request.session.session_key
    if not current_session_key:
        record_login_failure(provider.kind)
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
            record_login_failure(provider.kind)
            return render_identity_error(
                request,
                code="state_invalid",
                detail="Your sign-in session expired or was already completed. Please try again.",
                status_code=400,
            )

        if not constant_time_compare(attempt.session_binding, current_binding):
            logger.warning("OAuth attempt session binding mismatch for provider=%s", provider.id)
            record_login_failure(provider.kind)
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
                record_login_failure(provider.kind)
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
                record_login_failure(provider.kind)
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
        record_login_failure(provider.kind)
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


@require_http_methods(["GET", "POST"])
@csrf_protect
@never_cache
@xframe_options_deny
@sensitive_post_parameters("token")
@sensitive_variables("stored_token", "posted_token")
def confirm_lti_link_view(request: HttpRequest) -> HttpResponse:
    """Display, confirm, or cancel a pending first-time LTI-to-account binding.

    Args:
        request: Incoming GET or POST request for the confirmation step.

    Returns:
        Confirmation page on GET, redirect to the launch destination on confirm, ``/login`` on
        cancel, or a rendered error response when the state is missing, invalid, or expired.
    """

    def _invalid_state() -> HttpResponse:
        err = render_identity_error(
            request,
            code="state_invalid",
            detail="Your account linking confirmation expired or is invalid. Please launch again.",
            status_code=400,
        )
        err["Referrer-Policy"] = "same-origin"
        err["Cache-Control"] = "no-store"
        err["Pragma"] = "no-cache"
        return err

    def _parse_payload(
        raw_payload: object,
    ) -> tuple[str, datetime, uuid.UUID, uuid.UUID, uuid.UUID, str] | None:
        if not isinstance(raw_payload, dict):
            return None
        token = raw_payload.get("token")
        if not isinstance(token, str) or not token:
            return None
        try:
            expires_at = datetime.fromisoformat(str(raw_payload.get("expires_at")))
            pending_id = uuid.UUID(str(raw_payload.get("pending_launch_id")))
            provider_id = uuid.UUID(str(raw_payload.get("provider_id")))
            user_id = uuid.UUID(str(raw_payload.get("user_id")))
        except (TypeError, ValueError):
            return None
        if timezone.is_naive(expires_at):
            return None
        return (
            token,
            expires_at,
            pending_id,
            provider_id,
            user_id,
            str(raw_payload.get("next_path") or "/"),
        )

    if request.method == "GET":
        parsed = _parse_payload(request.session.get(PENDING_LTI_LINK_SESSION_KEY))
        now = timezone.now()
        if parsed is None or parsed[1] <= now:
            return _invalid_state()
        stored_token, _expires_at, pending_id, provider_id, user_id, _next_path = parsed
        pending = (
            PendingLaunch.objects.select_related("registration", "context")
            .filter(pk=pending_id)
            .first()
        )
        provider = LoginProvider.objects.filter(pk=provider_id, enabled=True).first()
        user = User.objects.filter(pk=user_id).first()
        if (
            pending is None
            or pending.expires_at <= now
            or not pending.registration.enabled
            or pending.registration.login_provider_id != provider_id
            or provider is None
            or user is None
        ):
            return _invalid_state()
        existing_lti = (
            LTIIdentity.objects.select_related("user")
            .filter(registration=pending.registration, subject=pending.subject)
            .first()
        )
        if existing_lti is not None and (
            existing_lti.user_id == user.id or not is_adoptable_lti_orphan(existing_lti)
        ):
            return _invalid_state()
        if not user.is_active:
            err = render_identity_error(
                request,
                code="user_inactive",
                detail="Your user account has been deactivated. Please contact an administrator.",
                status_code=403,
                title="Account Inactive",
            )
            err["Referrer-Policy"] = "same-origin"
            err["Cache-Control"] = "no-store"
            err["Pragma"] = "no-cache"
            return err

        course_title = pending.context.title if pending.context and pending.context.title else ""
        response = render(
            request,
            "identity/confirm_lti_link.html",
            {
                "token": stored_token,
                "user_display_name": user.display_name,
                "user_email": user.email,
                "provider_name": provider.name,
                "course_title": course_title,
                "issuer": pending.registration.issuer,
            },
        )
        response["Cache-Control"] = "no-store"
        response["Pragma"] = "no-cache"
        response["X-Frame-Options"] = "DENY"
        response["Referrer-Policy"] = "same-origin"
        return response

    payload = request.session.pop(PENDING_LTI_LINK_SESSION_KEY, None)
    request.session.modified = True
    parsed = _parse_payload(payload)
    now = timezone.now()
    if parsed is None or parsed[1] <= now:
        return _invalid_state()
    stored_token, _expires_at, pending_id, provider_id, user_id, next_path = parsed

    posted_token = request.POST.get("token", "")
    if (
        not isinstance(posted_token, str)
        or not posted_token
        or not secrets.compare_digest(posted_token, stored_token)
    ):
        return _invalid_state()

    decision = request.POST.get("decision", "")
    if decision == "cancel":
        response = redirect("/login")
        response["X-Frame-Options"] = "DENY"
        response["Referrer-Policy"] = "same-origin"
        response["Cache-Control"] = "no-store"
        return response
    if decision != "confirm":
        return _invalid_state()

    with transaction.atomic():
        pending = (
            PendingLaunch.objects.select_for_update(of=("self",))
            .select_related("registration", "deployment", "context")
            .filter(pk=pending_id)
            .first()
        )
        if (
            pending is None
            or pending.expires_at <= now
            or not pending.registration.enabled
            or pending.registration.login_provider_id != provider_id
            or not LoginProvider.objects.filter(pk=provider_id, enabled=True).exists()
        ):
            return _invalid_state()

        user = User.objects.filter(pk=user_id).first()
        if user is None:
            return _invalid_state()
        if not user.is_active:
            err = render_identity_error(
                request,
                code="user_inactive",
                detail="Your user account has been deactivated. Please contact an administrator.",
                status_code=403,
                title="Account Inactive",
            )
            err["Referrer-Policy"] = "same-origin"
            err["Cache-Control"] = "no-store"
            return err

        existing_lti = (
            LTIIdentity.objects.select_for_update(of=("self",))
            .select_related("user")
            .filter(registration=pending.registration, subject=pending.subject)
            .first()
        )
        if existing_lti is not None and (
            existing_lti.user_id == user.id or not is_adoptable_lti_orphan(existing_lti)
        ):
            return _invalid_state()

    response = complete_lti_session_login(
        request,
        pending,
        user,
        next_path=next_path,
    )
    response["Referrer-Policy"] = "same-origin"
    response["Cache-Control"] = "no-store"
    return response


@require_GET
@xframe_options_deny
def saml_metadata_view(request: HttpRequest, provider_id: uuid.UUID) -> HttpResponse:
    """Serve SAML 2.0 Service Provider EntityDescriptor XML metadata for a provider.

    Args:
        request: Incoming HTTP GET request.
        provider_id: UUID primary key of the SAML LoginProvider.

    Returns:
        XML metadata response, or rendered error response if unavailable/misconfigured.
    """
    provider = LoginProvider.objects.filter(id=provider_id, enabled=True, kind="saml").first()
    if not provider:
        return render_identity_error(
            request,
            code="provider_disabled",
            detail="The requested SAML provider is not available.",
            status_code=404,
            title="Provider Not Available",
        )
    try:
        config = provider.saml_config
    except ObjectDoesNotExist:
        return render_identity_error(
            request,
            code="provider_disabled",
            detail="SAML 2.0 configuration is missing for this provider.",
            status_code=404,
            title="Provider Not Available",
        )

    try:
        xml_bytes = render_sp_metadata(config)
    except PublicUrlNotConfiguredError as exc:
        logger.warning("SAML metadata unavailable for provider=%s: %s", provider.id, exc)
        return render_identity_error(
            request,
            code="public_url_not_configured",
            detail="Engage public base URL is not configured for SAML metadata.",
            status_code=503,
            title="SAML Metadata Unavailable",
        )
    except SAMLConfigurationError as exc:
        logger.warning("SAML metadata configuration error for provider=%s: %s", provider.id, exc)
        return render_identity_error(
            request,
            code="provider_error",
            detail="SAML provider metadata configuration is invalid.",
            status_code=500,
            title="SAML Metadata Unavailable",
        )

    response = HttpResponse(xml_bytes, content_type="application/samlmetadata+xml; charset=utf-8")
    response["X-Frame-Options"] = "DENY"
    return response


@csrf_exempt
@require_POST
@xframe_options_deny
@never_cache
@sensitive_post_parameters("SAMLResponse", "RelayState")
def saml_acs_view(request: HttpRequest, provider_id: uuid.UUID) -> HttpResponse:
    """Handle cross-site SAML 2.0 HTTP-POST ACS assertions and issue a same-site 303 hop.

    Only failed assertions count toward ``ENGAGE_THROTTLE_SAML_ACS``; a successful assertion does
    not. Once the budget is spent, an assertion still runs if its RelayState belongs to a live
    attempt bound to this browser's flow cookie. See ``_with_failure_budget`` for what counts.

    Args:
        request: Incoming HTTP POST from the user's browser via the IdP.
        provider_id: UUID primary key of the SAML LoginProvider.

    Returns:
        303 See Other redirect to ``saml_complete_view``, or error response.
    """
    return _with_failure_budget(
        request,
        scope="saml_acs",
        setting_name="ENGAGE_THROTTLE_SAML_ACS",
        default_rate="60/min",
        handler=lambda: _handle_saml_acs(request, provider_id),
        find_live_attempt=lambda: find_live_saml_attempt(
            request, provider_id, request.POST.get("RelayState", "").strip()
        ),
    )


@sensitive_variables("saml_response", "relay_state", "completion_token", "completion_token_hash")
def _handle_saml_acs(request: HttpRequest, provider_id: uuid.UUID) -> HttpResponse:
    """Verify a SAML assertion and issue the 303 hop. Called by ``saml_acs_view``.

    Args:
        request: Incoming HTTP POST from the user's browser via the IdP.
        provider_id: UUID primary key of the SAML LoginProvider.

    Returns:
        303 See Other redirect to ``saml_complete_view``, or error response.
    """
    provider = LoginProvider.objects.filter(id=provider_id, enabled=True, kind="saml").first()
    if not provider:
        record_login_failure("saml")
        return render_identity_error(
            request,
            code="provider_disabled",
            detail="The requested SAML provider is not available.",
            status_code=404,
            title="Provider Not Available",
        )
    try:
        config = provider.saml_config
    except ObjectDoesNotExist:
        record_login_failure("saml")
        return render_identity_error(
            request,
            code="provider_not_configured",
            detail="SAML 2.0 configuration is missing for this provider.",
            status_code=503,
            title="SAML Sign-In Unavailable",
        )

    saml_response = request.POST.get("SAMLResponse", "")
    relay_state = request.POST.get("RelayState", "").strip()
    if len(saml_response.encode("utf-8")) > MAX_SAML_RESPONSE_BYTES:
        record_login_failure("saml")
        return render_identity_error(
            request,
            code="saml_invalid",
            detail="The SAML response exceeded the maximum allowed size.",
            status_code=400,
        )
    if not saml_response.strip() or not relay_state:
        record_login_failure("saml")
        return render_identity_error(
            request,
            code="state_invalid",
            detail="Missing required SAML response parameters.",
            status_code=400,
        )

    relay_state_hash = hashlib.sha256(relay_state.encode("utf-8")).hexdigest()
    flow_cookie = get_saml_flow_cookie(request)

    with transaction.atomic():
        attempt = (
            SAMLAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "pending_launch",
                "pending_launch__registration",
                "pending_launch__context",
            )
            .filter(relay_state_hash=relay_state_hash, provider_id=provider.id)
            .first()
        )
        if not attempt or not attempt.is_valid:
            logger.warning(
                "Rejected invalid or expired SAML attempt: relay_hash=%s",
                relay_state_hash[:16],
            )
            record_login_failure("saml")
            return render_identity_error(
                request,
                code="state_invalid",
                detail="Your sign-in session expired or was already completed. Please try again.",
                status_code=400,
            )

        if not correlation_matches(flow_cookie, attempt.browser_binding_hash):
            logger.warning("SAML attempt flow cookie mismatch for provider=%s", provider.id)
            record_login_failure("saml")
            return render_identity_error(
                request,
                code="state_invalid",
                detail="Security check failed: browser binding mismatch. Please try again.",
                status_code=400,
            )

        if attempt.pending_launch:
            if attempt.pending_launch.registration.login_provider_id != provider.pk:
                record_login_failure("saml")
                return render_identity_error(
                    request,
                    code="state_invalid",
                    detail="The associated launch session does not match this provider.",
                    status_code=400,
                )
            if attempt.pending_launch.expires_at <= timezone.now():
                record_login_failure("saml")
                return render_identity_error(
                    request,
                    code="state_invalid",
                    detail=(
                        "The associated launch session has expired. Please initiate sign-in again."
                    ),
                    status_code=400,
                )

        try:
            verified = verify_saml_response(
                config,
                saml_response_b64=saml_response,
                expected_request_id=attempt.request_id,
            )
        except PublicUrlNotConfiguredError as exc:
            logger.warning("SAML ACS public URL error for provider=%s: %s", provider.id, exc)
            record_login_failure("saml")
            return render_identity_error(
                request,
                code="public_url_not_configured",
                detail="Engage public base URL is not configured for SAML.",
                status_code=503,
            )
        except SAMLConfigurationError as exc:
            logger.warning("SAML ACS configuration error for provider=%s: %s", provider.id, exc)
            record_login_failure("saml")
            return render_identity_error(
                request,
                code="provider_error",
                detail="SAML provider configuration is invalid.",
                status_code=500,
            )
        except SAMLVerificationError as exc:
            logger.warning("SAML ACS verification failed for provider=%s: %s", provider.id, exc)
            record_login_failure("saml")
            return render_identity_error(
                request,
                code="saml_invalid",
                detail="The SAML assertion could not be verified. Please try signing in again.",
                status_code=400,
            )

        assertion_replay_hash = hashlib.sha256(
            f"assert:{verified.assertion_id}".encode()
        ).hexdigest()
        response_replay_hash = hashlib.sha256(f"resp:{verified.response_id}".encode()).hexdigest()

        try:
            with transaction.atomic():
                SAMLReplay.objects.create(
                    provider=provider,
                    token_id_hash=assertion_replay_hash,
                    expires_at=verified.replay_expires_at,
                )
                SAMLReplay.objects.create(
                    provider=provider,
                    token_id_hash=response_replay_hash,
                    expires_at=verified.replay_expires_at,
                )
        except IntegrityError:
            logger.warning("Rejected replayed SAML assertion/response for provider=%s", provider.id)
            record_login_failure("saml")
            return render_identity_error(
                request,
                code="saml_replay",
                detail="This SAML sign-in response has already been used. Please try again.",
                status_code=400,
            )

        now = timezone.now()
        completion_token = secrets.token_urlsafe(32)
        completion_token_hash = hashlib.sha256(completion_token.encode("utf-8")).hexdigest()
        attempt.consumed_at = now
        attempt.completion_token_hash = completion_token_hash
        attempt.completion_expires_at = now + SAML_COMPLETION_TTL
        attempt.resolved_profile_json = {
            "external_user_id": verified.profile.external_user_id,
            "username": verified.profile.username,
            "email": verified.profile.email,
            "name": verified.profile.name,
        }
        attempt.save(
            update_fields=[
                "consumed_at",
                "completion_token_hash",
                "completion_expires_at",
                "resolved_profile_json",
            ]
        )

    complete_url = reverse("identity:saml_complete", kwargs={"token": completion_token})
    response = HttpResponseRedirect(complete_url)
    response.status_code = 303
    response["X-Frame-Options"] = "DENY"
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "no-store"
    return response


@require_GET
@xframe_options_deny
@never_cache
@sensitive_variables("token", "token_hash")
def saml_complete_view(request: HttpRequest, token: str) -> HttpResponse:
    """Complete SAML sign-in on a same-site top-level GET so SameSite=Lax sessions arrive intact.

    Args:
        request: Incoming HTTP GET after the 303 See Other redirect from ACS.
        token: Short-lived single-use completion token.

    Returns:
        HTTP redirect to the Engage destination, or rendered error response.
    """

    def _complete_error(
        code: str,
        detail: str,
        *,
        status_code: int = 400,
        title: str = "Sign-in could not complete",
    ) -> HttpResponse:
        record_login_failure("saml")
        err_resp = render_identity_error(
            request,
            code=code,
            detail=detail,
            status_code=status_code,
            title=title,
        )
        err_resp["Referrer-Policy"] = "no-referrer"
        err_resp["Cache-Control"] = "no-store"
        return err_resp

    if not token or len(token) > 128:
        return _complete_error(
            code="state_invalid",
            detail="Your sign-in session expired or was already completed. Please try again.",
        )

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    flow_cookie = get_saml_flow_cookie(request)
    now = timezone.now()

    with transaction.atomic():
        attempt = (
            SAMLAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "provider",
                "pending_launch",
                "pending_launch__registration",
                "pending_launch__context",
            )
            .filter(completion_token_hash=token_hash)
            .first()
        )
        if (
            not attempt
            or attempt.consumed_at is None
            or attempt.completed_at is not None
            or attempt.completion_expires_at is None
            or attempt.completion_expires_at <= now
        ):
            return _complete_error(
                code="state_invalid",
                detail="Your sign-in session expired or was already completed. Please try again.",
            )

        if not attempt.provider.enabled or attempt.provider.kind != "saml":
            return _complete_error(
                code="provider_disabled",
                detail="The requested authentication provider is not available.",
                status_code=404,
                title="Provider Not Available",
            )

        if not correlation_matches(flow_cookie, attempt.browser_binding_hash):
            logger.warning(
                "SAML completion flow cookie mismatch for provider=%s", attempt.provider_id
            )
            return _complete_error(
                code="state_invalid",
                detail="Security check failed: browser binding mismatch. Please try again.",
            )

        raw_profile = attempt.resolved_profile_json
        if not isinstance(raw_profile, dict):
            return _complete_error(
                code="state_invalid",
                detail="Your sign-in session expired or was already completed. Please try again.",
            )

        profile = Profile(
            external_user_id=str(raw_profile.get("external_user_id") or ""),
            username=str(raw_profile.get("username") or ""),
            email=raw_profile.get("email") if isinstance(raw_profile.get("email"), str) else None,
            name=str(raw_profile.get("name") or ""),
        )
        attempt.completed_at = now
        attempt.resolved_profile_json = None
        attempt.save(update_fields=["completed_at", "resolved_profile_json"])

    response = complete_provider_login(
        request,
        attempt.provider,
        profile,
        next_path=attempt.next_path,
        pending_launch=attempt.pending_launch,
    )
    matched_binding = matching_correlation_value(flow_cookie, attempt.browser_binding_hash)
    if matched_binding is not None:
        remaining = remove_correlation_binding(flow_cookie, matched_binding)
        set_saml_flow_cookie(response, request, remaining)
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "no-store"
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

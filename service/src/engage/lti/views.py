"""HTTP views for LTI 1.3 OIDC login initiation, launch handling, and navigation continuation."""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    JsonResponse,
)
from django.http.response import HttpResponseRedirectBase
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_deny, xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from engage.connectors.services import note_launch
from engage.http_guard import _DEFAULT_PORTS, _HOST_PATTERN, _is_ip_literal, ascii_host
from engage.identity.flows import initiate_provider_login, render_identity_error
from engage.identity.models import LoginProvider
from engage.identity.services import (
    InactiveUserError,
    UnclaimedAccountError,
    complete_first_launch,
    lock_launch_account,
    resolve_lti_only_user,
)

from .ags import bind_coupled_event_line_item
from .models import (
    DeepLinkSession,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
    PendingLaunch,
)
from .platform_connect import (
    MAX_BODY_BYTES,
    ConnectError,
    handle_disconnect,
    handle_nudge,
    handle_push,
)
from .registration import RegistrationError, frame_origin_for, register_platform
from .services import (
    CORRELATION_COOKIE,
    DEEP_LINKING_REQUEST_MESSAGE,
    FRAMED_DOCUMENT_TARGETS,
    RESOURCE_LAUNCH_MESSAGE,
    FramedDeepLinkInactiveUserError,
    LTIError,
    LTIValidationError,
    _digest,
    append_correlation_binding,
    authorization_url,
    correlation_matches,
    create_framed_deep_link_session,
    create_oidc_transaction,
    is_framed_deep_link,
    issue_launch_grant,
    normalize_target,
    resolve_post_launch_destination,
    resolve_registration,
    set_correlation_cookie,
    validate_launch_claims,
    validate_signed_launch,
)
from .tool_keys import active_and_recent_public_jwks

logger = logging.getLogger(__name__)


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


def _parameter(request: HttpRequest, name: str) -> str:
    """Extract a query or form parameter from an HTTP request.

    Args:
        request: The incoming HTTP request.
        name: Name of the parameter to retrieve.

    Returns:
        The parameter string value, or empty string if not present.
    """
    return request.POST.get(name) or request.GET.get(name) or ""


def _safe_origin(url: str) -> str | None:
    """Return a normalized ``scheme://netloc`` CSP origin for a valid http/https URL.

    Args:
        url: Candidate URL string.

    Returns:
        Normalized ``scheme://netloc`` string, or ``None`` if blank or malformed.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if (
        scheme not in _DEFAULT_PORTS
        or not parts.netloc
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or "@" in parts.netloc
        or port == 0
        or any(
            ord(char) <= 0x20 or ord(char) == 0x7F or char.isspace() or char == "\\"
            for char in parts.netloc
        )
    ):
        return None
    try:
        host = ascii_host(parts.hostname)
    except UnicodeError:
        return None
    if not host or (not _HOST_PATTERN.fullmatch(host) and not _is_ip_literal(host)):
        return None
    formatted_host = f"[{host}]" if ":" in host else host
    default_port = _DEFAULT_PORTS[scheme]
    netloc = formatted_host if port is None or port == default_port else f"{formatted_host}:{port}"
    return f"{scheme}://{netloc}"


def _registration_frame_origins(registration: LTIRegistration) -> list[str]:
    """Return deduplicated ``scheme://netloc`` origins for a registration's platform URLs.

    Args:
        registration: The LTIRegistration whose issuer, auth login URL, and optional login
            provider base URL may frame Engage LTI responses.

    Returns:
        Deduplicated list of normalized ``scheme://netloc`` origin strings.
    """
    candidates = [registration.issuer, registration.auth_login_url]
    if (
        getattr(registration, "login_provider_id", None) is not None
        and registration.login_provider is not None
        and registration.login_provider.kind in LoginProvider.LMS_KINDS
    ):
        candidates.append(registration.login_provider.base_url)
    origins: list[str] = []
    for candidate in candidates:
        origin = _safe_origin(candidate)
        if origin and origin not in origins:
            origins.append(origin)
    return origins


def _lms_frame_policy(registration: LTIRegistration, *extra_origins: str | None) -> str:
    """Build the frame-ancestors policy for the registration serving an LTI response.

    Args:
        registration: The LTI registration for this response.
        extra_origins: Additional origins already validated from this launch.

    Returns:
        A CSP ``frame-ancestors`` directive listing static, registration, and extra origins.
    """
    sources = [
        origin
        for source in settings.LTI_FRAME_ANCESTORS
        if isinstance(source, str) and (origin := _safe_origin(source))
    ]
    sources.extend(_registration_frame_origins(registration))
    sources.extend(origin for origin in extra_origins if origin)
    unique = list(dict.fromkeys(sources))
    return f"frame-ancestors {' '.join(unique)}" if unique else "frame-ancestors 'none'"


class HttpResponseSeeOther(HttpResponseRedirectBase):
    """HTTP 303 See Other redirect response."""

    status_code = 303


def _invalid(message: str = "Invalid LTI request", status_code: int = 400) -> HttpResponse:
    """Return an error HTTP response.

    Args:
        message: Error message string.
        status_code: HTTP status code, defaulting to 400.

    Returns:
        HttpResponse with the given error message and status code.
    """
    response = (
        HttpResponseForbidden(message) if status_code == 403 else HttpResponseBadRequest(message)
    )
    response["Content-Security-Policy"] = "frame-ancestors 'none'"
    return response


@csrf_exempt
@xframe_options_exempt
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
    """Handle third-party initiated OIDC login requests from an LTI platform.

    Args:
        request: The incoming HTTP request.

    Returns:
        HTTP redirect to the platform authorization endpoint, or bad request response.
    """
    try:
        registration = resolve_registration(
            _parameter(request, "iss"), _parameter(request, "client_id")
        )
        expected_target = normalize_target(request, _parameter(request, "target_link_uri"))
        transaction_data = create_oidc_transaction(registration, expected_target)
        response = redirect(
            authorization_url(
                registration,
                request,
                transaction_data,
                login_hint=_parameter(request, "login_hint"),
                lti_message_hint=_parameter(request, "lti_message_hint"),
            )
        )
        set_correlation_cookie(
            response,
            request,
            append_correlation_binding(
                request.COOKIES.get(CORRELATION_COOKIE), transaction_data.browser_binding
            ),
        )
        response["Content-Security-Policy"] = _lms_frame_policy(registration)
        return response
    except LTIError:
        return _invalid()


@csrf_exempt
@never_cache
@xframe_options_exempt
@sensitive_post_parameters()
@sensitive_variables()
@require_POST
def launch_view(request: HttpRequest) -> HttpResponse:
    """Handle POST id_token from the platform, validating claims and creating PendingLaunch.

    Does not read or write the Django session to ensure compatibility with
    third-party cookie blocking in LMS iframes.

    Args:
        request: Incoming HTTP POST request containing id_token and state.

    Returns:
        HTTP 303 redirect or rendered landing HTML page.
    """
    state = request.POST.get("state", "")
    raw_cookie = request.COOKIES.get(CORRELATION_COOKIE)
    try:
        if not state or not request.POST.get("id_token"):
            raise LTIValidationError

        attempt = OIDCLoginAttempt.objects.select_related(
            "registration", "registration__login_provider"
        ).get(state_hash=_digest(state))
        if not attempt.registration.enabled or not correlation_matches(
            raw_cookie, attempt.browser_binding_hash
        ):
            raise LTIValidationError

        claims = validate_signed_launch(request, attempt.registration)
        launch = validate_launch_claims(claims, attempt.registration, attempt)

        now = timezone.now()
        with transaction.atomic():
            locked_attempt = OIDCLoginAttempt.objects.select_for_update().get(pk=attempt.pk)
            if locked_attempt.consumed_at is not None or locked_attempt.expires_at <= now:
                raise LTIValidationError
            locked_attempt.consumed_at = now
            locked_attempt.save(update_fields=["consumed_at"])

            try:
                deployment = LTIDeployment.objects.get(
                    registration=attempt.registration, deployment_id=launch.deployment_id
                )
            except LTIDeployment.DoesNotExist as exc:
                raise LTIValidationError from exc

            context = None
            if launch.context_id:
                context, created = LTIContext.objects.get_or_create(
                    deployment=deployment,
                    context_id=launch.context_id,
                    defaults={
                        "title": launch.context_title,
                        "label": launch.context_label,
                        "lms_course_id": launch.lms_course_id,
                        "context_type": list(launch.context_type),
                        "nrps_memberships_url": launch.nrps_memberships_url,
                        "nrps_versions": list(launch.nrps_versions),
                        "ags_lineitems_url": launch.ags_lineitems_url,
                        "ags_scopes": list(launch.ags_scopes),
                    },
                )
                if not created:
                    changed = []
                    for field, value in (
                        ("title", launch.context_title),
                        ("label", launch.context_label),
                        ("lms_course_id", launch.lms_course_id),
                        ("context_type", list(launch.context_type)),
                        ("nrps_memberships_url", launch.nrps_memberships_url),
                        ("nrps_versions", list(launch.nrps_versions)),
                        ("ags_lineitems_url", launch.ags_lineitems_url),
                        ("ags_scopes", list(launch.ags_scopes)),
                    ):
                        if not value:
                            continue
                        existing_value = getattr(context, field)
                        if field == "lms_course_id" and existing_value and existing_value != value:
                            logger.warning(
                                "Ignoring conflicting lms_course_id on LTIContext %s "
                                "(existing=%s, incoming=%s ignored)",
                                context.pk,
                                existing_value,
                                value,
                            )
                            continue
                        if existing_value != value:
                            setattr(context, field, value)
                            changed.append(field)
                    if changed:
                        context.save(update_fields=[*changed, "updated_at"])

            token = secrets.token_hex(32)
            token_hash = _digest(token)
            correlation = secrets.token_hex(32)
            correlation_hash = _digest(correlation)

            launch_presentation = claims.get(
                "https://purl.imsglobal.org/spec/lti/claim/launch_presentation"
            )
            document_target = "window"
            if isinstance(launch_presentation, dict):
                document_target = str(launch_presentation.get("document_target", "window"))
            # Moodle sends no document_target on Deep Linking requests but runs "Select content"
            # in a modal iframe, which the browser reports in Sec-Fetch-Dest (stage 7.0 spike).
            if (
                launch.message_type == DEEP_LINKING_REQUEST_MESSAGE
                and request.headers.get("Sec-Fetch-Dest", "").lower() in FRAMED_DOCUMENT_TARGETS
            ):
                document_target = "iframe"

            PendingLaunch.objects.create(
                token_hash=token_hash,
                correlation_hash=correlation_hash,
                registration=attempt.registration,
                deployment=deployment,
                subject=launch.subject,
                lms_user_id=launch.lms_user_id,
                context=context,
                resource_link_id=launch.resource_link_id,
                recognized_roles=list(launch.recognized_roles),
                display_name=launch.display_name or "",
                email=launch.email or "",
                document_target=document_target,
                expires_at=now + timedelta(minutes=5),
                message_type=launch.message_type,
                engage_target=launch.engage_target,
                deep_linking=launch.deep_linking,
                return_url=launch.return_url,
                ags_lineitem_url=launch.ags_lineitem_url,
            )

            if (
                launch.message_type == RESOURCE_LAUNCH_MESSAGE
                and context is not None
                and launch.engage_target.startswith("event:")
            ):
                bind_coupled_event_line_item(
                    context=context,
                    engage_target=launch.engage_target,
                    resource_link_id=launch.resource_link_id,
                    ags_lineitem_url=launch.ags_lineitem_url,
                    recognized_roles=launch.recognized_roles,
                )

        continue_url = reverse("lti:continue", kwargs={"token": token})

        framed_deep_link = (
            launch.message_type == DEEP_LINKING_REQUEST_MESSAGE
            and document_target in FRAMED_DOCUMENT_TARGETS
        )
        if document_target == "window":
            response: HttpResponse = HttpResponseSeeOther(continue_url)
        elif framed_deep_link:
            # The picker must run inside the frame, so there is no new-tab landing page. The
            # correlation value travels in the query because third-party cookies may be blocked.
            response = HttpResponseSeeOther(f"{continue_url}?c={correlation}")
        else:
            continue_url = f"{continue_url}?c={correlation}"
            response = render(
                request,
                "lti/launch_landing.html",
                {"continue_url": continue_url, "context": context},
            )
            response["Referrer-Policy"] = "no-referrer"

        set_correlation_cookie(
            response, request, append_correlation_binding(raw_cookie, correlation)
        )
        deep_link_return = (launch.deep_linking or {}).get("return_url")
        response["Content-Security-Policy"] = _lms_frame_policy(
            attempt.registration,
            _safe_origin(launch.return_url),
            _safe_origin(deep_link_return) if isinstance(deep_link_return, str) else None,
        )
        return response

    except (
        LTIError,
        LTIRegistration.DoesNotExist,
        LTIDeployment.DoesNotExist,
        OIDCLoginAttempt.DoesNotExist,
        ValueError,
    ):
        logger.warning("LTI launch rejected", extra={"reason": "validation"})
        return _invalid("Invalid LTI launch")


@require_GET
@never_cache
@xframe_options_deny
@sensitive_variables("token", "token_hash")
def continue_view(request: HttpRequest, token: str) -> HttpResponse:
    """Consume pending launch token and transition user into authenticated session.

    Args:
        request: Incoming HTTP GET request.
        token: Cryptographic token string from the launch redirection URL.

    Returns:
        HttpResponse redirect to the target course context or external OAuth provider.
    """
    token_hash = _digest(token)
    try:
        return _consume_launch(request, token_hash)
    except UnclaimedAccountError:
        # The launch passed every check, and its transaction is rolled back. The account has to be
        # locked before the launch row, the order an erasure uses, so it is completed on its own.
        pending = PendingLaunch.objects.filter(token_hash=token_hash).first()
        if pending is not None:
            complete_first_launch(pending)
    return _consume_launch(request, token_hash)


@sensitive_variables("token_hash")
def _consume_launch(request: HttpRequest, token_hash: str) -> HttpResponse:
    """Check a pending launch, sign its user in and mark it used, in one transaction.

    Args:
        request: Incoming HTTP GET request.
        token_hash: Digest of the token from the launch redirection URL.

    Returns:
        HttpResponse redirect to the target course context or external OAuth provider.

    Raises:
        UnclaimedAccountError: If this is the first sign-in to an imported account.
    """
    with transaction.atomic():
        lock_launch_account(token_hash)
        pending = (
            PendingLaunch.objects.select_for_update(of=("self",))
            .select_related(
                "registration",
                "registration__login_provider",
                "deployment",
                "context",
            )
            .filter(token_hash=token_hash)
            .first()
        )

        if not pending or not pending.is_valid:
            return _invalid("Launch link is invalid, expired, or already used.")

        cookie_val = request.COOKIES.get(CORRELATION_COOKIE)
        query_val = request.GET.get("c")
        cookie_ok = bool(cookie_val and correlation_matches(cookie_val, pending.correlation_hash))
        param_ok = bool(query_val and correlation_matches(query_val, pending.correlation_hash))
        if not (cookie_ok or param_ok):
            logger.warning(
                "Correlation check failed on launch continue: token_hash=%s",
                token_hash[:16],
            )
            return _invalid("Security check failed: correlation verification failed.")

        if (
            pending.message_type == RESOURCE_LAUNCH_MESSAGE
            and pending.context is not None
            and pending.engage_target.startswith("event:")
        ):
            bind_coupled_event_line_item(
                context=pending.context,
                engage_target=pending.engage_target,
                resource_link_id=pending.resource_link_id,
                ags_lineitem_url=pending.ags_lineitem_url,
                recognized_roles=pending.recognized_roles,
            )

        if is_framed_deep_link(pending):
            try:
                _dl_session, dl_token = create_framed_deep_link_session(pending)
            except FramedDeepLinkInactiveUserError:
                return _invalid("Your account has been deactivated.", status_code=403)
            pending.consumed_at = timezone.now()
            pending.save(update_fields=["consumed_at"])
            response = redirect(reverse("lti:deep_link_picker", kwargs={"token": dl_token}))
            response["Referrer-Policy"] = "no-referrer"
            return response

        if pending.registration.login_provider:
            identity = LTIIdentity.objects.filter(
                registration=pending.registration,
                subject=pending.subject,
            ).first()

            if (
                identity
                and getattr(request.user, "is_authenticated", False)
                and identity.user_id == request.user.pk
            ):
                if not request.user.is_active:
                    return _invalid("Your account has been deactivated.", status_code=403)
                pending.consumed_at = timezone.now()
                pending.save(update_fields=["consumed_at"])
                issue_launch_grant(request, pending, request.user)
                if pending.context:
                    note_launch(pending.context, user=request.user)
                target_url = resolve_post_launch_destination(pending, request.user)
                if not _is_safe_same_origin_path(target_url):
                    target_url = "/"
                response = redirect(target_url)
                response["X-Frame-Options"] = "DENY"
                return response

            provider = pending.registration.login_provider
            if not provider.enabled:
                return render_identity_error(
                    request,
                    code="provider_disabled",
                    detail="The requested authentication provider is not available.",
                    status_code=404,
                    title="Provider Not Available",
                )
            next_path = f"/c/{pending.context.id}/" if pending.context else "/"
            return initiate_provider_login(
                request,
                provider,
                next_path=next_path,
                pending_launch=pending,
            )

        # No login_provider configured: LTI-only fallback
        try:
            user = resolve_lti_only_user(pending)
        except InactiveUserError:
            return _invalid("Your user account has been deactivated.", status_code=403)
        pending.consumed_at = timezone.now()
        pending.save(update_fields=["consumed_at"])
        issue_launch_grant(request, pending, user)
        if pending.context:
            note_launch(pending.context, user=user)
        target_url = resolve_post_launch_destination(pending, user)
        if not _is_safe_same_origin_path(target_url):
            target_url = "/"
        response = redirect(target_url)
        response["X-Frame-Options"] = "DENY"
        return response


@require_GET
def jwks_view(request: HttpRequest) -> JsonResponse:
    """Public JWKS endpoint exposing tool signing keys for platform verification.

    Args:
        request: Incoming HTTP GET request.

    Returns:
        JsonResponse containing public JWKs with public Cache-Control header.
    """
    keys = active_and_recent_public_jwks()
    response = JsonResponse({"keys": keys})
    response["Cache-Control"] = "public, max-age=300"
    return response


@csrf_exempt
@never_cache
@xframe_options_exempt
@require_http_methods(["GET", "POST"])
def deep_link_return_view(request: HttpRequest, session_id: uuid.UUID) -> HttpResponse:
    """Render an auto-submitting POST form returning selected items to the LMS.

    Args:
        request: Incoming HTTP request. Its body is never used to choose the JWT.
        session_id: Primary key of the DeepLinkSession.

    Returns:
        HttpResponse rendering the protocol auto-submission form with strict CSP.
    """
    session = get_object_or_404(
        DeepLinkSession.objects.select_related(
            "registration", "registration__login_provider", "user"
        ),
        pk=session_id,
    )

    if not (getattr(request.user, "is_authenticated", False) and request.user == session.user):
        return HttpResponseForbidden("Access denied.")

    if not session.is_consumed or session.is_expired:
        return HttpResponseBadRequest("Deep link session is invalid, expired, or not yet consumed.")

    # Only the JWT this server signed is forwarded. A client-supplied value is never used.
    jwt_token = session.signed_jwt
    if not jwt_token:
        return HttpResponseBadRequest("Missing required JWT parameter.")

    return_origin = _safe_origin(session.return_url)
    issuer_origin = _safe_origin(session.registration.issuer)
    if return_origin is None or issuer_origin is None:
        return HttpResponseBadRequest("Invalid origin host.")

    script_nonce = secrets.token_urlsafe(16)

    escaped_return_url = escape(session.return_url)
    escaped_jwt_token = escape(jwt_token)

    html = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        "  <title>Returning to course...</title>\n"
        "</head>\n"
        "<body>\n"
        f'  <form id="lti-dl-form" method="post" action="{escaped_return_url}">\n'
        f'    <input type="hidden" name="JWT" value="{escaped_jwt_token}" />\n'
        "    <p>Returning to your course. If you are not redirected automatically:</p>\n"
        '    <button type="submit">Return to course</button>\n'
        "  </form>\n"
        f'  <script nonce="{script_nonce}">\n'
        '    document.getElementById("lti-dl-form").submit();\n'
        "  </script>\n"
        "</body>\n"
        "</html>"
    )
    response = HttpResponse(html, content_type="text/html; charset=utf-8")
    response["Content-Security-Policy"] = (
        f"default-src 'none'; {_lms_frame_policy(session.registration, return_origin)}; "
        f"script-src 'nonce-{script_nonce}'; form-action {return_origin}; base-uri 'none';"
    )
    response["Referrer-Policy"] = "no-referrer"
    return response


@require_GET
@never_cache
@xframe_options_exempt
@sensitive_variables("token")
def deep_link_picker_view(request: HttpRequest, token: str) -> HttpResponse:
    """Serve the SPA shell for the framed Deep Linking picker (stage 7.6).

    The single-use token in the path identifies a framed ``DeepLinkSession``. The page is
    frameable only by that registration's platform origins and may submit forms only to itself
    and to the platform's return URL. No session or CSRF cookie is written, and the Referer is
    suppressed so the token never leaves this origin.

    Args:
        request: Incoming HTTP GET request.
        token: Raw bearer token minted by the continue view.

    Returns:
        The SPA index page, or a bare 404 that cannot be framed.
    """
    session = (
        DeepLinkSession.objects.select_related("registration", "registration__login_provider")
        .filter(token_hash=_digest(token), framed=True)
        .first()
    )
    if session is None or not session.is_valid or not session.registration.enabled:
        denied = HttpResponse("Deep link is invalid, expired, or already used.", status=404)
        denied["Content-Security-Policy"] = "frame-ancestors 'none'"
        denied["Referrer-Policy"] = "no-referrer"
        vars(denied)["_has_been_logged"] = True
        return denied
    response = render(request, "index.html")
    return_origin = _safe_origin(session.return_url)
    form_policy = f"'self' {return_origin}" if return_origin else "'self'"
    response["Content-Security-Policy"] = (
        f"{_lms_frame_policy(session.registration, return_origin)}; form-action {form_policy}"
    )
    response["Referrer-Policy"] = "no-referrer"
    return response


REGISTERED_MESSAGE = "Registered — waiting for approval by Engage staff."


def _registration_page(
    nonce: str, *, ok: bool, message: str, status: int, frame_origin: str | None, code: str = ""
) -> HttpResponse:
    """Render the Dynamic Registration result page with its security headers.

    The page may be framed only by the platform that is registering, and only once that
    platform's configuration URL has passed validation. The response is not cached, sends no
    Referer, and is marked as already logged so Django's request logger does not write the
    request path, which holds the invite token, into the application log.

    Args:
        nonce: CSP nonce shared by the page's inline style and script.
        ok: Whether the registration succeeded.
        message: Text to show. It must already be safe to display.
        code: Stable error code shown to the reader, empty on success.
        status: HTTP status code.
        frame_origin: Origin allowed to frame the page, or None to forbid framing.

    Returns:
        The rendered response.
    """
    html = render_to_string(
        "lti/register_result.html", {"nonce": nonce, "ok": ok, "message": message, "code": code}
    )
    response = HttpResponse(html, status=status, content_type="text/html; charset=utf-8")
    ancestors = frame_origin or "'none'"
    response["Content-Security-Policy"] = (
        f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
        f"base-uri 'none'; form-action 'none'; frame-ancestors {ancestors}"
    )
    response["Referrer-Policy"] = "no-referrer"
    add_never_cache_headers(response)
    if frame_origin is None:
        response["X-Frame-Options"] = "DENY"
    vars(response)["_has_been_logged"] = True
    return response


@xframe_options_exempt
@sensitive_variables("invite_token")
def register_view(request: HttpRequest, invite_token: str) -> HttpResponse:
    """Run LTI Dynamic Registration for a platform that opened an invite URL.

    The platform sends ``openid_configuration`` and, optionally, ``registration_token`` as query
    parameters. The invite token in the path is the only authority. Nothing in the response
    reflects what the platform sent, and no URL Engage builds is derived from the Host header.

    Args:
        request: Incoming HTTP request.
        invite_token: Plaintext invite token from the URL path.

    Returns:
        A small HTML page with the outcome, which also tells the platform the flow is over.
    """
    nonce = secrets.token_urlsafe(16)
    if request.method != "GET":
        refused = RegistrationError("method_not_allowed")
        response = _registration_page(
            nonce,
            ok=False,
            message=refused.message,
            code=refused.code,
            status=refused.status_code,
            frame_origin=None,
        )
        response["Allow"] = "GET"
        return response
    openid_configuration = request.GET.get("openid_configuration", "")
    try:
        register_platform(
            invite_token, openid_configuration, request.GET.get("registration_token", "")
        )
    except RegistrationError as err:
        return _registration_page(
            nonce,
            ok=False,
            message=err.message,
            code=err.code,
            status=err.status_code,
            frame_origin=frame_origin_for(openid_configuration) if err.url_validated else None,
        )
    except Exception as err:
        # Log the class only. The traceback and message can carry URLs and tokens.
        logger.error("LTI dynamic registration crashed: %s", type(err).__name__)
        return _registration_page(
            nonce,
            ok=False,
            message=RegistrationError("internal_error").message,
            code="internal_error",
            status=500,
            frame_origin=None,
        )
    return _registration_page(
        nonce,
        ok=True,
        message=REGISTERED_MESSAGE,
        status=200,
        frame_origin=frame_origin_for(openid_configuration),
    )


def _client_address(request: HttpRequest) -> str:
    """Return the caller's IP address, trusting X-Forwarded-For only behind a trusted proxy.

    Args:
        request: The incoming HTTP request.

    Returns:
        Client IP address string, or empty string if unavailable.
    """
    from engage.project.ratelimit import resolve_client_ip

    return resolve_client_ip(request)


@csrf_exempt
@require_POST
@sensitive_post_parameters()
@never_cache
@sensitive_variables("body")
def platform_connect_view(request: HttpRequest) -> JsonResponse:
    """Accept connector credentials pushed by a registered platform, authenticated by its JWT.

    Args:
        request: Incoming POST request with a JSON body and a bearer assertion.

    Returns:
        JSON: ``{"status": "connected", ...}`` or ``{"error": code, "detail": text}``. Secrets are
        never echoed.
    """
    declared = request.META.get("CONTENT_LENGTH", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        error = ConnectError("too_large")
        return JsonResponse({"error": error.code, "detail": error.detail}, status=error.status_code)
    body = request.read(MAX_BODY_BYTES + 1)
    try:
        result = handle_push(
            request.META.get("HTTP_AUTHORIZATION", ""), body, _client_address(request)
        )
    except ConnectError as error:
        return JsonResponse({"error": error.code, "detail": error.detail}, status=error.status_code)
    return JsonResponse(
        {
            "status": "connected",
            "connector_id": result.connector_id,
            "login_provider_id": result.login_provider_id,
        }
    )


@csrf_exempt
@require_POST
@sensitive_post_parameters()
@never_cache
@sensitive_variables("body")
def platform_disconnect_view(request: HttpRequest) -> JsonResponse:
    """Turn off the sign-in provider and connector of a platform that disconnected, by its JWT.

    Args:
        request: Incoming POST request with a JSON body and a bearer assertion.

    Returns:
        JSON: ``{"status": "disconnected"}`` or ``{"error": code, "detail": text}``.
    """
    declared = request.META.get("CONTENT_LENGTH", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        error = ConnectError("too_large")
        return JsonResponse({"error": error.code, "detail": error.detail}, status=error.status_code)
    body = request.read(MAX_BODY_BYTES + 1)
    try:
        handle_disconnect(
            request.META.get("HTTP_AUTHORIZATION", ""), body, _client_address(request)
        )
    except ConnectError as error:
        return JsonResponse({"error": error.code, "detail": error.detail}, status=error.status_code)
    return JsonResponse({"status": "disconnected"})


@csrf_exempt
@require_POST
@sensitive_post_parameters()
@never_cache
@sensitive_variables("body")
def platform_nudge_view(request: HttpRequest) -> JsonResponse:
    """Queue a connector sync for a registered platform's membership change, by its JWT.

    Args:
        request: Incoming POST request with a JSON body and a bearer assertion.

    Returns:
        JSON: ``{"status": "nudged"}`` or ``{"error": code, "detail": text}``.
    """
    declared = request.META.get("CONTENT_LENGTH", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        error = ConnectError("too_large")
        return JsonResponse({"error": error.code, "detail": error.detail}, status=error.status_code)
    body = request.read(MAX_BODY_BYTES + 1)
    try:
        handle_nudge(request.META.get("HTTP_AUTHORIZATION", ""), body, _client_address(request))
    except ConnectError as error:
        return JsonResponse({"error": error.code, "detail": error.detail}, status=error.status_code)
    return JsonResponse({"status": "nudged"})

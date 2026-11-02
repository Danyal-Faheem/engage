"""HTTP views for LTI 1.3 OIDC login initiation, launch handling, and navigation continuation."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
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
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_deny, xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from engage.connectors.services import note_launch
from engage.identity.adapters import get_adapter
from engage.identity.models import OAuthAttempt
from engage.identity.services import InactiveUserError, resolve_lti_only_user

from .models import (
    DeepLinkSession,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
    PendingLaunch,
)
from .services import (
    CORRELATION_COOKIE,
    LTIError,
    LTIValidationError,
    _digest,
    append_correlation_binding,
    authorization_url,
    correlation_matches,
    create_oidc_transaction,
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

NETLOC_RE = re.compile(r"^[a-zA-Z0-9.-]+(:[0-9]+)?$")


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


def _lms_frame_policy() -> str:
    """Build the frame-ancestors policy that lets registered LMS platforms frame LTI responses.

    Returns:
        A CSP ``frame-ancestors`` directive listing static and enabled issuer origins.
    """
    sources = [
        *settings.LTI_FRAME_ANCESTORS,
        *LTIRegistration.objects.filter(enabled=True).values_list("issuer", flat=True),
    ]
    unique = list(dict.fromkeys(source.rstrip("/") for source in sources if source))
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
    if status_code == 403:
        return HttpResponseForbidden(message)
    return HttpResponseBadRequest(message)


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
        response["Content-Security-Policy"] = _lms_frame_policy()
        return response
    except LTIError:
        return _invalid()


@csrf_exempt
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

        attempt = OIDCLoginAttempt.objects.select_related("registration").get(
            state_hash=_digest(state)
        )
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
                        "context_type": list(launch.context_type),
                    },
                )
                if not created:
                    changed = []
                    for field, value in (
                        ("title", launch.context_title),
                        ("label", launch.context_label),
                        ("context_type", list(launch.context_type)),
                    ):
                        if value and getattr(context, field) != value:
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

            PendingLaunch.objects.create(
                token_hash=token_hash,
                correlation_hash=correlation_hash,
                registration=attempt.registration,
                deployment=deployment,
                subject=launch.subject,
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
            )

        continue_url = reverse("lti:continue", kwargs={"token": token})

        if document_target == "window":
            response: HttpResponse = HttpResponseSeeOther(continue_url)
        else:
            continue_url = f"{continue_url}?c={correlation}"
            response = render(
                request,
                "lti/launch_landing.html",
                {"continue_url": continue_url, "context": context},
            )

        cookie_val = append_correlation_binding(raw_cookie, correlation)
        response.set_cookie(
            CORRELATION_COOKIE,
            cookie_val,
            max_age=300,
            samesite="None",
            secure=True,
            httponly=True,
            path="/",
        )
        response["Content-Security-Policy"] = _lms_frame_policy()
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
    with transaction.atomic():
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
                    note_launch(pending.context)
                target_url = resolve_post_launch_destination(pending, request.user)
                if not _is_safe_same_origin_path(target_url):
                    target_url = "/"
                response = redirect(target_url)
                response["X-Frame-Options"] = "DENY"
                return response

            provider = pending.registration.login_provider
            if not request.session.session_key:
                request.session.save()
            request.session["_auth_init"] = timezone.now().isoformat()
            request.session.modified = True
            session_key = request.session.session_key
            if not session_key:
                return _invalid("Session could not be initialized.")
            session_binding = _digest(session_key)

            code_verifier = secrets.token_urlsafe(64)[:128]
            verifier_digest = hashlib.sha256(code_verifier.encode()).digest()
            code_challenge = base64.urlsafe_b64encode(verifier_digest).decode().rstrip("=")

            state = secrets.token_hex(32)
            state_hash = _digest(state)
            next_path = f"/c/{pending.context.id}/" if pending.context else "/"

            pending.consumed_at = timezone.now()
            pending.save(update_fields=["consumed_at"])

            OAuthAttempt.objects.create(
                provider=provider,
                state_hash=state_hash,
                code_verifier=code_verifier,
                session_binding=session_binding,
                pending_launch=pending,
                next_path=next_path,
                expires_at=timezone.now() + timedelta(minutes=5),
            )

            redirect_uri = request.build_absolute_uri(
                reverse("identity:callback", kwargs={"provider_id": provider.id})
            )
            adapter = get_adapter(provider)
            auth_url = adapter.authorize_url(state, code_challenge, redirect_uri)

            if pending.context:
                note_launch(pending.context)

            response = redirect(auth_url)
            response["X-Frame-Options"] = "DENY"
            return response

        # No login_provider configured: LTI-only fallback
        try:
            user = resolve_lti_only_user(pending)
        except InactiveUserError:
            return _invalid("Your user account has been deactivated.", status_code=403)
        pending.consumed_at = timezone.now()
        pending.save(update_fields=["consumed_at"])
        issue_launch_grant(request, pending, user)
        if pending.context:
            note_launch(pending.context)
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
@xframe_options_exempt
@require_http_methods(["GET", "POST"])
def deep_link_return_view(request: HttpRequest, session_id: uuid.UUID) -> HttpResponse:
    """Render an auto-submitting POST form returning selected items to the LMS.

    Args:
        request: Incoming HTTP request containing JWT.
        session_id: Primary key of the DeepLinkSession.

    Returns:
        HttpResponse rendering the protocol auto-submission form with strict CSP.
    """
    session = get_object_or_404(
        DeepLinkSession.objects.select_related("registration", "user"), pk=session_id
    )

    if not (getattr(request.user, "is_authenticated", False) and request.user == session.user):
        return HttpResponseForbidden("Access denied.")

    if not session.is_consumed or session.is_expired:
        return HttpResponseBadRequest("Deep link session is invalid, expired, or not yet consumed.")

    jwt_token = request.POST.get("JWT") or request.POST.get("jwt") or ""
    if not jwt_token and request.content_type == "application/json":
        try:
            data = json.loads(request.body)
            jwt_token = data.get("JWT") or data.get("jwt") or ""
        except Exception:
            pass

    if not jwt_token:
        jwt_token = session.signed_jwt

    if not jwt_token:
        return HttpResponseBadRequest("Missing required JWT parameter.")

    parsed = urlsplit(session.return_url)
    issuer_parsed = urlsplit(session.registration.issuer)

    if not NETLOC_RE.match(parsed.netloc) or not NETLOC_RE.match(issuer_parsed.netloc):
        return HttpResponseBadRequest("Invalid origin host.")

    return_origin = f"{parsed.scheme}://{parsed.netloc}"
    issuer_origin = f"{issuer_parsed.scheme}://{issuer_parsed.netloc}"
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
        f"default-src 'none'; frame-ancestors {issuer_origin}; "
        f"script-src 'nonce-{script_nonce}'; form-action {return_origin};"
    )
    return response

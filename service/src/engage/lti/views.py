"""HTTP views for LTI 1.3 OIDC login initiation and launch handling."""

from __future__ import annotations

import json
import logging

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.safestring import mark_safe
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST

from .auth import generate_lti_jwt
from .models import LTIDeployment, LTIRegistration, OIDCLoginAttempt
from .services import (
    CORRELATION_COOKIE,
    SESSION_GRANT_KEY,
    LTIError,
    LTIValidationError,
    _digest,
    append_correlation_binding,
    authorization_url,
    clear_correlation_cookie,
    complete_launch,
    correlation_matches,
    create_oidc_transaction,
    matching_correlation_value,
    normalize_target,
    resolve_registration,
    set_correlation_cookie,
    validate_launch_claims,
    validate_signed_launch,
)

logger = logging.getLogger(__name__)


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


def _invalid(message: str = "Invalid LTI request") -> HttpResponse:
    """Return a 400 Bad Request HTTP response.

    Args:
        message: Error message string.

    Returns:
        HttpResponseBadRequest with the error message.
    """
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
    """Handle POST id_token from the platform, validating claims and establishing session.

    Args:
        request: The incoming HTTP POST request containing id_token and state.

    Returns:
        HTTP response rendering bootstrap HTML or bad request on failure.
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
        grant, _old_session_key = complete_launch(request, attempt.registration, attempt.pk, launch)
        token = generate_lti_jwt(
            user_id=grant.user_id,
            launch_grant_id=grant.pk,
            context_id=grant.context_id,
        )
        bootstrap_data = {
            "token": token,
            "user_id": str(grant.user_id),
            "launch_grant_id": str(grant.pk),
            "context_id": str(grant.context_id) if grant.context_id else None,
        }
        bootstrap_json = mark_safe(json.dumps(bootstrap_data))
        response = render(
            request,
            ["index.html", "lti/launch_bootstrap.html"],
            {"bootstrap_json": bootstrap_json},
        )
        response["Content-Security-Policy"] = _lms_frame_policy()
        binding = matching_correlation_value(raw_cookie, attempt.browser_binding_hash)
        if binding:
            clear_correlation_cookie(response, request, raw_cookie, binding)
        request.session[SESSION_GRANT_KEY] = str(grant.pk)
        request.session.save()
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

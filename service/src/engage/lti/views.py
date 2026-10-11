from __future__ import annotations

import json
import logging

from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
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
    return request.POST.get(name) or request.GET.get(name) or ""


def _invalid(message: str = "Invalid LTI request") -> HttpResponse:
    return HttpResponseBadRequest(message)


@csrf_exempt
@xframe_options_exempt
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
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
        # The cookie is intentionally multi-valued so two launch tabs do not invalidate
        # one another.
        set_correlation_cookie(
            response,
            request,
            append_correlation_binding(
                request.COOKIES.get(CORRELATION_COOKIE), transaction_data.browser_binding
            ),
        )
        return response
    except LTIError:
        return _invalid()


@csrf_exempt
@xframe_options_exempt
@sensitive_post_parameters()
@sensitive_variables()
@require_POST
def launch_view(request: HttpRequest) -> HttpResponse:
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
        bootstrap_json = json.dumps(bootstrap_data)
        response = render(
            request,
            "lti/launch_bootstrap.html",
            {"bootstrap_json": bootstrap_json},
        )
        binding = matching_correlation_value(raw_cookie, attempt.browser_binding_hash)
        if binding:
            clear_correlation_cookie(response, request, raw_cookie, binding)
        # Keep the grant only in the server-side session; its opaque UUID is not sent to
        # the browser as a query parameter or written to logs.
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

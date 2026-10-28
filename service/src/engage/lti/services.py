"""LTI 1.3 service functions for OIDC flow, launch validation, and session grants."""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

from engage.accounts.models import User

from .models import (
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
    PendingLaunch,
)

ATTEMPT_TTL = timedelta(minutes=5)
SESSION_TTL = timedelta(hours=8)
ELEVATED_ROLE_TTL = timedelta(minutes=30)
CORRELATION_COOKIE = "engage_lti_correlation"
SESSION_GRANT_KEY = "engage_launch_grant_id"
MAX_CORRELATION_BINDINGS = 8
LAUNCH_PATH = "/lti/launch/"
JWKS_CONNECT_TIMEOUT = 3.0
JWKS_READ_TIMEOUT = 5.0

LTI_VERSION_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/version"
LTI_MESSAGE_TYPE_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/message_type"
LTI_DEPLOYMENT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
LTI_RESOURCE_LINK_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/resource_link"
LTI_TARGET_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"
LTI_ROLES_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/roles"
LTI_CONTEXT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/context"
RESOURCE_LAUNCH_MESSAGE = "LtiResourceLinkRequest"
ROLE_PREFIX = "http://purl.imsglobal.org/vocab/lis/v2/membership#"
HTTPS_ROLE_PREFIX = "https://purl.imsglobal.org/vocab/lis/v2/membership#"
SYSTEM_ROLE_PREFIX = "http://purl.imsglobal.org/vocab/lis/v2/system/person#"
HTTPS_SYSTEM_ROLE_PREFIX = "https://purl.imsglobal.org/vocab/lis/v2/system/person#"
INSTITUTION_ROLE_PREFIX = "http://purl.imsglobal.org/vocab/lis/v2/institution/person#"
HTTPS_INSTITUTION_ROLE_PREFIX = "https://purl.imsglobal.org/vocab/lis/v2/institution/person#"
_ROLE_PREFIXES = (ROLE_PREFIX, HTTPS_ROLE_PREFIX)
_ADMIN_ROLE_PREFIXES = (
    ROLE_PREFIX,
    HTTPS_ROLE_PREFIX,
    SYSTEM_ROLE_PREFIX,
    HTTPS_SYSTEM_ROLE_PREFIX,
    INSTITUTION_ROLE_PREFIX,
    HTTPS_INSTITUTION_ROLE_PREFIX,
)
RECOGNIZED_LEAF_ROLES = frozenset(
    (
        "Administrator",
        "ContentDeveloper",
        "Instructor",
        "Learner",
        "Manager",
        "Mentor",
        "Member",
        "Observer",
        "Student",
        "TeachingAssistant",
    )
)
CANONICAL_ADMINISTRATOR_ROLES = frozenset(
    f"{prefix}Administrator" for prefix in _ADMIN_ROLE_PREFIXES
) | frozenset(["Administrator"])
CANONICAL_INSTRUCTOR_ROLES = frozenset(
    f"{prefix}Instructor" for prefix in _ADMIN_ROLE_PREFIXES
) | frozenset(["Instructor"])
TEACHING_ASSISTANT_ROLES = frozenset(
    f"{prefix}TeachingAssistant" for prefix in _ADMIN_ROLE_PREFIXES
) | frozenset(
    [
        "TeachingAssistant",
        "http://purl.imsglobal.org/vocab/lis/v2/membership/TeachingAssistant#TeachingAssistant",
        "https://purl.imsglobal.org/vocab/lis/v2/membership/TeachingAssistant#TeachingAssistant",
    ]
)
ELEVATED_ROLES = (
    CANONICAL_ADMINISTRATOR_ROLES | CANONICAL_INSTRUCTOR_ROLES | TEACHING_ASSISTANT_ROLES
)
RECOGNIZED_ROLES = (
    frozenset(f"{prefix}{role}" for prefix in _ROLE_PREFIXES for role in RECOGNIZED_LEAF_ROLES)
    | frozenset(
        f"{prefix}{role}"
        for prefix in _ADMIN_ROLE_PREFIXES
        for role in ("Administrator", "Instructor", "TeachingAssistant")
    )
    | RECOGNIZED_LEAF_ROLES
    | TEACHING_ASSISTANT_ROLES
)


def normalize_role(role: str) -> str:
    """Normalize role string by extracting leaf name to support sub-roles and simple names.

    Args:
        role: Raw role URI or leaf name string.

    Returns:
        Canonical role URI or accepted leaf name.
    """
    if role in RECOGNIZED_ROLES and (
        role.startswith(ROLE_PREFIX)
        or role.startswith(HTTPS_ROLE_PREFIX)
        or role.startswith(SYSTEM_ROLE_PREFIX)
        or role.startswith(HTTPS_SYSTEM_ROLE_PREFIX)
        or role.startswith(INSTITUTION_ROLE_PREFIX)
        or role.startswith(HTTPS_INSTITUTION_ROLE_PREFIX)
    ):
        return role
    leaf = role.split("/")[-1].split("#")[-1]
    canonical = f"{ROLE_PREFIX}{leaf}"
    if canonical in RECOGNIZED_ROLES:
        return canonical
    if leaf in RECOGNIZED_ROLES:
        return leaf
    return role


class LTIError(Exception):
    """Base class for expected, non-sensitive LTI failures."""


class RegistrationNotFound(LTIError):  # noqa: N818
    """Raised when an LTI registration cannot be found for given issuer and client ID."""


class LTIValidationError(LTIError):
    """Raised when an incoming LTI message fails validation or claim checks."""


def has_elevated_role(grant: LaunchGrant | object) -> bool:
    """Return whether a grant contains a canonical elevated LTI role.

    Args:
        grant: A LaunchGrant instance or object with recognized_roles attribute.

    Returns:
        True if the grant contains an elevated role, False otherwise.
    """
    roles = getattr(grant, "recognized_roles", ())
    return isinstance(roles, (list, tuple, set)) and bool(ELEVATED_ROLES.intersection(roles))


def launch_grant_is_valid_for_context(
    grant: object,
    actor: object,
    context: object,
    *,
    current_session_key: str | None,
    now: datetime | None = None,
) -> bool:
    """Check the full browser-bound authority required for a course mutation.

    Args:
        grant: The candidate LaunchGrant object.
        actor: The acting User object.
        context: The target LTIContext object.
        current_session_key: Stored digest of the active session key, i.e. the form kept on
            LaunchGrant.session_key (see _digest).
        now: Optional reference timestamp.

    Returns:
        True if the grant provides valid, unrevoked authority, False otherwise.
    """
    current = now or timezone.now()
    if not current_session_key or getattr(grant, "session_key", None) != current_session_key:
        return False
    if getattr(grant, "user_id", None) != getattr(actor, "pk", None):
        return False

    context_id = getattr(context, "pk", None)
    deployment = getattr(context, "deployment", None)
    deployment_id = getattr(context, "deployment_id", None)
    if (
        getattr(grant, "context_id", None) != context_id
        or context_id is None
        or deployment is None
        or deployment_id is None
        or getattr(grant, "deployment_id", None) != deployment_id
        or getattr(deployment, "registration_id", None) != getattr(grant, "registration_id", None)
    ):
        return False

    grant_context = getattr(grant, "context", None)
    grant_deployment = getattr(grant, "deployment", None)
    registration = getattr(grant, "registration", None)
    if (
        grant_context is None
        or getattr(grant_context, "deployment_id", None) != deployment_id
        or grant_deployment is None
        or getattr(grant_deployment, "registration_id", None)
        != getattr(grant, "registration_id", None)
        or registration is None
        or not getattr(registration, "enabled", False)
    ):
        return False
    if getattr(grant, "revoked_at", None) is not None:
        return False

    expires_at = getattr(grant, "expires_at", None)
    elevated_expires_at = getattr(grant, "elevated_role_expires_at", None)
    return bool(
        expires_at is not None
        and expires_at > current
        and elevated_expires_at is not None
        and elevated_expires_at > current
    )


def load_launch_grant(request: HttpRequest, *, require_elevated: bool = True) -> LaunchGrant:
    """Load the grant bound to this authenticated browser session.

    The session contains only an opaque UUID. Every binding is checked again at
    the request boundary so callers do not accidentally treat an ambient session
    value as course authority.

    Args:
        request: The incoming HTTP request.
        require_elevated: Whether to require elevated role permissions.

    Returns:
        The validated LaunchGrant bound to the active session.

    Raises:
        PermissionDenied: If the session has no valid, unexpired grant.
    """
    if not getattr(request.user, "is_authenticated", False):
        raise PermissionDenied("An authenticated LTI launch is required.")
    session = getattr(request, "session", None)
    if session is None:
        raise PermissionDenied("An LTI session is required.")
    raw_grant_id = session.get(SESSION_GRANT_KEY)
    try:
        grant_id = uuid.UUID(str(raw_grant_id))
    except (AttributeError, TypeError, ValueError):
        raise PermissionDenied("A valid LTI launch is required.") from None

    grant = (
        LaunchGrant.objects.select_related("context", "deployment", "registration")
        .filter(pk=grant_id)
        .first()
    )
    now = timezone.now()
    if (
        grant is None
        or grant.user_id != request.user.pk
        or not session.session_key
        or grant.session_key != _digest(session.session_key)
        or grant.context_id is None
        or grant.deployment_id is None
        or grant.context is None
        or grant.context.deployment_id != grant.deployment_id
        or grant.deployment.registration_id != grant.registration_id
        or not grant.registration.enabled
        or grant.revoked_at is not None
        or grant.expires_at <= now
    ):
        raise PermissionDenied("The LTI launch is no longer valid.")
    if require_elevated and (
        not has_elevated_role(grant)
        or grant.elevated_role_expires_at is None
        or grant.elevated_role_expires_at <= now
    ):
        raise PermissionDenied("An elevated LTI launch is required.")
    return grant


@dataclass(frozen=True)
class OIDCTransaction:
    """Ephemeral state data for an in-flight OIDC authentication request."""

    state: str
    nonce: str
    browser_binding: str
    attempt: OIDCLoginAttempt


@dataclass(frozen=True)
class ValidatedLaunch:
    """Structured data extracted from a validated LTI 1.3 resource link launch."""

    subject: str
    deployment_id: str
    resource_link_id: str
    recognized_roles: tuple[str, ...]
    expected_target: str
    display_name: str
    context_id: str | None
    context_title: str
    context_label: str
    context_type: tuple[str, ...]
    email: str | None = None


def _digest(value: str) -> str:
    """Compute the SHA-256 hexadecimal digest of a string value.

    Args:
        value: Input string to hash.

    Returns:
        Hexadecimal SHA-256 digest string.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def resolve_registration(issuer: str, client_id: str) -> LTIRegistration:
    """Resolve configured issuer/client pair, or single candidate when client_id is empty.

    Args:
        issuer: LTI issuer URL string.
        client_id: Client identifier string.

    Returns:
        The matched LTIRegistration instance.

    Raises:
        RegistrationNotFound: If no unique enabled registration is found.
    """
    if not client_id:
        candidates = LTIRegistration.objects.filter(issuer=issuer, enabled=True)
        if candidates.count() == 1:
            candidate = candidates.first()
            if candidate is not None:
                return candidate
        raise RegistrationNotFound
    try:
        return LTIRegistration.objects.get(issuer=issuer, client_id=client_id, enabled=True)
    except LTIRegistration.DoesNotExist as exc:
        raise RegistrationNotFound from exc


def normalize_target(request: HttpRequest, target: str) -> str:
    """Accept only a same-origin absolute or root-relative target URI.

    Args:
        request: The incoming HTTP request.
        target: Target URI string.

    Returns:
        Normalized absolute URI string.

    Raises:
        LTIValidationError: If the target is not same-origin or is invalid.
    """
    target = target.strip()
    if not target or "#" in target:
        raise LTIValidationError
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme != request.scheme or parsed.netloc != request.get_host():
            raise LTIValidationError
        return target
    if not target.startswith("/") or target.startswith("//"):
        raise LTIValidationError
    return request.build_absolute_uri(target)


def create_oidc_transaction(
    registration: LTIRegistration, expected_target: str
) -> OIDCTransaction:
    """Create a persistent OIDC login attempt with cryptographic secrets.

    Args:
        registration: The LTIRegistration for the target platform.
        expected_target: Target URI intended for post-launch redirection.

    Returns:
        OIDCTransaction containing raw tokens and the saved attempt model.
    """
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    browser_binding = secrets.token_urlsafe(32)
    attempt = OIDCLoginAttempt.objects.create(
        registration=registration,
        state_hash=_digest(state),
        nonce_hash=_digest(nonce),
        browser_binding_hash=_digest(browser_binding),
        expected_target=expected_target,
        expires_at=timezone.now() + ATTEMPT_TTL,
    )
    return OIDCTransaction(state, nonce, browser_binding, attempt)


def authorization_url(
    registration: LTIRegistration,
    request: HttpRequest,
    transaction_data: OIDCTransaction,
    *,
    login_hint: str = "",
    lti_message_hint: str = "",
) -> str:
    """Build the platform authorization URL with OIDC launch query parameters.

    Args:
        registration: Target platform registration.
        request: Incoming HTTP request.
        transaction_data: Active OIDCTransaction data.
        login_hint: Platform login hint parameter.
        lti_message_hint: Platform message hint parameter.

    Returns:
        Complete authorization URL string.
    """
    params = {
        "iss": registration.issuer,
        "client_id": registration.client_id,
        "redirect_uri": request.build_absolute_uri(LAUNCH_PATH),
        "response_type": "id_token",
        "response_mode": "form_post",
        "scope": "openid",
        "state": transaction_data.state,
        "nonce": transaction_data.nonce,
        "target_link_uri": transaction_data.attempt.expected_target,
    }
    if login_hint:
        params["login_hint"] = login_hint
    if lti_message_hint:
        params["lti_message_hint"] = lti_message_hint
    separator = "&" if "?" in registration.auth_login_url else "?"
    return f"{registration.auth_login_url}{separator}{urlencode(params)}"


def correlation_values(raw_cookie: str | None) -> list[str]:
    """Parse comma-separated binding values from the correlation cookie.

    Args:
        raw_cookie: Raw correlation cookie string or None.

    Returns:
        List of binding value strings.
    """
    if not raw_cookie:
        return []
    return [value for value in raw_cookie.split(",") if value]


def append_correlation_binding(raw_cookie: str | None, binding: str) -> str:
    """Append a new correlation binding to the cookie, capping at maximum retained bindings.

    Args:
        raw_cookie: Existing cookie string or None.
        binding: New binding string to append.

    Returns:
        Updated comma-separated cookie string.
    """
    values = [value for value in correlation_values(raw_cookie) if value != binding]
    values.append(binding)
    return ",".join(values[-MAX_CORRELATION_BINDINGS:])


def correlation_matches(raw_cookie: str | None, expected_hash: str) -> bool:
    """Check whether any correlation binding in the cookie matches the expected hash.

    Args:
        raw_cookie: Cookie string or None.
        expected_hash: Expected SHA-256 hash digest string.

    Returns:
        True if any binding digest matches, False otherwise.
    """
    return any(
        hmac.compare_digest(_digest(value), expected_hash)
        for value in correlation_values(raw_cookie)
    )


def matching_correlation_value(raw_cookie: str | None, expected_hash: str) -> str | None:
    """Find the specific binding value in the cookie matching the expected hash.

    Args:
        raw_cookie: Cookie string or None.
        expected_hash: Expected SHA-256 hash digest string.

    Returns:
        The matched binding string, or None if no match found.
    """
    for value in correlation_values(raw_cookie):
        if hmac.compare_digest(_digest(value), expected_hash):
            return value
    return None


def remove_correlation_binding(raw_cookie: str | None, binding: str) -> str:
    """Remove a specific correlation binding value from the cookie string.

    Args:
        raw_cookie: Existing cookie string or None.
        binding: Binding string to remove.

    Returns:
        Updated comma-separated cookie string.
    """
    return ",".join(value for value in correlation_values(raw_cookie) if value != binding)


def set_correlation_cookie(response: HttpResponse, request: HttpRequest, value: str) -> None:
    """Set the correlation cookie on the HTTP response with secure defaults.

    Args:
        response: Outgoing HTTP response.
        request: Incoming HTTP request.
        value: Cookie string value.
    """
    secure = request.is_secure()
    response.set_cookie(
        CORRELATION_COOKIE,
        value,
        max_age=int(ATTEMPT_TTL.total_seconds()),
        httponly=True,
        secure=secure,
        samesite="None" if secure else "Lax",
        path="/",
    )


def clear_correlation_cookie(
    response: HttpResponse, request: HttpRequest, raw_cookie: str | None, binding: str
) -> None:
    """Remove a single binding from the cookie, deleting the cookie if no bindings remain.

    Args:
        response: Outgoing HTTP response.
        request: Incoming HTTP request.
        raw_cookie: Existing cookie string or None.
        binding: Binding string to clear.
    """
    remaining = remove_correlation_binding(raw_cookie, binding)
    if remaining:
        set_correlation_cookie(response, request, remaining)
    else:
        response.delete_cookie(
            CORRELATION_COOKIE,
            path="/",
            samesite="None" if request.is_secure() else "Lax",
        )


class DatabaseLaunchSessionService:
    """PyLTI adapter backed by the hashed OIDC attempt instead of Django session data."""

    def __init__(self, request: HttpRequest) -> None:
        """Initialize session service with request reference.

        Args:
            request: The incoming HTTP request.
        """
        self.request = request

    def _attempt(self, state: str, nonce: str | None = None) -> OIDCLoginAttempt | None:
        """Look up the valid OIDC attempt matching state and optional nonce.

        Args:
            state: The OIDC state parameter.
            nonce: Optional nonce parameter to match.

        Returns:
            The matched OIDCLoginAttempt or None if invalid or expired.
        """
        if not state:
            return None
        filters: dict[str, Any] = {
            "state_hash": _digest(state),
            "consumed_at__isnull": True,
            "expires_at__gt": timezone.now(),
        }
        if nonce is not None:
            filters["nonce_hash"] = _digest(nonce)
        try:
            attempt = OIDCLoginAttempt.objects.get(**filters)
        except OIDCLoginAttempt.DoesNotExist:
            return None
        if not correlation_matches(
            self.request.COOKIES.get(CORRELATION_COOKIE), attempt.browser_binding_hash
        ):
            return None
        return attempt

    def check_state_is_valid(self, state: str, _id_token_hash: str) -> bool:
        """Check whether state token corresponds to an active login attempt.

        Args:
            state: State string.
            _id_token_hash: Unused ID token hash.

        Returns:
            True if state is valid, False otherwise.
        """
        return self._attempt(state) is not None

    def check_nonce(self, nonce: str) -> bool:
        """Check whether nonce corresponds to the active login attempt.

        Args:
            nonce: Nonce string.

        Returns:
            True if nonce is valid, False otherwise.
        """
        return self._attempt(self.request.POST.get("state", ""), nonce) is not None

    def save_launch_data(self, _key: str, _jwt_body: dict[str, Any]) -> None:
        """No-op stub for PyLTI compatibility; Engage does not persist raw launch claims.

        Args:
            _key: Unused storage key.
            _jwt_body: Unused JWT claims dictionary.
        """
        return None

    def set_state_valid(self, _state: str, _id_token_hash: str) -> None:
        """No-op stub for PyLTI compatibility; OIDCLoginAttempt is authoritative.

        Args:
            _state: Unused state string.
            _id_token_hash: Unused ID token hash.
        """
        return None


def _tool_config(registration: LTIRegistration) -> Any:
    """Build PyLTI config from DB values; JWT key URLs are never taken from a token.

    Args:
        registration: The target LTIRegistration instance.

    Returns:
        ToolConfDict instance configured for PyLTI.

    Raises:
        LTIValidationError: If pylti1p3 is not installed or importable.
    """
    try:
        from pylti1p3.tool_config import ToolConfDict
    except ImportError as exc:
        raise LTIValidationError from exc

    deployment_ids = list(
        LTIDeployment.objects.filter(registration=registration).values_list(
            "deployment_id", flat=True
        )
    )
    return ToolConfDict(
        {
            registration.issuer: [
                {
                    "default": True,
                    "client_id": registration.client_id,
                    "auth_login_url": registration.auth_login_url,
                    "auth_token_url": registration.auth_token_url,
                    "key_set_url": registration.jwks_url,
                    "deployment_ids": deployment_ids,
                }
            ]
        }
    )


def validate_signed_launch(request: HttpRequest, registration: LTIRegistration) -> dict[str, Any]:
    """Delegate JWT signature and protocol verification to PyLTI1p3.

    Args:
        request: The incoming HTTP POST request.
        registration: The active LTIRegistration.

    Returns:
        Dictionary of validated launch claims.

    Raises:
        LTIValidationError: If signature verification or claim extraction fails.
    """
    try:
        import requests
        from pylti1p3.contrib.django import DjangoMessageLaunch

        class BoundedRequestsSession(requests.Session):
            """Requests session with strict timeouts for JWKS fetching."""

            def request(
                self, method: str, url: str | bytes, *args: Any, **kwargs: Any
            ) -> requests.Response:
                """Send request with enforced timeout values."""
                kwargs["timeout"] = (JWKS_CONNECT_TIMEOUT, JWKS_READ_TIMEOUT)
                return super().request(method, url, *args, **kwargs)

        class EngageMessageLaunch(DjangoMessageLaunch):
            """MessageLaunch subclass that handles multi-audience client resolution."""

            def get_client_id(self) -> str:
                """Resolve authorized party client ID when multiple audiences are present."""
                body: dict[str, Any] = dict(self._get_jwt_body())
                audience = body.get("aud")
                if isinstance(audience, list) and len(audience) > 1 and body.get("azp"):
                    return str(body["azp"])
                return str(super().get_client_id())

        launch = EngageMessageLaunch(
            request,
            _tool_config(registration),
            session_service=DatabaseLaunchSessionService(request),
            requests_session=BoundedRequestsSession(),
        )
        claims = launch.get_launch_data()
    except Exception as exc:
        raise LTIValidationError from exc
    if not isinstance(claims, dict):
        raise LTIValidationError
    return dict(claims)


def _required_string(claims: dict[str, Any], key: str, *, max_length: int = 2048) -> str:
    """Extract and validate a required string claim.

    Args:
        claims: Dictionary of claims.
        key: Claim key name.
        max_length: Maximum allowed string length.

    Returns:
        The validated string value.

    Raises:
        LTIValidationError: If missing, not a string, empty, or exceeds max_length.
    """
    value = claims.get(key)
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise LTIValidationError
    return value


def _optional_string(value: Any, *, max_length: int) -> str:
    """Extract and validate an optional string value.

    Args:
        value: Candidate value or None.
        max_length: Maximum allowed string length.

    Returns:
        The string value or empty string if None.

    Raises:
        LTIValidationError: If value is not a string or exceeds max_length.
    """
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_length:
        raise LTIValidationError
    return value


def _number_claim(claims: dict[str, Any], key: str) -> float:
    """Extract and validate a numeric claim.

    Args:
        claims: Dictionary of claims.
        key: Claim key name.

    Returns:
        Finite float value.

    Raises:
        LTIValidationError: If missing, non-numeric, boolean, or infinite.
    """
    value = claims.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LTIValidationError
    number = float(value)
    if not math.isfinite(number):
        raise LTIValidationError
    return number


def validate_launch_claims(
    claims: dict[str, Any],
    registration: LTIRegistration,
    attempt: OIDCLoginAttempt,
    *,
    now: datetime | None = None,
) -> ValidatedLaunch:
    """Apply the Engage-specific checks PyLTI cannot know about.

    Args:
        claims: Raw verified JWT claims dictionary.
        registration: The active LTIRegistration instance.
        attempt: The corresponding OIDCLoginAttempt model.
        now: Optional reference timestamp.

    Returns:
        ValidatedLaunch structured data.

    Raises:
        LTIValidationError: If any claim validation check fails.
    """
    if claims.get("iss") != registration.issuer:
        raise LTIValidationError

    audience = claims.get("aud")
    if isinstance(audience, str):
        audiences = [audience]
    elif isinstance(audience, list) and all(isinstance(item, str) for item in audience):
        audiences = audience
    else:
        raise LTIValidationError
    if registration.client_id not in audiences:
        raise LTIValidationError
    azp = claims.get("azp")
    if azp is not None and azp != registration.client_id:
        raise LTIValidationError
    if len(audiences) > 1 and azp != registration.client_id:
        raise LTIValidationError

    current = (now or timezone.now()).timestamp()
    expires_at = _number_claim(claims, "exp")
    issued_at = _number_claim(claims, "iat")
    if expires_at <= current or issued_at > current + 60 or expires_at <= issued_at:
        raise LTIValidationError
    if "nbf" in claims and _number_claim(claims, "nbf") > current + 60:
        raise LTIValidationError

    if claims.get(LTI_VERSION_CLAIM) != "1.3.0":
        raise LTIValidationError
    if claims.get(LTI_MESSAGE_TYPE_CLAIM) != RESOURCE_LAUNCH_MESSAGE:
        raise LTIValidationError
    if not hmac.compare_digest(
        _digest(_required_string(claims, "nonce", max_length=512)), attempt.nonce_hash
    ):
        raise LTIValidationError
    expected_target = _required_string(claims, LTI_TARGET_CLAIM)
    if not hmac.compare_digest(expected_target, attempt.expected_target):
        raise LTIValidationError

    deployment_id = _required_string(claims, LTI_DEPLOYMENT_CLAIM, max_length=255)
    resource_link = claims.get(LTI_RESOURCE_LINK_CLAIM)
    if not isinstance(resource_link, dict):
        raise LTIValidationError
    resource_link_id = _required_string(resource_link, "id", max_length=512)

    roles = claims.get(LTI_ROLES_CLAIM)
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        raise LTIValidationError
    normalized = []
    for role in roles:
        norm = normalize_role(role)
        if norm in RECOGNIZED_ROLES:
            normalized.append(norm)
        elif role in RECOGNIZED_ROLES:
            normalized.append(role)
    recognized_roles = tuple(sorted(set(normalized)))

    context = claims.get(LTI_CONTEXT_CLAIM)
    if context is not None and not isinstance(context, dict):
        raise LTIValidationError
    context_id = None
    context_title = ""
    context_label = ""
    context_type: tuple[str, ...] = ()
    if context is not None:
        context_id = _required_string(context, "id", max_length=512)
        context_title = _optional_string(context.get("title"), max_length=500)
        context_label = _optional_string(context.get("label"), max_length=255)
        raw_context_type = context.get("type")
        if raw_context_type is None:
            raw_context_type = []
        elif isinstance(raw_context_type, str):
            raw_context_type = [raw_context_type]
        elif not isinstance(raw_context_type, list) or not all(
            isinstance(value, str) for value in raw_context_type
        ):
            raise LTIValidationError
        context_type = tuple(raw_context_type)

    name = claims.get("name")
    if name is None:
        given = _optional_string(claims.get("given_name"), max_length=255)
        family = _optional_string(claims.get("family_name"), max_length=255)
        name = " ".join(part for part in (given, family) if part)
    display_name = _optional_string(name, max_length=255) or "LTI user"
    subject = _required_string(claims, "sub", max_length=512)
    email = _optional_string(claims.get("email"), max_length=254) or None
    return ValidatedLaunch(
        subject=subject,
        deployment_id=deployment_id,
        resource_link_id=resource_link_id,
        recognized_roles=recognized_roles,
        expected_target=expected_target,
        display_name=display_name,
        context_id=context_id,
        context_title=context_title,
        context_label=context_label,
        context_type=context_type,
        email=email,
    )


def _get_or_create_identity(
    registration: LTIRegistration, launch: ValidatedLaunch, now: datetime
) -> LTIIdentity:
    """Retrieve or create an LTIIdentity mapping for the validated launch.

    A new (registration, subject) always gets a new user. The LMS email is stored
    on that user only when no other user holds it, and is never written onto an
    existing user, so a launch cannot take over an account by sharing its email.

    Args:
        registration: Locked LTIRegistration instance.
        launch: ValidatedLaunch data.
        now: Current timestamp.

    Returns:
        The active LTIIdentity model instance.

    Raises:
        LTIValidationError: If the associated user account is inactive.
    """
    identity = (
        LTIIdentity.objects.select_for_update()
        .select_related("user")
        .filter(registration=registration, subject=launch.subject)
        .first()
    )
    if identity is None:
        email = launch.email
        # shortcut: check-then-insert can race a concurrent first launch with the same
        # email into an IntegrityError; upgrade to a savepoint retry if that is observed.
        if email and User.objects.filter(email__iexact=email).exists():
            email = None
        user = User.objects.create_user(email=email, display_name=launch.display_name)
        identity = LTIIdentity.objects.create(
            registration=registration,
            subject=launch.subject,
            user=user,
        )
    elif not identity.user.is_active:
        raise LTIValidationError
    else:
        identity.last_seen_at = now
        identity.save(update_fields=["last_seen_at"])
    return identity


def complete_launch(
    request: HttpRequest,
    registration: LTIRegistration,
    attempt_id: uuid.UUID | str,
    launch: ValidatedLaunch,
) -> tuple[LaunchGrant, str]:
    """Consume the OIDC transaction and create one session-bound grant atomically.

    Args:
        request: Incoming HTTP request.
        registration: Target LTIRegistration.
        attempt_id: Primary key of the OIDCLoginAttempt.
        launch: ValidatedLaunch parameters.

    Returns:
        Tuple of (new LaunchGrant instance, old session key string).

    Raises:
        LTIValidationError: If verification fails or attempt is consumed/expired.
    """
    request.session.save()
    old_session_key = request.session.session_key
    if not old_session_key:
        raise LTIValidationError
    now = timezone.now()
    with transaction.atomic():
        locked_registration = LTIRegistration.objects.select_for_update().get(pk=registration.pk)
        if not locked_registration.enabled:
            raise LTIValidationError
        attempt = OIDCLoginAttempt.objects.select_for_update().get(pk=attempt_id)
        if (
            attempt.registration_id != locked_registration.pk
            or attempt.consumed_at is not None
            or attempt.expires_at <= now
        ):
            raise LTIValidationError
        try:
            deployment = LTIDeployment.objects.get(
                registration=locked_registration, deployment_id=launch.deployment_id
            )
        except LTIDeployment.DoesNotExist as exc:
            raise LTIValidationError from exc
        if not correlation_matches(
            request.COOKIES.get(CORRELATION_COOKIE), attempt.browser_binding_hash
        ):
            raise LTIValidationError

        identity = _get_or_create_identity(locked_registration, launch, now)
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

        LaunchGrant.objects.filter(
            session_key=_digest(old_session_key), revoked_at__isnull=True
        ).update(revoked_at=now)
        auth_login(request, identity.user, backend="django.contrib.auth.backends.ModelBackend")
        request.session.cycle_key()
        request.session.set_expiry(int(SESSION_TTL.total_seconds()))
        session_key = request.session.session_key
        if not session_key:
            raise LTIValidationError
        elevated_expiry = (
            now + ELEVATED_ROLE_TTL
            if ELEVATED_ROLES.intersection(launch.recognized_roles)
            else None
        )
        grant = LaunchGrant.objects.create(
            user=identity.user,
            session_key=_digest(session_key),
            registration=locked_registration,
            deployment=deployment,
            context=context,
            resource_link_id=launch.resource_link_id,
            recognized_roles=list(launch.recognized_roles),
            expires_at=now + SESSION_TTL,
            elevated_role_expires_at=elevated_expiry,
        )
        attempt.consumed_at = now
        attempt.save(update_fields=["consumed_at"])
    return grant, old_session_key


def issue_launch_grant(
    request: HttpRequest,
    pending: PendingLaunch,
    user: User,
) -> LaunchGrant:
    """Establish authenticated session and issue a session-bound LaunchGrant.

    Preserves other context grants within the same browser session so multi-course
    workflows in separate tabs remain active. Revokes previous session state only
    when the authenticated user identity actually changes.

    Args:
        request: The incoming HTTP request.
        pending: The validated PendingLaunch instance.
        user: The authenticated User to bind to the launch grant.

    Returns:
        The newly created LaunchGrant instance.
    """
    old_key = getattr(request.session, "session_key", None)
    old_digest = _digest(old_key) if old_key else None

    if getattr(request.user, "is_authenticated", False) and request.user.pk != user.pk:
        if old_digest:
            LaunchGrant.objects.filter(
                session_key=old_digest, revoked_at__isnull=True
            ).update(revoked_at=timezone.now())
        auth_logout(request)
        old_key = None
        old_digest = None

    if not (getattr(request.user, "is_authenticated", False) and request.user.pk == user.pk):
        auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session.cycle_key()
    request.session.set_expiry(int(SESSION_TTL.total_seconds()))

    session_key = request.session.session_key
    if not session_key:
        request.session.save()
        session_key = request.session.session_key or ""
    session_digest = _digest(session_key)

    if old_digest and old_digest != session_digest:
        LaunchGrant.objects.filter(
            session_key=old_digest, user=user, revoked_at__isnull=True
        ).update(session_key=session_digest)

    now = timezone.now()
    recognized = set(pending.recognized_roles) if pending.recognized_roles else set()
    elevated_expiry = now + ELEVATED_ROLE_TTL if ELEVATED_ROLES.intersection(recognized) else None

    grant = LaunchGrant.objects.create(
        user=user,
        session_key=session_digest,
        registration=pending.registration,
        deployment=pending.deployment,
        context=pending.context,
        resource_link_id=pending.resource_link_id,
        recognized_roles=list(pending.recognized_roles),
        expires_at=now + SESSION_TTL,
        elevated_role_expires_at=elevated_expiry,
    )
    request.session[SESSION_GRANT_KEY] = str(grant.pk)
    request.session.modified = True
    return grant


def grant_for_context(
    request: HttpRequest,
    context_id: uuid.UUID | str,
) -> LaunchGrant | None:
    """Retrieve the active LaunchGrant for this session digest and target context.

    Args:
        request: The incoming HTTP request containing the user session.
        context_id: UUID or string primary key of the target LTIContext.

    Returns:
        Matching unrevoked, unexpired LaunchGrant or None.
    """
    if not getattr(request.user, "is_authenticated", False):
        return None

    session = getattr(request, "session", None)
    if not session or not session.session_key:
        return None

    try:
        target_uuid = (
            context_id if isinstance(context_id, uuid.UUID) else uuid.UUID(str(context_id))
        )
    except (AttributeError, TypeError, ValueError):
        return None

    session_digest = _digest(session.session_key)
    now = timezone.now()

    user = cast(User, request.user)
    return (
        LaunchGrant.objects.select_related("context", "deployment", "registration")
        .filter(
            session_key=session_digest,
            context_id=target_uuid,
            user=user,
            revoked_at__isnull=True,
            expires_at__gt=now,
            registration__enabled=True,
        )
        .first()
    )

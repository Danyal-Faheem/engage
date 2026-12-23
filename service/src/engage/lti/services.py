"""LTI 1.3 service functions for OIDC flow, launch validation, and session grants."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.utils import timezone

from engage.accounts.models import User
from engage.http_guard import (
    _DEFAULT_PORTS,
    _HOST_PATTERN,
    _is_ip_literal,
    ascii_host,
    normalize_site_url,
    origin_of,
    url_is_under_site,
)
from engage.identity.models import LoginProvider
from engage.imports.models import ImportBatch, ImportedPerson

from .models import (
    NAMELESS_LEARNER,
    DeepLinkSession,
    LaunchGrant,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
    PendingLaunch,
    RegistrationInvite,
)
from .provider_sites import (
    CANVAS_SHARED_ISSUER,
    provider_matches_registration_for_transfer,
    registration_supersede_key,
)
from .provider_sites import (
    normalized_site as _normalized_site,
)

logger = logging.getLogger(__name__)

ATTEMPT_TTL = timedelta(minutes=5)
INVITE_TTL = timedelta(hours=24)
INVITE_TOKEN_MAX_LENGTH = 128
PLACEHOLDER_PUBLIC_BASE_URL = "http://testserver"
SESSION_TTL = timedelta(hours=8)
ELEVATED_ROLE_TTL = timedelta(minutes=30)
CORRELATION_COOKIE = "engage_lti_correlation"
SESSION_GRANT_KEY = "engage_launch_grant_id"
MAX_CORRELATION_BINDINGS = 8
LAUNCH_PATH = "/lti/launch/"
JWKS_CONNECT_TIMEOUT = 3.0
JWKS_READ_TIMEOUT = 5.0
JWKS_MAX_BYTES = 256 * 1024
_CANVAS_COURSE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_-]{0,254}")
# Each key segment must hold a letter or digit, so "." and ".." can never be a path segment: a
# course key is placed in the courseware URL path, and dot segments would climb out of /courses/.
_OPENEDX_KEY_SEGMENT = r"(?=[A-Za-z0-9._~-]*[A-Za-z0-9])[A-Za-z0-9._~-]+"
_OPENEDX_COURSE_KEY = re.compile(
    rf"course-v1:{_OPENEDX_KEY_SEGMENT}\+{_OPENEDX_KEY_SEGMENT}\+{_OPENEDX_KEY_SEGMENT}"
    rf"|{_OPENEDX_KEY_SEGMENT}/{_OPENEDX_KEY_SEGMENT}/{_OPENEDX_KEY_SEGMENT}"
)

LTI_VERSION_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/version"
LTI_MESSAGE_TYPE_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/message_type"
LTI_DEPLOYMENT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
LTI_RESOURCE_LINK_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/resource_link"
LTI_TARGET_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"
LTI_ROLES_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/roles"
LTI_CONTEXT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/context"
LTI_CUSTOM_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/custom"
LTI_EXT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/ext"
LTI_NRPS_CLAIM = "https://purl.imsglobal.org/spec/lti-nrps/claim/namesroleservice"
LTI_AGS_CLAIM = "https://purl.imsglobal.org/spec/lti-ags/claim/endpoint"
LAUNCH_PRESENTATION_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/launch_presentation"
RESOURCE_LAUNCH_MESSAGE = "LtiResourceLinkRequest"
DEEP_LINKING_REQUEST_MESSAGE = "LtiDeepLinkingRequest"
DEEP_LINKING_RESPONSE_MESSAGE = "LtiDeepLinkingResponse"
DEEP_LINKING_SETTINGS_CLAIM = "https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings"
DEEP_LINKING_DATA_CLAIM = "https://purl.imsglobal.org/spec/lti-dl/claim/data"
DEEP_LINKING_CONTENT_ITEMS_CLAIM = "https://purl.imsglobal.org/spec/lti-dl/claim/content_items"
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


class ReplayError(LTIValidationError):
    """Raised when a single-use LTI login attempt or nonce is replayed."""


class PublicUrlNotConfiguredError(LTIError):
    """Raised when ENGAGE_PUBLIC_BASE_URL cannot be used to build registration URLs."""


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
    """Structured data extracted from a validated LTI 1.3 launch message."""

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
    message_type: str = RESOURCE_LAUNCH_MESSAGE
    engage_target: str = ""
    deep_linking: dict[str, Any] | None = None
    return_url: str = ""
    nrps_memberships_url: str = ""
    nrps_versions: tuple[str, ...] = ()
    ags_lineitems_url: str = ""
    ags_lineitem_url: str = ""
    ags_scopes: tuple[str, ...] = ()
    lms_course_id: str = ""
    lms_user_id: str = ""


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
    registrations = LTIRegistration.objects.select_related("login_provider")
    if not client_id:
        candidates = registrations.filter(issuer=issuer, enabled=True)
        if candidates.count() == 1:
            candidate = candidates.first()
            if candidate is not None:
                return candidate
        raise RegistrationNotFound
    try:
        return registrations.get(issuer=issuer, client_id=client_id, enabled=True)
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


def create_oidc_transaction(registration: LTIRegistration, expected_target: str) -> OIDCTransaction:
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
        "prompt": "none",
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

    The cookie is ``Secure; SameSite=None`` whenever DEBUG and ENGAGE_INSECURE_LOCAL are off or
    the request is https, because a production LMS may post the launch cross-site. Only DEBUG or
    ENGAGE_INSECURE_LOCAL on plain http (local dev, e2e, and plain-http Tutor installs) drops
    ``Secure`` and uses ``SameSite=Lax``. In CI, Linux WebKit was observed not to keep a Secure
    cookie set over http://localhost, while it kept the non-Secure Lax login cookie. Lax is still
    sent on the same-site launch POST and on the top-level continue navigation. SameSite=None
    without Secure is rejected by browsers, so Lax is the only option that works there.

    Args:
        response: Outgoing HTTP response.
        request: Incoming HTTP request.
        value: Cookie string value.
    """
    allow_insecure = settings.DEBUG or getattr(settings, "ENGAGE_INSECURE_LOCAL", False)
    secure = request.is_secure() or not allow_insecure
    response.set_cookie(
        CORRELATION_COOKIE,
        value,
        max_age=int(ATTEMPT_TTL.total_seconds()),
        httponly=True,
        secure=secure,
        samesite="None" if secure else "Lax",
        path="/",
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


def _jwks_session(registration: LTIRegistration) -> Any:  # noqa: ANN401
    """Build the HTTP session PyLTI1p3 uses to fetch the platform's key set.

    A registration that staff typed in by hand keeps the plain bounded session, because staff
    vouch for its URLs (an intranet LMS may legitimately sit on a private address). A
    dynamically registered one came from a platform operator, so its JWKS URL is fetched through
    the SSRF guard on every launch: public addresses only, the address pinned, no redirects and a
    size cap.

    Args:
        registration: The registration the launch belongs to.

    Returns:
        A ``requests.Session`` subclass.
    """
    import requests

    from engage.http_guard import (
        GuardError,
        ResponseTooLarge,
        guarded_request,
    )

    class BoundedRequestsSession(requests.Session):
        """Requests session with strict timeouts and disabled redirects for JWKS fetching."""

        def request(
            self, method: str, url: str | bytes, *args: Any, **kwargs: Any
        ) -> requests.Response:
            """Send request with enforced timeout values and redirects disabled."""
            kwargs["timeout"] = (JWKS_CONNECT_TIMEOUT, JWKS_READ_TIMEOUT)
            kwargs["allow_redirects"] = False
            return super().request(method, url, *args, **kwargs)

    class GuardedJwksSession(requests.Session):
        """Session whose only operation, GET, goes through the SSRF guard."""

        def request(
            self, method: str, url: str | bytes, *args: Any, **kwargs: Any
        ) -> requests.Response:
            """Fetch the key set through the guard and wrap it as a ``requests.Response``."""
            if method.upper() != "GET" or not isinstance(url, str):
                raise requests.exceptions.InvalidURL("Only guarded GET requests are allowed.")
            allow_private = bool(settings.DEBUG) and bool(
                getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False)
            )
            try:
                guarded = guarded_request(
                    "GET",
                    url,
                    max_bytes=JWKS_MAX_BYTES,
                    headers={"Accept": "application/json"},
                    allow_http=bool(settings.DEBUG),
                    allow_private=allow_private,
                    timeout=(JWKS_CONNECT_TIMEOUT, JWKS_READ_TIMEOUT),
                )
            except (GuardError, ResponseTooLarge) as exc:
                raise requests.exceptions.ConnectionError(
                    "The key set could not be fetched."
                ) from exc
            if guarded.status_code >= 400:
                raise requests.exceptions.HTTPError(
                    f"Key set request failed: {guarded.status_code}"
                )
            response = requests.Response()
            response.status_code = guarded.status_code
            response._content = guarded.body
            response._content_consumed = True
            response.url = url
            response.encoding = "utf-8"
            return response

    if (
        registration.source == LTIRegistration.Source.DYNAMIC
        and not registration.trusted_internal_jwks_url
    ):
        return GuardedJwksSession()
    return BoundedRequestsSession()


def _validate_signed_launch_pylti1p3(
    request: HttpRequest, registration: LTIRegistration
) -> dict[str, Any]:
    """Delegate JWT signature and protocol verification to PyLTI1p3."""
    try:
        from pylti1p3.contrib.django import DjangoMessageLaunch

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
            requests_session=_jwks_session(registration),
        )
        claims = launch.get_launch_data()
    except Exception as exc:
        raise LTIValidationError from exc
    if not isinstance(claims, dict):
        raise LTIValidationError
    return dict(claims)


def validate_signed_launch(request: HttpRequest, registration: LTIRegistration) -> dict[str, Any]:
    """Validate an inbound LTI launch according to ``settings.ENGAGE_LTI_VALIDATOR``.

    Args:
        request: The incoming HTTP POST request.
        registration: The active LTIRegistration.

    Returns:
        Dictionary of validated launch claims.

    Raises:
        LTIValidationError: If signature verification or claim extraction fails.
    """
    from . import validator

    mode = str(getattr(settings, "ENGAGE_LTI_VALIDATOR", "pyjwt") or "pyjwt").lower()
    if mode == "pylti1p3":
        return _validate_signed_launch_pylti1p3(request, registration)

    if mode == "dual":
        try:
            claims = validator.validate_signed_launch(request, registration)
        except LTIValidationError:
            try:
                _validate_signed_launch_pylti1p3(request, registration)
            except Exception:
                pass
            else:
                logger.warning(
                    "Dual LTI validator discrepancy: pyjwt rejected launch for registration=%s "
                    "while pylti1p3 accepted",
                    registration.pk,
                )
            raise

        try:
            legacy_claims = _validate_signed_launch_pylti1p3(request, registration)
        except Exception as exc:
            logger.warning(
                "Dual LTI validator discrepancy: pyjwt accepted launch for registration=%s "
                "while pylti1p3 raised %s",
                registration.pk,
                type(exc).__name__,
            )
        else:
            if legacy_claims.get("sub") != claims.get("sub"):
                logger.warning(
                    "Dual LTI validator discrepancy: subject mismatch for registration=%s",
                    registration.pk,
                )
        return claims

    return validator.validate_signed_launch(request, registration)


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


def _parse_url_origin(url: str) -> tuple[str, str, int] | None:
    """Parse an http/https URL into a validated ``(scheme, ascii_host, port)`` origin.

    Args:
        url: Candidate URL string.

    Returns:
        Normalized ``(scheme, host, port)`` tuple, or ``None`` if blank or malformed.
    """
    if (
        not isinstance(url, str)
        or not url
        or any(
            ord(char) <= 0x20 or ord(char) == 0x7F or char.isspace() or char == "\\" for char in url
        )
    ):
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if (
        scheme not in _DEFAULT_PORTS
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or not parsed.hostname
        or port == 0
    ):
        return None
    try:
        host = ascii_host(parsed.hostname)
    except UnicodeError:
        return None
    if not host or (not _HOST_PATTERN.fullmatch(host) and not _is_ip_literal(host)):
        return None
    return scheme, host, port or _DEFAULT_PORTS[scheme]


def _matches_issuer_site(
    raw: str,
    *,
    ret_scheme: str,
    ret_host: str,
    ret_port: int,
    normalized_issuer: str,
    iss_origin: tuple[str, str, int | None],
    allow_http: bool,
) -> str | None:
    """Check whether ``raw`` matches the registration issuer site rules.

    Args:
        raw: Validated return URL string.
        ret_scheme: Lower-cased scheme of ``raw``.
        ret_host: ASCII lower-cased host of ``raw``.
        ret_port: Effective integer port of ``raw``.
        normalized_issuer: Canonicalized registration issuer URL.
        iss_origin: ``(scheme, host, port)`` tuple for ``normalized_issuer``.
        allow_http: Whether plain HTTP is allowed when the issuer uses HTTP.

    Returns:
        ``None`` if matched, or ``"https"`` / ``"origin"`` failure category.
    """
    iss_scheme, iss_host, iss_port = iss_origin
    if ret_scheme == "http" and not (allow_http and iss_scheme == "http"):
        return "https"
    if ret_scheme != iss_scheme or ret_port != iss_port:
        return "origin"
    if _is_ip_literal(iss_host):
        if ret_host != iss_host:
            return "origin"
    elif ret_host != iss_host and not ret_host.endswith(f".{iss_host}"):
        return "origin"
    issuer_path = urlsplit(normalized_issuer).path
    if ret_host == iss_host and issuer_path and not url_is_under_site(raw, normalized_issuer):
        return "origin"
    return None


def _matches_exact_origin(
    raw: str,
    *,
    ret_scheme: str,
    ret_host: str,
    ret_port: int,
    candidate_url: str,
    issuer_origin: tuple[str, str, int | None],
    allow_http: bool,
    enforce_subpath: bool,
) -> tuple[str | None, bool]:
    """Check whether ``raw`` matches a distinct alternate candidate's exact origin.

    Args:
        raw: Validated return URL string.
        ret_scheme: Lower-cased scheme of ``raw``.
        ret_host: ASCII lower-cased host of ``raw``.
        ret_port: Effective integer port of ``raw``.
        candidate_url: Alternate platform URL (``auth_login_url`` or ``login_provider.base_url``).
        issuer_origin: ``(scheme, host, port)`` tuple of the registration issuer.
        allow_http: Whether plain HTTP is allowed when the candidate itself uses HTTP.
        enforce_subpath: Whether ``raw`` must also lie under ``candidate_url``'s path prefix.

    Returns:
        Tuple of ``(error_or_none, candidate_allows_http)`` where ``error_or_none`` is ``None``
        on match, ``"https"`` on protocol downgrade for matching host, or ``"origin"`` otherwise.
    """
    cand_origin = _parse_url_origin(candidate_url)
    if cand_origin is None or cand_origin == issuer_origin:
        return "origin", False
    cand_scheme, cand_host, _cand_port = cand_origin
    cand_allows_http = allow_http and cand_scheme == "http"
    if ret_scheme == "http" and not cand_allows_http:
        return ("https" if ret_host == cand_host else "origin"), cand_allows_http
    if (ret_scheme, ret_host, ret_port) != cand_origin:
        return "origin", cand_allows_http
    if enforce_subpath and not url_is_under_site(raw, candidate_url):
        return "origin", cand_allows_http
    return None, cand_allows_http


def _validate_issuer_return_url(
    raw: str,
    registration: LTIRegistration,
    *,
    allow_http: bool,
) -> str | None:
    """Validate that a return URL is well-formed and matches the registration's allowed origins.

    Args:
        raw: Candidate return URL string.
        registration: The LTIRegistration whose issuer, auth login URL, and optional login
            provider base URL constrain the allowed return origins.
        allow_http: Whether plain HTTP is allowed when the matched site itself uses HTTP.

    Returns:
        ``None`` when the URL is valid, or an error category (``"absolute"``,
        ``"https"``, or ``"origin"``) describing why it was rejected.
    """
    if (
        not isinstance(raw, str)
        or not raw
        or any(
            ord(char) <= 0x20 or ord(char) == 0x7F or char.isspace() or char == "\\" for char in raw
        )
    ):
        return "absolute"
    try:
        parsed = urlsplit(raw)
        ret_port = parsed.port
    except ValueError:
        return "absolute"
    ret_scheme = parsed.scheme.lower()
    if not ret_scheme or not parsed.netloc:
        return "absolute"
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or not parsed.hostname
        or ret_port == 0
    ):
        return "absolute"
    try:
        ret_host = ascii_host(parsed.hostname)
    except UnicodeError:
        return "absolute"
    if not ret_host or (not _HOST_PATTERN.fullmatch(ret_host) and not _is_ip_literal(ret_host)):
        return "absolute"

    try:
        normalized_issuer = normalize_site_url(registration.issuer)
        iss_origin = origin_of(normalized_issuer)
    except ValueError:
        return "origin"

    if ret_scheme not in _DEFAULT_PORTS:
        return "https"
    effective_ret_port = ret_port or _DEFAULT_PORTS[ret_scheme]

    issuer_err = _matches_issuer_site(
        raw,
        ret_scheme=ret_scheme,
        ret_host=ret_host,
        ret_port=effective_ret_port,
        normalized_issuer=normalized_issuer,
        iss_origin=iss_origin,
        allow_http=allow_http,
    )
    if issuer_err is None:
        return None

    candidates: list[tuple[str, bool]] = []
    if registration.auth_login_url:
        candidates.append((registration.auth_login_url, False))
    if (
        getattr(registration, "login_provider_id", None) is not None
        and registration.login_provider is not None
        and registration.login_provider.kind in LoginProvider.LMS_KINDS
    ):
        base_url = registration.login_provider.base_url
        if base_url:
            candidates.append((base_url, True))

    saw_https_downgrade = False
    any_http_candidate = bool(allow_http and iss_origin[0] == "http")
    for candidate_url, enforce_subpath in candidates:
        cand_err, cand_allows_http = _matches_exact_origin(
            raw,
            ret_scheme=ret_scheme,
            ret_host=ret_host,
            ret_port=effective_ret_port,
            candidate_url=candidate_url,
            issuer_origin=iss_origin,
            allow_http=allow_http,
            enforce_subpath=enforce_subpath,
        )
        if cand_err is None:
            return None
        any_http_candidate = any_http_candidate or cand_allows_http
        if cand_err == "https":
            saw_https_downgrade = True

    if ret_scheme == "http" and (saw_https_downgrade or not any_http_candidate):
        return "https"
    return issuer_err if issuer_err != "https" else "origin"


def _extract_safe_return_url(
    claims: Mapping[str, Any],
    registration: LTIRegistration,
) -> str:
    """Extract and validate an optional launch_presentation.return_url claim.

    Args:
        claims: Raw verified JWT claims mapping.
        registration: The LTIRegistration whose issuer constrains the allowed origin.

    Returns:
        The validated return_url string, or an empty string when missing or disallowed.
    """
    lp = claims.get(LAUNCH_PRESENTATION_CLAIM)
    if not isinstance(lp, dict):
        return ""
    raw_value = lp.get("return_url")
    if not isinstance(raw_value, str) or not raw_value or len(raw_value) > 2048:
        return ""
    allow_http = bool(settings.DEBUG or getattr(settings, "ENGAGE_INSECURE_LOCAL", False))
    if _validate_issuer_return_url(raw_value, registration, allow_http=allow_http) is not None:
        return ""
    return raw_value


def _is_openedx_registration(registration: LTIRegistration) -> bool:
    """Return whether the registration belongs to an Open edX platform.

    Args:
        registration: The LTI registration to check.

    Returns:
        True when the platform family or the linked login provider kind is Open edX.
    """
    return registration.platform_family.casefold() == "openedx" or (
        registration.login_provider is not None and registration.login_provider.kind == "openedx"
    )


def lms_course_url(registration: LTIRegistration, context_id: str) -> str:
    """Return the Open edX courseware URL for a launch context that sent no return URL.

    Open edX new-window launches carry no ``launch_presentation.return_url``. The registration
    issuer is the LMS root and the context id is the course key, so the courseware URL is built
    from registered data. The result must pass the same origin checks as a platform return URL.
    Other platforms get no fallback: Canvas may share an issuer host that is not the institution's
    Canvas, and Moodle context ids are opaque.

    Args:
        registration: The LTI registration of the launch.
        context_id: The launch context id, which is expected to be an Open edX course key.

    Returns:
        The courseware URL, or an empty string when the platform, key or origin do not qualify.
    """
    if not _is_openedx_registration(registration) or not _OPENEDX_COURSE_KEY.fullmatch(context_id):
        return ""
    issuer = urlsplit(registration.issuer)
    url = f"{issuer.scheme}://{issuer.netloc}/courses/{context_id}/courseware/"
    allow_http = bool(settings.DEBUG or getattr(settings, "ENGAGE_INSECURE_LOCAL", False))
    if _validate_issuer_return_url(url, registration, allow_http=allow_http) is not None:
        return ""
    return url


def _extract_nrps_claim(
    claims: Mapping[str, Any],
    registration: LTIRegistration,
) -> tuple[str, tuple[str, ...]]:
    """Extract and validate an optional LTI NRPS 2.0 namesroleservice claim.

    Invalid, unsupported, or off-origin claims are discarded cleanly without failing
    the launch.

    Args:
        claims: Raw verified JWT claims mapping.
        registration: The LTIRegistration constraining allowed service origins.

    Returns:
        Tuple of ``(context_memberships_url, service_versions)``.
    """
    from .advantage import is_allowed_service_url

    claim = claims.get(LTI_NRPS_CLAIM)
    if not isinstance(claim, dict):
        return "", ()

    raw_versions = claim.get("service_versions")
    if not isinstance(raw_versions, list) or "2.0" not in raw_versions:
        return "", ()
    versions = tuple(v for v in raw_versions if isinstance(v, str) and v)

    raw_url = claim.get("context_memberships_url")
    if not isinstance(raw_url, str) or not is_allowed_service_url(raw_url, registration):
        return "", ()

    return raw_url, versions


def _extract_ags_claim(
    claims: Mapping[str, Any],
    registration: LTIRegistration,
) -> tuple[str, str, tuple[str, ...]]:
    """Extract and validate an optional LTI AGS 2.0 endpoint claim.

    Invalid or off-origin endpoint URLs are discarded cleanly without failing the launch.

    Args:
        claims: Raw verified JWT claims mapping.
        registration: The LTIRegistration constraining allowed service origins.

    Returns:
        Tuple of ``(lineitems_url, lineitem_url, scopes)``.
    """
    from .advantage import is_allowed_service_url

    claim = claims.get(LTI_AGS_CLAIM)
    if not isinstance(claim, dict):
        return "", "", ()

    raw_lineitems = claim.get("lineitems")
    lineitems_url = (
        raw_lineitems
        if isinstance(raw_lineitems, str) and is_allowed_service_url(raw_lineitems, registration)
        else ""
    )

    raw_lineitem = claim.get("lineitem")
    lineitem_url = (
        raw_lineitem
        if isinstance(raw_lineitem, str) and is_allowed_service_url(raw_lineitem, registration)
        else ""
    )

    raw_scope = claim.get("scope")
    scopes: tuple[str, ...] = ()
    if isinstance(raw_scope, list):
        scopes = tuple(
            dict.fromkeys(
                item.strip() for item in raw_scope if isinstance(item, str) and item.strip()
            )
        )

    return lineitems_url, lineitem_url, scopes


def validate_launch_claims(
    claims: dict[str, Any],
    registration: LTIRegistration,
    attempt: OIDCLoginAttempt,
    *,
    now: datetime | None = None,
) -> ValidatedLaunch:
    """Apply Engage-specific claim validation and normalization after signature verification.

    Enforces strict ``exp > now`` expiry (zero grace leeway, matching
    ``engage.lti.validator.validate_signed_launch``), 60-second clock-skew leeway on ``iat`` and
    ``nbf``, ``target_link_uri`` correlation against ``attempt.expected_target``, and ``roles``
    list-of-strings shape.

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

    message_type = claims.get(LTI_MESSAGE_TYPE_CLAIM)
    if message_type not in (RESOURCE_LAUNCH_MESSAGE, DEEP_LINKING_REQUEST_MESSAGE):
        raise LTIValidationError(f"Unsupported LTI message type: {message_type}")

    if not hmac.compare_digest(
        _digest(_required_string(claims, "nonce", max_length=512)), attempt.nonce_hash
    ):
        raise LTIValidationError
    expected_target = _required_string(claims, LTI_TARGET_CLAIM)
    if not hmac.compare_digest(expected_target, attempt.expected_target):
        raise LTIValidationError

    deployment_id = _required_string(claims, LTI_DEPLOYMENT_CLAIM, max_length=255)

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

    resource_link_id = ""
    engage_target = ""
    lms_course_id = ""
    lms_user_id = ""
    deep_linking: dict[str, Any] | None = None
    is_canvas_registration = (
        registration.platform_family.casefold() == "canvas"
        or (
            registration.login_provider is not None and registration.login_provider.kind == "canvas"
        )
        or _normalized_site(registration.issuer) == CANVAS_SHARED_ISSUER
    )
    is_openedx_registration = _is_openedx_registration(registration)

    custom = claims.get(LTI_CUSTOM_CLAIM)
    if isinstance(custom, dict) and is_canvas_registration:
        raw_canvas_user_id = custom.get("canvas_user_id")
        if raw_canvas_user_id is not None and raw_canvas_user_id != "$Canvas.user.id":
            if (
                isinstance(raw_canvas_user_id, bool)
                or not isinstance(raw_canvas_user_id, str | int)
                or not (uid_text := str(raw_canvas_user_id).strip())
                or len(uid_text) > 255
                or any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in uid_text)
            ):
                raise LTIValidationError("Canvas user ID is invalid.")
            lms_user_id = uid_text

    if is_openedx_registration:
        ext_claim = claims.get(LTI_EXT_CLAIM)
        raw_username: Any = ext_claim.get("user_username") if isinstance(ext_claim, dict) else None
        if not isinstance(raw_username, str) or not raw_username.strip():
            raw_username = claims.get("preferred_username")
        if isinstance(raw_username, str):
            cleaned_username = raw_username.strip()
            if (
                cleaned_username
                and len(cleaned_username) <= 255
                and not any(
                    ord(ch) <= 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in cleaned_username
                )
            ):
                lms_user_id = cleaned_username

    if message_type == RESOURCE_LAUNCH_MESSAGE:
        resource_link = claims.get(LTI_RESOURCE_LINK_CLAIM)
        if not isinstance(resource_link, dict):
            raise LTIValidationError
        resource_link_id = _required_string(resource_link, "id", max_length=512)

        if isinstance(custom, dict):
            raw_target = custom.get("engage_target", "")
            if isinstance(raw_target, str) and len(raw_target) <= 64:
                engage_target = raw_target
            raw_canvas_course_id = custom.get("canvas_course_id")
            if is_canvas_registration and raw_canvas_course_id is not None:
                if (
                    isinstance(raw_canvas_course_id, bool)
                    or not isinstance(raw_canvas_course_id, str | int)
                    or not _CANVAS_COURSE_ID.fullmatch(str(raw_canvas_course_id))
                ):
                    raise LTIValidationError("Canvas course ID is invalid.")
                lms_course_id = str(raw_canvas_course_id)

    elif message_type == DEEP_LINKING_REQUEST_MESSAGE:
        if not ELEVATED_ROLES.intersection(recognized_roles):
            raise LTIValidationError(
                "Deep linking requests require instructor or administrator role."
            )

        dl_settings = claims.get(DEEP_LINKING_SETTINGS_CLAIM)
        if not isinstance(dl_settings, dict):
            raise LTIValidationError("Missing deep linking settings.")

        return_url = _required_string(dl_settings, "deep_link_return_url", max_length=1000)
        # HTTPS is waived only under DEBUG (and never for an https issuer). The origin check is
        # never waived: a return URL outside the issuer would receive the signed response.
        return_url_error = _validate_issuer_return_url(
            return_url,
            registration,
            allow_http=bool(settings.DEBUG),
        )
        if return_url_error == "absolute":
            raise LTIValidationError("deep_link_return_url must be an absolute URL.")
        if return_url_error == "https":
            raise LTIValidationError("deep_link_return_url must use HTTPS.")
        if return_url_error == "origin":
            raise LTIValidationError("deep_link_return_url origin must match registration issuer.")

        accept_types = dl_settings.get("accept_types")
        if not isinstance(accept_types, list) or "ltiResourceLink" not in accept_types:
            raise LTIValidationError("accept_types must include ltiResourceLink.")

        # Engage opens every launch in a new window (decision 8), so the picker must accept it.
        doc_targets = dl_settings.get("accept_presentation_document_targets")
        if not isinstance(doc_targets, list):
            raise LTIValidationError("accept_presentation_document_targets must be a list.")
        if "window" not in doc_targets:
            raise LTIValidationError("accept_presentation_document_targets must include window.")

        raw_data = dl_settings.get("data", "")
        if raw_data is not None and raw_data != "":
            if not isinstance(raw_data, str):
                raw_data = json.dumps(raw_data)
            if len(raw_data.encode("utf-8")) > 4096:
                raise LTIValidationError("Deep linking data exceeds 4 KB limit.")
            data = raw_data
        else:
            data = ""

        accept_multiple = bool(dl_settings.get("accept_multiple", False))
        accept_lineitem = bool(dl_settings.get("accept_lineitem", False))
        deep_linking = {
            "return_url": return_url,
            "data": data,
            "accept_multiple": accept_multiple,
            "accept_lineitem": accept_lineitem,
        }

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
    display_name = _optional_string(name, max_length=255) or NAMELESS_LEARNER
    subject = _required_string(claims, "sub", max_length=512)
    email = _optional_string(claims.get("email"), max_length=254) or None
    nrps_memberships_url, nrps_versions = (
        _extract_nrps_claim(claims, registration) if context_id else ("", ())
    )
    ags_lineitems_url, ags_lineitem_url, ags_scopes = (
        _extract_ags_claim(claims, registration) if context_id else ("", "", ())
    )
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
        message_type=str(message_type),
        engage_target=engage_target,
        deep_linking=deep_linking,
        return_url=_extract_safe_return_url(claims, registration),
        nrps_memberships_url=nrps_memberships_url,
        nrps_versions=nrps_versions,
        ags_lineitems_url=ags_lineitems_url,
        ags_lineitem_url=ags_lineitem_url,
        ags_scopes=ags_scopes,
        lms_course_id=lms_course_id,
        lms_user_id=lms_user_id,
    )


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
            LaunchGrant.objects.filter(session_key=old_digest, revoked_at__isnull=True).update(
                revoked_at=timezone.now()
            )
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
        return_url=pending.return_url,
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

    target_uuid = None
    try:
        target_uuid = (
            context_id if isinstance(context_id, uuid.UUID) else uuid.UUID(str(context_id))
        )
    except (AttributeError, TypeError, ValueError):
        target_uuid = None

    session_digest = _digest(session.session_key)
    now = timezone.now()

    user = cast(User, request.user)
    base_qs = LaunchGrant.objects.select_related("context", "deployment", "registration").filter(
        session_key=session_digest,
        user=user,
        revoked_at__isnull=True,
        expires_at__gt=now,
        registration__enabled=True,
    )
    if target_uuid is not None:
        match = base_qs.filter(context_id=target_uuid).first()
        if match is not None:
            return match
    return base_qs.filter(context__context_id=str(context_id)).first()


def resolve_post_launch_destination(
    pending: PendingLaunch,
    user: User,
) -> str:
    """Determine the post-launch redirection URL for a validated pending launch.

    A target the user may not see leads to a not-found page. While the user is not on the launched
    course's roster yet, every well-formed target leads to its own address instead, whether or not
    it exists, so that the page can explain the wait and open once the roster sync has run.

    Args:
        pending: The validated PendingLaunch instance. Its launch must be noted (``note_launch``)
            before this call, so that the sync it waits for is already queued.
        user: The authenticated User.

    Returns:
        Redirection URL string.
    """
    if pending.message_type == DEEP_LINKING_REQUEST_MESSAGE:
        from .models import DeepLinkSession

        dl_settings = pending.deep_linking or {}
        dl_session = DeepLinkSession.objects.create(
            user=user,
            registration=pending.registration,
            deployment=pending.deployment,
            context=pending.context,
            return_url=dl_settings.get("return_url", ""),
            data=dl_settings.get("data", ""),
            accept_multiple=bool(dl_settings.get("accept_multiple", False)),
            accept_lineitem=bool(dl_settings.get("accept_lineitem", False)),
            expires_at=timezone.now() + timedelta(minutes=30),
        )
        return f"/deep-link/{dl_session.id}"

    if pending.engage_target:
        from engage.connectors.services import course_access_for
        from engage.events.services import visible_events_for
        from engage.organizations.services import visible_organizations_for

        # The context segment is the LTIContext primary key, as in the plain launch redirect below.
        # The course id is not a path segment: the frontend and the context-scoped APIs look a
        # context up by that key.
        ctx_prefix = f"/c/{pending.context.id}" if pending.context else ""
        not_found = f"{ctx_prefix}/404"

        target_kind, _, target_raw = pending.engage_target.partition(":")
        try:
            target_uuid = uuid.UUID(target_raw)
        except ValueError:
            return not_found

        if target_kind == "org":
            org = visible_organizations_for(user).filter(pk=target_uuid).first()
            if org:
                return f"{ctx_prefix}/clubs/{org.slug}"
            # The id from the launch, not the slug: a slug would say that the club exists.
            target_path = f"{ctx_prefix}/clubs/{target_uuid}"
        elif target_kind == "event":
            target_path = f"{ctx_prefix}/events/{target_uuid}"
            if visible_events_for(user).filter(pk=target_uuid).exists():
                return target_path
        else:
            return not_found

        if pending.context and course_access_for(user, {pending.context.id: timezone.now()}):
            return target_path
        return not_found

    return f"/c/{pending.context.id}/" if pending.context else "/"


def public_base_url() -> str:
    """Return the public origin of this install, for URLs a remote platform will call.

    The value comes from ENGAGE_PUBLIC_BASE_URL and never from the request Host header, which a
    caller controls. The development placeholder and plain http are accepted only under DEBUG.

    Returns:
        The origin with no trailing slash, for example ``https://engage.institution.edu``.

    Raises:
        PublicUrlNotConfiguredError: If the setting is empty, is the placeholder, or is not
            https outside DEBUG.
    """
    base_url = str(settings.ENGAGE_PUBLIC_BASE_URL or "").strip().rstrip("/")
    if not base_url:
        raise PublicUrlNotConfiguredError("ENGAGE_PUBLIC_BASE_URL is not set.")
    if not settings.DEBUG:
        if base_url == PLACEHOLDER_PUBLIC_BASE_URL:
            raise PublicUrlNotConfiguredError("ENGAGE_PUBLIC_BASE_URL is the placeholder.")
        if not base_url.lower().startswith("https://"):
            raise PublicUrlNotConfiguredError("ENGAGE_PUBLIC_BASE_URL must be https.")
    return base_url


def create_registration_invite(
    created_by: User,
    *,
    note: str = "",
    login_provider: LoginProvider | None = None,
    now: datetime | None = None,
) -> tuple[RegistrationInvite, str]:
    """Mint a single-use invite that lets one platform register itself.

    Only the SHA-256 digest of the token is stored. The returned token is the only copy.

    Args:
        created_by: The staff user minting the invite.
        note: Free-text label, for example "Moodle production". Truncated to the column size.
        login_provider: Optional provider to pair with the registration once it is created.
        now: Creation time, for tests. Defaults to the current time.

    Returns:
        The saved invite and its plaintext token.
    """
    issued_at = now or timezone.now()
    token = secrets.token_urlsafe(32)  # 256 bits
    invite = RegistrationInvite.objects.create(
        token_hash=_digest(token),
        created_by=created_by,
        note=note[:200],
        login_provider=login_provider,
        expires_at=issued_at + INVITE_TTL,
    )
    return invite, token


def registration_invite_url(token: str) -> str:
    """Build the URL a platform administrator opens to start Dynamic Registration.

    Args:
        token: Plaintext invite token.

    Returns:
        ``<public base URL>/lti/register/<token>/``.

    Raises:
        PublicUrlNotConfiguredError: If the public base URL cannot be used.
    """
    return f"{public_base_url()}{reverse('lti:register', kwargs={'invite_token': token})}"


def find_valid_invite(token: str) -> RegistrationInvite | None:
    """Look an invite up by the digest of its token.

    Args:
        token: Plaintext invite token from the URL.

    Returns:
        The invite if it exists, is unconsumed and has not expired, otherwise None.
    """
    if not token or len(token) > INVITE_TOKEN_MAX_LENGTH:
        return None
    invite = (
        RegistrationInvite.objects.select_related("login_provider")
        .filter(token_hash=_digest(token))
        .first()
    )
    if invite is None or not invite.is_valid:
        return None
    return invite


def same_issuer_registrations(registration: LTIRegistration) -> list[LTIRegistration]:
    """Return other registrations sharing the same tenant-scoped issuer key.

    Args:
        registration: The registration to match against.

    Returns:
        List of other LTIRegistration objects ordered by primary key.
    """
    target_key = registration_supersede_key(registration)
    if target_key is None:
        return []
    others = (
        LTIRegistration.objects.select_related("login_provider")
        .exclude(pk=registration.pk)
        .order_by("pk")
    )
    return [other for other in others if registration_supersede_key(other) == target_key]


def _move_imported_people(old: LTIRegistration, new: LTIRegistration) -> None:
    """Point imports and the people they brought in at the registration that replaces theirs.

    A person whose identifier one source already has at the new registration stays where they are.

    Args:
        old: The registration that is superseded.
        new: The registration that replaces it.
    """
    known = ImportedPerson.objects.filter(
        lti_registration=new, source_key=OuterRef("source_key"), subject=OuterRef("subject")
    )
    ImportedPerson.objects.filter(~Exists(known), lti_registration=old).update(lti_registration=new)
    ImportBatch.objects.filter(lti_registration=old).update(lti_registration=new)


def approve_registration(
    registration: LTIRegistration,
    *,
    approved_by: User,
    supersede_same_issuer: bool = False,
    nrps_auto_mirror: bool | None = None,
) -> bool:
    """Enable a registration that staff have reviewed.

    Dynamic registrations are created disabled, so no launch from that platform is accepted until
    this runs. Approval never adds a deployment id: a platform that did not return one needs it
    added by hand, and Engage does not trust new ones automatically.

    Args:
        registration: The registration to enable.
        approved_by: The staff user approving it.
        supersede_same_issuer: When True, disable other registrations for the same normalized
            issuer site and move their login provider (if compatible and unset), connectors,
            imports with the people in them, and non-conflicting LTI identities to this
            registration.
        nrps_auto_mirror: Optional override for ``nrps_auto_mirror`` set from the approval
            confirmation form. ``None`` preserves the registration's existing value.

    Returns:
        True if the registration was disabled and is now enabled, False if it already was.

    Raises:
        PermissionDenied: If approved_by is not a staff user.
    """
    if not approved_by.is_staff:
        raise PermissionDenied("Only staff can approve a registration.")

    from engage.audit.services import record
    from engage.connectors.models import Connector

    superseded_count = 0
    with transaction.atomic():
        if supersede_same_issuer:
            candidates = same_issuer_registrations(registration)
            lock_ids = sorted({registration.pk, *(c.pk for c in candidates)})
            imports = ImportBatch.objects.filter(lti_registration__in=lock_ids)
            while True:
                with transaction.atomic():
                    # An import holds its batch while it locks people and adds them to a
                    # registration, so take these first.
                    locked_imports = set(
                        imports.select_for_update(no_key=True)
                        .order_by("pk")
                        .values_list("pk", flat=True)
                    )
                    locked_rows = list(
                        LTIRegistration.objects.select_for_update(of=("self",))
                        .select_related("login_provider")
                        .filter(pk__in=lock_ids)
                        .order_by("pk")
                    )
                    # A locked registration gets no new imports. One that was uploaded between
                    # the two locks has to come first as well, so let go and start again.
                    if locked_imports.issuperset(imports.values_list("pk", flat=True)):
                        break
                    transaction.set_rollback(True)
            by_pk = {row.pk: row for row in locked_rows}
            locked = by_pk[registration.pk]
            if locked.enabled:
                return False
            locked_key = registration_supersede_key(locked)
            superseded = sorted(
                (
                    row
                    for row in locked_rows
                    if row.pk != locked.pk
                    and locked_key is not None
                    and registration_supersede_key(row) == locked_key
                ),
                key=lambda row: (
                    row.enabled,
                    bool(row.login_provider and row.login_provider.enabled),
                    row.updated_at,
                    row.created_at,
                ),
                reverse=True,
            )
            for old in superseded:
                if old.enabled:
                    old.enabled = False
                    old.save(update_fields=["enabled", "updated_at"])
                if (
                    locked.login_provider_id is None
                    and old.login_provider_id is not None
                    and old.login_provider is not None
                    and provider_matches_registration_for_transfer(old.login_provider, locked, old)
                ):
                    locked.login_provider_id = old.login_provider_id
                    locked.login_provider = old.login_provider
                for conn in (
                    Connector.objects.select_for_update().filter(registration=old).order_by("pk")
                ):
                    conn.registration = locked
                    conn.save(update_fields=["registration", "updated_at"])
                _move_imported_people(old, locked)
                existing_subjects = set(
                    LTIIdentity.objects.filter(registration=locked).values_list(
                        "subject", flat=True
                    )
                )
                LTIIdentity.objects.filter(registration=old).exclude(
                    subject__in=existing_subjects
                ).update(registration=locked)
                superseded_count += 1
            locked.enabled = True
            update_fields = ["enabled", "login_provider", "updated_at"]
            if nrps_auto_mirror is not None:
                locked.nrps_auto_mirror = nrps_auto_mirror
                update_fields.append("nrps_auto_mirror")
            locked.save(update_fields=update_fields)
        else:
            locked = (
                LTIRegistration.objects.select_for_update(of=("self",))
                .select_related("login_provider")
                .get(pk=registration.pk)
            )
            if locked.enabled:
                return False
            locked.enabled = True
            update_fields = ["enabled", "updated_at"]
            if nrps_auto_mirror is not None:
                locked.nrps_auto_mirror = nrps_auto_mirror
                update_fields.append("nrps_auto_mirror")
            locked.save(update_fields=update_fields)

        from .ags import backfill_ags_scores_for_registration

        backfill_ags_scores_for_registration(locked)

        record(
            "registration.approved",
            locked,
            actor=approved_by,
            changes={
                "supersede_same_issuer": supersede_same_issuer,
                "superseded_count": superseded_count,
                "nrps_auto_mirror": locked.nrps_auto_mirror,
            },
        )

    registration.enabled = True
    registration.login_provider_id = locked.login_provider_id
    registration.login_provider = locked.login_provider
    registration.nrps_auto_mirror = locked.nrps_auto_mirror

    if superseded_count:
        logger.info(
            "LTI registration approved: registration=%s family=%s by=%s superseded=%s",
            locked.pk,
            locked.platform_family or "-",
            approved_by.pk,
            superseded_count,
        )
    else:
        logger.info(
            "LTI registration approved: registration=%s family=%s by=%s",
            locked.pk,
            locked.platform_family or "-",
            approved_by.pk,
        )
    return True


FRAMED_DEEP_LINK_TTL = timedelta(minutes=30)
FRAMED_DOCUMENT_TARGETS = frozenset({"iframe", "frame"})


class FramedDeepLinkInactiveUserError(Exception):
    """Raised when the Engage user behind a framed Deep Linking launch is deactivated."""


def is_framed_deep_link(pending: PendingLaunch) -> bool:
    """Return whether a pending launch is a Deep Linking request running inside a frame.

    Moodle opens "Select content" in a modal iframe and sends no ``document_target`` on Deep
    Linking requests, so the launch view records ``iframe`` from the browser's
    ``Sec-Fetch-Dest`` header (or an explicit ``document_target``).

    Args:
        pending: The validated pending launch.

    Returns:
        True when the launch is a Deep Linking request whose target is a frame.
    """
    return (
        pending.message_type == DEEP_LINKING_REQUEST_MESSAGE
        and pending.document_target in FRAMED_DOCUMENT_TARGETS
    )


def create_framed_deep_link_session(pending: PendingLaunch) -> tuple[DeepLinkSession, str]:
    """Create the token-scoped Deep Linking session for the framed picker.

    No Django session and no launch grant are written. The user is resolved only from an existing
    ``LTIIdentity`` on this registration (never from email or username), so an unknown subject
    gets a session with no user. An imported account that nobody has signed in to counts as
    unknown too, because the framed picker is no sign-in. The raw token is returned once and only
    its SHA-256 is stored.

    Args:
        pending: A validated, unconsumed framed Deep Linking launch.

    Returns:
        The new session and its raw single-use bearer token.

    Raises:
        FramedDeepLinkInactiveUserError: If the linked Engage user is deactivated.
    """
    identity = (
        LTIIdentity.objects.select_related("user")
        .filter(registration=pending.registration, subject=pending.subject)
        .first()
    )
    user = identity.user if identity is not None else None
    if user is not None and not user.is_active:
        raise FramedDeepLinkInactiveUserError
    if user is not None and user.unclaimed_since is not None:
        user = None
    token = secrets.token_hex(32)
    dl_settings = pending.deep_linking or {}
    session = DeepLinkSession.objects.create(
        user=user,
        registration=pending.registration,
        deployment=pending.deployment,
        context=pending.context,
        return_url=dl_settings.get("return_url", ""),
        data=dl_settings.get("data", ""),
        accept_multiple=bool(dl_settings.get("accept_multiple", False)),
        accept_lineitem=bool(dl_settings.get("accept_lineitem", False)),
        framed=True,
        token_hash=_digest(token),
        expires_at=timezone.now() + FRAMED_DEEP_LINK_TTL,
    )
    return session, token

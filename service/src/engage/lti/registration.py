"""LTI Advantage Dynamic Registration, tool side (1EdTech LTI Dynamic Registration 1.0).

A platform administrator opens ``/lti/register/<invite-token>/?openid_configuration=...``. Engage
fetches the platform's OpenID configuration, posts its own client registration to the platform's
``registration_endpoint``, and stores the result as a disabled ``LTIRegistration`` that staff
approve in admin.

Everything the platform sends is untrusted. The configuration URL goes through the SSRF guard in
``engage.http_guard`` (public addresses only, the resolved address is pinned, no redirects, capped
and time-limited reads), and so does the registration POST. Two secrets pass through this module
and must never be stored or logged:

* the invite token, which authorises one registration, and
* the platform's ``registration_token``, which is sent only as a Bearer header to the
  registration endpoint and is not kept.

The ``registration_access_token`` the platform may return is discarded. Engage never updates a
registration through RFC 7592, so a re-registration creates a new one.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from engage.http_guard import (
    REASON_ENCODING,
    REASON_HOST_REFUSED,
    REASON_REDIRECT,
    REASON_TOO_LARGE,
    REASON_URL,
    GuardedResponse,
    GuardError,
    guarded_request,
    parse_target,
    resolve_pinned,
    url_is_under_site,
)
from engage.identity.models import LoginProvider

from .models import LTIDeployment, LTIRegistration, RegistrationInvite
from .provider_sites import provider_matches_issuer_site
from .services import PublicUrlNotConfiguredError, find_valid_invite, public_base_url

logger = logging.getLogger(__name__)

PLATFORM_CONFIGURATION_CLAIM = "https://purl.imsglobal.org/spec/lti-platform-configuration"
TOOL_CONFIGURATION_CLAIM = "https://purl.imsglobal.org/spec/lti-tool-configuration"
CONFIG_MAX_BYTES = 256 * 1024
REGISTRATION_RESPONSE_MAX_BYTES = 64 * 1024
MAX_REGISTRATION_TOKEN_LENGTH = 4096
LTI_ADVANTAGE_DESIRED_SCOPES: tuple[str, ...] = (
    "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly",
    "https://purl.imsglobal.org/spec/lti-ags/scope/lineitem",
    "https://purl.imsglobal.org/spec/lti-ags/scope/lineitem.readonly",
    "https://purl.imsglobal.org/spec/lti-ags/scope/score",
)
_TOKEN_CHARS = re.compile(r"[\x21-\x7e]+")  # printable ASCII, no whitespace: safe in a header
_ERROR_CODE = re.compile(r"[a-z_]{1,64}")  # RFC 7591 error codes, safe to log

# code -> (HTTP status, human message). The messages are the only text a browser ever sees.
ERROR_CATALOG: dict[str, tuple[int, str]] = {
    "invite_invalid": (
        403,
        "This registration link is not valid. It may have expired or already been used. "
        "Ask Engage staff for a new one.",
    ),
    "config_unreachable": (
        502,
        "Engage could not reach the platform's registration information. "
        "Check that the platform is online, then try again.",
    ),
    "config_invalid": (
        400,
        "The platform's registration information cannot be used with LTI Advantage.",
    ),
    "issuer_mismatch": (
        400,
        "The platform's issuer does not match the address it registered from.",
    ),
    "registration_rejected": (
        502,
        "The platform did not accept the registration. Check its settings, then try again.",
    ),
    "duplicate_registration": (
        409,
        "This platform is already registered with Engage. Ask Engage staff to review it.",
    ),
    "not_configured": (
        503,
        "Engage is not set up to accept registrations yet. Ask Engage staff to finish setup.",
    ),
    "internal_error": (
        500,
        "Registration could not be completed. Try again, or ask Engage staff.",
    ),
    "method_not_allowed": (405, "Open the registration link from your platform."),
}


class RegistrationError(Exception):
    """A registration attempt failed. Carries a stable code and a message that is safe to show.

    Neither the code, the message nor the detail ever contains a URL, a token, a stack trace or
    text taken from the platform's response.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        """Initialize the error.

        Args:
            code: A key of ERROR_CATALOG.
            detail: Optional fixed sentence that narrows the failure down. Written by Engage,
                never copied from upstream.
        """
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.url_validated = False
        # Set when the guard refused the configuration URL itself (scheme, userinfo, or a host
        # that is not public), so its origin must not be allowed to frame the error page.
        self.url_refused = False

    @property
    def status_code(self) -> int:
        """Return the HTTP status the registration page responds with.

        Returns:
            The status for this error code.
        """
        return ERROR_CATALOG[self.code][0]

    @property
    def message(self) -> str:
        """Return the human message, with the detail sentence when there is one.

        Returns:
            Text that is safe to render.
        """
        base = ERROR_CATALOG[self.code][1]
        return f"{base} {self.detail}".strip()


@dataclass(frozen=True)
class PlatformConfiguration:
    """The parts of a platform's OpenID configuration that Engage keeps."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    registration_endpoint: str
    product_family_code: str
    version: str
    scopes_supported: tuple[str, ...] | None = None


def _allow_http() -> bool:
    """Say whether plain http URLs are acceptable. They are a development convenience.

    Returns:
        True only under DEBUG.
    """
    return bool(settings.DEBUG)


def _allow_private() -> bool:
    """Say whether loopback and private hosts are acceptable.

    The override exists for a moodle-docker stack on the same machine. It needs DEBUG, and
    settings refuse it without DEBUG, so a production process can never have it.

    Returns:
        True only under DEBUG with ENGAGE_DR_ALLOW_PRIVATE_HOSTS set.
    """
    return bool(settings.DEBUG) and bool(getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False))


def frame_origin_for(openid_configuration_url: str) -> str | None:
    """Return the origin allowed to frame the registration page, if the URL is acceptable.

    Args:
        openid_configuration_url: The URL the platform supplied.

    Returns:
        The URL's origin (``https://lms.example.edu``), or None if the URL fails the checks that
        come before any network access.
    """
    try:
        return parse_target(openid_configuration_url, allow_http=_allow_http()).origin
    except GuardError:
        return None


def build_registration_request(
    base_url: str, *, scopes_supported: Sequence[str] | None = None, canvas: bool = False
) -> dict[str, Any]:
    """Build the client registration JSON Engage posts to the platform.

    Every URL comes from the public base URL setting. None comes from the incoming request.

    Args:
        base_url: Public origin of this install, without a trailing slash.
        scopes_supported: Optional list of scopes advertised by the platform's OpenID
            configuration. When provided, Engage requests the ordered intersection with
            ``LTI_ADVANTAGE_DESIRED_SCOPES``; when ``None``, ``scope`` stays ``""``.
        canvas: Whether the registration is for Canvas and needs its course ID substitution.

    Returns:
        The registration payload.
    """
    launch_url = f"{base_url}/lti/launch/"
    if scopes_supported is None:
        scope_value = ""
    else:
        supported_set = set(scopes_supported)
        scope_value = " ".join(
            scope for scope in LTI_ADVANTAGE_DESIRED_SCOPES if scope in supported_set
        )
    tool_configuration: dict[str, Any] = {
        # host[:port] of the target link; Moodle answers 400 domain_targetlinkuri_mismatch if
        # a port is left off (7.0 spike).
        "domain": urlsplit(base_url).netloc.lower(),
        "target_link_uri": launch_url,
        "claims": ["iss", "sub", "name", "given_name", "family_name", "email"],
        "messages": [
            {
                "type": "LtiResourceLinkRequest",
                "target_link_uri": launch_url,
                "label": "Engage",
            },
            {
                "type": "LtiDeepLinkingRequest",
                "target_link_uri": launch_url,
                "label": "Add a club or event",
            },
        ],
    }
    if canvas:
        tool_configuration["custom_parameters"] = {
            "canvas_course_id": "$Canvas.course.id",
            "canvas_user_id": "$Canvas.user.id",
        }
    return {
        "application_type": "web",
        "response_types": ["id_token"],
        "grant_types": ["implicit", "client_credentials"],
        "initiate_login_uri": f"{base_url}/lti/login/",
        "redirect_uris": [launch_url],
        "client_name": "Engage",
        "jwks_uri": f"{base_url}/lti/jwks/",
        "token_endpoint_auth_method": "private_key_jwt",
        "scope": scope_value,
        TOOL_CONFIGURATION_CLAIM: tool_configuration,
    }


def _json_object(body: bytes) -> dict[str, Any] | None:
    """Parse a response body as a JSON object.

    Args:
        body: Raw response bytes.

    Returns:
        The object, or None if the body is not valid UTF-8 JSON holding an object.
    """
    try:
        document = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return document if isinstance(document, dict) else None


def _endpoint(document: dict[str, Any], key: str, *, max_length: int = 1000) -> str:
    """Read a required absolute URL from the configuration.

    Args:
        document: The parsed OpenID configuration.
        key: Field name.
        max_length: Longest value the model column can hold.

    Returns:
        The URL exactly as the platform gave it.

    Raises:
        RegistrationError: With config_invalid if it is missing, too long, or not an acceptable
            absolute URL (https; http only in DEBUG; no fragment or userinfo).
    """
    value = document.get(key)
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise RegistrationError("config_invalid", f"The configuration has no usable {key}.")
    try:
        parse_target(value, allow_http=_allow_http())
    except GuardError:
        raise RegistrationError(
            "config_invalid", f"The configuration has no usable {key}."
        ) from None
    return value


def _string_list_contains(document: dict[str, Any], key: str, wanted: str) -> bool:
    """Check that a list-valued configuration field contains a value.

    Args:
        document: The parsed OpenID configuration.
        key: Field name.
        wanted: Value that must be in the list.

    Returns:
        True if the field is a list that contains the value.
    """
    values = document.get(key)
    return isinstance(values, list) and wanted in values


def validate_platform_configuration(
    document: dict[str, Any], openid_configuration_url: str
) -> PlatformConfiguration:
    """Validate a platform's OpenID configuration for Dynamic Registration.

    Args:
        document: The parsed OpenID configuration.
        openid_configuration_url: The URL it was fetched from.

    Returns:
        The fields Engage keeps.

    Raises:
        RegistrationError: With issuer_mismatch if the configuration URL or registration endpoint
            is not under the issuer site, or config_invalid for anything else that does not meet
            LTI Advantage's needs.
    """
    issuer = _endpoint(document, "issuer", max_length=500)
    if not url_is_under_site(openid_configuration_url, issuer):
        raise RegistrationError(
            "issuer_mismatch", "The issuer must be on the same host as the configuration URL."
        )

    authorization_endpoint = _endpoint(document, "authorization_endpoint")
    token_endpoint = _endpoint(document, "token_endpoint")
    jwks_uri = _endpoint(document, "jwks_uri")
    registration_endpoint = _endpoint(document, "registration_endpoint")
    if not url_is_under_site(registration_endpoint, issuer):
        # An Engage rule beyond the specification: the registration token must not leave the
        # site that issued it.
        raise RegistrationError(
            "issuer_mismatch", "The registration endpoint must be on the issuer's host."
        )

    for key, endpoint in (
        ("authorization_endpoint", authorization_endpoint),
        ("token_endpoint", token_endpoint),
        ("jwks_uri", jwks_uri),
    ):
        _require_public_endpoint(endpoint, key)

    if not _string_list_contains(
        document, "token_endpoint_auth_methods_supported", "private_key_jwt"
    ):
        raise RegistrationError("config_invalid", "The platform does not support private_key_jwt.")
    if not _string_list_contains(document, "id_token_signing_alg_values_supported", "RS256"):
        raise RegistrationError(
            "config_invalid", "The platform does not sign id_tokens with RS256."
        )

    platform = document.get(PLATFORM_CONFIGURATION_CLAIM)
    if not isinstance(platform, dict):
        raise RegistrationError("config_invalid", "The LTI platform configuration is missing.")
    family = _display_text(platform.get("product_family_code"))
    version = _display_text(platform.get("version"))
    if not family or not version or not isinstance(platform.get("messages_supported"), list):
        raise RegistrationError("config_invalid", "The LTI platform configuration is incomplete.")
    raw_scopes = document.get("scopes_supported")
    scopes_supported: tuple[str, ...] | None = None
    if isinstance(raw_scopes, list):
        scopes_supported = tuple(
            scope.strip() for scope in raw_scopes if isinstance(scope, str) and scope.strip()
        )
    return PlatformConfiguration(
        issuer=issuer,
        authorization_endpoint=authorization_endpoint,
        token_endpoint=token_endpoint,
        jwks_uri=jwks_uri,
        registration_endpoint=registration_endpoint,
        product_family_code=family,
        version=version,
        scopes_supported=scopes_supported,
    )


def _require_public_endpoint(url: str, key: str) -> None:
    """Refuse a platform endpoint whose host is not on the public internet.

    The authorization, token and JWKS URLs are stored and used later (the JWKS on every launch),
    so an invited platform must not be able to point them at an internal address. They may sit
    on another host than the issuer (Canvas does), so only the address is vetted, not the origin.
    A host that does not resolve yet is tolerated here, because launch time re-checks it.

    Args:
        url: The endpoint URL, already shape-checked.
        key: Field name, for the message.

    Raises:
        RegistrationError: With config_invalid if the host resolves to a non-public address.
    """
    if _allow_private():
        return
    target = parse_target(url, allow_http=_allow_http())
    try:
        resolve_pinned(target.host, target.port)
    except GuardError as error:
        if error.reason == REASON_HOST_REFUSED:
            raise RegistrationError(
                "config_invalid", f"The {key} is not on a public host."
            ) from None


def _display_text(value: object, *, max_length: int = 64) -> str:
    """Clean a platform-supplied label before it is stored, shown in admin or logged.

    Newlines and other control characters are dropped, so a label cannot forge a log line.

    Args:
        value: The JSON value.
        max_length: Longest value the model column can hold.

    Returns:
        The printable characters of the value, trimmed and truncated, or an empty string if the
        value is not a string.
    """
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value if char.isprintable()).strip()[:max_length]


def _scalar_id(value: object, *, max_length: int = 255) -> str:
    """Turn an identifier a platform returned into a string, if it is a usable one.

    Moodle returns its deployment id as a string, but other platforms return integers.

    Args:
        value: The JSON value.
        max_length: Longest value the model column can hold.

    Returns:
        The identifier, or an empty string if it is missing, a bool, too long, or holds
        whitespace or control characters.
    """
    if isinstance(value, bool) or not isinstance(value, str | int):
        return ""
    text = str(value)
    if (
        not text
        or len(text) > max_length
        or any(ord(char) <= 0x20 or ord(char) == 0x7F for char in text)
    ):
        return ""
    return text


def _fetch_configuration(openid_configuration_url: str) -> PlatformConfiguration:
    """Fetch and validate the platform's OpenID configuration.

    Args:
        openid_configuration_url: The URL the platform supplied.

    Returns:
        The validated configuration.

    Raises:
        RegistrationError: With config_invalid if the URL or document is unacceptable, or
            config_unreachable if the platform cannot be reached or redirects.
    """
    try:
        response = guarded_request(
            "GET",
            openid_configuration_url,
            max_bytes=CONFIG_MAX_BYTES,
            allow_http=_allow_http(),
            allow_private=_allow_private(),
        )
    except GuardError as err:
        if err.reason in {REASON_URL, REASON_HOST_REFUSED}:
            refused = RegistrationError(
                "config_invalid", "The OpenID configuration URL is not allowed."
            )
            refused.url_refused = True
            raise refused from None
        if err.reason == REASON_TOO_LARGE:
            raise RegistrationError(
                "config_invalid", "The OpenID configuration is too large."
            ) from None
        raise RegistrationError("config_unreachable") from None
    if response.status_code != 200:
        raise RegistrationError("config_unreachable")
    document = _json_object(response.body)
    if document is None:
        raise RegistrationError("config_invalid", "The OpenID configuration is not valid JSON.")
    return validate_platform_configuration(document, openid_configuration_url)


def _post_registration(
    configuration: PlatformConfiguration,
    base_url: str,
    registration_token: str,
    *,
    canvas: bool = False,
) -> dict[str, Any]:
    """Post Engage's client registration to the platform and return its JSON reply.

    The registration token goes only in the Authorization header of this request. It is not
    stored, logged, or sent anywhere else.

    Args:
        configuration: The validated platform configuration.
        base_url: Public origin of this install.
        registration_token: Short-lived platform token, or an empty string if none was sent.
        canvas: Whether to request Canvas custom launch fields.

    Returns:
        The parsed registration response.

    Raises:
        RegistrationError: With config_invalid if the endpoint is not allowed, config_unreachable
            if it cannot be reached, or registration_rejected if the platform declines or
            answers with something unusable.
    """
    headers = {"Content-Type": "application/json"}
    if registration_token:
        headers["Authorization"] = f"Bearer {registration_token}"
    payload = json.dumps(
        build_registration_request(
            base_url, scopes_supported=configuration.scopes_supported, canvas=canvas
        )
    ).encode("utf-8")
    try:
        response: GuardedResponse = guarded_request(
            "POST",
            configuration.registration_endpoint,
            max_bytes=REGISTRATION_RESPONSE_MAX_BYTES,
            headers=headers,
            body=payload,
            allow_http=_allow_http(),
            allow_private=_allow_private(),
        )
    except GuardError as err:
        if err.reason in {REASON_URL, REASON_HOST_REFUSED}:
            raise RegistrationError(
                "config_invalid", "The platform's registration endpoint is not allowed."
            ) from None
        if err.reason in {REASON_REDIRECT, REASON_TOO_LARGE, REASON_ENCODING}:
            raise RegistrationError("registration_rejected") from None
        raise RegistrationError("config_unreachable") from None
    document = _json_object(response.body)
    if response.status_code not in {200, 201}:
        platform_error = document.get("error") if document else None
        if not isinstance(platform_error, str) or not _ERROR_CODE.fullmatch(platform_error):
            platform_error = "-"  # only an RFC 7591 error code is ever logged, never free text
        logger.warning(
            "LTI dynamic registration rejected by platform: status=%s platform_error=%s",
            response.status_code,
            platform_error,
        )
        raise RegistrationError("registration_rejected")
    if document is None:
        raise RegistrationError("registration_rejected", "The platform's reply was not valid JSON.")
    return document


def _check_invite_provider_matches_issuer(invite: RegistrationInvite, issuer: str) -> None:
    """Verify that a provider-bound invite is used only by that provider's platform site.

    Args:
        invite: The registration invite.
        issuer: The registering platform's issuer URL.

    Raises:
        RegistrationError: With ``issuer_mismatch`` if the invite has a login provider whose
            normalized base URL differs from the normalized issuer.
    """
    if invite.login_provider is None:
        return
    if invite.login_provider.kind not in LoginProvider.LMS_KINDS:
        return
    if not provider_matches_issuer_site(invite.login_provider, issuer):
        raise RegistrationError(
            "issuer_mismatch",
            "The registering platform does not match the invite's login provider.",
        )


def _store_registration(
    invite: RegistrationInvite, configuration: PlatformConfiguration, reply: dict[str, Any]
) -> LTIRegistration:
    """Create the disabled registration and consume the invite, atomically.

    The invite row is locked and re-checked inside the transaction. Two requests that both passed
    the earlier unlocked check cannot both succeed.

    Args:
        invite: The invite that authorised this attempt.
        configuration: The validated platform configuration.
        reply: The platform's parsed registration response.

    Returns:
        The new LTIRegistration, with enabled=False.

    Raises:
        RegistrationError: With registration_rejected if the reply has no client_id, with
            invite_invalid if the invite was used or expired meanwhile, with issuer_mismatch if
            a bound login provider does not match the issuer, or with duplicate_registration if
            the (issuer, client_id) pair already exists.
    """
    client_id = _scalar_id(reply.get("client_id"))
    if not client_id:
        raise RegistrationError("registration_rejected", "The platform did not return a client_id.")
    tool_configuration = reply.get(TOOL_CONFIGURATION_CLAIM)
    nested_deployment_id = (
        tool_configuration.get("deployment_id") if isinstance(tool_configuration, dict) else None
    )
    deployment_id = _scalar_id(nested_deployment_id) or _scalar_id(reply.get("deployment_id"))
    client_uri = reply.get("registration_client_uri")
    registration_client_uri = ""
    if isinstance(client_uri, str) and len(client_uri) <= 1000:
        try:
            parse_target(client_uri, allow_http=_allow_http())
            registration_client_uri = client_uri
        except GuardError:
            pass  # informational only, and never fetched

    now = timezone.now()
    with transaction.atomic():
        locked = (
            RegistrationInvite.objects.select_for_update(of=("self",))
            .select_related("login_provider")
            .get(pk=invite.pk)
        )
        if locked.consumed_at is not None or locked.expires_at <= now:
            raise RegistrationError("invite_invalid")
        _check_invite_provider_matches_issuer(locked, configuration.issuer)
        if LTIRegistration.objects.filter(
            issuer=configuration.issuer, client_id=client_id
        ).exists():
            raise RegistrationError("duplicate_registration")
        try:
            with transaction.atomic():
                registration = LTIRegistration.objects.create(
                    issuer=configuration.issuer,
                    client_id=client_id,
                    auth_login_url=configuration.authorization_endpoint,
                    auth_token_url=configuration.token_endpoint,
                    platform_jwks_url=configuration.jwks_uri,
                    login_provider_id=locked.login_provider_id,
                    enabled=False,
                    source=LTIRegistration.Source.DYNAMIC,
                    platform_family=configuration.product_family_code,
                    platform_version=configuration.version,
                    registration_client_uri=registration_client_uri,
                )
        except IntegrityError:
            raise RegistrationError("duplicate_registration") from None
        if deployment_id:
            LTIDeployment.objects.create(registration=registration, deployment_id=deployment_id)
        locked.consumed_at = now
        locked.registration = registration
        locked.save(update_fields=["consumed_at", "registration"])
    return registration


@sensitive_variables("invite_token", "registration_token")
def register_platform(
    invite_token: str, openid_configuration_url: str, registration_token: str = ""
) -> LTIRegistration:
    """Register Engage with a platform that presented a valid invite.

    The invite is consumed only when the registration row is created, so a platform error leaves
    it usable for another attempt.

    Args:
        invite_token: Plaintext token from the registration URL path.
        openid_configuration_url: The platform's ``openid_configuration`` parameter.
        registration_token: The platform's optional ``registration_token`` parameter.

    Returns:
        The new registration. It is disabled until staff approve it.

    Raises:
        RegistrationError: With one of the stable codes in ERROR_CATALOG. Its ``url_validated``
            flag says whether the configuration URL passed the checks that come before any
            network access, so the caller may allow that origin to frame the error page.
    """
    validated = False
    try:
        invite = find_valid_invite(invite_token)
        if invite is None:
            raise RegistrationError("invite_invalid")
        try:
            base_url = public_base_url()
        except PublicUrlNotConfiguredError:
            raise RegistrationError("not_configured") from None
        if not openid_configuration_url:
            raise RegistrationError(
                "config_invalid", "The platform did not send an openid_configuration URL."
            )
        if registration_token and (
            len(registration_token) > MAX_REGISTRATION_TOKEN_LENGTH
            or not _TOKEN_CHARS.fullmatch(registration_token)
        ):
            raise RegistrationError("config_invalid", "The registration token is not valid.")
        validated = frame_origin_for(openid_configuration_url) is not None

        configuration = _fetch_configuration(openid_configuration_url)
        _check_invite_provider_matches_issuer(invite, configuration.issuer)
        reply = _post_registration(
            configuration,
            base_url,
            registration_token,
            canvas=(
                configuration.product_family_code.casefold() == "canvas"
                or bool(invite.login_provider and invite.login_provider.kind == "canvas")
            ),
        )
        registration = _store_registration(invite, configuration, reply)
    except RegistrationError as err:
        err.url_validated = validated and not err.url_refused
        logger.warning("LTI dynamic registration failed: code=%s", err.code)
        raise
    logger.info(
        "LTI dynamic registration created: registration=%s invite=%s family=%s",
        registration.pk,
        invite.pk,
        registration.platform_family,
    )
    return registration

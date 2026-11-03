"""Platform stand-ins for the Dynamic Registration tests.

Platform responses come from ``fixture(name)``. For Moodle it reads the real Moodle 4.5 samples
the 7.0 spike recorded in ``fixtures/moodle/`` (``moodle_openid_configuration_405.json`` and
``moodle_registration_response_405.json``). Other platforms read
``fixtures/<name>/openid-configuration.json`` and ``registration-response.json`` when present.
Otherwise the shapes below are used; they follow Moodle's ``mod/lti/openid-configuration.php`` and
``registration_helper`` and Canvas's public Dynamic Registration documentation. A Moodle sample's
own site root is rewritten to ``https://lms.example.edu`` on load (see ``MOODLE_TEST_ROOT``), so
the tests keep their production-shaped assumptions and everything else in the sample is used as
the platform sent it.
"""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engage.http_guard import GuardedResponse, GuardError

FIXTURE_DIR = Path(__file__).parent / "fixtures"
PLATFORM_CLAIM = "https://purl.imsglobal.org/spec/lti-platform-configuration"
TOOL_CLAIM = "https://purl.imsglobal.org/spec/lti-tool-configuration"
MOODLE_TEST_ROOT = "https://lms.example.edu"


def _moodle_config(wwwroot: str) -> dict[str, Any]:
    """Build a Moodle-shaped OpenID configuration for a site root.

    Args:
        wwwroot: Moodle's ``$CFG->wwwroot``, which is also the issuer.

    Returns:
        The configuration document.
    """
    return {
        "issuer": wwwroot,
        "token_endpoint": f"{wwwroot}/mod/lti/token.php",
        "token_endpoint_auth_methods_supported": ["private_key_jwt"],
        "token_endpoint_auth_signing_alg_values_supported": ["RS256"],
        "jwks_uri": f"{wwwroot}/mod/lti/certs.php",
        "authorization_endpoint": f"{wwwroot}/mod/lti/auth.php",
        "registration_endpoint": f"{wwwroot}/mod/lti/openid-registration.php",
        "scopes_supported": [
            "https://purl.imsglobal.org/spec/lti-ags/scope/lineitem",
            "https://purl.imsglobal.org/spec/lti-ags/scope/score",
            "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly",
        ],
        "response_types_supported": ["id_token"],
        "subject_types_supported": ["public", "pairwise"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "claims_supported": ["sub", "iss", "name", "given_name", "family_name", "email"],
        PLATFORM_CLAIM: {
            "product_family_code": "moodle",
            "version": "4.5.15+ (Build: 20261005)",
            "messages_supported": [
                {"type": "LtiResourceLinkRequest"},
                {"type": "LtiDeepLinkingRequest"},
            ],
            "variables": ["User.id", "Context.id"],
        },
    }


def _moodle_reply(wwwroot: str) -> dict[str, Any]:
    """Build a Moodle-shaped registration response.

    Args:
        wwwroot: Moodle's ``$CFG->wwwroot``.

    Returns:
        The response document. ``deployment_id`` is a string inside the tool configuration.
    """
    return {
        "client_id": "Tq3rLm7vPbX9sKd",
        "response_types": ["id_token"],
        "jwks_uri": "https://engage.example.edu/lti/jwks/",
        "initiate_login_uri": "https://engage.example.edu/lti/login/",
        "grant_types": ["client_credentials", "implicit"],
        "redirect_uris": ["https://engage.example.edu/lti/launch/"],
        "application_type": "web",
        "token_endpoint_auth_method": "private_key_jwt",
        "client_name": "Engage",
        "scope": "",
        TOOL_CLAIM: {
            "domain": "engage.example.edu",
            "deployment_id": "7",
            "target_link_uri": "https://engage.example.edu/lti/launch/",
            "claims": ["iss", "sub", "name", "given_name", "family_name", "email"],
        },
    }


def _canvas_config() -> dict[str, Any]:
    """Build a Canvas-shaped OpenID configuration from its public documentation.

    Returns:
        The configuration document. Canvas's issuer is the same for every cloud instance.
    """
    return {
        "issuer": "https://canvas.instructure.com",
        "authorization_endpoint": "https://canvas.instructure.com/api/lti/authorize_redirect",
        "registration_endpoint": "https://canvas.instructure.com/api/lti/registrations",
        "jwks_uri": "https://canvas.instructure.com/login/oauth2/jwks",
        "token_endpoint": "https://canvas.instructure.com/login/oauth2/token",
        "token_endpoint_auth_methods_supported": ["private_key_jwt"],
        "token_endpoint_auth_signing_alg_values_supported": ["RS256"],
        "scopes_supported": ["openid"],
        "response_types_supported": ["id_token"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "claims_supported": ["sub", "picture", "email", "name", "given_name", "family_name"],
        "subject_types_supported": ["public"],
        "authorization_server": "canvas.instructure.com",
        PLATFORM_CLAIM: {
            "product_family_code": "canvas",
            "version": "vCloud",
            "messages_supported": [
                {"type": "LtiResourceLinkRequest", "placements": ["course_navigation"]},
                {"type": "LtiDeepLinkingRequest", "placements": ["editor_button"]},
            ],
            "variables": ["Canvas.user.id"],
        },
    }


def _canvas_reply() -> dict[str, Any]:
    """Build a Canvas-shaped registration response, which carries no deployment id.

    Returns:
        The response document.
    """
    return {
        "client_id": "10000000000001",
        "application_type": "web",
        "grant_types": ["client_credentials", "implicit"],
        "initiate_login_uri": "https://engage.example.edu/lti/login/",
        "redirect_uris": ["https://engage.example.edu/lti/launch/"],
        "response_types": ["id_token"],
        "client_name": "Engage",
        "jwks_uri": "https://engage.example.edu/lti/jwks/",
        "token_endpoint_auth_method": "private_key_jwt",
        "scope": "",
        TOOL_CLAIM: {
            "domain": "engage.example.edu",
            "target_link_uri": "https://engage.example.edu/lti/launch/",
            "claims": ["iss", "sub", "name", "given_name", "family_name", "email"],
        },
    }


@dataclass
class PlatformFixture:
    """A platform's configuration document, its registration reply, and where it is served."""

    config: dict[str, Any]
    reply: dict[str, Any]
    config_url: str

    @property
    def issuer(self) -> str:
        """Return the issuer the configuration advertises.

        Returns:
            The issuer string.
        """
        return str(self.config["issuer"])

    @property
    def registration_endpoint(self) -> str:
        """Return the registration endpoint the configuration advertises.

        Returns:
            The endpoint URL.
        """
        return str(self.config["registration_endpoint"])


def _replace_in_strings(value: Any, old: str, new: str) -> Any:
    """Replace a substring in every string of a parsed JSON document, keys included.

    Args:
        value: A parsed JSON value.
        old: Text to replace.
        new: Replacement text.

    Returns:
        A copy of the document with the replacement applied.
    """
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_replace_in_strings(item, old, new) for item in value]
    if isinstance(value, dict):
        return {
            _replace_in_strings(key, old, new): _replace_in_strings(item, old, new)
            for key, item in value.items()
        }
    return value


def fixture(name: str) -> PlatformFixture:
    """Load the named platform's documents, from fixture files if present, else inline.

    Args:
        name: ``"moodle"`` or ``"canvas"``.

    Returns:
        A fresh, independently mutable copy of the documents.
    """
    directory = FIXTURE_DIR / name
    config_file = directory / "openid-configuration.json"
    reply_file = directory / "registration-response.json"
    if name == "moodle":  # the real 4.5 samples recorded by the 7.0 spike
        config_file = directory / "moodle_openid_configuration_405.json"
        reply_file = directory / "moodle_registration_response_405.json"
    if config_file.is_file() and reply_file.is_file():
        config = json.loads(config_file.read_text(encoding="utf-8"))
        reply = json.loads(reply_file.read_text(encoding="utf-8"))
        if name == "moodle":
            # A sample comes from a dev site (http://localhost:8000, say). The tests assume a
            # production-shaped https root, so the sample's own root is swapped for it wherever it
            # appears. Every other field stays exactly as the platform sent it.
            sample_root = str(config["issuer"]).rstrip("/")
            config = _replace_in_strings(config, sample_root, MOODLE_TEST_ROOT)
            reply = _replace_in_strings(reply, sample_root, MOODLE_TEST_ROOT)
            return PlatformFixture(
                config, reply, f"{config['issuer']}/mod/lti/openid-configuration.php"
            )
        issuer = config["issuer"]
        return PlatformFixture(config, reply, f"{issuer}/api/lti/security/openid-configuration")
    if name == "moodle":
        root = MOODLE_TEST_ROOT
        return PlatformFixture(
            _moodle_config(root), _moodle_reply(root), f"{root}/mod/lti/openid-configuration.php"
        )
    if name == "canvas":
        return PlatformFixture(
            _canvas_config(),
            _canvas_reply(),
            "https://canvas.instructure.com/api/lti/security/openid-configuration",
        )
    raise KeyError(name)


@dataclass
class PlatformCall:
    """One request the registration code made to the stub platform."""

    method: str
    url: str
    headers: dict[str, str]
    body: dict[str, Any] | None
    max_bytes: int
    allow_http: bool
    allow_private: bool


@dataclass
class FakePlatform:
    """A stand-in for ``engage.http_guard.guarded_request`` that plays one platform.

    Set ``config_error``, ``config_status``, ``config_body``, ``post_error``, ``post_status`` or
    ``post_body`` before the call to script a failure. ``before_post`` runs just before the
    registration reply is returned, for tests that need to interleave.
    """

    fixture: PlatformFixture
    calls: list[PlatformCall] = field(default_factory=list)
    config_error: GuardError | None = None
    config_status: int = 200
    config_body: bytes | None = None
    post_error: GuardError | None = None
    post_status: int = 201
    post_body: bytes | None = None
    before_post: Callable[[], None] | None = None
    reply_for_call: Callable[[int], dict[str, Any]] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(
        self,
        method: str,
        url: str,
        *,
        max_bytes: int,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        allow_http: bool = False,
        allow_private: bool = False,
        **_ignored: Any,
    ) -> GuardedResponse:
        """Answer a guarded request the way the scripted platform would.

        Args:
            method: HTTP method.
            url: Requested URL.
            max_bytes: Size cap the caller asked for.
            headers: Request headers.
            body: Request body.
            allow_http: Guard flag, recorded.
            allow_private: Guard flag, recorded.
            **_ignored: Other guard arguments, such as timeout.

        Returns:
            The scripted response.

        Raises:
            GuardError: When a transport failure is scripted.
        """
        with self._lock:
            call = PlatformCall(
                method,
                url,
                dict(headers or {}),
                json.loads(body) if body else None,
                max_bytes,
                allow_http,
                allow_private,
            )
            self.calls.append(call)
            index = len([c for c in self.calls if c.method == "POST"])
        if method == "GET":
            if self.config_error is not None:
                raise self.config_error
            payload = (
                self.config_body
                if self.config_body is not None
                else json.dumps(self.fixture.config).encode()
            )
            return GuardedResponse(
                self.config_status, payload, {"content-type": "application/json"}
            )
        if self.before_post is not None:
            self.before_post()
        if self.post_error is not None:
            raise self.post_error
        reply = copy.deepcopy(self.fixture.reply)
        if self.reply_for_call is not None:
            reply = self.reply_for_call(index)
        payload = self.post_body if self.post_body is not None else json.dumps(reply).encode()
        return GuardedResponse(self.post_status, payload, {"content-type": "application/json"})

    @property
    def gets(self) -> list[PlatformCall]:
        """Return the GET calls made so far.

        Returns:
            The recorded GET calls.
        """
        return [call for call in self.calls if call.method == "GET"]

    @property
    def posts(self) -> list[PlatformCall]:
        """Return the POST calls made so far.

        Returns:
            The recorded POST calls.
        """
        return [call for call in self.calls if call.method == "POST"]

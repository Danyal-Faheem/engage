"""Signing and verification for the test-only LTI platform.

The platform key is generated once per process and never stored, so no private key is committed.
The authorization view and the JWKS view must run in the same process, so the e2e server runs a
threaded runserver. The claim names below are written out here rather than imported from Engage,
so the fake platform checks Engage's responses against the LTI spec and not against Engage itself.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import threading
import time
from collections.abc import Mapping
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

KEY_ID = "fake-lms-test-key"
# Must match the demo LTI registration written by engage_seed_demo. A test asserts they agree.
CLIENT_ID = "engage-demo-lti"
DEPLOYMENT_ID = "demo-deployment"
COURSE_KEY = "course-v1:Engage+ROBO101+2026_T1"
# A second mirrored course used only by multi-context E2E coverage.
SECOND_COURSE_KEY = "course-v1:Engage+DATA101+2026_T1"
# A course that Engage does not mirror. Its launches show the plain directory, not a course space.
UNMIRRORED_COURSE_KEY = "course-v1:Engage+CS101+2026_T1"
COURSES: dict[str, tuple[str, str]] = {
    COURSE_KEY: ("Intro to Robotics", "ROBO101"),
    SECOND_COURSE_KEY: ("Introduction to Data Science", "DATA101"),
    UNMIRRORED_COURSE_KEY: ("CS101 Introduction to Computing", "CS101"),
}

ID_TOKEN_TTL_SECONDS = 300
RESOURCE_KIND = "resource"
DEEP_LINKING_KIND = "deep_linking"
KINDS = (RESOURCE_KIND, DEEP_LINKING_KIND)

VERSION_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/version"
MESSAGE_TYPE_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/message_type"
DEPLOYMENT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
TARGET_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"
ROLES_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/roles"
CONTEXT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/context"
RESOURCE_LINK_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/resource_link"
CUSTOM_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/custom"
EXT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/ext"
LAUNCH_PRESENTATION_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/launch_presentation"
DEEP_LINKING_SETTINGS_CLAIM = "https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings"
CONTENT_ITEMS_CLAIM = "https://purl.imsglobal.org/spec/lti-dl/claim/content_items"
DATA_CLAIM = "https://purl.imsglobal.org/spec/lti-dl/claim/data"

ROLE_LEARNER = "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"
ROLE_INSTRUCTOR = "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
COURSE_TYPE = "http://purl.imsglobal.org/vocab/lis/v2/course#CourseOffering"


@dataclasses.dataclass(frozen=True)
class Persona:
    """A platform user who launches Engage.

    Attributes:
        lms_user_id: Platform user id sent as the id_token subject.
        username: Open edX username sent in the ext claim, as a PII-enabled Open edX does. It
            names the fake OAuth account the persona signs in as.
        name: Display name sent in the id_token.
        role: LTI membership role URI.
    """

    lms_user_id: str
    username: str
    name: str
    role: str


PERSONAS: dict[str, Persona] = {
    "learner": Persona(lms_user_id="1", username="learner", name="Jane Student", role=ROLE_LEARNER),
    "instructor": Persona(
        lms_user_id="4", username="instructor", name="Riley Instructor", role=ROLE_INSTRUCTOR
    ),
}


@dataclasses.dataclass(frozen=True)
class LaunchSpec:
    """What one launch asks the platform to send, carried through the OIDC round trip.

    Engage echoes ``lti_message_hint`` back to the authorization endpoint, so the launch settings
    travel with the request and the platform keeps no server-side state.

    Attributes:
        issuer: Platform issuer, which must equal the Engage registration's issuer.
        target: Absolute Engage launch URL, sent as target_link_uri.
        persona: Key into PERSONAS.
        kind: RESOURCE_KIND or DEEP_LINKING_KIND.
        accept_multiple: Whether the Deep Linking picker may select several items.
        engage_target: Optional custom ``engage_target`` for a resource launch.
        course_key: Course the launch belongs to, a key of COURSES.
        return_url: Optional ``launch_presentation.return_url`` override for resource launches.
    """

    issuer: str
    target: str
    persona: str
    kind: str
    accept_multiple: bool = False
    engage_target: str = ""
    course_key: str = COURSE_KEY
    return_url: str = ""

    def to_hint(self) -> str:
        """Encode the spec as an unpadded base64url JSON string.

        Returns:
            The value for the ``lti_message_hint`` parameter.
        """
        raw = json.dumps(dataclasses.asdict(self), separators=(",", ":"), sort_keys=True)
        return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")

    @classmethod
    def from_hint(cls, hint: str) -> LaunchSpec:
        """Decode and validate a hint produced by ``to_hint``.

        Args:
            hint: The ``lti_message_hint`` value Engage echoed back.

        Returns:
            The launch spec.

        Raises:
            ValueError: If the hint is malformed or names an unknown persona or kind.
        """
        try:
            padded = hint + "=" * (-len(hint) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode()))
            spec = cls(**data)
        except (ValueError, TypeError) as exc:
            raise ValueError("The launch hint is malformed.") from exc
        if spec.persona not in PERSONAS or spec.kind not in KINDS:
            raise ValueError("The launch hint names an unknown persona or kind.")
        if spec.course_key not in COURSES:
            raise ValueError("The launch hint names an unknown course.")
        return spec


_KEY_LOCK = threading.Lock()
_PRIVATE_KEY: rsa.RSAPrivateKey | None = None


def _platform_key() -> rsa.RSAPrivateKey:
    """Return the process-local platform signing key, generating it on first use.

    Returns:
        The RSA private key.
    """
    global _PRIVATE_KEY
    with _KEY_LOCK:
        if _PRIVATE_KEY is None:
            _PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        return _PRIVATE_KEY


def platform_jwks() -> dict[str, Any]:
    """Build the public JWKS that Engage fetches to verify launches.

    Returns:
        A JWKS document holding the platform's public key.
    """
    jwk: dict[str, Any] = json.loads(RSAAlgorithm.to_jwk(_platform_key().public_key()))
    jwk.update({"kid": KEY_ID, "alg": "RS256", "use": "sig"})
    return {"keys": [jwk]}


def build_id_token(spec: LaunchSpec, *, nonce: str, return_url: str, data: str) -> str:
    """Sign the LTI id_token for one launch.

    Args:
        spec: The launch to describe.
        nonce: The nonce Engage sent in the authorization request.
        return_url: The Deep Linking return endpoint, used for deep linking launches.
        data: Opaque platform state that Engage must echo in its response.

    Returns:
        A compact RS256 JWT.
    """
    persona = PERSONAS[spec.persona]
    issued = int(time.time())
    claims: dict[str, Any] = {
        "iss": spec.issuer,
        "aud": CLIENT_ID,
        "sub": persona.lms_user_id,
        "name": persona.name,
        "iat": issued,
        "exp": issued + ID_TOKEN_TTL_SECONDS,
        "nonce": nonce,
        VERSION_CLAIM: "1.3.0",
        DEPLOYMENT_CLAIM: DEPLOYMENT_ID,
        TARGET_CLAIM: spec.target,
        ROLES_CLAIM: [persona.role],
        CONTEXT_CLAIM: {
            "id": spec.course_key,
            "title": COURSES[spec.course_key][0],
            "label": COURSES[spec.course_key][1],
            "type": [COURSE_TYPE],
        },
        LAUNCH_PRESENTATION_CLAIM: {"document_target": "window"},
        # Open edX sends the username here only when PII sharing is enabled. Engage binds the
        # launch on this claim, so the fake platform sends it to keep e2e on the verified path.
        EXT_CLAIM: {"user_username": persona.username},
    }
    if spec.kind == RESOURCE_KIND:
        claims[MESSAGE_TYPE_CLAIM] = "LtiResourceLinkRequest"
        claims[RESOURCE_LINK_CLAIM] = {"id": "robo101-robotics-lab-1", "title": "Robotics Lab 1"}
        if spec.engage_target:
            claims[CUSTOM_CLAIM] = {"engage_target": spec.engage_target}
        if spec.return_url:
            claims[LAUNCH_PRESENTATION_CLAIM]["return_url"] = spec.return_url
    else:
        claims[MESSAGE_TYPE_CLAIM] = "LtiDeepLinkingRequest"
        claims[DEEP_LINKING_SETTINGS_CLAIM] = {
            "deep_link_return_url": return_url,
            "accept_types": ["ltiResourceLink"],
            "accept_presentation_document_targets": ["window"],
            "accept_multiple": spec.accept_multiple,
            "auto_create": False,
            "data": data,
        }
    return jwt.encode(claims, _platform_key(), algorithm="RS256", headers={"kid": KEY_ID})


def verify_deep_link_response(
    token: str, *, jwks: Mapping[str, Any], issuer: str, state: str
) -> dict[str, Any]:
    """Verify a Deep Linking response the way a platform must.

    Args:
        token: The JWT that Engage posted back.
        jwks: Engage's JWKS document, fetched from /lti/jwks/.
        issuer: This platform's issuer, which must equal the response audience.
        state: The data value the platform sent, which Engage must echo.

    Returns:
        The verified claims.

    Raises:
        ValueError: If the signature, audience, issuer, message type, deployment or echoed
            data does not match.
    """
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        keyset = jwt.PyJWKSet.from_dict(dict(jwks))
        key = next((jwk.key for jwk in keyset.keys if jwk.key_id == kid), None)
        if key is None:
            raise ValueError("No Engage key in the JWKS matches the response kid.")
        claims: dict[str, Any] = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=issuer,
            issuer=CLIENT_ID,
            options={"require": ["exp", "iat", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        raise ValueError(f"The response signature or claims are invalid: {exc}") from exc
    if claims.get(MESSAGE_TYPE_CLAIM) != "LtiDeepLinkingResponse":
        raise ValueError("The response is not a Deep Linking response.")
    if claims.get(DEPLOYMENT_CLAIM) != DEPLOYMENT_ID:
        raise ValueError("The response names another deployment.")
    if claims.get(DATA_CLAIM) != state:
        raise ValueError("The response does not echo the data this platform sent.")
    if not isinstance(claims.get(CONTENT_ITEMS_CLAIM), list):
        raise ValueError("The response has no content_items list.")
    return claims

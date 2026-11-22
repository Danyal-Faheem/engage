"""LTI Advantage Names and Role Provisioning Services (NRPS 2.0) connector adapter."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from typing import Any, Literal

import requests
from django.conf import settings

from engage.connectors.http import ConnectorHttpError, endpoint_template
from engage.connectors.models import Connector, Course
from engage.http_guard import origin_of
from engage.lti.advantage import (
    LTIAdvantageError,
    LTIAdvantageTokenError,
    advantage_request,
    is_allowed_service_url,
)
from engage.lti.tool_keys import MissingToolKeyError, get_active_tool_key

from .base import (
    Capability,
    ConnectorAdapter,
    RemoteCourse,
    RemoteEnrollment,
    RemoteGroup,
    RemoteMember,
)

logger = logging.getLogger(__name__)

NRPS_READONLY_SCOPE = "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly"
NRPS_MEDIA_TYPE = "application/vnd.ims.lti-nrps.v2.membershipcontainer+json"
DEFAULT_MAX_PAGES = 50
MAX_EXTERNAL_USER_ID_LENGTH = 512

_MEMBERSHIP_URI_PREFIXES = (
    "http://purl.imsglobal.org/vocab/lis/v2/membership",
    "https://purl.imsglobal.org/vocab/lis/v2/membership",
)
_STAFF_CONTEXT_ROLES = frozenset({"Instructor", "TeachingAssistant", "Administrator"})
_LEARNER_CONTEXT_ROLES = frozenset(
    {"Learner", "Student", "Member", "ContentDeveloper", "Manager", "Mentor", "Observer"}
)
_ALLOWED_CONTEXT_ROLES = _STAFF_CONTEXT_ROLES | _LEARNER_CONTEXT_ROLES


def _map_nrps_roles(raw_roles: Any) -> Literal["teaching_staff", "learner"] | None:
    """Map NRPS member ``roles`` using context-membership roles only.

    Only ``vocab/lis/v2/membership`` context roles (including sub-roles such as
    ``membership/Instructor#PrimaryInstructor``) and bare context role names are inspected.
    System (``system/person#...``), institution (``institution/person#...``), empty, and
    unrecognized roles are ignored so platform-only accounts are neither enrolled nor escalated.

    Args:
        raw_roles: Raw ``roles`` value from an NRPS member dictionary.

    Returns:
        ``"teaching_staff"``, ``"learner"``, or ``None`` if no context membership role matches.
    """
    if not isinstance(raw_roles, list):
        return None

    has_staff = False
    has_learner = False
    for entry in raw_roles:
        if not isinstance(entry, str):
            continue
        role = entry.strip()
        if not role:
            continue

        context_role = ""
        matched_prefix = next(
            (prefix for prefix in _MEMBERSHIP_URI_PREFIXES if role.startswith(prefix)), None
        )
        if matched_prefix is not None:
            rest = role[len(matched_prefix) :]
            if rest.startswith("#"):
                context_role = rest[1:]
            elif rest.startswith("/"):
                context_role = rest[1:].split("#", 1)[0]
            else:
                continue
        elif "://" not in role and "/" not in role and "#" not in role:
            if role in _ALLOWED_CONTEXT_ROLES:
                context_role = role
            else:
                continue
        else:
            continue

        if context_role in _STAFF_CONTEXT_ROLES:
            has_staff = True
        elif context_role in _LEARNER_CONTEXT_ROLES:
            has_learner = True

    if has_staff:
        return "teaching_staff"
    if has_learner:
        return "learner"
    return None


def _translate_advantage_error(exc: LTIAdvantageError, *, endpoint: str = "") -> ConnectorHttpError:
    """Translate ``LTIAdvantageError`` / ``LTIAdvantageTokenError`` into ``ConnectorHttpError``."""
    if isinstance(exc, LTIAdvantageTokenError):
        if exc.status_code == 429:
            error_code = "rate_limited"
        elif exc.status_code is not None and exc.status_code >= 500:
            error_code = "upstream_error"
        elif exc.code in {"token_request_failed", "service_redirect"}:
            error_code = "upstream_error"
        else:
            error_code = "auth_failed"
    elif exc.code in {"disallowed_service_url", "invalid_url"}:
        error_code = "forbidden"
    elif exc.code == "response_too_large":
        error_code = "too_large"
    elif exc.code == "registration_disabled":
        error_code = "auth_failed"
    else:
        error_code = "upstream_error"
    return ConnectorHttpError(
        error_code,
        status_code=exc.status_code,
        message=exc.detail or exc.code,
        endpoint=endpoint,
    )


def _extract_next_link(link_header: str) -> str | None:
    """Return the first ``rel="next"`` URL from a folded RFC 5988 ``Link`` header."""
    if not link_header:
        return None
    for link in requests.utils.parse_header_links(link_header):
        if not isinstance(link, dict):
            continue
        rel_val = next(
            (v for k, v in link.items() if isinstance(k, str) and k.lower() == "rel"),
            "",
        )
        rels = str(rel_val).lower().split()
        if "next" in rels:
            url = link.get("url")
            if isinstance(url, str) and url.strip():
                return url.strip()
    return None


class NrpsConnectorAdapter(ConnectorAdapter):
    """Connector adapter for LTI Advantage NRPS 2.0 course membership rosters."""

    def __init__(self, connector: Connector, *, max_pages: int = DEFAULT_MAX_PAGES) -> None:
        """Initialize the NRPS adapter.

        Args:
            connector: Target ``Connector`` instance with ``kind == Connector.Kind.LTI_NRPS``.
            max_pages: Maximum pagination pages to fetch per roster sync.
        """
        self.connector = connector
        self.max_pages = max_pages

    def capabilities(self) -> frozenset[Capability]:
        """Return the capabilities supported by this adapter.

        Returns:
            Frozenset containing ``ENROLLMENTS`` and ``USER_IDS_IN_ROSTER``.
        """
        return frozenset({Capability.ENROLLMENTS, Capability.USER_IDS_IN_ROSTER})

    def get_course(self, external_id: str) -> RemoteCourse | None:
        """Unsupported for NRPS connectors (no course catalogue endpoint)."""
        raise NotImplementedError("NRPS connectors do not support course catalogue lookup.")

    def iter_courses(self) -> Iterator[RemoteCourse]:
        """Unsupported for NRPS connectors (no course catalogue endpoint)."""
        raise NotImplementedError("NRPS connectors do not support course catalogue listing.")

    def iter_groups(self, course_external_id: str) -> Iterator[RemoteGroup]:
        """Unsupported for NRPS connectors (no course groups endpoint)."""
        raise NotImplementedError("NRPS connectors do not support course groups.")

    def resolve_user_ids(self, usernames: Sequence[str]) -> dict[str, str]:
        """Return empty mapping because NRPS rosters already carry the LTI user ID."""
        return {}

    def check(self) -> list[str]:
        """Verify LTI registration, token endpoint, and active ``ToolKey`` health.

        Returns:
            List of diagnostic finding strings, empty when healthy.
        """
        findings: list[str] = []
        registration = self.connector.registration
        if registration is None:
            findings.append("NRPS connector has no LTI registration.")
            return findings
        if not registration.enabled:
            findings.append("LTI registration is disabled.")
        if not (
            isinstance(registration.auth_token_url, str) and registration.auth_token_url.strip()
        ):
            findings.append("LTI registration has no auth_token_url.")
        try:
            get_active_tool_key()
        except MissingToolKeyError:
            findings.append("No active LTI tool signing key is configured.")
        return findings

    def iter_enrollments(self, course_external_id: str) -> Iterator[RemoteEnrollment]:
        """Iterate over NRPS 2.0 memberships for a linked course.

        Args:
            course_external_id: Course ``external_id`` on this connector.

        Yields:
            Zero-PII ``RemoteEnrollment`` records keyed by LTI ``user_id``.

        Raises:
            ConnectorHttpError: If configuration is missing, an HTTP or token error occurs,
                pagination leaves the initial origin or loops, or the payload is invalid.
        """
        course = (
            Course.objects.select_related(
                "lti_context",
                "connector__registration",
                "connector__registration__login_provider",
            )
            .filter(connector=self.connector, external_id=course_external_id)
            .first()
        )
        if (
            course is None
            or course.lti_context is None
            or not course.lti_context.nrps_memberships_url
        ):
            raise ConnectorHttpError(
                "not_found",
                message="Course has no NRPS memberships URL configured",
            )

        registration = course.connector.registration
        if registration is None:
            raise ConnectorHttpError(
                "auth_failed",
                message="NRPS connector has no LTI registration configured",
            )

        initial_url = course.lti_context.nrps_memberships_url
        if not is_allowed_service_url(initial_url, registration):
            raise ConnectorHttpError(
                "forbidden",
                message="NRPS memberships URL is not allowed for this registration",
                endpoint=endpoint_template("GET", initial_url),
            )
        try:
            initial_origin = origin_of(initial_url)
        except ValueError as exc:
            raise ConnectorHttpError(
                "forbidden",
                message="NRPS memberships URL is malformed",
                endpoint=endpoint_template("GET", initial_url),
            ) from exc

        max_enrollments = int(getattr(settings, "ENGAGE_SYNC_MAX_ENROLLMENTS", 50000))
        seen_urls: set[str] = set()
        current_url: str | None = initial_url
        page_count = 0
        emitted = 0

        while current_url:
            if current_url in seen_urls:
                raise ConnectorHttpError(
                    "invalid_payload",
                    message="NRPS pagination cycle detected",
                    endpoint=endpoint_template("GET", current_url),
                )
            seen_urls.add(current_url)

            page_count += 1
            if page_count > self.max_pages:
                raise ConnectorHttpError(
                    "too_large",
                    message="Exceeded maximum NRPS page count limit",
                    endpoint=endpoint_template("GET", current_url),
                )

            endpoint = endpoint_template("GET", current_url)
            try:
                resp = advantage_request(
                    registration,
                    "GET",
                    current_url,
                    scopes=[NRPS_READONLY_SCOPE],
                    headers={"Accept": NRPS_MEDIA_TYPE},
                )
            except LTIAdvantageError as exc:
                raise _translate_advantage_error(exc, endpoint=endpoint) from exc

            if resp.status_code == 401:
                raise ConnectorHttpError(
                    "auth_failed",
                    status_code=401,
                    message="NRPS authentication failed",
                    endpoint=endpoint,
                )
            if resp.status_code == 403:
                raise ConnectorHttpError(
                    "forbidden",
                    status_code=403,
                    message="NRPS access forbidden",
                    endpoint=endpoint,
                )
            if resp.status_code in {404, 410}:
                raise ConnectorHttpError(
                    "not_found",
                    status_code=resp.status_code,
                    message="NRPS resource not found",
                    endpoint=endpoint,
                )
            if resp.status_code == 429:
                raise ConnectorHttpError(
                    "rate_limited",
                    status_code=429,
                    message="NRPS rate limit exceeded",
                    endpoint=endpoint,
                )
            if resp.status_code >= 500:
                raise ConnectorHttpError(
                    "upstream_error",
                    status_code=resp.status_code,
                    message=f"NRPS server error HTTP {resp.status_code}",
                    endpoint=endpoint,
                )
            if resp.status_code != 200:
                raise ConnectorHttpError(
                    "upstream_error",
                    status_code=resp.status_code,
                    message=f"NRPS returned HTTP {resp.status_code}",
                    endpoint=endpoint,
                )

            try:
                payload = json.loads(resp.body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                raise ConnectorHttpError(
                    "invalid_payload",
                    status_code=resp.status_code,
                    message="NRPS endpoint did not return valid JSON",
                    endpoint=endpoint,
                ) from exc

            members = payload.get("members") if isinstance(payload, dict) else None
            if not isinstance(members, list):
                raise ConnectorHttpError(
                    "invalid_payload",
                    status_code=resp.status_code,
                    message="NRPS payload has no members list",
                    endpoint=endpoint,
                )

            for member in members:
                if not isinstance(member, dict):
                    continue
                raw_uid = member.get("user_id")
                if not isinstance(raw_uid, str | int) or isinstance(raw_uid, bool):
                    continue
                user_id = str(raw_uid).strip()
                if not user_id or len(user_id) > MAX_EXTERNAL_USER_ID_LENGTH:
                    continue

                status = member.get("status")
                if status in (None, "Active"):
                    is_active = True
                elif status in ("Inactive", "Deleted"):
                    is_active = False
                else:
                    continue

                mapped_role = _map_nrps_roles(member.get("roles"))
                if mapped_role is None:
                    continue

                yield RemoteEnrollment(
                    member=RemoteMember(username="", external_user_id=user_id),
                    role=mapped_role,
                    is_active=is_active,
                )
                emitted += 1
                if emitted > max_enrollments:
                    return

            next_url = _extract_next_link(resp.headers.get("link", ""))
            if next_url is not None:
                try:
                    next_origin = origin_of(next_url)
                except ValueError as exc:
                    raise ConnectorHttpError(
                        "forbidden",
                        message="NRPS pagination next URL is malformed",
                        endpoint=endpoint,
                    ) from exc
                if next_origin != initial_origin or not is_allowed_service_url(
                    next_url, registration
                ):
                    raise ConnectorHttpError(
                        "forbidden",
                        message="NRPS pagination next URL is outside allowed origin",
                        endpoint=endpoint,
                    )
                if next_url in seen_urls:
                    raise ConnectorHttpError(
                        "invalid_payload",
                        message="NRPS pagination cycle detected",
                        endpoint=endpoint,
                    )
            current_url = next_url


__all__ = ["NRPS_MEDIA_TYPE", "NRPS_READONLY_SCOPE", "NrpsConnectorAdapter"]

"""Tests for LTI NRPS 2.0 claim extraction, NrpsConnectorAdapter, and NRPS sync."""

from __future__ import annotations

import datetime
import gzip
import json
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest
from django.contrib import admin
from django.test import override_settings
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.adapters import (
    NRPS_DEFAULT_PAGE_LIMIT,
    NRPS_MEDIA_TYPE,
    NRPS_READONLY_SCOPE,
    NRPS_RESPONSE_MAX_BYTES,
    CanvasConnectorAdapter,
    Capability,
    NrpsConnectorAdapter,
    get_adapter,
)
from engage.connectors.http import ConnectorHttpError
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    Enrollment,
    ExternalUser,
    SyncJob,
)
from engage.connectors.services import SyncResult, sync_course
from engage.http_guard import ResponseTooLarge
from engage.lti.admin import LTIContextAdmin
from engage.lti.advantage import AdvantageResponse, LTIAdvantageError, LTIAdvantageTokenError
from engage.lti.models import (
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
)
from engage.lti.services import (
    CORRELATION_COOKIE,
    LTI_CONTEXT_CLAIM,
    LTI_DEPLOYMENT_CLAIM,
    LTI_MESSAGE_TYPE_CLAIM,
    LTI_NRPS_CLAIM,
    LTI_RESOURCE_LINK_CLAIM,
    LTI_ROLES_CLAIM,
    LTI_TARGET_CLAIM,
    LTI_VERSION_CLAIM,
    RESOURCE_LAUNCH_MESSAGE,
    ROLE_PREFIX,
    _digest,
    validate_launch_claims,
)
from engage.lti.tool_keys import rotate_tool_key
from engage.organizations.models import Membership
from engage.organizations.services import ensure_space
from engage.secret_store import generate_key
from local_server import LocalServer, RecordedRequest, StubResponse

ISSUER = "https://lms.example.edu"


@pytest.fixture
def registration(db: None) -> LTIRegistration:
    """Create an enabled LTI registration with token endpoint."""
    return LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id="engage-nrps-client",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
    )


@pytest.fixture
def deployment(registration: LTIRegistration) -> LTIDeployment:
    """Create an LTI deployment for the registration."""
    return LTIDeployment.objects.create(registration=registration, deployment_id="dep-1")


@pytest.fixture
def lti_context(deployment: LTIDeployment) -> LTIContext:
    """Create an LTIContext with a valid NRPS memberships URL."""
    return LTIContext.objects.create(
        deployment=deployment,
        context_id="course-42",
        title="Intro to Biology",
        label="BIO101",
        nrps_memberships_url=f"{ISSUER}/mod/lti/services.php/CourseSection/42/bindings/1/memberships?rlid=9",
        nrps_versions=["2.0"],
    )


@pytest.fixture
def nrps_connector(registration: LTIRegistration) -> Connector:
    """Create an enabled LTI_NRPS connector."""
    conn = Connector(
        kind=Connector.Kind.LTI_NRPS,
        name="Canvas NRPS",
        registration=registration,
        enabled=True,
    )
    conn.full_clean()
    conn.save()
    return conn


@pytest.fixture
def nrps_course(nrps_connector: Connector, lti_context: LTIContext) -> Course:
    """Create a tracked Course linked to lti_context on an LTI_NRPS connector."""
    return Course.objects.create(
        connector=nrps_connector,
        external_id=f"{lti_context.deployment.deployment_id}:{lti_context.context_id}",
        lti_context=lti_context,
        title="Old Title",
        short_code="OLD",
        tracked=True,
    )


def _attempt(registration: LTIRegistration) -> OIDCLoginAttempt:
    return OIDCLoginAttempt.objects.create(
        registration=registration,
        state_hash=_digest("state-1"),
        nonce_hash=_digest("nonce-1"),
        browser_binding_hash=_digest("binding-1"),
        expected_target="http://testserver/lti/launch/",
        expires_at=timezone.now() + datetime.timedelta(minutes=5),
    )


def _claims(
    attempt: OIDCLoginAttempt,
    deployment: LTIDeployment,
    *,
    nrps_claim: Any = ...,
) -> dict[str, Any]:
    now = timezone.now().timestamp()
    data: dict[str, Any] = {
        "iss": attempt.registration.issuer,
        "aud": attempt.registration.client_id,
        "sub": "user-101",
        "nonce": "nonce-1",
        "iat": now - 1,
        "exp": now + 300,
        LTI_VERSION_CLAIM: "1.3.0",
        LTI_MESSAGE_TYPE_CLAIM: RESOURCE_LAUNCH_MESSAGE,
        LTI_DEPLOYMENT_CLAIM: deployment.deployment_id,
        LTI_RESOURCE_LINK_CLAIM: {"id": "resource-1"},
        LTI_TARGET_CLAIM: attempt.expected_target,
        LTI_ROLES_CLAIM: [f"{ROLE_PREFIX}Learner"],
        LTI_CONTEXT_CLAIM: {
            "id": "ctx-nrps-1",
            "title": "NRPS Course",
            "label": "NRPS101",
            "type": ["CourseOffering"],
        },
        "name": "LTI Learner",
    }
    if nrps_claim is not ...:
        data[LTI_NRPS_CLAIM] = nrps_claim
    return data


def _json_response(
    payload: Any,
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> AdvantageResponse:
    return AdvantageResponse(
        status_code=status_code,
        headers=headers or {},
        body=json.dumps(payload).encode("utf-8"),
    )


# ---------------------------------------------------------------------------------------------
# LTIContext NRPS claim extraction, persistence, & admin
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_lti_context_admin_exposes_nrps_fields_readonly() -> None:
    """LTIContextAdmin marks nrps_memberships_url and nrps_versions read-only."""
    ctx_admin = LTIContextAdmin(LTIContext, admin.site)
    assert "nrps_memberships_url" in ctx_admin.readonly_fields
    assert "nrps_versions" in ctx_admin.readonly_fields


@pytest.mark.django_db
def test_launch_persists_valid_nrps_claim_and_preserves_on_missing_claim(
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
    registration: LTIRegistration,
    deployment: LTIDeployment,
) -> None:
    """Valid NRPS claim is extracted and saved on LTIContext without overwriting on omission."""
    nrps_url = f"{ISSUER}/api/lti/courses/7/names_and_roles?rlid=abc"
    attempt1 = _attempt(registration)
    claims1 = _claims(
        attempt1,
        deployment,
        nrps_claim={"context_memberships_url": nrps_url, "service_versions": ["2.0"]},
    )
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    monkeypatch.setattr("engage.lti.views.validate_signed_launch", lambda req, reg: claims1)

    res1 = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert res1.status_code == 303

    ctx = LTIContext.objects.get(deployment=deployment, context_id="ctx-nrps-1")
    assert ctx.nrps_memberships_url == nrps_url
    assert ctx.nrps_versions == ["2.0"]

    # Second launch without NRPS claim must preserve existing nrps_memberships_url
    attempt2 = OIDCLoginAttempt.objects.create(
        registration=registration,
        state_hash=_digest("state-2"),
        nonce_hash=_digest("nonce-1"),
        browser_binding_hash=_digest("binding-2"),
        expected_target="http://testserver/lti/launch/",
        expires_at=timezone.now() + datetime.timedelta(minutes=5),
    )
    claims2 = _claims(attempt2, deployment)
    client.cookies[CORRELATION_COOKIE] = "binding-2"
    monkeypatch.setattr("engage.lti.views.validate_signed_launch", lambda req, reg: claims2)

    res2 = client.post("/lti/launch/", {"state": "state-2", "id_token": "opaque"})
    assert res2.status_code == 303
    ctx.refresh_from_db()
    assert ctx.nrps_memberships_url == nrps_url


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_nrps",
    [
        "not-a-dict",
        {"context_memberships_url": "https://evil.example.com/nrps", "service_versions": ["2.0"]},
        {"context_memberships_url": "http://lms.example.edu/nrps", "service_versions": ["2.0"]},
        {"context_memberships_url": f"{ISSUER}/" + ("a" * 1000), "service_versions": ["2.0"]},
        {"context_memberships_url": f"{ISSUER}/nrps", "service_versions": "2.0"},
        {"context_memberships_url": f"{ISSUER}/nrps", "service_versions": ["1.0"]},
        {"context_memberships_url": f"{ISSUER}/nrps"},
        {"service_versions": ["2.0"]},
    ],
)
def test_launch_discards_invalid_or_off_origin_nrps_claim_without_failing(
    settings: Any,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    bad_nrps: Any,
) -> None:
    """Invalid, non-2.0, oversized, or off-origin NRPS claims are discarded cleanly."""
    settings.DEBUG = True
    settings.ENGAGE_INSECURE_LOCAL = True
    attempt = _attempt(registration)
    claims = _claims(attempt, deployment, nrps_claim=bad_nrps)
    validated = validate_launch_claims(claims, registration, attempt)
    assert validated.nrps_memberships_url == ""
    assert validated.nrps_versions == ()


@pytest.mark.django_db
def test_launch_discards_http_nrps_claim_when_debug_false_even_with_insecure_local(
    settings: Any,
) -> None:
    """Plain-HTTP NRPS service URLs require DEBUG=True even when ENGAGE_INSECURE_LOCAL=True."""
    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = True
    http_reg = LTIRegistration.objects.create(
        issuer="http://localhost:8100",
        client_id="nrps-http-client",
        auth_login_url="http://localhost:8100/mod/lti/auth.php",
        auth_token_url="http://localhost:8100/mod/lti/token.php",
        platform_jwks_url="http://localhost:8100/mod/lti/certs.php",
    )
    dep = LTIDeployment.objects.create(registration=http_reg, deployment_id="dep-http")
    attempt = _attempt(http_reg)
    claims = _claims(
        attempt,
        dep,
        nrps_claim={
            "context_memberships_url": "http://localhost:8100/mod/lti/services.php/nrps",
            "service_versions": ["2.0"],
        },
    )
    validated = validate_launch_claims(claims, http_reg, attempt)
    assert validated.nrps_memberships_url == ""
    assert validated.nrps_versions == ()


# ---------------------------------------------------------------------------------------------
# NrpsConnectorAdapter capabilities, check(), pagination, roles, & error translation
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_nrps_adapter_capabilities_and_registry(nrps_connector: Connector) -> None:
    """get_adapter returns NrpsConnectorAdapter with ENROLLMENTS + USER_IDS_IN_ROSTER only."""
    adapter = get_adapter(nrps_connector)
    assert isinstance(adapter, NrpsConnectorAdapter)
    assert adapter.capabilities() == frozenset(
        {Capability.ENROLLMENTS, Capability.USER_IDS_IN_ROSTER}
    )
    assert Capability.COURSE_CATALOGUE not in adapter.capabilities()
    assert Capability.GROUPS not in adapter.capabilities()
    assert Capability.LTI_SUBJECT_IS_USER_ID not in adapter.capabilities()


@pytest.mark.django_db
def test_nrps_adapter_check_verifies_registration_and_tool_key(
    nrps_connector: Connector, registration: LTIRegistration
) -> None:
    """check() returns [] when healthy and reports a bad ToolKey, token URL, or disabled reg."""
    adapter = NrpsConnectorAdapter(nrps_connector)
    assert any("signing key" in f for f in adapter.check())

    rotate_tool_key()
    assert adapter.check() == []

    with override_settings(ENGAGE_SECRETS_KEYS=(generate_key(),)):
        assert adapter.check() == ["The LTI tool signing key cannot be decrypted."]

    registration.auth_token_url = ""
    registration.save(update_fields=["auth_token_url"])
    assert any("auth_token_url" in f for f in adapter.check())

    registration.auth_token_url = f"{ISSUER}/mod/lti/token.php"
    registration.enabled = False
    registration.save(update_fields=["auth_token_url", "enabled"])
    assert any("disabled" in f for f in adapter.check())


@pytest.mark.django_db
def test_nrps_adapter_pagination_preserves_query_and_strips_pii(
    nrps_connector: Connector,
    nrps_course: Course,
    lti_context: LTIContext,
) -> None:
    """Multi-page folded Link pagination preserves query strings and strips all PII."""
    page1_url = f"{lti_context.nrps_memberships_url}&limit={NRPS_DEFAULT_PAGE_LIMIT}"
    page2_url = (
        f"{ISSUER}/mod/lti/services.php/CourseSection/42/bindings/1/memberships?page=2&rlid=9"
    )
    seen_calls: list[tuple[str, list[str], dict[str, str], int]] = []

    def fake_advantage_request(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: list[str],
        headers: dict[str, str] | None = None,
        max_bytes: int = 0,
    ) -> AdvantageResponse:
        seen_calls.append((url, list(scopes), dict(headers or {}), max_bytes))
        if url == page1_url:
            return _json_response(
                {
                    "members": [
                        {
                            "user_id": "sub-inst-1",
                            "name": "Prof Ada",
                            "given_name": "Ada",
                            "family_name": "Lovelace",
                            "email": "ada@example.edu",
                            "picture": "https://cdn.example.edu/ada.png",
                            "lis_person_sourcedid": "sis-1",
                            "status": "Active",
                            "roles": [
                                "http://purl.imsglobal.org/vocab/lis/v2/membership/Instructor#PrimaryInstructor"
                            ],
                        },
                        {
                            "user_id": "sub-ta-2",
                            "roles": [
                                "https://purl.imsglobal.org/vocab/lis/v2/membership/TeachingAssistant#TeachingAssistant"
                            ],
                        },
                    ]
                },
                headers={"link": f'<{page1_url}>; rel="self", <{page2_url}>; REL="next"'},
            )
        if url == page2_url:
            return _json_response(
                {
                    "members": [
                        {
                            "user_id": "sub-learner-3",
                            "status": "Inactive",
                            "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"],
                        },
                        {
                            "user_id": "sub-deleted-4",
                            "status": "Deleted",
                            "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Student"],
                        },
                    ]
                }
            )
        raise AssertionError(f"Unexpected URL: {url}")

    adapter = NrpsConnectorAdapter(nrps_connector)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        side_effect=fake_advantage_request,
    ):
        enrollments = list(adapter.iter_enrollments(nrps_course.external_id))

    assert [c[0] for c in seen_calls] == [page1_url, page2_url]
    assert seen_calls[0][1] == [NRPS_READONLY_SCOPE]
    assert seen_calls[0][2]["Accept"] == NRPS_MEDIA_TYPE
    assert seen_calls[0][3] == NRPS_RESPONSE_MAX_BYTES
    assert [
        (e.member.external_user_id, e.member.username, e.role, e.is_active) for e in enrollments
    ] == [
        ("sub-inst-1", "", "teaching_staff", True),
        ("sub-ta-2", "", "teaching_staff", True),
        ("sub-learner-3", "", "learner", False),
        ("sub-deleted-4", "", "learner", False),
    ]


@pytest.mark.django_db
def test_nrps_adapter_role_filtering_ignores_system_and_institution_roles(
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """Platform-only system/institution roles are skipped; mixed system+Learner stays learner."""
    payload = {
        "members": [
            {
                "user_id": "sys-admin-only",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/system/person#Administrator"],
            },
            {
                "user_id": "inst-faculty-only",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/institution/person#Instructor"],
            },
            {
                "user_id": "empty-roles",
                "roles": [],
            },
            {
                "user_id": "unknown-role",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Unknown"],
            },
            {
                "user_id": "sys-admin-plus-learner",
                "roles": [
                    "http://purl.imsglobal.org/vocab/lis/v2/system/person#Administrator",
                    "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner",
                ],
            },
            {
                "user_id": "ctx-admin",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Administrator"],
            },
            {
                "user_id": "bare-member",
                "roles": ["Member"],
            },
            {
                "user_id": "x" * 512,
                "roles": ["Instructor"],
            },
            {
                "user_id": "y" * 513,
                "roles": ["Instructor"],
            },
            {
                "user_id": "",
                "roles": ["Learner"],
            },
            {
                "user_id": 4242,
                "roles": ["Learner"],
            },
            {
                "user_id": True,
                "roles": ["Learner"],
            },
            {
                "user_id": {"id": "dict-uid"},
                "roles": ["Learner"],
            },
            {
                "user_id": ["list-uid"],
                "roles": ["Learner"],
            },
        ]
    }
    adapter = NrpsConnectorAdapter(nrps_connector)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        return_value=_json_response(payload),
    ):
        enrollments = list(adapter.iter_enrollments(nrps_course.external_id))

    assert [(e.member.external_user_id, e.role) for e in enrollments] == [
        ("sys-admin-plus-learner", "learner"),
        ("ctx-admin", "teaching_staff"),
        ("bare-member", "learner"),
        ("x" * 512, "teaching_staff"),
        ("4242", "learner"),
    ]


@pytest.mark.django_db
def test_nrps_adapter_rejects_cross_origin_next_link_before_request(
    registration: LTIRegistration,
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """Pagination refuses next links whose origin differs from initial_url even if allowed."""
    registration.allowed_service_origins = ["https://cdn-nrps.example.edu"]
    registration.save(update_fields=["allowed_service_origins"])
    called_urls: list[str] = []

    def fake_advantage_request(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: list[str],
        headers: dict[str, str] | None = None,
        max_bytes: int = 0,
    ) -> AdvantageResponse:
        called_urls.append(url)
        return _json_response(
            {"members": []},
            headers={"link": '<https://cdn-nrps.example.edu/nrps?page=2>; rel="next"'},
        )

    adapter = NrpsConnectorAdapter(nrps_connector)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        side_effect=fake_advantage_request,
    ):
        with pytest.raises(ConnectorHttpError) as exc_info:
            list(adapter.iter_enrollments(nrps_course.external_id))

    assert exc_info.value.error_code == "forbidden"
    assert len(called_urls) == 1


@pytest.mark.django_db
def test_nrps_adapter_cycle_guard_and_max_pages(
    nrps_connector: Connector,
    nrps_course: Course,
    lti_context: LTIContext,
) -> None:
    """Pagination aborts on Link cycle and enforces max_pages."""
    url1 = f"{lti_context.nrps_memberships_url}&limit={NRPS_DEFAULT_PAGE_LIMIT}"
    url2 = f"{ISSUER}/mod/lti/services.php/CourseSection/42/bindings/1/memberships?page=2"

    def cyclic_request(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: list[str],
        headers: dict[str, str] | None = None,
        max_bytes: int = 0,
    ) -> AdvantageResponse:
        next_u = url2 if url == url1 else url1
        return _json_response({"members": []}, headers={"link": f'<{next_u}>; rel="next"'})

    adapter = NrpsConnectorAdapter(nrps_connector, max_pages=10)
    with patch("engage.connectors.adapters.lti_nrps.advantage_request", side_effect=cyclic_request):
        with pytest.raises(ConnectorHttpError) as exc_info:
            list(adapter.iter_enrollments(nrps_course.external_id))
    assert exc_info.value.error_code == "invalid_payload"

    # Page cap
    page_counter = 0

    def many_pages_request(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: list[str],
        headers: dict[str, str] | None = None,
        max_bytes: int = 0,
    ) -> AdvantageResponse:
        nonlocal page_counter
        page_counter += 1
        return _json_response(
            {"members": []},
            headers={"link": f'<{ISSUER}/nrps?page={page_counter + 1}>; rel="next"'},
        )

    capped_adapter = NrpsConnectorAdapter(nrps_connector, max_pages=2)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        side_effect=many_pages_request,
    ):
        with pytest.raises(ConnectorHttpError) as cap_exc:
            list(capped_adapter.iter_enrollments(nrps_course.external_id))
    assert cap_exc.value.error_code == "too_large"
    assert page_counter == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("exc_or_resp", "expected_code"),
    [
        (LTIAdvantageTokenError("no_active_tool_key", detail="No key"), "auth_failed"),
        (LTIAdvantageTokenError("tool_key_unreadable", detail="Bad key"), "auth_failed"),
        (LTIAdvantageTokenError("token_rejected", status_code=429), "rate_limited"),
        (LTIAdvantageTokenError("token_request_failed", detail="Timeout"), "upstream_error"),
        (LTIAdvantageError("response_too_large", status_code=200), "too_large"),
        (LTIAdvantageError("disallowed_service_url"), "forbidden"),
        (_json_response({}, status_code=401), "auth_failed"),
        (_json_response({}, status_code=403), "forbidden"),
        (_json_response({}, status_code=404), "not_found"),
        (_json_response({}, status_code=410), "not_found"),
        (_json_response({}, status_code=429), "rate_limited"),
        (_json_response({}, status_code=503), "upstream_error"),
        (_json_response({"not_members": []}), "invalid_payload"),
    ],
)
def test_nrps_adapter_translates_errors_to_connector_http_error(
    nrps_connector: Connector,
    nrps_course: Course,
    exc_or_resp: Any,
    expected_code: str,
) -> None:
    """LTIAdvantageError/TokenError and HTTP/payload errors map to ConnectorHttpError codes."""
    adapter = NrpsConnectorAdapter(nrps_connector)
    kwargs: dict[str, Any] = (
        {"side_effect": exc_or_resp}
        if isinstance(exc_or_resp, Exception)
        else {"return_value": exc_or_resp}
    )
    with patch("engage.connectors.adapters.lti_nrps.advantage_request", **kwargs):
        with pytest.raises(ConnectorHttpError) as exc_info:
            list(adapter.iter_enrollments(nrps_course.external_id))
    assert exc_info.value.error_code == expected_code


# ---------------------------------------------------------------------------------------------
# sync_course integration with NrpsConnectorAdapter
# ---------------------------------------------------------------------------------------------


def _running_job(connector: Connector, course: Course) -> SyncJob:
    return SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )


@pytest.mark.django_db
def test_sync_course_nrps_links_lti_identity_creates_space_and_preserves_groups(
    registration: LTIRegistration,
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """NRPS sync_course updates metadata from LTIContext, links LTIIdentity, and skips groups."""
    long_sub = "lti-subject-" + ("z" * 490)
    assert len(long_sub) == 502
    learner = User.objects.create_user(email=None, display_name="Learner")
    staff = User.objects.create_user(email=None, display_name="Instructor")
    LTIIdentity.objects.create(registration=registration, subject=long_sub, user=learner)
    LTIIdentity.objects.create(registration=registration, subject="staff-sub-1", user=staff)

    existing_group = CourseGroup.objects.create(
        course=nrps_course,
        kind=CourseGroup.Kind.GROUP,
        external_id="g1",
        name="Existing Group",
    )
    ensure_space(existing_group)

    payload = {
        "members": [
            {
                "user_id": long_sub,
                "status": "Active",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"],
            },
            {
                "user_id": "staff-sub-1",
                "status": "Active",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"],
            },
            {
                "user_id": "unlaunched-learner",
                "status": "Active",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"],
            },
        ]
    }
    job = _running_job(nrps_connector, nrps_course)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        return_value=_json_response(payload),
    ):
        result = sync_course(job)

    assert result.status == "succeeded", result
    nrps_course.refresh_from_db()
    assert nrps_course.title == "Intro to Biology"
    assert nrps_course.short_code == "BIO101"
    assert nrps_course.space is not None
    assert CourseGroup.objects.filter(pk=existing_group.pk).exists()

    ext_learner = ExternalUser.objects.get(connector=nrps_connector, external_user_id=long_sub)
    assert ext_learner.user == learner
    assert (
        ExternalUser.objects.get(
            connector=nrps_connector, external_user_id="unlaunched-learner"
        ).user
        is None
    )

    roles = dict(
        Membership.objects.filter(organization=nrps_course.space).values_list("user_id", "role")
    )
    assert roles == {learner.pk: Membership.Role.MEMBER, staff.pk: Membership.Role.OFFICER}


@pytest.mark.django_db
def test_sync_course_nrps_skips_when_nrps_url_blank_and_handles_404_410(
    nrps_connector: Connector,
    nrps_course: Course,
    lti_context: LTIContext,
) -> None:
    """Blank NRPS URL marks SKIPPED; HTTP 404/410 applies missing/archived lifecycle."""
    lti_context.nrps_memberships_url = ""
    lti_context.save(update_fields=["nrps_memberships_url"])

    job1 = _running_job(nrps_connector, nrps_course)
    res1 = sync_course(job1)
    assert res1.status == "skipped"
    assert res1.error_code == "nrps_not_configured"

    # Restore URL and test 410 Gone
    lti_context.nrps_memberships_url = f"{ISSUER}/nrps/42"
    lti_context.save(update_fields=["nrps_memberships_url"])

    job2 = _running_job(nrps_connector, nrps_course)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        return_value=_json_response({}, status_code=410),
    ):
        res2 = sync_course(job2)
    assert res2.status == "succeeded"
    assert res2.counters == {"missing": 1}
    nrps_course.refresh_from_db()
    assert nrps_course.status == Course.Status.MISSING


@pytest.mark.django_db
def test_sync_course_nrps_preserves_shrink_guard_on_invalid_payload(
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """Invalid payload fails without deleting existing active enrollments."""
    ext = ExternalUser.objects.create(connector=nrps_connector, external_user_id="u1")
    Enrollment.objects.create(
        course=nrps_course, external_user=ext, role=Enrollment.Role.LEARNER, is_active=True
    )

    job = _running_job(nrps_connector, nrps_course)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        return_value=_json_response({"bad": "shape"}),
    ):
        res = sync_course(job)
    assert res.status == "failed"
    assert res.error_code == "invalid_payload"
    assert Enrollment.objects.filter(course=nrps_course, is_active=True).count() == 1


@pytest.mark.django_db
def test_sync_course_nrps_abandons_when_concurrent_handover_detaches_course(
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """If a native handover clears lti_context/tracked before apply, NRPS sync marks SKIPPED."""
    payload = {
        "members": [
            {
                "user_id": "u-concurrent",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"],
            }
        ]
    }

    def fake_request_with_concurrent_handover(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: list[str],
        headers: dict[str, str] | None = None,
        max_bytes: int = 0,
    ) -> AdvantageResponse:
        # Simulate native handover running during the HTTP fetch phase
        Course.objects.filter(pk=nrps_course.pk).update(lti_context=None, tracked=False)
        return _json_response(payload)

    job = _running_job(nrps_connector, nrps_course)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        side_effect=fake_request_with_concurrent_handover,
    ):
        res: SyncResult = sync_course(job)

    assert res.status == "skipped"
    assert res.error_code == "nrps_detached"
    assert not Enrollment.objects.filter(course=nrps_course).exists()


@pytest.mark.django_db
def test_nrps_role_mapping_skips_non_enrolled_and_keeps_paired_staff(
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """Learner/Student/Member map to learner; Mentor/Observer/standalone ContentDeveloper skip."""
    payload = {
        "members": [
            {
                "user_id": "u-learner",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"],
            },
            {
                "user_id": "u-student",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Student"],
            },
            {"user_id": "u-member", "roles": ["Member"]},
            {
                "user_id": "u-mentor",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Mentor"],
            },
            {
                "user_id": "u-observer",
                "roles": ["http://purl.imsglobal.org/vocab/lis/v2/membership#Observer"],
            },
            {"user_id": "u-cd-only", "roles": ["ContentDeveloper"]},
            {"user_id": "u-mgr-only", "roles": ["Manager"]},
            {
                "user_id": "u-cd-inst",
                "roles": [
                    "http://purl.imsglobal.org/vocab/lis/v2/membership#ContentDeveloper",
                    "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor",
                ],
            },
        ]
    }
    adapter = NrpsConnectorAdapter(nrps_connector)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        return_value=_json_response(payload),
    ):
        enrollments = list(adapter.iter_enrollments(nrps_course.external_id))

    assert [(e.member.external_user_id, e.role) for e in enrollments] == [
        ("u-learner", "learner"),
        ("u-student", "learner"),
        ("u-member", "learner"),
        ("u-cd-inst", "teaching_staff"),
    ]


@pytest.mark.django_db
def test_observer_parity_between_nrps_and_canvas_adapters(
    registration: LTIRegistration,
    nrps_connector: Connector,
    nrps_course: Course,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both NrpsConnectorAdapter and CanvasConnectorAdapter exclude Observer roles."""
    monkeypatch.setenv("CANVAS_PARITY_TOKEN", "canvas-tok")
    canvas_conn = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name="Canvas Parity",
        registration=registration,
        base_url="https://canvas.example.edu",
        internal_base_url="http://canvas.internal",
        client_id="canvas-id",
        client_secret_env="CANVAS_PARITY_TOKEN",
    )

    nrps_payload = {
        "members": [
            {"user_id": "u-student", "roles": ["Learner"]},
            {"user_id": "u-observer", "roles": ["Observer"]},
        ]
    }
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        return_value=_json_response(nrps_payload),
    ):
        nrps_ids = [
            e.member.external_user_id
            for e in NrpsConnectorAdapter(nrps_connector).iter_enrollments(nrps_course.external_id)
        ]

    from unittest.mock import MagicMock

    canvas_resp = MagicMock()
    canvas_resp.status_code = 200
    canvas_resp.headers = {}
    canvas_resp.content = json.dumps(
        [
            {"type": "StudentEnrollment", "user_id": "u-student", "enrollment_state": "active"},
            {"type": "ObserverEnrollment", "user_id": "u-observer", "enrollment_state": "active"},
        ]
    ).encode("utf-8")
    canvas_client = MagicMock()
    canvas_client.max_pages = 50
    canvas_client.get.return_value = canvas_resp
    canvas_ids = [
        e.member.external_user_id
        for e in CanvasConnectorAdapter(canvas_conn, client=canvas_client).iter_enrollments("101")
    ]

    assert nrps_ids == ["u-student"]
    assert canvas_ids == ["u-student"]


@pytest.mark.django_db
def test_nrps_large_paginated_roster_20000_members_and_limit_query_handling(
    nrps_connector: Connector,
    nrps_course: Course,
    lti_context: LTIContext,
) -> None:
    """A 20,000-member roster across 40 pages succeeds and preserves query params / limit."""
    total_pages = 40
    per_page = 500
    lti_context.nrps_memberships_url = (
        f"{ISSUER}/nrps/memberships?"
        "role=http%3A%2F%2Fpurl.imsglobal.org%2Fvocab%2Flis%2Fv2%2Fmembership%23Learner"
    )
    lti_context.save(update_fields=["nrps_memberships_url"])

    seen_urls: list[str] = []

    def paged_request(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: list[str],
        headers: dict[str, str] | None = None,
        max_bytes: int = 0,
    ) -> AdvantageResponse:
        seen_urls.append(url)
        page_idx = len(seen_urls)
        start = (page_idx - 1) * per_page
        members = [
            {"user_id": f"u-{i}", "roles": ["Learner"]} for i in range(start, start + per_page)
        ]
        hdrs = (
            {"link": f'</nrps/memberships?page={page_idx + 1}>; rel="next"'}
            if page_idx < total_pages
            else {}
        )
        return _json_response({"members": members}, headers=hdrs)

    adapter = NrpsConnectorAdapter(nrps_connector)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        side_effect=paged_request,
    ):
        enrollments = list(adapter.iter_enrollments(nrps_course.external_id))

    assert len(enrollments) == total_pages * per_page
    assert len(seen_urls) == total_pages
    assert "limit=500" in seen_urls[0]
    assert "role=" in seen_urls[0]
    assert seen_urls[1] == f"{ISSUER}/nrps/memberships?page=2"

    # Existing limit parameter is preserved without duplication.
    lti_context.nrps_memberships_url = f"{ISSUER}/nrps/memberships?role=Learner&limit=200"
    lti_context.save(update_fields=["nrps_memberships_url"])
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        return_value=_json_response({"members": []}),
    ) as mock_adv:
        list(adapter.iter_enrollments(nrps_course.external_id))
    assert mock_adv.call_args.args[2] == f"{ISSUER}/nrps/memberships?role=Learner&limit=200"


@pytest.mark.django_db
def test_nrps_relative_next_link_resolution_and_invalid_links(
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """Relative next links resolve against current_url; off-origin or bad chars fail forbidden."""
    calls: list[str] = []

    def rel_request(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: list[str],
        headers: dict[str, str] | None = None,
        max_bytes: int = 0,
    ) -> AdvantageResponse:
        calls.append(url)
        if len(calls) == 1:
            return _json_response(
                {"members": [{"user_id": "u1", "roles": ["Learner"]}]},
                headers={"link": '</courses/1/members?page=2>; rel="next"'},
            )
        return _json_response({"members": [{"user_id": "u2", "roles": ["Learner"]}]})

    adapter = NrpsConnectorAdapter(nrps_connector)
    with patch("engage.connectors.adapters.lti_nrps.advantage_request", side_effect=rel_request):
        enrollments = list(adapter.iter_enrollments(nrps_course.external_id))

    assert [e.member.external_user_id for e in enrollments] == ["u1", "u2"]
    assert calls[1] == f"{ISSUER}/courses/1/members?page=2"

    for bad_link in (
        '<https://evil.example.com/nrps?page=2>; rel="next"',
        '<//evil.example.com/nrps?page=2>; rel="next"',
        '</courses/1/members\n?page=2>; rel="next"',
    ):
        with patch(
            "engage.connectors.adapters.lti_nrps.advantage_request",
            return_value=_json_response({"members": []}, headers={"link": bad_link}),
        ):
            with pytest.raises(ConnectorHttpError) as exc_info:
                list(adapter.iter_enrollments(nrps_course.external_id))
        assert exc_info.value.error_code == "forbidden"


@pytest.mark.django_db
def test_nrps_oversized_response_under_guarded_transport_maps_to_too_large(
    registration: LTIRegistration,
    nrps_connector: Connector,
    nrps_course: Course,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Oversized guarded NRPS response translates ResponseTooLarge to too_large."""
    registration.source = LTIRegistration.Source.DYNAMIC
    registration.save(update_fields=["source"])

    def oversized_guard(*args: Any, **kwargs: Any) -> Any:
        raise ResponseTooLarge(NRPS_RESPONSE_MAX_BYTES)

    adapter = NrpsConnectorAdapter(nrps_connector)
    with (
        patch("engage.lti.advantage.fetch_service_token", return_value="svc-tok"),
        patch("engage.lti.advantage.guarded_request", side_effect=oversized_guard),
    ):
        with pytest.raises(ConnectorHttpError) as exc_info:
            list(adapter.iter_enrollments(nrps_course.external_id))
    assert exc_info.value.error_code == "too_large"


@pytest.mark.django_db
def test_nrps_limit_skipped_when_url_near_max_length_and_small_page_pagination(
    nrps_connector: Connector,
    nrps_course: Course,
    lti_context: LTIContext,
) -> None:
    """Near-1000-char URLs keep valid length, and small LMS pages can paginate up to limit."""
    from engage.lti.advantage import MAX_SERVICE_URL_LENGTH

    base = f"{ISSUER}/nrps/memberships?"
    long_url = base + "x=" + ("a" * (MAX_SERVICE_URL_LENGTH - len(base) - 4))
    assert len(long_url) <= MAX_SERVICE_URL_LENGTH
    assert len(long_url) + len("&limit=500") > MAX_SERVICE_URL_LENGTH
    lti_context.nrps_memberships_url = long_url
    lti_context.save(update_fields=["nrps_memberships_url"])

    adapter = NrpsConnectorAdapter(nrps_connector)
    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        return_value=_json_response({"members": []}),
    ) as mock_adv:
        list(adapter.iter_enrollments(nrps_course.external_id))
    assert mock_adv.call_args.args[2] == long_url

    # Platform capping pages to 50 members succeeds past 105 pages under default max_pages=None.
    lti_context.nrps_memberships_url = f"{ISSUER}/nrps/memberships"
    lti_context.save(update_fields=["nrps_memberships_url"])
    total_pages = 110
    per_page = 50
    seen_pages = 0

    def small_paged_request(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: list[str],
        headers: dict[str, str] | None = None,
        max_bytes: int = 0,
    ) -> AdvantageResponse:
        nonlocal seen_pages
        seen_pages += 1
        start = (seen_pages - 1) * per_page
        members = [
            {"user_id": f"small-{i}", "roles": ["Learner"]} for i in range(start, start + per_page)
        ]
        hdrs = (
            {"link": f'</nrps/memberships?page={seen_pages + 1}>; rel="next"'}
            if seen_pages < total_pages
            else {}
        )
        return _json_response({"members": members}, headers=hdrs)

    with patch(
        "engage.connectors.adapters.lti_nrps.advantage_request",
        side_effect=small_paged_request,
    ):
        enrollments = list(adapter.iter_enrollments(nrps_course.external_id))
    assert len(enrollments) == total_pages * per_page
    assert seen_pages == total_pages


@pytest.mark.django_db
@pytest.mark.parametrize("source", LTIRegistration.Source.values)
def test_nrps_roster_is_read_from_a_platform_that_compresses_every_answer(
    source: str,
    local_server: Callable[..., LocalServer],
    settings: Any,
    registration: LTIRegistration,
    lti_context: LTIContext,
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """Every page and the token are decompressed, whoever registered the platform."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    rotate_tool_key()
    server = local_server()
    site = f"http://127.0.0.1:{server.port}"

    def always_gzip(request: RecordedRequest) -> StubResponse:
        headers = {"Content-Encoding": "gzip"}
        if request.path == "/token":
            answer: dict[str, Any] = {"access_token": "tok", "expires_in": 300}
        else:
            page = 2 if "page=2" in request.path else 1
            answer = {"members": [{"user_id": f"u{page}", "roles": ["Learner"]}]}
            if page == 1:
                headers["Link"] = f'<{site}/members?page=2>; rel="next"'
        return StubResponse(200, gzip.compress(json.dumps(answer).encode()), headers)

    server.responder = always_gzip
    registration.source = source
    registration.issuer = site
    registration.auth_token_url = f"{site}/token"
    registration.save()
    lti_context.nrps_memberships_url = f"{site}/members"
    lti_context.save()

    adapter = NrpsConnectorAdapter(Connector.objects.get(pk=nrps_connector.pk))
    enrollments = list(adapter.iter_enrollments(nrps_course.external_id))

    assert [enrollment.member.external_user_id for enrollment in enrollments] == ["u1", "u2"]


@pytest.mark.django_db
def test_nrps_sync_row_tells_a_certificate_failure_apart(
    local_server: Callable[..., LocalServer],
    self_signed_cert: Callable[..., tuple[str, str]],
    settings: Any,
    registration: LTIRegistration,
    lti_context: LTIContext,
    nrps_connector: Connector,
    nrps_course: Course,
) -> None:
    """The operator sees why the roster failed, and not only that an LTI request did."""
    settings.DEBUG = True
    rotate_tool_key()
    server = local_server(self_signed_cert("127.0.0.1"))
    site = f"https://127.0.0.1:{server.port}"
    registration.issuer = site
    registration.auth_token_url = f"{site}/token"
    registration.save()
    lti_context.nrps_memberships_url = f"{site}/members"
    lti_context.save()

    job = _running_job(nrps_connector, nrps_course)
    assert sync_course(job).error_code == "upstream_error"
    job.refresh_from_db()
    assert job.error_detail.startswith("Outbound LTI service request failed (transport, SSLError).")
    assert str(server.port) not in job.error_detail

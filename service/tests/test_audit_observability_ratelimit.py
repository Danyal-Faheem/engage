"""Tests for B4 (Audit log), B5 (Observability), and B9 (Rate limiting)."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import subprocess
import sys
import time
import types
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import OperationalError, connection
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm
from rest_framework.request import Request
from rest_framework.test import APIClient
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle, UserRateThrottle

from engage import secret_store
from engage.api.throttling import (
    FailOpenAnonRateThrottle,
    FailOpenScopedRateThrottle,
    FailOpenUserRateThrottle,
)
from engage.api.views import CalendarFeedTokenThrottle
from engage.audit.admin import AuditEventAdmin
from engage.audit.context import get_audit_context, reset_audit_context, set_audit_context
from engage.audit.models import AuditEvent
from engage.audit.services import hash_ip, record
from engage.connectors.admin import ConnectorAdmin
from engage.connectors.models import Connector, SyncJob
from engage.events.services import (
    cancel_event,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    restore_attendance,
    revealed_checkin_pin,
    rotate_calendar_feed_token,
    rotate_checkin_pin,
    self_check_in,
    void_attendance,
)
from engage.http_guard import GuardedResponse
from engage.identity.adapters.base import Profile
from engage.identity.adapters.openedx import OpenEdxOAuthAdapter
from engage.identity.admin import LoginProviderAdmin
from engage.identity.models import LoginProvider, SAMLProviderConfig
from engage.identity.services import attach_lti_identity
from engage.jobs.models import Job
from engage.lti import platform_connect
from engage.lti.admin import LTIIdentityAdmin, LTIRegistrationAdmin
from engage.lti.models import LTIDeployment, LTIIdentity, LTIRegistration, PendingLaunch
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    admin_update_membership,
    appoint_officer,
    approve_membership,
    create_membership_for_staff,
    decline_membership,
    leave_membership,
    remove_member,
    remove_officer_role,
    request_membership,
    restore_membership,
)
from engage.project.observability import (
    JsonLogFormatter,
    SensitiveDataFilter,
    TextLogFormatter,
    _sentry_before_send,
    init_sentry,
    record_login_failure,
    reset_metrics,
    scrub_sensitive_text,
)
from engage.project.ratelimit import (
    check_rate_limit,
    rate_limit_client_key,
    rate_limit_exhausted,
    record_rate_limit_hit,
    resolve_client_ip,
)
from engage.project.settings import _drf_default_throttle_classes, _validated_positive_int

User = get_user_model()


# ---------------------------------------------------------------------------
# B4: Append-only Audit Log
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_audit_event_is_append_only_and_admin_readonly() -> None:
    staff = User.objects.create_user(
        email="staff-audit@example.edu", display_name="Staff Audit", is_staff=True
    )
    event = record(
        "membership.removed",
        None,
        actor=staff,
        changes={"reason": "inactive"},
        request_id="req-append-1",
        ip_address="203.0.113.10",
    )
    assert event.ip_hash == hash_ip("203.0.113.10")
    assert "203.0.113.10" not in event.ip_hash
    assert hash_ip("") == ""

    event.action = "tampered"
    with pytest.raises(ValueError, match="append-only"):
        event.save()

    rf = RequestFactory()
    req = rf.get("/admin/audit/auditevent/")
    req.user = staff
    model_admin = AuditEventAdmin(AuditEvent, AdminSite())
    assert model_admin.has_add_permission(req) is False
    assert model_admin.has_change_permission(req, event) is False
    assert model_admin.has_delete_permission(req, event) is False


@pytest.mark.django_db
def test_audit_changes_scrubs_sensitive_keys_and_serializes_types() -> None:
    org = Organization.objects.create(slug="scrub-club", name="Scrub Club")
    now = timezone.now()
    event = record(
        "custom.test",
        org,
        changes={
            "client_secret": "super-secret",
            "api_token": "tok-123",
            "user_password": "pw",
            "checkin_pin": "123456",
            "private_key_pem": "-----BEGIN PRIVATE KEY-----",
            "authorization_header": "Bearer abc",
            "cookie_value": "sess=xyz",
            "connect_assertion": "jwt-value",
            "jws_signature": "sig-value",
            "nested": [{"ws_token": "secret-ws", "safe_id": org.id}],
            "when": now,
            "kind": Organization.Kind.CLUB,
        },
    )
    assert event.organization_id == org.id
    assert event.object_type == "organizations.organization"
    assert event.object_id == str(org.id)
    assert event.changes["client_secret"] == "[REDACTED]"
    assert event.changes["api_token"] == "[REDACTED]"
    assert event.changes["user_password"] == "[REDACTED]"
    assert event.changes["checkin_pin"] == "[REDACTED]"
    assert event.changes["private_key_pem"] == "[REDACTED]"
    assert event.changes["authorization_header"] == "[REDACTED]"
    assert event.changes["cookie_value"] == "[REDACTED]"
    assert event.changes["connect_assertion"] == "[REDACTED]"
    assert event.changes["jws_signature"] == "[REDACTED]"
    assert event.changes["nested"] == [{"ws_token": "[REDACTED]", "safe_id": str(org.id)}]
    assert event.changes["when"] == now.isoformat()
    assert event.changes["kind"] == "club"


@pytest.mark.django_db
def test_wired_org_and_event_services_write_exact_audit_events() -> None:
    staff = User.objects.create_user(
        email="staff-svc@example.edu", display_name="Dean Staff", is_staff=True
    )
    officer = User.objects.create_user(email="officer-svc@example.edu", display_name="Sam Officer")
    member_a = User.objects.create_user(email="ma@example.edu", display_name="Member Alpha")
    member_b = User.objects.create_user(email="mb@example.edu", display_name="Member Beta")
    org = Organization.objects.create(
        slug="robotics-audit",
        name="Robotics Audit",
        membership_policy=Organization.MembershipPolicy.APPROVAL,
    )
    Membership.objects.create(
        organization=org,
        user=officer,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )

    # Approve -> Decline -> Appoint -> Remove officer -> Remove member -> Restore -> Leave
    m_a = request_membership(org, member_a)
    m_b = request_membership(org, member_b)
    assert AuditEvent.objects.filter(organization=org).count() == 0

    approve_membership(officer, m_a)
    decline_membership(officer, m_b)
    appoint_officer(staff, m_a, title="Treasurer")
    remove_officer_role(staff, m_a)
    remove_member(officer, m_a)
    restore_membership(officer, m_a)
    leave_membership(member_a, m_a)

    actions = list(
        AuditEvent.objects.filter(organization=org)
        .order_by("at", "id")
        .values_list("action", flat=True)
    )
    assert actions == [
        "membership.approved",
        "membership.declined",
        "membership.role_changed",
        "membership.role_changed",
        "membership.removed",
        "membership.restored",
        "membership.left",
    ]

    # Event lifecycle + PIN rotation + attendance void/restore + export
    AuditEvent.objects.filter(organization=org).delete()
    now = timezone.now()
    event = create_event(
        officer,
        org,
        title="Audit Workshop",
        starts_at=now - timedelta(minutes=10),
        ends_at=now + timedelta(hours=2),
    )
    assert AuditEvent.objects.filter(organization=org).count() == 0

    publish_event(officer, event)
    rotated = rotate_checkin_pin(officer, event)
    reg = register_for_event(rotated, officer)
    att = check_in_registration(officer, reg)
    void_attendance(officer, att)
    restore_attendance(officer, att)

    api_client = APIClient()
    api_client.force_authenticate(user=officer)
    export_resp = api_client.get(f"/api/v1/events/{event.id}/attendance.csv")
    assert export_resp.status_code == 200
    cancel_event(officer, rotated)

    event_actions = list(
        AuditEvent.objects.filter(organization=org)
        .order_by("at", "id")
        .values_list("action", flat=True)
    )
    assert event_actions == [
        "event.status_changed",
        "event.pin_rotated",
        "attendance.voided",
        "attendance.restored",
        "attendance.exported",
        "event.status_changed",
    ]
    pin_evt = AuditEvent.objects.get(organization=org, action="event.pin_rotated")
    assert revealed_checkin_pin(rotated) not in json.dumps(pin_evt.changes)


@pytest.mark.django_db
def test_wired_identity_lti_connector_admin_and_platform_connect_audit_events() -> None:
    staff = User.objects.create_user(
        email="staff-admin-audit@example.edu", display_name="Admin Staff", is_staff=True
    )
    learner = User.objects.create_user(
        email="learner-link@example.edu", display_name="Learner Link"
    )
    rf = RequestFactory()
    admin_site = AdminSite()

    # LoginProviderAdmin.save_model
    provider = LoginProvider(
        kind="openedx",
        name="Campus edX",
        base_url="https://lms.audit.edu",
        client_id="cid-1",
        client_secret_env="TEST_EDX_SECRET",
        enabled=True,
    )
    lp_admin = LoginProviderAdmin(LoginProvider, admin_site)
    req = rf.post("/admin/identity/loginprovider/add/")
    req.user = staff
    lp_form = MagicMock(changed_data=["name", "client_secret_env"])
    lp_admin.save_model(req, provider, lp_form, change=False)
    assert (
        AuditEvent.objects.filter(action="provider.changed", object_id=str(provider.pk)).count()
        == 1
    )

    # LTIRegistrationAdmin.save_model
    reg = LTIRegistration(
        issuer="https://moodle.audit.edu",
        client_id="lti-cid-1",
        auth_login_url="https://moodle.audit.edu/auth",
        auth_token_url="https://moodle.audit.edu/token",
        platform_jwks_url="https://moodle.audit.edu/jwks",
        source=LTIRegistration.Source.DYNAMIC,
        enabled=True,
    )
    reg_admin = LTIRegistrationAdmin(LTIRegistration, admin_site)
    reg_form = MagicMock(changed_data=["enabled"])
    reg_admin.save_model(req, reg, reg_form, change=False)
    assert (
        AuditEvent.objects.filter(action="registration.changed", object_id=str(reg.pk)).count() == 1
    )

    # ConnectorAdmin.save_model
    connector = Connector(
        kind=Connector.Kind.OPENEDX,
        name="Audit Connector",
        base_url="https://lms.audit.edu",
        client_id="conn-cid",
        client_secret_env="TEST_CONN_SECRET",
        login_provider=provider,
        enabled=True,
    )
    conn_admin = ConnectorAdmin(Connector, admin_site)
    conn_form = MagicMock(changed_data=["name", "client_secret_env"])
    conn_admin.save_model(req, connector, conn_form, change=False)
    assert (
        AuditEvent.objects.filter(action="connector.changed", object_id=str(connector.pk)).count()
        == 1
    )

    # identity.linked + LTIIdentityAdmin.unlink_lti_identities -> identity.unlinked
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    pending = PendingLaunch.objects.create(
        token_hash=hashlib.sha256(b"t1").hexdigest(),
        correlation_hash=hashlib.sha256(b"c1").hexdigest(),
        registration=reg,
        deployment=dep,
        subject="sub-audit-1",
        resource_link_id="rl-1",
        recognized_roles=["Learner"],
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    attach_lti_identity(pending, learner)
    identity = LTIIdentity.objects.get(registration=reg, subject="sub-audit-1")
    assert (
        AuditEvent.objects.filter(action="identity.linked", object_id=str(identity.pk)).count() == 1
    )

    lti_id_admin = LTIIdentityAdmin(LTIIdentity, admin_site)
    unlink_req = rf.post("/admin/lti/ltiidentity/")
    unlink_req.user = staff
    with patch.object(lti_id_admin, "message_user"):
        lti_id_admin.unlink_lti_identities(unlink_req, LTIIdentity.objects.filter(pk=identity.pk))
    assert (
        AuditEvent.objects.filter(action="identity.unlinked", object_id=str(identity.pk)).count()
        == 1
    )

    # platform_connect.applied
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": "audit-k1", "use": "sig", "alg": "RS256"})
    jwks_bytes = json.dumps({"keys": [jwk]}).encode()
    moodle_reg = LTIRegistration.objects.create(
        issuer="https://connect.audit.edu",
        client_id="connect-cid",
        auth_login_url="https://connect.audit.edu/auth",
        auth_token_url="https://connect.audit.edu/token",
        platform_jwks_url="https://connect.audit.edu/certs",
        source=LTIRegistration.Source.DYNAMIC,
        enabled=True,
    )
    ws_secret = "super-secret-ws-token-999"
    oauth_secret = "super-secret-oauth-999"
    body = json.dumps(
        {
            "base_url": "https://connect.audit.edu",
            "site_name": "Audit Moodle",
            "ws_token": ws_secret,
            "oauth": {"client_id": "moodle-oauth", "client_secret": oauth_secret},
        }
    ).encode()
    now_ts = int(time.time())
    assertion = jwt.encode(
        {
            "iss": moodle_reg.issuer,
            "aud": moodle_reg.client_id,
            "iat": now_ts,
            "exp": now_ts + 120,
            "jti": uuid.uuid4().hex,
            "bsh": hashlib.sha256(body).hexdigest(),
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "audit-k1"},
    )
    enc_key = secret_store.generate_key()
    with (
        override_settings(ENGAGE_SECRETS_KEYS=(enc_key,)),
        patch.object(
            platform_connect,
            "guarded_request",
            return_value=GuardedResponse(status_code=200, body=jwks_bytes, headers={}),
        ),
    ):
        result = platform_connect.handle_push(f"Bearer {assertion}", body, "198.51.100.42")

    push_evt = AuditEvent.objects.get(
        action="platform_connect.applied", object_id=result.connector_id
    )
    assert push_evt.actor_kind == AuditEvent.ActorKind.PLATFORM_PUSH
    assert push_evt.ip_hash == hash_ip("198.51.100.42")
    serialized = json.dumps(push_evt.changes)
    assert ws_secret not in serialized
    assert oauth_secret not in serialized


@pytest.mark.django_db
def test_engage_purge_expired_purges_old_audit_events_only() -> None:
    now = timezone.now()
    old_evt = AuditEvent.objects.create(
        at=now - timedelta(days=800),
        action="membership.approved",
        object_type="organizations.membership",
        object_id="old-1",
    )
    recent_evt = AuditEvent.objects.create(
        at=now - timedelta(days=10),
        action="membership.approved",
        object_type="organizations.membership",
        object_id="recent-1",
    )
    out = io.StringIO()
    with override_settings(ENGAGE_AUDIT_RETENTION_DAYS=730):
        call_command("engage_purge_expired", stdout=out)

    assert not AuditEvent.objects.filter(pk=old_evt.pk).exists()
    assert AuditEvent.objects.filter(pk=recent_evt.pk).exists()
    assert "AuditEvent: 1 row(s) purged." in out.getvalue()


@pytest.mark.django_db
def test_organization_audit_events_api_permissions_and_redaction() -> None:
    staff = User.objects.create_user(
        email="staff-api@example.edu", display_name="Staff API", is_staff=True
    )
    officer = User.objects.create_user(email="officer-api@example.edu", display_name="Officer API")
    member = User.objects.create_user(email="member-api@example.edu", display_name="Regular Member")
    outsider = User.objects.create_user(email="outsider-api@example.edu", display_name="Outsider")
    listed_org = Organization.objects.create(
        slug="listed-audit", name="Listed Audit", visibility=Organization.Visibility.LISTED
    )
    unlisted_org = Organization.objects.create(
        slug="unlisted-audit", name="Unlisted Audit", visibility=Organization.Visibility.UNLISTED
    )
    Membership.objects.create(
        organization=listed_org,
        user=officer,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )
    Membership.objects.create(
        organization=listed_org,
        user=member,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    Membership.objects.create(
        organization=unlisted_org,
        user=officer,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )

    record(
        "membership.removed",
        listed_org,
        actor=officer,
        organization=listed_org,
        changes={"display_name": "Regular Member", "checkin_pin": "654321"},
        ip_address="192.0.2.55",
        request_id="req-api-audit-1",
    )

    client = APIClient()
    # Anonymous -> 403
    assert client.get(f"/api/v1/organizations/{listed_org.id}/audit-events/").status_code == 403

    # Regular member -> 403
    client.force_authenticate(user=member)
    assert client.get(f"/api/v1/organizations/{listed_org.id}/audit-events/").status_code == 403

    # Non-member on unlisted org -> 404
    client.force_authenticate(user=outsider)
    assert client.get(f"/api/v1/organizations/{unlisted_org.id}/audit-events/").status_code == 404

    # Active officer -> 200, paginated, no ip_hash or actor email exposed
    client.force_authenticate(user=officer)
    res = client.get(f"/api/v1/organizations/{listed_org.id}/audit-events/")
    assert res.status_code == 200
    payload = res.json()
    assert payload["count"] == 1
    item = payload["results"][0]
    assert item["action"] == "membership.removed"
    assert item["actor_name"] == "Officer API"
    assert item["request_id"] == "req-api-audit-1"
    assert item["changes"]["checkin_pin"] == "[REDACTED]"
    assert "ip_hash" not in item
    assert "officer-api@example.edu" not in json.dumps(item)

    # Staff -> 200 on both
    client.force_authenticate(user=staff)
    assert client.get(f"/api/v1/organizations/{listed_org.id}/audit-events/").status_code == 200
    assert client.get(f"/api/v1/organizations/{unlisted_org.id}/audit-events/").status_code == 200


# ---------------------------------------------------------------------------
# B5: Observability (Formatters, Request ID, Scrubbing, Metrics, Sentry)
# ---------------------------------------------------------------------------


def test_text_and_json_log_formatters_and_sensitive_filter() -> None:
    token = set_audit_context("req-fmt-42", "198.51.100.1")
    try:
        filt = SensitiveDataFilter()
        rec = logging.LogRecord(
            name="engage.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=(
                "Authorization: Bearer secret-jwt-123 code=oauth-code-99 "
                "id_token=idt-abc register_token=reg-xyz client_secret=cs-1 "
                "password=pw-1 pin=998877 SAMLResponse=PHNhbWw+ engage_sessionid=sess-1 "
                "engage_csrftoken=csrf-1"
            ),
            args=None,
            exc_info=None,
        )
        assert filt.filter(rec) is True
        assert rec.request_id == "req-fmt-42"

        text_line = TextLogFormatter("%(levelname)s [%(request_id)s] %(message)s").format(rec)
        json_line = JsonLogFormatter().format(rec)
        parsed = json.loads(json_line)

        for secret_val in (
            "secret-jwt-123",
            "oauth-code-99",
            "idt-abc",
            "reg-xyz",
            "cs-1",
            "pw-1",
            "998877",
            "PHNhbWw+",
            "sess-1",
            "csrf-1",
        ):
            assert secret_val not in text_line
            assert secret_val not in json_line

        assert "[req-fmt-42]" in text_line
        assert parsed["request_id"] == "req-fmt-42"
        assert parsed["level"] == "INFO"
        assert parsed["logger"] == "engage.test"
    finally:
        reset_audit_context(token)


@override_settings(TIME_ZONE="America/Los_Angeles")
def test_text_log_times_are_utc() -> None:
    """Django gives the process this time zone, and a log line has no offset to show it."""
    entry = logging.makeLogRecord({"msg": "hello", "created": 0.0, "msecs": 0.0})

    assert TextLogFormatter("%(asctime)s").format(entry) == "1970-01-01 00:00:00,000"


def test_invalid_engage_log_format_raises_improperly_configured() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", "import engage.project.settings"],
        env={
            "PATH": "",
            "DJANGO_DEBUG": "1",
            "ENGAGE_ALLOW_INSECURE_DEV": "1",
            "ENGAGE_LOG_FORMAT": "xml",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "ENGAGE_LOG_FORMAT" in proc.stderr


@pytest.mark.django_db
def test_request_id_middleware_trusted_proxy_and_context_cleanup(client: Client) -> None:
    # Untrusted proxy (SECURE_PROXY_SSL_HEADER is None): spoofed X-Request-ID is ignored.
    with override_settings(SECURE_PROXY_SSL_HEADER=None):
        res = client.get("/healthz", HTTP_X_REQUEST_ID="spoofed-id-123")
        assert res.status_code == 200
        assert res.has_header("X-Request-ID")
        assert res["X-Request-ID"] != "spoofed-id-123"
        assert len(res["X-Request-ID"]) == 32
    assert get_audit_context() == ("", "")

    # Trusted proxy: valid X-Request-ID is preserved; invalid characters are rejected.
    with override_settings(SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https")):
        res_ok = client.get("/healthz", HTTP_X_REQUEST_ID="trace-abc_1.2")
        assert res_ok["X-Request-ID"] == "trace-abc_1.2"

        res_bad = client.get("/healthz", HTTP_X_REQUEST_ID="bad id with spaces\n")
        assert res_bad["X-Request-ID"] != "bad id with spaces\n"
    assert get_audit_context() == ("", "")


@pytest.mark.django_db
def test_end_to_end_logs_contain_no_secrets_over_oauth_connect_and_checkin(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    # Attach SensitiveDataFilter directly to caplog's handler to mirror prod filtering.
    caplog.handler.addFilter(SensitiveDataFilter())
    try:
        provider = LoginProvider.objects.create(
            kind="openedx",
            name="Log Test edX",
            base_url="https://lms.logtest.edu",
            client_id="cid-logtest",
            client_secret_env="TEST_LOG_SECRET",
            enabled=True,
        )
        oauth_code = "secret-oauth-code-abc123"
        oauth_secret_token = "secret-oauth-access-token-xyz"
        init_res = client.get(reverse("identity:login", kwargs={"provider_id": provider.id}))
        assert init_res.status_code == 302
        state_param = init_res["Location"].split("state=")[1].split("&")[0]

        with patch.object(
            OpenEdxOAuthAdapter,
            "exchange",
            return_value=Profile(
                external_user_id="ext-log-1",
                username="loguser",
                email="loguser@example.edu",
                name="Log User",
            ),
        ):
            cb_res = client.get(
                reverse("identity:callback", kwargs={"provider_id": provider.id}),
                {"code": oauth_code, "state": state_param},
                HTTP_AUTHORIZATION=f"Bearer {oauth_secret_token}",
            )
        assert cb_res.status_code == 302

        # Platform connect push with ws_token & oauth client_secret
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
        jwk.update({"kid": "log-k1", "use": "sig", "alg": "RS256"})
        jwks_bytes = json.dumps({"keys": [jwk]}).encode()
        reg = LTIRegistration.objects.create(
            issuer="https://moodle.logtest.edu",
            client_id="lti-log-1",
            auth_login_url="https://moodle.logtest.edu/auth",
            auth_token_url="https://moodle.logtest.edu/token",
            platform_jwks_url="https://moodle.logtest.edu/certs",
            source=LTIRegistration.Source.DYNAMIC,
            enabled=True,
        )
        ws_tok = "ws-token-never-log-777"
        oa_sec = "oauth-secret-never-log-888"
        body = json.dumps(
            {
                "base_url": "https://moodle.logtest.edu",
                "ws_token": ws_tok,
                "oauth": {"client_id": "m-cid", "client_secret": oa_sec},
            }
        ).encode()
        now_ts = int(time.time())
        assertion = jwt.encode(
            {
                "iss": reg.issuer,
                "aud": reg.client_id,
                "iat": now_ts,
                "exp": now_ts + 120,
                "jti": uuid.uuid4().hex,
                "bsh": hashlib.sha256(body).hexdigest(),
            },
            private_key,
            algorithm="RS256",
            headers={"kid": "log-k1"},
        )
        enc_key = secret_store.generate_key()
        with (
            override_settings(ENGAGE_SECRETS_KEYS=(enc_key,)),
            patch.object(
                platform_connect,
                "guarded_request",
                return_value=GuardedResponse(status_code=200, body=jwks_bytes, headers={}),
            ),
        ):
            conn_res = client.post(
                "/lti/platform/connect/",
                data=body,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {assertion}",
            )
        assert conn_res.status_code == 200

        # Self check-in with PIN
        staff = User.objects.create_user(
            email="staff-log@example.edu", display_name="Staff Log", is_staff=True
        )
        attendee = User.objects.create_user(
            email="att-log@example.edu", display_name="Attendee Log"
        )
        org = Organization.objects.create(slug="log-club", name="Log Club")
        now = timezone.now()
        event = create_event(
            staff,
            org,
            title="Log Event",
            starts_at=now - timedelta(minutes=5),
            ends_at=now + timedelta(hours=1),
        )
        publish_event(staff, event)
        self_check_in(attendee, event, revealed_checkin_pin(event))

        # Log an artificial line containing sensitive patterns through the filtered logger
        logging.getLogger("engage.test").info(
            "debug code=%s pin=%s Authorization: Bearer %s token=%s",
            oauth_code,
            revealed_checkin_pin(event),
            oauth_secret_token,
            ws_tok,
        )

        combined = "\n".join(caplog.messages)
        for sensitive in (
            oauth_code,
            oauth_secret_token,
            ws_tok,
            oa_sec,
            assertion,
            revealed_checkin_pin(event),
        ):
            assert sensitive not in combined
    finally:
        caplog.handler.filters.clear()


@pytest.mark.django_db
def test_metrics_endpoint_auth_and_prometheus_payload(client: Client) -> None:
    reset_metrics()

    # Disabled when token is empty
    with override_settings(ENGAGE_METRICS_TOKEN=""):
        assert client.get("/metrics").status_code == 404

    with override_settings(ENGAGE_METRICS_TOKEN="metrics-secret-token"):
        unauth = client.get("/metrics")
        assert unauth.status_code == 401
        assert unauth["WWW-Authenticate"] == "Bearer"

        wrong = client.get("/metrics", HTTP_AUTHORIZATION="Bearer wrong-token")
        assert wrong.status_code == 401

        # Create queue item, failed sync job, login failure, and HTTP request traffic
        Job.objects.create(kind="demo", payload={})
        connector = Connector.objects.create(
            kind=Connector.Kind.OPENEDX,
            name="Metrics Conn",
            base_url="https://lms.metrics.edu",
            client_id="cid-m",
            client_secret_env="TEST_M_SECRET",
        )
        SyncJob.objects.create(
            connector=connector,
            status=SyncJob.Status.FAILED,
            error_code="upstream_500",
        )
        record_login_failure("openedx")
        assert client.get("/healthz").status_code == 200

        ok = client.get("/metrics", HTTP_AUTHORIZATION="Bearer metrics-secret-token")
        assert ok.status_code == 200
        assert ok["Content-Type"].startswith("text/plain; version=0.0.4")
        body = ok.content.decode("utf-8")
        assert 'engage_queue_depth{queue="jobs",status="queued"} 1' in body
        assert 'engage_queue_oldest_age_seconds{queue="jobs"}' in body
        assert 'engage_sync_failures_total{error_code="upstream_500"} 1' in body
        assert 'engage_login_failures_total{provider="openedx"} 1' in body
        assert 'engage_http_request_duration_seconds_count{method="GET",status_class="2xx"}' in body


def test_init_sentry_optional_and_before_send_scrubbing() -> None:
    assert init_sentry("") is False

    fake_sdk = types.SimpleNamespace(init=MagicMock())
    with patch.dict(sys.modules, {"sentry_sdk": fake_sdk}):
        assert init_sentry("https://public@example.ingest.sentry.io/1") is True
        fake_sdk.init.assert_called_once()
        kwargs = fake_sdk.init.call_args.kwargs
        assert kwargs["send_default_pii"] is False
        assert kwargs["include_local_variables"] is False
        assert callable(kwargs["before_send"])

    scrubbed = _sentry_before_send(
        {
            "request": {
                "headers": {
                    "Authorization": "Bearer top-secret-bearer",
                    "Cookie": "engage_sessionid=abc",
                    "X-CSRFToken": "csrf-val",
                },
                "cookies": {"engage_sessionid": "abc"},
                "query_string": "token=feed-tok&code=oauth-c",
                "data": {"pin": "123456", "client_secret": "shh"},
            },
            "message": "Failed with token=my-secret-tok",
        },
        {},
    )
    serialized = json.dumps(scrubbed)
    for sensitive in (
        "top-secret-bearer",
        "csrf-val",
        "feed-tok",
        "oauth-c",
        "123456",
        "shh",
        "my-secret-tok",
    ):
        assert sensitive not in serialized


def test_sentry_log_entries_tags_and_contexts_are_scrubbed() -> None:
    """The log line, tags and contexts are scrubbed, and the raw log parameters are dropped."""
    event = {
        "logentry": {
            "message": "sent %s",
            "formatted": "sent token=SENSITIVE-2",
            "params": ["token=SENSITIVE-3", "SENSITIVE-4 without a name", 7],
        },
        "tags": {"token": "SENSITIVE-1", "server": "web-1"},
        "contexts": {"lms": {"token": "SENSITIVE-6", "url": "/x?code=SENSITIVE-7", "page": 2}},
    }
    sent = _sentry_before_send(event, {})
    assert "SENSITIVE" not in json.dumps(sent)
    assert sent["tags"]["server"] == "web-1"
    assert set(sent["logentry"]) == {"message", "formatted"}
    assert sent["contexts"]["lms"]["page"] == 2


def test_sentry_events_carry_no_local_variables() -> None:
    """Locals are dropped from every stack trace even if the SDK option stops working."""

    def stacktrace() -> dict[str, object]:
        return {"frames": [{"function": "sign", "lineno": 7, "vars": {"pem": "PRIVATE KEY"}}]}

    event = {
        "stacktrace": stacktrace(),
        "exception": {"values": [{"type": "ValueError", "stacktrace": stacktrace()}, {}]},
        "threads": {"values": [{"stacktrace": stacktrace()}, {"stacktrace": None}]},
    }
    sent = _sentry_before_send(event, {})
    assert "PRIVATE KEY" not in json.dumps(sent)
    assert sent["exception"]["values"][0]["stacktrace"]["frames"] == [
        {"function": "sign", "lineno": 7}
    ]


# ---------------------------------------------------------------------------
# B9: Cache-backed Rate Limiting
# ---------------------------------------------------------------------------


def test_check_rate_limit_fixed_window() -> None:
    allowed1, retry1 = check_rate_limit("unit_test", "caller-1", "2/min")
    allowed2, retry2 = check_rate_limit("unit_test", "caller-1", "2/min")
    allowed3, retry3 = check_rate_limit("unit_test", "caller-1", "2/min")
    assert (allowed1, retry1) == (True, 0)
    assert (allowed2, retry2) == (True, 0)
    assert allowed3 is False
    assert retry3 >= 1


@pytest.mark.django_db
def test_drf_user_and_anon_throttles(monkeypatch: pytest.MonkeyPatch) -> None:
    user = User.objects.create_user(email="throttle-user@example.edu", display_name="Throttled")
    monkeypatch.setitem(AnonRateThrottle.THROTTLE_RATES, "anon", "2/min")
    monkeypatch.setitem(UserRateThrottle.THROTTLE_RATES, "user", "2/min")

    anon = APIClient()
    assert anon.get("/api/v1/theme/").status_code == 200
    assert anon.get("/api/v1/theme/").status_code == 200
    assert anon.get("/api/v1/theme/").status_code == 429

    authed = APIClient()
    authed.force_authenticate(user=user)
    assert authed.get("/api/v1/auth/me/").status_code == 200
    assert authed.get("/api/v1/auth/me/").status_code == 200
    assert authed.get("/api/v1/auth/me/").status_code == 429


@pytest.mark.django_db
def test_auth_views_rate_limiting_returns_429_with_retry_after(client: Client) -> None:
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Throttle edX",
        base_url="https://lms.throttle.edu",
        client_id="cid-th",
        client_secret_env="TEST_TH_SECRET",
        enabled=True,
    )
    # Disabled, so the ACS answers 404 (counted) instead of 503 (not counted).
    saml_provider = LoginProvider.objects.create(
        kind="saml",
        name="Throttle SAML",
        enabled=False,
    )
    with override_settings(
        ENGAGE_THROTTLE_AUTH_LOGIN="1/min",
        ENGAGE_THROTTLE_AUTH_CALLBACK="1/min",
        ENGAGE_THROTTLE_SAML_ACS="1/min",
    ):
        login_url = reverse("identity:login", kwargs={"provider_id": provider.id})
        assert client.get(login_url).status_code == 302
        login_429 = client.get(login_url)
        assert login_429.status_code == 429
        assert int(login_429["Retry-After"]) >= 1

        cb_url = reverse("identity:callback", kwargs={"provider_id": provider.id})
        assert client.get(cb_url).status_code == 400
        cb_429 = client.get(cb_url)
        assert cb_429.status_code == 429
        assert int(cb_429["Retry-After"]) >= 1

        acs_url = reverse("identity:saml_acs", kwargs={"provider_id": saml_provider.id})
        assert client.post(acs_url).status_code == 404
        acs_429 = client.post(acs_url)
        assert acs_429.status_code == 429
        assert int(acs_429["Retry-After"]) >= 1


@pytest.mark.django_db
def test_calendar_feed_is_throttled_per_token_independently(client: Client) -> None:
    user_a = User.objects.create_user(email="cal-a@example.edu", display_name="Cal A")
    user_b = User.objects.create_user(email="cal-b@example.edu", display_name="Cal B")
    tok_a, _ = rotate_calendar_feed_token(user_a)
    tok_b, _ = rotate_calendar_feed_token(user_b)

    with override_settings(ENGAGE_THROTTLE_CALENDAR_FEED="2/min"):
        assert client.get(f"/api/v1/me/calendar.ics?token={tok_a}").status_code == 200
        assert client.get(f"/api/v1/me/calendar.ics?token={tok_a}").status_code == 200
        throttled_a = client.get(f"/api/v1/me/calendar.ics?token={tok_a}")
        assert throttled_a.status_code == 429

        # Token B has its own bucket and must still succeed.
        assert client.get(f"/api/v1/me/calendar.ics?token={tok_b}").status_code == 200


@pytest.mark.django_db
def test_audit_event_force_update_rejected_and_pin_rotate_not_redacted() -> None:
    staff = User.objects.create_user(
        email="staff-force@example.edu", display_name="Staff Force", is_staff=True
    )
    org = Organization.objects.create(slug="force-club", name="Force Club")
    now = timezone.now()
    event = create_event(
        staff,
        org,
        title="Force Event",
        starts_at=now + timedelta(minutes=10),
        ends_at=now + timedelta(hours=1),
    )
    rotated = rotate_checkin_pin(staff, event)
    pin_evt = AuditEvent.objects.get(organization=org, action="event.pin_rotated")
    assert pin_evt.changes == {"title": "Force Event", "rotated": True}
    assert revealed_checkin_pin(rotated) not in json.dumps(pin_evt.changes)

    with pytest.raises(ValueError, match="append-only"):
        AuditEvent(
            id=pin_evt.id,
            action="tamper",
            object_type="events.event",
            object_id=str(event.pk),
        ).save(force_update=True)


@pytest.mark.django_db
def test_admin_delete_and_staff_membership_audit_coverage() -> None:
    staff = User.objects.create_user(
        email="staff-cov@example.edu", display_name="Staff Cov", is_staff=True
    )
    member = User.objects.create_user(email="mem-cov@example.edu", display_name="Mem Cov")
    org = Organization.objects.create(slug="cov-club", name="Cov Club")

    membership = create_membership_for_staff(
        staff, org, member, role=Membership.Role.OFFICER, officer_title="Lead"
    )
    assert AuditEvent.objects.filter(organization=org, action="membership.created").count() == 1

    admin_update_membership(
        staff,
        membership,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="President",
    )
    title_evt = AuditEvent.objects.get(organization=org, action="membership.role_changed")
    assert title_evt.changes["officer_title"] == ["Lead", "President"]

    rf = RequestFactory()
    req = rf.post("/admin/")
    req.user = staff
    admin_site = AdminSite()

    saml_provider = LoginProvider.objects.create(
        kind="saml",
        name="Cov SAML",
        enabled=True,
    )
    saml_cfg = SAMLProviderConfig.objects.create(
        provider=saml_provider,
        idp_entity_id="https://idp.cov.edu/entity",
        idp_sso_url="https://idp.cov.edu/sso",
        idp_x509_cert_pem="-----BEGIN CERTIFICATE-----\nMII=\n-----END CERTIFICATE-----",
    )
    lp_admin = LoginProviderAdmin(LoginProvider, admin_site)
    form = MagicMock(instance=saml_provider)
    formset = MagicMock(
        new_objects=[],
        changed_objects=[(saml_cfg, ["idp_sso_url"])],
        deleted_objects=[],
    )
    with patch("django.contrib.admin.ModelAdmin.save_formset"):
        lp_admin.save_formset(req, form, formset, change=True)
    assert (
        AuditEvent.objects.filter(
            action="provider.changed", object_id=str(saml_provider.pk)
        ).count()
        == 1
    )

    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Del Conn",
        base_url="https://lms.del.edu",
        client_id="del-cid",
        client_secret_env="TEST_DEL_SECRET",
        login_provider=saml_provider,
    )
    connector_id = str(connector.pk)
    ConnectorAdmin(Connector, admin_site).delete_model(req, connector)
    assert (
        AuditEvent.objects.filter(action="connector.deleted", object_id=connector_id).count() == 1
    )

    reg = LTIRegistration.objects.create(
        issuer="https://del.lti.edu",
        client_id="del-lti-cid",
        auth_login_url="https://del.lti.edu/auth",
        auth_token_url="https://del.lti.edu/token",
        platform_jwks_url="https://del.lti.edu/jwks",
    )
    reg_id = str(reg.pk)
    LTIRegistrationAdmin(LTIRegistration, admin_site).delete_model(req, reg)
    assert AuditEvent.objects.filter(action="registration.deleted", object_id=reg_id).count() == 1

    provider_id = str(saml_provider.pk)
    lp_admin.delete_model(req, saml_provider)
    assert AuditEvent.objects.filter(action="provider.deleted", object_id=provider_id).count() == 1


@pytest.mark.django_db
def test_organization_audit_events_ignores_org_filter_params() -> None:
    officer = User.objects.create_user(
        email="officer-filter@example.edu", display_name="Officer Filter"
    )
    org = Organization.objects.create(
        slug="filter-audit", name="Filter Audit", status=Organization.Status.ACTIVE
    )
    Membership.objects.create(
        organization=org,
        user=officer,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )
    record("membership.approved", org, actor=officer, organization=org)

    client = APIClient()
    client.force_authenticate(user=officer)
    res = client.get(
        f"/api/v1/organizations/{org.id}/audit-events/?status=archived&search=nonexistent"
    )
    assert res.status_code == 200
    assert res.json()["count"] == 1


@pytest.mark.parametrize(
    ("hops", "expected"),
    [(1, "3.3.3.3"), (2, "2.2.2.2"), (3, "1.1.1.1"), (4, "10.0.0.1")],
)
def test_resolve_client_ip_selects_nth_entry_from_right(hops: int, expected: str) -> None:
    """Trusted hop N selects the Nth X-Forwarded-For entry; a shorter chain uses REMOTE_ADDR."""
    request = RequestFactory().get(
        "/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="1.1.1.1, 2.2.2.2, 3.3.3.3"
    )
    with override_settings(
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
        ENGAGE_TRUSTED_PROXY_COUNT=hops,
    ):
        assert resolve_client_ip(request) == expected


@pytest.mark.parametrize("raw", ["0", "-2", "abc", "1.5"])
def test_trusted_proxy_count_rejects_invalid_values(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    """ENGAGE_TRUSTED_PROXY_COUNT must be an integer of at least 1."""
    monkeypatch.setenv("ENGAGE_TRUSTED_PROXY_COUNT", raw)
    with pytest.raises(ImproperlyConfigured, match="ENGAGE_TRUSTED_PROXY_COUNT"):
        _validated_positive_int("ENGAGE_TRUSTED_PROXY_COUNT", 1)


def test_trusted_proxy_count_defaults_when_unset_or_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unset or blank count falls back to the default of 1; surrounding spaces are ignored."""
    monkeypatch.delenv("ENGAGE_TRUSTED_PROXY_COUNT", raising=False)
    assert _validated_positive_int("ENGAGE_TRUSTED_PROXY_COUNT", 1) == 1
    monkeypatch.setenv("ENGAGE_TRUSTED_PROXY_COUNT", "")
    assert _validated_positive_int("ENGAGE_TRUSTED_PROXY_COUNT", 1) == 1
    monkeypatch.setenv("ENGAGE_TRUSTED_PROXY_COUNT", " 2 ")
    assert _validated_positive_int("ENGAGE_TRUSTED_PROXY_COUNT", 1) == 2


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("unknown-host", "unknown-host"),
        ("", "unknown"),
    ],
)
def test_rate_limit_client_key_groups_ipv6_by_slash_64(address: str, expected: str) -> None:
    """IPv6 clients share a bucket per /64; IPv4 and IPv4-mapped addresses keep their own key."""
    request = RequestFactory().get("/", REMOTE_ADDR=address)
    assert rate_limit_client_key(request) == expected


def test_same_slash_64_shares_one_auth_bucket() -> None:
    """Two IPv6 addresses in one /64 consume the same rate limit bucket."""
    first = RequestFactory().get("/", REMOTE_ADDR="2001:db8:7:7::1")
    second = RequestFactory().get("/", REMOTE_ADDR="2001:db8:7:7:ffff::2")
    assert check_rate_limit("grouping_test", rate_limit_client_key(first), "1/min")[0] is True
    assert check_rate_limit("grouping_test", rate_limit_client_key(second), "1/min")[0] is False


class _BrokenRateCache:
    """Cache stand-in whose every operation raises, as a down or misconfigured backend would."""

    def get(self, *args: object, **kwargs: object) -> None:
        """Raise like an unreachable cache backend.

        Raises:
            RuntimeError: Always, with a message that must never reach the logs.
        """
        raise RuntimeError("cache backend unreachable password=hunter2")

    def set(self, *args: object, **kwargs: object) -> None:
        """Raise like an unreachable cache backend.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("cache backend unreachable password=hunter2")

    def add(self, *args: object, **kwargs: object) -> None:
        """Raise like an unreachable cache backend.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("cache backend unreachable password=hunter2")

    def incr(self, *args: object, **kwargs: object) -> None:
        """Raise like an unreachable cache backend.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("cache backend unreachable password=hunter2")


def test_rate_limit_helpers_fail_open_when_cache_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A raising cache allows checks, reports no exhaustion and never raises from recording."""
    monkeypatch.setattr("engage.project.ratelimit.caches", {"default": _BrokenRateCache()})
    with caplog.at_level(logging.WARNING, logger="engage.project.ratelimit"):
        assert check_rate_limit("fail_open", "client", "1/min") == (True, 0)
        assert rate_limit_exhausted("fail_open", "client", "1/min") == (False, 0)
        record_rate_limit_hit("fail_open", "client", "1/min")
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 3
    assert all("RuntimeError" in message for message in messages)
    assert not any("hunter2" in message for message in messages)


def test_malformed_rate_is_a_configuration_error_not_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed rate string raises even when the cache is also broken."""
    monkeypatch.setattr("engage.project.ratelimit.caches", {"default": _BrokenRateCache()})
    with pytest.raises(ValueError):
        check_rate_limit("bad_rate", "client", "bogus")


def test_record_hit_and_exhausted_share_the_counter() -> None:
    """Recorded hits count toward exhaustion without refusing; check_rate_limit sees them too."""
    assert rate_limit_exhausted("split_scope", "client-a", "2/min") == (False, 0)
    record_rate_limit_hit("split_scope", "client-a", "2/min")
    record_rate_limit_hit("split_scope", "client-a", "2/min")
    exhausted, retry_after = rate_limit_exhausted("split_scope", "client-a", "2/min")
    assert exhausted is True
    assert retry_after >= 1
    assert check_rate_limit("split_scope", "client-a", "2/min")[0] is False


@pytest.mark.django_db
def test_record_hit_and_exhausted_on_database_cache() -> None:
    """The get-then-set fallback used by DatabaseCache supports record and exhaustion."""
    with override_settings(
        CACHES={
            "default": {
                "BACKEND": "django.core.cache.backends.db.DatabaseCache",
                "LOCATION": "engage_test_split_cache",
            }
        }
    ):
        call_command("createcachetable", "engage_test_split_cache", verbosity=0)
        try:
            record_rate_limit_hit("db_split", "client-b", "2/min")
            assert rate_limit_exhausted("db_split", "client-b", "2/min")[0] is False
            record_rate_limit_hit("db_split", "client-b", "2/min")
            assert rate_limit_exhausted("db_split", "client-b", "2/min")[0] is True
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE IF EXISTS engage_test_split_cache")


@pytest.mark.parametrize(
    "throttle_cls",
    [
        FailOpenUserRateThrottle,
        FailOpenAnonRateThrottle,
        FailOpenScopedRateThrottle,
        CalendarFeedTokenThrottle,
    ],
)
def test_api_throttles_fail_open_when_cache_raises(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    throttle_cls: type,
) -> None:
    """A throttle whose cache raises allows the request and logs only the exception class."""
    monkeypatch.setattr(throttle_cls, "cache", _BrokenRateCache())
    request = Request(RequestFactory().get("/api/v1/me/calendar.ics?token=abc"))
    view = types.SimpleNamespace(throttle_scope="export")
    with caplog.at_level(logging.WARNING, logger="engage.api.throttling"):
        assert throttle_cls().allow_request(request, view) is True
    messages = [r.getMessage() for r in caplog.records if r.name == "engage.api.throttling"]
    assert len(messages) == 1
    assert throttle_cls.__name__ in messages[0]
    assert "RuntimeError" in messages[0]
    assert "hunter2" not in messages[0]


@pytest.mark.django_db
def test_api_request_survives_broken_throttle_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken throttle cache does not turn an API request into a server error."""
    monkeypatch.setattr(FailOpenAnonRateThrottle, "cache", _BrokenRateCache())
    monkeypatch.setattr(FailOpenUserRateThrottle, "cache", _BrokenRateCache())
    assert APIClient().get("/api/v1/theme/").status_code == 200


class _RaisingRateCache:
    """Cache stand-in whose lookup raises the given exception."""

    def __init__(self, error: Exception) -> None:
        """Remember the exception to raise on every lookup.

        Args:
            error: Exception raised by ``get``.
        """
        self._error = error

    def get(self, *args: object, **kwargs: object) -> None:
        """Raise the configured exception.

        Raises:
            Exception: Always, the configured exception.
        """
        raise self._error


@pytest.mark.parametrize(
    ("error", "fails_open"),
    [
        (OperationalError("database is gone"), True),
        (RuntimeError("unclassified backend failure"), True),
        (TypeError("programming error in a throttle"), False),
    ],
)
def test_throttle_fails_open_on_outages_and_propagates_programming_errors(
    monkeypatch: pytest.MonkeyPatch, error: Exception, fails_open: bool
) -> None:
    """Cache and database outages allow the request; a TypeError in a throttle propagates."""
    monkeypatch.setattr(FailOpenAnonRateThrottle, "cache", _RaisingRateCache(error))
    request = Request(RequestFactory().get("/api/v1/theme/"))
    view = types.SimpleNamespace(throttle_scope="export")
    if fails_open:
        assert FailOpenAnonRateThrottle().allow_request(request, view) is True
    else:
        with pytest.raises(TypeError):
            FailOpenAnonRateThrottle().allow_request(request, view)


def test_unknown_throttle_scope_raises_improperly_configured() -> None:
    """A view naming a scope with no configured rate is a configuration error, not an outage."""
    request = Request(RequestFactory().get("/api/v1/theme/"))
    view = types.SimpleNamespace(throttle_scope="no-such-scope")
    with pytest.raises(ImproperlyConfigured, match="no-such-scope"):
        FailOpenScopedRateThrottle().allow_request(request, view)


@pytest.mark.parametrize(
    ("cache_backend", "global_user_and_anon"),
    [
        ("django.core.cache.backends.db.DatabaseCache", False),
        ("django.core.cache.backends.redis.RedisCache", True),
        ("django.core.cache.backends.filebased.FileBasedCache", True),
        ("django.core.cache.backends.locmem.LocMemCache", True),
    ],
)
def test_global_user_and_anon_throttles_only_without_database_cache(
    cache_backend: str, global_user_and_anon: bool
) -> None:
    """Global User/Anon throttles are dropped on DatabaseCache; scoped throttles always remain."""
    classes = _drf_default_throttle_classes(cache_backend)
    scoped = "engage.api.throttling.FailOpenScopedRateThrottle"
    assert scoped in classes
    user_and_anon = {
        "engage.api.throttling.FailOpenUserRateThrottle",
        "engage.api.throttling.FailOpenAnonRateThrottle",
    }
    assert user_and_anon.issubset(classes) is global_user_and_anon


def test_configured_default_throttles_follow_the_cache_setting() -> None:
    """REST_FRAMEWORK uses the helper with the configured default cache backend."""
    from django.conf import settings

    assert settings.REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"] == _drf_default_throttle_classes(
        str(settings.CACHES["default"]["BACKEND"])
    )


@pytest.mark.django_db
def test_spoofed_xff_ignored_and_drf_num_proxies_enforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rf = RequestFactory()
    spoofed = rf.get(
        "/healthz",
        REMOTE_ADDR="192.0.2.1",
        HTTP_X_FORWARDED_FOR="1.2.3.4, 198.51.100.99",
    )
    with override_settings(SECURE_PROXY_SSL_HEADER=None):
        assert resolve_client_ip(spoofed) == "192.0.2.1"
    with override_settings(SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https")):
        assert resolve_client_ip(spoofed) == "198.51.100.99"

    monkeypatch.setitem(AnonRateThrottle.THROTTLE_RATES, "anon", "2/min")
    anon = APIClient()
    # With proxy trust off, rotating X-Forwarded-For is ignored and every request shares the
    # REMOTE_ADDR bucket, for the API throttles and the login limits alike.
    with override_settings(SECURE_PROXY_SSL_HEADER=None):
        assert (
            anon.get(
                "/api/v1/theme/", REMOTE_ADDR="10.0.0.5", HTTP_X_FORWARDED_FOR="1.1.1.1"
            ).status_code
            == 200
        )
        assert (
            anon.get(
                "/api/v1/theme/", REMOTE_ADDR="10.0.0.5", HTTP_X_FORWARDED_FOR="2.2.2.2"
            ).status_code
            == 200
        )
        assert (
            anon.get(
                "/api/v1/theme/", REMOTE_ADDR="10.0.0.5", HTTP_X_FORWARDED_FOR="3.3.3.3"
            ).status_code
            == 429
        )


@pytest.mark.parametrize(
    ("forwarded", "remote", "hops", "expected"),
    [
        # Two-hop chain: the second-from-right entry is the client the trusted proxies saw.
        ("1.2.3.4, 198.51.100.99", "10.0.0.5", 2, "1.2.3.4"),
        # Single-entry header with one trusted proxy: the entry is the client.
        ("198.51.100.99", "10.0.0.5", 1, "198.51.100.99"),
        # Fewer entries than trusted hops: fall back to the connection address.
        ("198.51.100.99", "10.0.0.5", 2, "10.0.0.5"),
        # IPv6 clients are grouped by their /64 prefix, as the login limits group them.
        ("", "2001:db8:9:9::10", 1, "2001:db8:9:9::/64"),
    ],
)
def test_api_throttle_identity_matches_the_login_rate_limit_key(
    forwarded: str, remote: str, hops: int, expected: str
) -> None:
    """DRF throttles key a client exactly as the login rate limits do, for every proxy shape."""
    headers = {"HTTP_X_FORWARDED_FOR": forwarded} if forwarded else {}
    raw = RequestFactory().get("/api/v1/theme/", REMOTE_ADDR=remote, **headers)
    with override_settings(
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
        ENGAGE_TRUSTED_PROXY_COUNT=hops,
        NUM_PROXIES=1,
    ):
        throttle_ident = FailOpenAnonRateThrottle().get_ident(Request(raw))
        assert throttle_ident == rate_limit_client_key(raw) == expected


@pytest.mark.django_db
def test_request_id_rejects_trailing_newline(client: Client) -> None:
    with override_settings(SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https")):
        res = client.get("/healthz", HTTP_X_REQUEST_ID="trace-123\n")
        assert res.status_code == 200
        assert res["X-Request-ID"] != "trace-123\n"
        assert "\n" not in res["X-Request-ID"]
        assert len(res["X-Request-ID"]) == 32


@pytest.mark.django_db
def test_database_cache_rate_limit_preserves_long_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed_epoch = 1_800_000_000  # Exact multiple of 3600 so ~3600s remain in the hour bucket.
    # Only the rate limiter's clock is fixed. The cache keeps the real one, which the time left is
    # measured with, so the result does not depend on today's date.
    monkeypatch.setattr(
        "engage.project.ratelimit.time", types.SimpleNamespace(time=lambda: fixed_epoch)
    )
    with override_settings(
        CACHES={
            "default": {
                "BACKEND": "django.core.cache.backends.db.DatabaseCache",
                "LOCATION": "engage_test_ratelimit_cache",
            }
        }
    ):
        call_command("createcachetable", "engage_test_ratelimit_cache", verbosity=0)
        try:
            assert check_rate_limit("db_hour", "user-1", "10/hour")[0] is True
            assert check_rate_limit("db_hour", "user-1", "10/hour")[0] is True
            with connection.cursor() as cursor:
                cursor.execute("SELECT expires FROM engage_test_ratelimit_cache")
                rows = cursor.fetchall()
            assert len(rows) == 1
            raw_expires = rows[0][0]
            if isinstance(raw_expires, str):
                expires_dt = datetime.fromisoformat(raw_expires)
            else:
                expires_dt = raw_expires
            if timezone.is_naive(expires_dt):
                expires_dt = expires_dt.replace(tzinfo=UTC)
            remaining = expires_dt.timestamp() - time.time()
            # 10/hour bucket must preserve >3500s TTL (DatabaseCache.incr shrinks to 300s).
            assert remaining > 3500
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE IF EXISTS engage_test_ratelimit_cache")


@pytest.mark.django_db
def test_export_throttle_and_single_user_throttle_on_pin_checkin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff = User.objects.create_user(
        email="staff-exp@example.edu", display_name="Staff Exp", is_staff=True
    )
    attendee = User.objects.create_user(email="att-pin@example.edu", display_name="Att Pin")
    org = Organization.objects.create(slug="exp-club", name="Exp Club")
    now = timezone.now()
    event = publish_event(
        staff,
        create_event(
            staff,
            org,
            title="Exp Event",
            starts_at=now - timedelta(minutes=5),
            ends_at=now + timedelta(hours=1),
        ),
    )

    monkeypatch.setitem(ScopedRateThrottle.THROTTLE_RATES, "export", "1/hour")
    monkeypatch.setitem(UserRateThrottle.THROTTLE_RATES, "user", "3/min")
    monkeypatch.setitem(ScopedRateThrottle.THROTTLE_RATES, "checkin", "10/minute")

    staff_client = APIClient()
    staff_client.force_authenticate(user=staff)
    assert staff_client.get(f"/api/v1/events/{event.id}/attendance.csv").status_code == 200
    assert staff_client.get(f"/api/v1/events/{event.id}/attendance.csv").status_code == 429

    # PIN check-in via /check-in/ must deduct only 1 UserRateThrottle unit (3 allowed, 4th 429).
    att_client = APIClient()
    att_client.force_authenticate(user=attendee)
    wrong = "000000" if revealed_checkin_pin(event) != "000000" else "999999"
    statuses = [
        att_client.post(
            f"/api/v1/events/{event.id}/check-in/", {"pin": wrong}, format="json"
        ).status_code
        for _ in range(4)
    ]
    assert statuses == [400, 400, 400, 429]


def test_invalid_engage_throttle_rate_raises_improperly_configured() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", "import engage.project.settings"],
        env={
            "PATH": "",
            "DJANGO_DEBUG": "1",
            "ENGAGE_ALLOW_INSECURE_DEV": "1",
            "ENGAGE_THROTTLE_USER": "not-a-rate",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "ENGAGE_THROTTLE_USER" in proc.stderr


def test_scrub_sensitive_text_prefixed_keys_and_spaced_json_and_sentry_exceptions() -> None:
    raw = (
        "ws_token=secret123 access_token=secret456 registration_token=reg-999 "
        'checkin_pin=654321 error_code=upstream_500 {"password": "my secret pass"}'
    )
    scrubbed = scrub_sensitive_text(raw)
    assert "secret123" not in scrubbed
    assert "secret456" not in scrubbed
    assert "reg-999" not in scrubbed
    assert "654321" not in scrubbed
    assert "my secret pass" not in scrubbed
    assert "error_code=upstream_500" in scrubbed

    sentry_event = _sentry_before_send(
        {
            "exception": {"values": [{"value": "Bad ws_token=exc-secret-1"}]},
            "breadcrumbs": {
                "values": [
                    {
                        "message": "pin=112233",
                        "data": {"headers": [{"Authorization": "Bearer nested-tok"}]},
                    }
                ]
            },
        },
        {},
    )
    dumped = json.dumps(sentry_event)
    for secret in ("exc-secret-1", "112233", "nested-tok"):
        assert secret not in dumped


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Basic xyz-0042",
        "Authorization: Basic Y2M6cy0wMDQy",
        "Authorization: JWT eyJhbGci.0042.sig",
        "Authorization: Token 0042",
        "Authorization: Bearer abc-0042",
        "{'Authorization': 'JWT eyJhbGci.0042.sig'}",
        "ValueError: Invalid header value b'JWT eyJhbGci.0042.sig\\r\\n'",
        "ValueError: Invalid header value b'Basic Y2M6cy0042=='",
        "retry with JWT eyJhbGci.0042.sig",
    ],
)
def test_scrub_sensitive_text_covers_every_authorization_scheme(text: str) -> None:
    """Credentials after JWT, Basic or an unknown scheme are redacted like bearer tokens."""
    assert "0042" not in scrub_sensitive_text(text)
    assert "xyz" not in scrub_sensitive_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "JWT verification failed, falling back to API: expired",
        "Basic authentication required",
        "Missing required JWT parameter.",
    ],
)
def test_scrub_sensitive_text_keeps_plain_words_after_a_scheme_name(text: str) -> None:
    """JWT and Basic are also ordinary words in log lines."""
    assert scrub_sensitive_text(text) == text


@pytest.mark.django_db
def test_metrics_merges_empty_and_unknown_sync_error_codes(client: Client) -> None:
    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Dup Conn",
        base_url="https://lms.dup.edu",
        client_id="cid-dup",
        client_secret_env="TEST_DUP_SECRET",
    )
    SyncJob.objects.create(connector=connector, status=SyncJob.Status.FAILED, error_code="")
    SyncJob.objects.create(connector=connector, status=SyncJob.Status.FAILED, error_code="unknown")

    with override_settings(ENGAGE_METRICS_TOKEN="dup-metrics-tok"):
        res = client.get("/metrics", HTTP_AUTHORIZATION="Bearer dup-metrics-tok")
    assert res.status_code == 200
    body = res.content.decode("utf-8")
    unknown_lines = [
        line
        for line in body.splitlines()
        if line.startswith('engage_sync_failures_total{error_code="unknown"}')
    ]
    assert unknown_lines == ['engage_sync_failures_total{error_code="unknown"} 2']


@pytest.mark.django_db
def test_http_lti_launch_continue_and_self_checkin_logs_contain_no_secrets(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.handler.addFilter(SensitiveDataFilter())
    try:
        platform_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(RSAAlgorithm.to_jwk(platform_priv.public_key()))
        jwk.update({"kid": "lti-log-k1", "use": "sig", "alg": "RS256"})
        reg = LTIRegistration.objects.create(
            issuer="https://lti-log.example.edu",
            client_id="lti-log-cid",
            auth_login_url="https://lti-log.example.edu/auth",
            auth_token_url="https://lti-log.example.edu/token",
            platform_jwks_url="https://lti-log.example.edu/jwks",
            enabled=True,
        )
        LTIDeployment.objects.create(registration=reg, deployment_id="1")

        # 1. GET /lti/login/
        login_res = client.get(
            "/lti/login/",
            {
                "iss": reg.issuer,
                "login_hint": "user-hint-1",
                "target_link_uri": "http://testserver/lti/launch/",
                "client_id": reg.client_id,
            },
        )
        assert login_res.status_code == 302
        qs = parse_qs(urlparse(login_res["Location"]).query)
        state = qs["state"][0]
        nonce = qs["nonce"][0]

        # 2. POST /lti/launch/ with signed id_token
        now_ts = int(time.time())
        id_token = jwt.encode(
            {
                "iss": reg.issuer,
                "aud": reg.client_id,
                "sub": "lti-log-sub-1",
                "iat": now_ts,
                "exp": now_ts + 300,
                "nonce": nonce,
                "name": "LTI Log Learner",
                "https://purl.imsglobal.org/spec/lti/claim/message_type": "LtiResourceLinkRequest",
                "https://purl.imsglobal.org/spec/lti/claim/version": "1.3.0",
                "https://purl.imsglobal.org/spec/lti/claim/deployment_id": "1",
                "https://purl.imsglobal.org/spec/lti/claim/target_link_uri": (
                    "http://testserver/lti/launch/"
                ),
                "https://purl.imsglobal.org/spec/lti/claim/resource_link": {"id": "rl-log-1"},
                "https://purl.imsglobal.org/spec/lti/claim/roles": [
                    "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"
                ],
                "https://purl.imsglobal.org/spec/lti/claim/launch_presentation": {
                    "document_target": "window"
                },
            },
            platform_priv,
            algorithm="RS256",
            headers={"kid": "lti-log-k1"},
        )
        jwks_resp = MagicMock(
            status_code=200,
            headers={"Content-Type": "application/json"},
            content=json.dumps({"keys": [jwk]}).encode(),
            text=json.dumps({"keys": [jwk]}),
        )
        jwks_resp.json.return_value = {"keys": [jwk]}
        with patch("requests.Session.get", return_value=jwks_resp):
            launch_res = client.post("/lti/launch/", {"id_token": id_token, "state": state})
        assert launch_res.status_code == 303
        continue_url = launch_res["Location"]

        # 3. GET /lti/continue/
        cont_res = client.get(continue_url)
        assert cont_res.status_code == 302

        # 4. POST /api/v1/events/<id>/self-check-in/ over HTTP
        staff = User.objects.create_user(
            email="staff-http-log@example.edu", display_name="Staff HTTP", is_staff=True
        )
        org = Organization.objects.create(slug="http-log-club", name="HTTP Log Club")
        now = timezone.now()
        event = publish_event(
            staff,
            create_event(
                staff,
                org,
                title="HTTP Log Event",
                starts_at=now - timedelta(minutes=5),
                ends_at=now + timedelta(hours=1),
            ),
        )
        api = APIClient()
        lti_user = LTIIdentity.objects.get(registration=reg, subject="lti-log-sub-1").user
        api.force_authenticate(user=lti_user)
        checkin_res = api.post(
            f"/api/v1/events/{event.pk}/self-check-in/",
            {"pin": revealed_checkin_pin(event)},
            format="json",
        )
        assert checkin_res.status_code == 200

        combined = "\n".join(caplog.messages)
        assert id_token not in combined
        assert revealed_checkin_pin(event) not in combined
        assert continue_url not in combined
    finally:
        caplog.handler.filters.clear()

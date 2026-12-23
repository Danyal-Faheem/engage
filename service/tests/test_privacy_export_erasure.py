"""Tests for B6: personal data export, tombstone erasure, and account deletion."""

from __future__ import annotations

import json
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.apps import apps
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.management import CommandError, call_command
from django.db.models import CharField, EmailField
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.admin import ErasureRequestAdmin
from engage.accounts.models import ErasureRequest, User
from engage.accounts.privacy import (
    ERASED_EMAIL_FIELDS,
    ERASED_OR_ANONYMIZED_USER_RELATIONS,
    EXPORTED_USER_RELATIONS,
    INDIRECT_PERSONAL_DATA,
    erase_user,
    export_user_data,
)
from engage.audit.models import AuditEvent
from engage.audit.services import record
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    SiteGroup,
    SiteGroupMembership,
)
from engage.events.models import Attendance, CalendarFeedToken, CheckInAttempt, Event, Registration
from engage.events.services import rotate_calendar_feed_token
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, OAuthAttempt, ProviderAccount, SAMLAttempt
from engage.identity.services import resolve_lti_only_user, resolve_provider_user
from engage.lti.models import (
    AgsScoreJob,
    DeepLinkSession,
    EventLineItem,
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.notifications.models import OutboundEmail
from engage.organizations.models import Membership, Organization, RecordShare
from engage.organizations.services import create_record_share, live_record_share_for_token
from tenancy_classes import TENANCY

UserModel = get_user_model()


def _create_full_user_footprint(email: str = "alice@example.edu") -> dict[str, Any]:
    """Create a realistic user footprint across every Engage personal data store."""
    staff = User.objects.create_user(
        email="staff-fp@example.edu",
        display_name="Staff Footprint",
        is_staff=True,
    )
    user = User.objects.create_user(
        email=email,
        display_name="Alice Student",
        password="test-password-123",
    )
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Campus edX",
        base_url="https://lms.example.edu",
        client_id="edx-client",
        client_secret_env="EDX_SECRET",
    )
    ProviderAccount.objects.create(
        provider=provider,
        external_user_id="ext-alice-1",
        user=user,
        username="alice_lms",
        last_login_at=timezone.now(),
    )
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client",
        auth_login_url="https://lms.example.edu/oidc",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        login_provider=provider,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx = LTIContext.objects.create(deployment=dep, context_id="ctx-1", title="CS101")
    LTIIdentity.objects.create(registration=reg, subject="sub-alice-1", user=user)

    club = Organization.objects.create(
        slug="robotics-fp",
        name="Robotics Club",
        created_by=user,
    )
    Membership.objects.create(
        organization=club,
        user=user,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="President",
    )
    Membership.objects.create(
        organization=club,
        user=staff,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
        decision_by=user,
    )

    now = timezone.now()
    event = Event.objects.create(
        organization=club,
        title="Orientation",
        status=Event.Status.PUBLISHED,
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=2),
        creator=user,
    )
    registration = Registration.objects.create(event=event, user=user)
    Attendance.objects.create(
        registration=registration,
        checked_in_at=now,
        checked_in_by=staff,
    )
    CheckInAttempt.objects.create(event=event, user=user, failed_count=1, window_start=now)

    raw_feed_token, feed_token = rotate_calendar_feed_token(user)
    OutboundEmail.objects.create(
        to=email,
        subject="Welcome",
        text="Welcome to Orientation",
        kind="registration",
        user=user,
        status=OutboundEmail.Status.SENT,
        sent_at=now,
    )

    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Open edX",
        login_provider=provider,
        registration=reg,
        base_url="https://lms.example.edu",
        client_id="conn-client",
        client_secret_env="CONN_SECRET",
    )
    course = Course.objects.create(
        connector=connector,
        external_id="course-v1:CS+101+2026",
        title="Intro CS",
        short_code="CS101",
        synced_at=now,
    )
    ext_user = ExternalUser.objects.create(
        connector=connector,
        external_user_id="ext-alice-1",
        username="alice_lms",
        user=user,
        last_seen_at=now,
    )
    enrollment = Enrollment.objects.create(
        course=course,
        external_user=ext_user,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )
    c_group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.COHORT,
        external_id="coh-1",
        name="Cohort A",
    )
    CourseGroupMembership.objects.create(group=c_group, enrollment=enrollment)
    s_group = SiteGroup.objects.create(
        connector=connector,
        external_id="sg-1",
        name="Honors Cohort",
        tracked=True,
    )
    SiteGroupMembership.objects.create(site_group=s_group, external_user=ext_user)

    grant = LaunchGrant.objects.create(
        user=user,
        session_key="deadbeef" * 8,
        registration=reg,
        deployment=dep,
        context=ctx,
        resource_link_id="rl-1",
        recognized_roles=["Learner"],
        expires_at=now + timedelta(hours=4),
    )
    dl_session = DeepLinkSession.objects.create(
        user=user,
        registration=reg,
        deployment=dep,
        context=ctx,
        return_url="https://lms.example.edu/dl",
        token_hash="cafe" * 16,
        expires_at=now + timedelta(minutes=30),
    )
    line_item = EventLineItem.objects.create(
        event=event,
        context=ctx,
        resource_link_id="rl-1",
        created_by=user,
    )
    AgsScoreJob.objects.create(
        line_item=line_item,
        user=user,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now,
    )
    pending = PendingLaunch.objects.create(
        token_hash="1234" * 16,
        correlation_hash="5678" * 16,
        registration=reg,
        deployment=dep,
        subject="sub-alice-1",
        context=ctx,
        resource_link_id="rl-1",
        expires_at=now + timedelta(minutes=5),
    )
    OAuthAttempt.objects.create(
        provider=provider,
        state_hash="abcd" * 16,
        session_binding="ef01" * 16,
        pending_launch=pending,
        expires_at=now + timedelta(minutes=5),
    )
    SAMLAttempt.objects.create(
        provider=provider,
        request_id="_req-1",
        relay_state_hash="2222" * 16,
        browser_binding_hash="3333" * 16,
        pending_launch=pending,
        expires_at=now + timedelta(minutes=5),
    )
    audit_ev = record(
        "event.created",
        event,
        actor=user,
        organization=club,
        changes={"title": "Orientation", "client_secret": "do-not-leak"},
        ip_address="203.0.113.42",
    )

    return {
        "user": user,
        "staff": staff,
        "provider": provider,
        "registration": reg,
        "club": club,
        "event": event,
        "ext_user": ext_user,
        "feed_token": feed_token,
        "raw_feed_token": raw_feed_token,
        "grant": grant,
        "dl_session": dl_session,
        "pending": pending,
        "audit_ev": audit_ev,
    }


@pytest.mark.django_db
def test_every_user_model_relation_is_categorized_in_privacy_registries() -> None:
    """Fail automatically if a new model adds a User relation without privacy classification."""
    discovered: set[tuple[str, str]] = set()
    for model in apps.get_models():
        for field in model._meta.get_fields():
            if getattr(field, "related_model", None) is UserModel and field.concrete:
                discovered.add((model._meta.label, field.name))

    assert discovered
    assert discovered.issubset(set(EXPORTED_USER_RELATIONS.keys()))
    assert discovered.issubset(set(ERASED_OR_ANONYMIZED_USER_RELATIONS.keys()))


@pytest.mark.django_db
def test_every_model_with_personal_data_is_in_a_privacy_registry() -> None:
    """A model about a person needs an entry even when no relation to User shows whose row it is.

    A relation to whoever created or handled the row does not count, because the row can be about
    someone else.
    """
    export = export_user_data(User.objects.create_user(email="sections@example.edu"))
    own_sections = export.keys() - {"acted_references"}
    linked = {
        model
        for (model, _field), section in EXPORTED_USER_RELATIONS.items()
        if section.split(".")[0] in own_sections
    }
    personal = {label for label, entry in TENANCY.items() if entry.personal_data}

    missing = sorted(personal - linked - INDIRECT_PERSONAL_DATA.keys())
    assert not missing, (
        f"{', '.join(missing)}: marked as personal data, but not in a privacy registry. Cover it "
        "in the data export and in erasure, then add it to INDIRECT_PERSONAL_DATA in "
        "engage/accounts/privacy.py."
    )
    unmarked = sorted((linked | INDIRECT_PERSONAL_DATA.keys()) - personal)
    assert not unmarked, f"{', '.join(unmarked)}: set personal_data in tenancy_classes.py."

    for section, _erasure in INDIRECT_PERSONAL_DATA.values():
        found: Any = export
        for key in section.split("."):
            assert key in found, f"the data export has no section {section}"
            found = found[key]


def test_every_email_address_column_says_what_erasure_does() -> None:
    """A contact field can hold a person's address on a record that is not about the person."""
    columns = {
        (model._meta.label, field.name)
        for model in apps.get_models()
        for field in model._meta.concrete_fields
        if isinstance(field, EmailField) or (isinstance(field, CharField) and field.name == "email")
    }

    assert columns == ERASED_EMAIL_FIELDS.keys()


@pytest.mark.django_db
def test_personal_data_export_endpoint_returns_complete_secret_free_payload(
    settings: Any,
) -> None:
    """GET /api/v1/me/export/ returns all user data sections, excludes secrets, and audits."""
    fp = _create_full_user_footprint()
    user: User = fp["user"]

    anon = APIClient()
    assert anon.get("/api/v1/me/export/").status_code == 403

    api = APIClient()
    api.force_authenticate(user=user)
    response = api.get("/api/v1/me/export/")

    assert response.status_code == 200
    assert response["Content-Disposition"] == 'attachment; filename="engage-data-export.json"'
    assert "no-store" in response["Cache-Control"]

    data = response.json()
    expected_keys = {
        "exported_at",
        "profile",
        "provider_accounts",
        "lti_identities",
        "memberships",
        "registrations",
        "attendances",
        "outbound_emails",
        "course_data",
        "calendar_feed_tokens",
        "record_shares",
        "officer_term_records",
        "badge_awards",
        "launch_grants",
        "deep_link_sessions",
        "ags_score_jobs",
        "checkin_attempts",
        "pending_launches",
        "oauth_attempts",
        "saml_attempts",
        "audit_events",
        "erasure_requests",
        "acted_references",
    }
    assert expected_keys.issubset(set(data.keys()))
    assert data["profile"]["email"] == "alice@example.edu"
    assert len(data["provider_accounts"]) == 1
    assert len(data["lti_identities"]) == 1
    assert len(data["memberships"]) == 1
    assert len(data["registrations"]) == 1
    assert len(data["attendances"]) == 1
    assert data["attendances"][0]["method"] == "manager_override"
    assert len(data["outbound_emails"]) == 1
    assert len(data["course_data"]["courses"]) == 1
    assert len(data["course_data"]["external_users"]) == 1
    assert len(data["course_data"]["enrollments"]) == 1
    assert len(data["course_data"]["course_group_memberships"]) == 1
    assert len(data["course_data"]["site_group_memberships"]) == 1
    assert len(data["calendar_feed_tokens"]) == 1
    assert len(data["launch_grants"]) == 1
    assert len(data["deep_link_sessions"]) == 1
    assert len(data["ags_score_jobs"]) == 1
    assert len(data["checkin_attempts"]) == 1
    assert len(data["pending_launches"]) == 1
    assert len(data["oauth_attempts"]) == 1
    assert len(data["saml_attempts"]) == 1
    assert len(data["audit_events"]) >= 1
    assert len(data["acted_references"]["events_created"]) == 1

    raw_json = json.dumps(data)
    assert fp["feed_token"].token_hash not in raw_json
    assert fp["raw_feed_token"] not in raw_json
    assert fp["grant"].session_key not in raw_json
    assert fp["dl_session"].token_hash not in raw_json
    assert fp["pending"].token_hash not in raw_json
    assert fp["audit_ev"].ip_hash not in raw_json
    assert user.password not in raw_json
    assert "token_hash" not in raw_json
    assert "ip_hash" not in raw_json

    assert AuditEvent.objects.filter(
        actor=user,
        action="user.exported",
        object_id=str(user.pk),
    ).exists()

    # Verify export rate limit ("export" scope = 5/hour by default).
    for _ in range(4):
        assert api.get("/api/v1/me/export/").status_code == 200
    assert api.get("/api/v1/me/export/").status_code == 429


@pytest.mark.django_db
def test_self_service_account_deletion_tombstones_clears_pii_and_prevents_revival(
    client: Client,
) -> None:
    """POST /api/v1/me/delete/ requires DELETE, tombstones user, cleans PII, and blocks revival."""
    fp = _create_full_user_footprint()
    user: User = fp["user"]
    staff: User = fp["staff"]
    provider: LoginProvider = fp["provider"]
    reg: LTIRegistration = fp["registration"]
    club: Organization = fp["club"]
    event: Event = fp["event"]

    # Record an officer membership action targeting the user prior to erasure.
    pending_target_mem = Membership.objects.create(
        user=user,
        organization=Organization.objects.create(name="Scrub Test Org", slug="scrub-test-org"),
        role=Membership.Role.MEMBER,
        state=Membership.State.PENDING,
    )
    from engage.organizations.services import approve_membership

    approve_membership(staff, pending_target_mem)

    # Create a real Django session for the user and one corrupt session row to ensure resilience.
    session_store = SessionStore()
    session_store["_auth_user_id"] = str(user.pk)
    session_store["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
    session_store.save()
    Session.objects.create(
        session_key="corrupt-session-key",
        session_data="not-valid-base64!!!",
        expire_date=timezone.now() + timedelta(days=1),
    )

    # Anonymous rejected.
    assert client.post("/api/v1/me/delete/", {"confirmation": "DELETE"}).status_code == 403

    client.force_login(user)

    # Wrong confirmation rejected with 400 without erasing.
    bad_res = client.post(
        "/api/v1/me/delete/",
        data=json.dumps({"confirmation": "delete"}),
        content_type="application/json",
    )
    assert bad_res.status_code == 400
    user.refresh_from_db()
    assert user.deleted_at is None
    assert user.is_active is True

    # The user is the club's only officer, so self-service erasure is refused until another
    # officer exists. Promote the staff member to give the club a successor.
    refused_res = client.post(
        "/api/v1/me/delete/",
        data=json.dumps({"confirmation": "DELETE"}),
        content_type="application/json",
    )
    assert refused_res.status_code == 400
    Membership.objects.filter(organization=club, user=staff).update(
        role=Membership.Role.OFFICER, officer_title="Vice President"
    )

    # Valid confirmation erases account and logs out.
    ok_res = client.post(
        "/api/v1/me/delete/",
        data=json.dumps({"confirmation": "DELETE"}),
        content_type="application/json",
    )
    assert ok_res.status_code == 200
    assert ok_res.json() == {"status": "erased"}
    assert client.get("/api/v1/auth/me/").status_code == 403

    user.refresh_from_db()
    assert user.deleted_at is not None
    assert user.email is None
    assert user.display_name == "Former member"
    assert user.is_active is False
    assert user.is_staff is False
    assert user.is_superuser is False
    assert user.share_course_signals is False
    assert user.last_login is None
    assert user.has_usable_password() is False
    assert str(user) == "Former member"

    # Auth/session/transient PII deleted; ExternalUser unlinked.
    assert not ProviderAccount.objects.filter(user=user).exists()
    assert not LTIIdentity.objects.filter(user=user).exists()
    assert not CalendarFeedToken.objects.filter(user=user).exists()
    assert not LaunchGrant.objects.filter(user=user).exists()
    assert not DeepLinkSession.objects.filter(user=user).exists()
    assert not AgsScoreJob.objects.filter(user=user).exists()
    assert not CheckInAttempt.objects.filter(user=user).exists()
    assert not OutboundEmail.objects.filter(user=user).exists()
    assert not PendingLaunch.objects.filter(registration=reg, subject="sub-alice-1").exists()
    assert not OAuthAttempt.objects.exists()
    assert not SAMLAttempt.objects.exists()
    # Erasure no longer scans session rows. The erased user's session stops authenticating (see
    # test_erased_user_sessions_stop_authenticating), and the row is purged after it expires.
    assert Session.objects.filter(session_key=session_store.session_key).exists()
    assert Session.objects.filter(session_key="corrupt-session-key").exists()

    ext_user: ExternalUser = fp["ext_user"]
    ext_user.refresh_from_db()
    assert ext_user.user is None
    assert ext_user.username == ""

    # Institutional integrity rows preserved and resolve as "Former member" without PII.
    assert Membership.objects.filter(organization=club, user=user).exists()
    assert Registration.objects.filter(event=event, user=user).exists()
    assert Attendance.objects.filter(registration__user=user).exists()
    assert AuditEvent.objects.filter(actor=user, action="user.erased").exists()
    erasure_req = ErasureRequest.objects.get(user=user)
    assert erasure_req.status == ErasureRequest.Status.COMPLETED
    assert erasure_req.completed_at is not None

    staff_client = Client()
    staff_client.force_login(staff)
    members_res = staff_client.get(f"/api/v1/organizations/{club.slug}/members/")
    assert members_res.status_code == 200
    member_payloads = members_res.json()
    # Erasure leaves the club, so the active roster no longer lists the erased account.
    assert all(m["user"]["id"] != str(user.pk) for m in member_payloads)
    assert Membership.objects.get(organization=club, user=user).state == Membership.State.LEFT

    audit_res = staff_client.get(f"/api/v1/organizations/{club.slug}/audit-events/")
    assert audit_res.status_code == 200
    assert any(ev["actor_name"] == "Former member" for ev in audit_res.json()["results"])

    # Scrubbed officer action on the target user never exposes pre-erasure display_name.
    scrub_org = pending_target_mem.organization
    scrub_ev = AuditEvent.objects.get(organization=scrub_org, action="membership.approved")
    assert scrub_ev.changes["display_name"] == "Former member"

    # Defense-in-depth: even if an older AuditEvent row kept a stale name, serializer masks it.
    AuditEvent.objects.create(
        actor=staff,
        organization=scrub_org,
        action="attendance.voided",
        object_type="attendance",
        object_id="att-legacy",
        changes={"user_id": str(user.pk), "display_name": "Alice Student", "event_title": "Meet"},
    )
    scrub_audit_res = staff_client.get(f"/api/v1/organizations/{scrub_org.slug}/audit-events/")
    assert scrub_audit_res.status_code == 200
    scrub_body = json.dumps(scrub_audit_res.json())
    assert "Alice Student" not in scrub_body
    assert "Former member" in scrub_body

    csv_res = staff_client.get(f"/api/v1/events/{event.pk}/attendance.csv")
    assert csv_res.status_code == 200
    csv_body = b"".join(csv_res.streaming_content).decode("utf-8")
    assert "Former member" in csv_body
    assert "Alice Student" not in csv_body
    assert "alice@example.edu" not in csv_body

    # Idempotent repeat call returns the same completed ErasureRequest.
    repeat_req = erase_user(user, requested_by=staff, reason="repeat")
    assert repeat_req.pk == erasure_req.pk
    assert ErasureRequest.objects.filter(user=user).count() == 1

    # Re-login via OAuth and LTI creates fresh Users instead of reviving the tombstone.
    new_oauth_user = resolve_provider_user(
        provider,
        Profile(
            external_user_id="ext-alice-1",
            username="alice_lms",
            email="alice@example.edu",
            name="Alice Returned",
        ),
    )
    assert new_oauth_user.pk != user.pk
    assert new_oauth_user.is_active is True
    assert new_oauth_user.email == "alice@example.edu"

    new_lti_pending = PendingLaunch.objects.create(
        token_hash="9999" * 16,
        correlation_hash="8888" * 16,
        registration=reg,
        deployment=LTIDeployment.objects.get(registration=reg),
        subject="sub-alice-1",
        display_name="Alice LTI",
        resource_link_id="rl-2",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    new_lti_user = resolve_lti_only_user(new_lti_pending)
    assert new_lti_user.pk != user.pk
    assert new_lti_user.is_active is True


@pytest.mark.django_db
def test_engage_erase_user_cli_and_admin_actions(admin_client: Client, admin_user: User) -> None:
    """CLI engage_erase_user and UserAdmin action safely tombstone accounts."""
    u1 = User.objects.create_user(email="cli1@example.edu", display_name="CLI One")
    u2 = User.objects.create_user(email="cli2@example.edu", display_name="CLI Two")
    super_other = User.objects.create_superuser(email="super2@example.edu", password="pw")

    with pytest.raises(CommandError, match="Specify exactly one"):
        call_command("engage_erase_user", yes=True)
    with pytest.raises(CommandError, match="--yes"):
        call_command("engage_erase_user", email="cli1@example.edu")

    out = StringIO()
    call_command("engage_erase_user", email="cli1@example.edu", reason="gdpr", yes=True, stdout=out)
    u1.refresh_from_db()
    assert u1.deleted_at is not None
    assert u1.display_name == "Former member"
    assert "erased" in out.getvalue()

    # Admin action erases u2 while skipping already-erased u1, self (admin_user), and super_other.
    res = admin_client.post(
        reverse("admin:accounts_user_changelist"),
        {
            "action": "erase_selected_users",
            "_selected_action": [str(u1.pk), str(u2.pk), str(admin_user.pk), str(super_other.pk)],
        },
        follow=True,
    )
    assert res.status_code == 200
    assert b"Erased and anonymized 1 user account(s)." in res.content
    assert b"Skipped 1 already-erased user account(s)." in res.content
    u2.refresh_from_db()
    admin_user.refresh_from_db()
    super_other.refresh_from_db()
    assert u2.deleted_at is not None
    assert admin_user.deleted_at is None
    assert super_other.deleted_at is None

    # Raw delete action is disabled on UserAdmin and ErasureRequestAdmin is read-only.
    changelist = admin_client.get(reverse("admin:accounts_user_changelist"))
    assert b'value="delete_selected"' not in changelist.content

    rf = RequestFactory()
    req = rf.get("/admin/accounts/erasurerequest/")
    req.user = admin_user
    er_admin = ErasureRequestAdmin(ErasureRequest, AdminSite())
    assert er_admin.has_add_permission(req) is False
    assert er_admin.has_change_permission(req) is False
    assert er_admin.has_delete_permission(req) is False


@pytest.mark.django_db
def test_erase_user_cleans_unlinked_pending_launch_and_standalone_saml_attempt() -> None:
    """erase_user deletes unlinked PendingLaunch and standalone SAMLAttempt rows by email."""
    user = User.objects.create_user(
        email="Transient.User@example.edu",
        display_name="Transient User",
    )
    reg = LTIRegistration.objects.create(
        issuer="https://transient-lms.example.edu",
        client_id="client-transient",
        auth_login_url="https://transient-lms.example.edu/auth",
        auth_token_url="https://transient-lms.example.edu/token",
        platform_jwks_url="https://transient-lms.example.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-transient")
    unlinked_pending = PendingLaunch.objects.create(
        token_hash="aaaa" * 16,
        correlation_hash="bbbb" * 16,
        registration=reg,
        deployment=dep,
        subject="unlinked-sub",
        display_name="Transient User",
        email="transient.user@example.edu",
        resource_link_id="rl-transient",
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    saml_provider = LoginProvider.objects.create(
        name="Campus SAML",
        kind="saml",
        base_url="https://idp.example.edu",
        client_id="",
    )
    standalone_saml = SAMLAttempt.objects.create(
        provider=saml_provider,
        request_id="req-standalone-1",
        relay_state_hash="dddd" * 16,
        browser_binding_hash="cccc" * 16,
        expires_at=timezone.now() + timedelta(minutes=10),
        resolved_profile_json={
            "external_user_id": "saml-1",
            "username": "transient",
            "email": "transient.user@example.edu",
            "name": "Transient User",
        },
    )

    erase_user(user, reason="gdpr_transient")

    assert not PendingLaunch.objects.filter(pk=unlinked_pending.pk).exists()
    assert not SAMLAttempt.objects.filter(pk=standalone_saml.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("released_email", ["Saml.User@example.edu", None])
def test_saml_sign_in_outside_a_launch_is_exported_and_erased(released_email: str | None) -> None:
    """A SAML sign-in with no launch is matched by the email or the account it signed in to."""
    user = User.objects.create_user(email="saml.user@example.edu", display_name="Saml User")
    provider = LoginProvider.objects.create(
        name="Campus SAML", kind="saml", base_url="https://idp.example.edu", client_id=""
    )
    if released_email is None:
        ProviderAccount.objects.create(provider=provider, external_user_id="saml-1", user=user)

    def attempt(suffix: str, external_user_id: str, email: str | None) -> SAMLAttempt:
        return SAMLAttempt.objects.create(
            provider=provider,
            request_id=f"req-{suffix}",
            relay_state_hash=suffix * 64,
            browser_binding_hash="c" * 64,
            expires_at=timezone.now() + timedelta(minutes=10),
            resolved_profile_json={
                "external_user_id": external_user_id,
                "username": "someone",
                "email": email,
                "name": "Someone",
            },
        )

    own = attempt("a", "saml-1", released_email)
    other = attempt("b", "saml-2", None)

    assert [row["id"] for row in export_user_data(user)["saml_attempts"]] == [str(own.pk)]

    erase_user(user, reason="gdpr_saml")

    assert list(SAMLAttempt.objects.all()) == [other]


@pytest.mark.django_db
def test_record_links_export_dates_only_and_erasure_removes_them() -> None:
    """A record link's export lists its dates and never its token. Erasure deletes the link."""
    user = User.objects.create_user(email="record-privacy@example.edu", display_name="Record Owner")
    raw_token, share = create_record_share(user, expires_in_days=30)
    assert live_record_share_for_token(raw_token) is not None

    payload = export_user_data(user)
    exported = json.dumps(payload, default=str)

    assert payload["record_shares"] == [
        {
            "id": str(share.id),
            "include_unlisted": False,
            "created_at": share.created_at.isoformat(),
            "expires_at": share.expires_at.isoformat(),
            "revoked_at": None,
        }
    ]
    assert raw_token not in exported
    assert share.token_hash not in exported

    erase_user(user, reason="gdpr_transient")

    assert not RecordShare.objects.filter(user=user).exists()
    assert live_record_share_for_token(raw_token) is None

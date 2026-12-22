import json
from datetime import UTC, datetime, timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.connectors.models import Connector, SiteGroup, SyncJob
from engage.events.models import ContextEvent, Event, EventQuestion, Registration
from engage.events.services import (
    CHECKIN_NEEDS_RSVP,
    add_event_question,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
)
from engage.identity.models import EMAIL_ADDRESS_NAMEID_FORMAT, LoginProvider
from engage.lti.models import (
    AgsScoreJob,
    EventLineItem,
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
)
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    archive_organization,
    create_organization,
)

ORGANIZATION_FORM = {
    "slug": "robotics",
    "name": "Robotics Club",
    "description": "Build things",
    "category": "engineering_tech",
    "tagline": "Build things together",
    "logo_url": "https://cdn.example.edu/logo.png",
    "cover_image_url": "https://cdn.example.edu/cover.png",
    "contact_email": "robotics@example.edu",
    "website_url": "https://robotics.example.edu",
    "visibility": "listed",
    "status": "active",
    "membership_policy": "open",
}


def _event_form(organization: Organization, **overrides: str) -> dict[str, str]:
    data = {
        "organization": str(organization.pk),
        "title": "Open house",
        "description": "Come along",
        "category": "workshop",
        "status": "draft",
        "audience": "campus",
        "starts_at_0": "2030-03-01",
        "starts_at_1": "12:00:00",
        "ends_at_0": "2030-03-01",
        "ends_at_1": "14:00:00",
        "timezone": "UTC",
        "location": "Lab",
        "capacity": "",
        "waitlist_enabled": "",
        "waitlist_mode": "auto",
        "offer_hours": "24",
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_organization_admin_saves_every_editable_field(admin_client: Client) -> None:
    response = admin_client.post(reverse("admin:organizations_organization_add"), ORGANIZATION_FORM)

    assert response.status_code == 302
    organization = Organization.objects.get(slug="robotics")
    for field, value in ORGANIZATION_FORM.items():
        if field != "status":
            assert getattr(organization, field) == value, field


@pytest.mark.django_db
def test_archiving_an_organization_in_admin_keeps_the_other_edits(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")

    response = admin_client.post(
        reverse("admin:organizations_organization_change", args=[organization.pk]),
        {**ORGANIZATION_FORM, "slug": "chess", "name": "Chess Society", "status": "archived"},
    )

    assert response.status_code == 302
    organization.refresh_from_db()
    assert organization.name == "Chess Society"
    assert organization.status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_organization_admin_shows_reactivation_refusal_on_the_form(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")
    archive_organization(admin_user, organization)

    response = admin_client.post(
        reverse("admin:organizations_organization_change", args=[organization.pk]),
        {**ORGANIZATION_FORM, "slug": "chess", "name": "Chess Club", "status": "active"},
    )

    assert response.status_code == 200
    assert "Archived organizations cannot be reactivated here." in response.content.decode()
    organization.refresh_from_db()
    assert organization.status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_organization_admin_reactivates_an_inactive_club_through_the_service(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")
    Organization.objects.filter(pk=organization.pk).update(status=Organization.Status.INACTIVE)

    response = admin_client.post(
        reverse("admin:organizations_organization_change", args=[organization.pk]),
        {**ORGANIZATION_FORM, "slug": "chess", "name": "Chess Club", "status": "active"},
    )

    assert response.status_code == 302
    organization.refresh_from_db()
    assert organization.status == Organization.Status.ACTIVE
    assert AuditEvent.objects.filter(action="organization.reactivated").count() == 1


@pytest.mark.django_db
def test_organization_admin_refuses_a_status_change_it_cannot_apply(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")

    response = admin_client.post(
        reverse("admin:organizations_organization_change", args=[organization.pk]),
        {**ORGANIZATION_FORM, "slug": "chess", "name": "Chess Club", "status": "inactive"},
    )

    assert response.status_code == 200
    assert (
        "Here a club can only be archived, or an inactive club made active again."
        in response.content.decode()
    )
    organization.refresh_from_db()
    assert organization.status == Organization.Status.ACTIVE


@pytest.mark.django_db
def test_admin_registration_add_shows_the_required_question_as_a_form_error(
    admin_client: Client, admin_user: User
) -> None:
    """An admin cannot add a walk-in to an event with required questions; the form says why."""
    organization = create_organization(admin_user, slug="chess", name="Chess Club")
    start = timezone.now() + timedelta(days=2)
    event = publish_event(
        admin_user,
        create_event(
            admin_user,
            organization,
            title="Chess night",
            starts_at=start,
            ends_at=start + timedelta(hours=2),
        ),
    )
    add_event_question(
        admin_user, event, kind=EventQuestion.Kind.CHECKBOX_ACK, label="I agree", required=True
    )
    learner = User.objects.create_user(email="admin-walk-in@example.edu", display_name="Walk")

    response = admin_client.post(
        reverse("admin:events_registration_add"),
        {"event": str(event.pk), "user": str(learner.pk), "status": Registration.Status.REGISTERED},
    )

    assert response.status_code == 200
    errors = response.context["adminform"].form.errors["event"]
    assert errors == [CHECKIN_NEEDS_RSVP]
    assert not Registration.objects.filter(event=event).exists()


@pytest.mark.django_db
def test_event_admin_saves_category(admin_client: Client, admin_user: User) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")

    response = admin_client.post(
        reverse("admin:events_event_add"), _event_form(organization, category="social")
    )

    assert response.status_code == 302
    assert Event.objects.get(title="Open house").category == Event.Category.SOCIAL


@pytest.mark.django_db
def test_event_admin_saves_the_waitlist_settings(admin_client: Client, admin_user: User) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")

    response = admin_client.post(
        reverse("admin:events_event_add"),
        _event_form(
            organization,
            capacity="2",
            waitlist_enabled="on",
            waitlist_mode="offer",
            offer_hours="6",
        ),
    )

    assert response.status_code == 302
    event = Event.objects.get(title="Open house")
    assert event.waitlist_enabled is True
    assert event.waitlist_mode == Event.WaitlistMode.OFFER
    assert event.offer_hours == 6


@pytest.mark.django_db
def test_event_admin_adds_the_join_link_notes_and_free_food(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")

    response = admin_client.post(
        reverse("admin:events_event_add"),
        _event_form(
            organization,
            online_url="https://meet.example.org/open-house",
            accessibility_notes="Step-free entrance.",
            free_food="on",
        ),
    )

    assert response.status_code == 302
    event = Event.objects.get(title="Open house")
    assert event.online_url == "https://meet.example.org/open-house"
    assert event.accessibility_notes == "Step-free entrance."
    assert event.free_food is True


@pytest.mark.django_db
def test_event_admin_changes_the_join_link_notes_and_free_food(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")
    start = datetime(2030, 3, 1, 12, tzinfo=UTC)
    event = create_event(
        admin_user,
        organization,
        title="Open house",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
    )

    response = admin_client.post(
        reverse("admin:events_event_change", args=[event.pk]),
        _event_form(
            organization,
            online_url="https://meet.example.org/open-house",
            accessibility_notes="Live captions on screen.",
            free_food="on",
        ),
    )

    assert response.status_code == 302
    event.refresh_from_db()
    assert event.online_url == "https://meet.example.org/open-house"
    assert event.accessibility_notes == "Live captions on screen."
    assert event.free_food is True


@pytest.mark.django_db
def test_event_admin_publishing_a_new_event_shows_a_form_error(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")

    response = admin_client.post(
        reverse("admin:events_event_add"), _event_form(organization, status="published")
    )

    assert response.status_code == 200
    assert "New events must start as drafts." in response.content.decode()
    assert not Event.objects.exists()


@pytest.mark.django_db
def test_event_admin_refuses_cancelling_a_draft_on_the_form(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")
    start = datetime(2030, 3, 1, 12, tzinfo=UTC)
    event = create_event(
        admin_user,
        organization,
        title="Open house",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
    )

    response = admin_client.post(
        reverse("admin:events_event_change", args=[event.pk]),
        _event_form(organization, status="cancelled"),
    )

    assert response.status_code == 200
    assert "Events must move draft → published → cancelled." in response.content.decode()
    event.refresh_from_db()
    assert event.status == Event.Status.DRAFT


@pytest.mark.django_db
def test_service_refusal_in_membership_admin_is_a_message_not_a_server_error(
    admin_client: Client, admin_user: User
) -> None:
    organization = create_organization(admin_user, slug="chess", name="Chess Club")
    learner = User.objects.create_user(email="learner@example.edu")

    response = admin_client.post(
        reverse("admin:organizations_membership_add"),
        {
            "organization": str(organization.pk),
            "user": str(learner.pk),
            "role": Membership.Role.MEMBER,
            "state": Membership.State.REMOVED,
            "officer_title": "",
        },
        follow=True,
    )

    assert response.status_code == 200
    assert "Staff-created memberships must be active or pending." in response.content.decode()
    assert not Membership.objects.filter(organization=organization, user=learner).exists()


@pytest.mark.django_db
def test_sync_job_admin_shows_the_failure_detail(admin_client: Client) -> None:
    """Operators see the bounded failure detail on the job page and in the job list."""
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="LMS provider",
        base_url="https://lms.example.edu",
        client_id="login-client",
        client_secret_env="LMS_LOGIN_SECRET",
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="LMS connector",
        login_provider=provider,
        base_url="https://lms.example.edu",
        client_id="connector-client",
        client_secret_env="ENGAGE_CONNECTOR_SECRET",
    )
    detail = "HTTP 401 POST /courses/{course_key}/instructor/api/list_course_role_members"
    job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        error_code="auth_failed",
        error_detail=detail,
    )

    change = admin_client.get(reverse("admin:connectors_syncjob_change", args=[job.pk]))
    assert change.status_code == 200
    assert detail.encode() in change.content

    listing = admin_client.get(reverse("admin:connectors_syncjob_changelist"))
    assert listing.status_code == 200
    assert detail.encode() in listing.content


def _make_moodle_connector() -> Connector:
    """Create an enabled Moodle connector backed by a LoginProvider."""
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Moodle provider",
        base_url="https://moodle.example.edu",
        client_id="moodle-login",
        client_secret_env="MOODLE_LOGIN_SECRET",
    )
    return Connector.objects.create(
        kind=Connector.Kind.MOODLE,
        name="Moodle connector",
        login_provider=provider,
        base_url="https://moodle.example.edu",
        client_secret_env="ENGAGE_MOODLE_SECRET",
        enabled=True,
    )


@pytest.mark.django_db
def test_site_group_admin_enabling_tracked_persists_and_queues_catalogue_sync(
    admin_client: Client,
) -> None:
    """POSTing tracked=on to SiteGroupAdmin persists tracked=True and queues a catalogue job."""
    connector = _make_moodle_connector()
    group = SiteGroup.objects.create(
        connector=connector, external_id="101", name="Cohort 101", tracked=False
    )

    response = admin_client.post(
        reverse("admin:connectors_sitegroup_change", args=[group.pk]),
        {"tracked": "on"},
    )

    assert response.status_code == 302
    group.refresh_from_db()
    assert group.tracked is True
    assert SyncJob.objects.filter(
        connector=connector,
        course__isnull=True,
        program__isnull=True,
        status=SyncJob.Status.QUEUED,
    ).exists()


@pytest.mark.django_db
def test_site_group_admin_disabling_tracked_persists_false(admin_client: Client) -> None:
    """POSTing an unchecked form to SiteGroupAdmin persists tracked=False."""
    connector = _make_moodle_connector()
    group = SiteGroup.objects.create(
        connector=connector, external_id="102", name="Cohort 102", tracked=True
    )

    response = admin_client.post(
        reverse("admin:connectors_sitegroup_change", args=[group.pk]),
        {},
    )

    assert response.status_code == 302
    group.refresh_from_db()
    assert group.tracked is False


@pytest.mark.django_db
def test_site_group_admin_retracking_reactivates_archived_space(
    admin_client: Client, admin_user: User
) -> None:
    """Re-tracking a SiteGroup with an archived space in admin reactivates the space."""
    connector = _make_moodle_connector()
    space = create_organization(admin_user, slug="cohort-103", name="Cohort 103")
    archive_organization(admin_user, space)
    group = SiteGroup.objects.create(
        connector=connector,
        external_id="103",
        name="Cohort 103",
        tracked=False,
        space=space,
    )

    response = admin_client.post(
        reverse("admin:connectors_sitegroup_change", args=[group.pk]),
        {"tracked": "on"},
    )

    assert response.status_code == 302
    group.refresh_from_db()
    space.refresh_from_db()
    assert group.tracked is True
    assert space.status == Organization.Status.ACTIVE


def _registration_form(registration: LTIRegistration, **overrides: str) -> dict[str, str]:
    data = {
        "issuer": registration.issuer,
        "client_id": registration.client_id,
        "auth_login_url": registration.auth_login_url,
        "auth_token_url": registration.auth_token_url,
        "platform_jwks_url": registration.platform_jwks_url,
        "allowed_service_origins": json.dumps(registration.allowed_service_origins),
        "enabled": "on",
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "value", "accepted"),
    [
        ("auth_token_url", "https://lms.example.edu./token", False),
        ("auth_token_url", "https://user:pass@lms.example.edu/token", False),
        ("auth_token_url", "https://lms.example.edu/token#x", False),
        ("auth_token_url", "https://lms.example.edu/new-token?tenant=1", True),
        ("auth_token_url", "http://lms.example.edu/token", True),
        ("allowed_service_origins", '["https://tenant.example.edu."]', False),
        (
            "allowed_service_origins",
            '["https://ok.example.edu", "https://bad.example.edu."]',
            False,
        ),
        ("allowed_service_origins", '["https://tenant.example.edu"]', True),
    ],
)
def test_lti_registration_admin_refuses_a_url_that_engage_would_never_request(
    admin_client: Client, field: str, value: str, accepted: bool
) -> None:
    """Such a URL used to pass here, and then every roster and grade failed with only (url)."""
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="client",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    response = admin_client.post(
        reverse("admin:lti_ltiregistration_change", args=[registration.pk]),
        _registration_form(registration, **{field: value}),
    )
    if accepted:
        assert response.status_code == 302
        return
    [message] = response.context["adminform"].form.errors[field]
    assert "Remove any user name, password or fragment (#)" in message
    assert "dot at the end of the host name" in message


@pytest.mark.django_db
def test_lti_registration_admin_can_still_disable_a_row_saved_with_such_a_url(
    admin_client: Client,
) -> None:
    """Only a changed value is checked, so an older row can be switched off as it is."""
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="client",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu./token",
        platform_jwks_url="https://lms.example.edu/jwks",
        allowed_service_origins=["https://tenant.example.edu."],
    )
    form = _registration_form(registration)
    del form["enabled"]
    response = admin_client.post(
        reverse("admin:lti_ltiregistration_change", args=[registration.pk]), form
    )
    assert response.status_code == 302
    registration.refresh_from_db()
    assert registration.enabled is False
    assert registration.auth_token_url == "https://lms.example.edu./token"


@pytest.mark.django_db
def test_lti_registration_admin_exposes_and_validates_allowed_service_origins(
    admin_client: Client,
) -> None:
    """LTIRegistrationAdmin renders, normalizes, and validates allowed_service_origins."""
    reg = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-admin-client",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
    )

    change_url = reverse("admin:lti_ltiregistration_change", args=[reg.pk])
    page = admin_client.get(change_url)
    assert page.status_code == 200
    assert b"allowed_service_origins" in page.content

    base_post = {
        "issuer": reg.issuer,
        "client_id": reg.client_id,
        "auth_login_url": reg.auth_login_url,
        "auth_token_url": reg.auth_token_url,
        "platform_jwks_url": reg.platform_jwks_url,
        "enabled": "on",
    }

    bad = admin_client.post(
        change_url,
        {**base_post, "allowed_service_origins": '["https://tenant.instructure.com/api"]'},
    )
    assert bad.status_code == 200
    assert b"origins must not include a path" in bad.content

    good = admin_client.post(
        change_url,
        {
            **base_post,
            "allowed_service_origins": '["HTTPS://Tenant.Instructure.com:443/"]',
        },
    )
    assert good.status_code == 302
    reg.refresh_from_db()
    assert reg.allowed_service_origins == ["https://tenant.instructure.com"]


@pytest.mark.django_db
def test_lti_identity_admin_unlink_action_revokes_grants_deletes_and_logs(
    admin_client: Client,
    admin_user: User,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """unlink_lti_identities revokes matching LaunchGrants, deletes identities, and logs."""
    import logging

    reg1 = LTIRegistration.objects.create(
        issuer="https://lms1.example.edu",
        client_id="c1",
        auth_login_url="https://lms1.example.edu/login",
        auth_token_url="https://lms1.example.edu/token",
        platform_jwks_url="https://lms1.example.edu/jwks",
    )
    reg2 = LTIRegistration.objects.create(
        issuer="https://lms2.example.edu",
        client_id="c2",
        auth_login_url="https://lms2.example.edu/login",
        auth_token_url="https://lms2.example.edu/token",
        platform_jwks_url="https://lms2.example.edu/jwks",
    )
    dep1 = LTIDeployment.objects.create(registration=reg1, deployment_id="d1")
    dep2 = LTIDeployment.objects.create(registration=reg2, deployment_id="d2")
    learner = User.objects.create_user(email="learner@example.edu")
    id1 = LTIIdentity.objects.create(registration=reg1, subject="sub-1", user=learner)
    id2 = LTIIdentity.objects.create(registration=reg2, subject="sub-2", user=learner)

    grant1 = LaunchGrant.objects.create(
        user=learner,
        session_key="sess-1",
        registration=reg1,
        deployment=dep1,
        resource_link_id="rl-1",
        expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
    )
    grant2 = LaunchGrant.objects.create(
        user=learner,
        session_key="sess-2",
        registration=reg2,
        deployment=dep2,
        resource_link_id="rl-2",
        expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
    )

    caplog.set_level(logging.INFO, logger="engage.lti.admin")
    response = admin_client.post(
        reverse("admin:lti_ltiidentity_changelist"),
        {"action": "unlink_lti_identities", "_selected_action": [str(id1.pk)]},
        follow=True,
    )

    assert response.status_code == 200
    assert not LTIIdentity.objects.filter(pk=id1.pk).exists()
    assert LTIIdentity.objects.filter(pk=id2.pk).exists()

    grant1.refresh_from_db()
    grant2.refresh_from_db()
    assert grant1.revoked_at is not None
    assert grant2.revoked_at is None

    records = [r for r in caplog.records if r.name == "engage.lti.admin"]
    assert len(records) == 1
    assert getattr(records[0], "actor_id", None) == str(admin_user.pk)
    assert getattr(records[0], "registration_ids", None) == [str(reg1.pk)]
    assert getattr(records[0], "user_ids", None) == [str(learner.pk)]
    assert getattr(records[0], "unlinked_count", None) == 1


@pytest.mark.django_db
def test_lti_registration_admin_exposes_nrps_auto_mirror(admin_client: Client) -> None:
    """LTIRegistrationAdmin changelist and change form expose nrps_auto_mirror."""
    reg = LTIRegistration.objects.create(
        issuer="https://nrps-admin.example.edu",
        client_id="nrps-admin-client",
        auth_login_url="https://nrps-admin.example.edu/auth",
        auth_token_url="https://nrps-admin.example.edu/token",
        platform_jwks_url="https://nrps-admin.example.edu/jwks",
        nrps_auto_mirror=False,
    )
    changelist = admin_client.get(reverse("admin:lti_ltiregistration_changelist"))
    assert changelist.status_code == 200
    assert b"nrps_auto_mirror" in changelist.content

    change_url = reverse("admin:lti_ltiregistration_change", args=[reg.pk])
    change_page = admin_client.get(change_url)
    assert change_page.status_code == 200
    assert b"nrps_auto_mirror" in change_page.content


def _generate_test_cert_pem() -> str:
    """Generate a self-signed X.509 certificate PEM string for SAML admin tests."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(tz=UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "idp.example.edu")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "idp.example.edu")]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


@pytest.mark.django_db
def test_login_provider_admin_warns_on_email_address_nameid_without_subject_attribute(
    admin_client: Client,
) -> None:
    """Saving SAML config with emailAddress NameID and empty subject_attribute emits a warning."""
    cert_pem = _generate_test_cert_pem()
    add_url = reverse("admin:identity_loginprovider_add")

    base_payload = {
        "name": "Campus SAML Email",
        "kind": "saml",
        "enabled": "on",
        "saml_config-TOTAL_FORMS": "1",
        "saml_config-INITIAL_FORMS": "0",
        "saml_config-MIN_NUM_FORMS": "0",
        "saml_config-MAX_NUM_FORMS": "1",
        "saml_config-0-idp_entity_id": "https://idp.example.edu/metadata",
        "saml_config-0-idp_sso_url": "https://idp.example.edu/sso",
        "saml_config-0-idp_x509_cert_pem": cert_pem,
        "saml_config-0-want_assertions_signed": "on",
        "saml_config-0-nameid_format": EMAIL_ADDRESS_NAMEID_FORMAT,
        "saml_config-0-subject_attribute": "",
        "saml_config-0-clock_skew_seconds": "120",
    }

    warn_res = admin_client.post(add_url, base_payload, follow=True)
    assert warn_res.status_code == 200
    assert (
        "Warning: using the emailAddress NameID format without a stable subject_attribute"
        in warn_res.content.decode()
    )

    safe_res = admin_client.post(
        add_url,
        {
            **base_payload,
            "name": "Campus SAML UID",
            "saml_config-0-subject_attribute": "uid",
        },
        follow=True,
    )
    assert safe_res.status_code == 200
    assert (
        "Warning: using the emailAddress NameID format without a stable subject_attribute"
        not in safe_res.content.decode()
    )


@pytest.mark.django_db
def test_lti_registration_admin_enable_backfills_ags_score_jobs(
    admin_client: Client, admin_user: User
) -> None:
    """Enabling a disabled LTIRegistration in admin back-fills AGS score jobs."""
    reg = LTIRegistration.objects.create(
        issuer="https://ags-admin.example.edu",
        client_id="ags-admin-client",
        auth_login_url="https://ags-admin.example.edu/auth",
        auth_token_url="https://ags-admin.example.edu/token",
        platform_jwks_url="https://ags-admin.example.edu/jwks",
        enabled=False,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-admin")
    ctx = LTIContext.objects.create(
        deployment=dep,
        context_id="ctx-admin",
        title="Admin Course",
        ags_lineitems_url="https://ags-admin.example.edu/lineitems",
    )
    org = create_organization(admin_user, slug="ags-admin-club", name="AGS Admin Club")
    event = create_event(
        admin_user,
        org,
        title="AGS Admin Event",
        starts_at=datetime.now(tz=UTC) + timedelta(days=1),
        ends_at=datetime.now(tz=UTC) + timedelta(days=1, hours=2),
    )
    event = publish_event(admin_user, event)
    ContextEvent.objects.create(context=ctx, event=event, created_by=admin_user)
    li = EventLineItem.objects.create(
        event=event,
        context=ctx,
        resource_link_id="rl-admin",
        lineitem_url="https://ags-admin.example.edu/lineitems/1",
        status=EventLineItem.Status.ACTIVE,
    )
    learner = User.objects.create_user(email="ags-admin-learner@example.edu")
    LTIIdentity.objects.create(registration=reg, subject="sub-admin-1", user=learner)
    Membership.objects.create(organization=org, user=learner, state=Membership.State.ACTIVE)
    LaunchGrant.objects.create(
        user=learner,
        session_key="sess-admin-1",
        registration=reg,
        deployment=dep,
        context=ctx,
        resource_link_id="rl-admin",
        issued_at=datetime.now(tz=UTC) - timedelta(hours=1),
        expires_at=datetime.now(tz=UTC) + timedelta(hours=2),
    )
    ev_reg = register_for_event(event, learner)
    check_in_registration(admin_user, ev_reg)
    assert not AgsScoreJob.objects.filter(line_item=li, user=learner).exists()

    res = admin_client.post(
        reverse("admin:lti_ltiregistration_change", args=[reg.pk]),
        {
            "issuer": reg.issuer,
            "client_id": reg.client_id,
            "auth_login_url": reg.auth_login_url,
            "auth_token_url": reg.auth_token_url,
            "platform_jwks_url": reg.platform_jwks_url,
            "enabled": "on",
        },
    )
    assert res.status_code == 302
    job = AgsScoreJob.objects.get(line_item=li, user=learner)
    assert job.status == AgsScoreJob.Status.QUEUED
    assert job.target_state == AgsScoreJob.TargetState.PRESENT

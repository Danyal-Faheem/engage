"""Tests for linking Moodle roster rows to LTI identities (LTI subject is the user id)."""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.models import Connector, Course, Enrollment, ExternalUser, SyncJob
from engage.connectors.services import SyncResult, link_external_users, note_launch, sync_course
from engage.identity.models import LoginProvider, ProviderAccount
from engage.lti.models import LTIContext, LTIDeployment, LTIIdentity, LTIRegistration
from engage.organizations.models import Membership
from moodle_support import TOKEN, FakeMoodle, make_adapter, student, teacher

ISSUER = "https://moodle.example.edu"


@pytest.fixture
def registration(db: None) -> LTIRegistration:
    """Create the Moodle LTI registration with one deployment."""
    reg = LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id="lti",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
    )
    LTIDeployment.objects.create(registration=reg, deployment_id="1")
    return reg


@pytest.fixture
def provider(db: None) -> LoginProvider:
    """Create the Moodle login provider."""
    return LoginProvider.objects.create(
        kind="moodle",
        name="Moodle",
        base_url=ISSUER,
        client_id="c",
        client_secret_env="TEST_MOODLE_SECRET",
    )


@pytest.fixture
def lti_only_connector(
    db: None, registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch
) -> Connector:
    """Create a Moodle connector with no login provider."""
    monkeypatch.setenv("TEST_MOODLE_WS_TOKEN", TOKEN)
    connector = Connector(
        kind=Connector.Kind.MOODLE,
        name="Moodle",
        registration=registration,
        base_url=ISSUER,
        client_secret_env="TEST_MOODLE_WS_TOKEN",
    )
    connector.full_clean()
    connector.save()
    return connector


def lti_user(registration: LTIRegistration, subject: str, email: str | None = None) -> User:
    """Create an LTI-only user with an identity."""
    user = User.objects.create_user(email=email, display_name=f"User {subject}")
    LTIIdentity.objects.create(registration=registration, subject=subject, user=user)
    return user


def run_course_sync(
    connector: Connector, course: Course, site: FakeMoodle, mp: pytest.MonkeyPatch
) -> SyncResult:
    """Sync one course against the fake site."""
    adapter = make_adapter(connector, site)
    mp.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    return sync_course(job)


@pytest.mark.django_db
def test_lti_only_users_become_course_space_members_after_sync(
    lti_only_connector: Connector,
    registration: LTIRegistration,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no login provider, launched users are linked by LTI subject and join the space."""
    site = FakeMoodle()
    site.rosters["2"] = [teacher(3), student(4), student(5)]
    learner = lti_user(registration, "4")
    staff = lti_user(registration, "3")
    course = Course.objects.create(connector=lti_only_connector, external_id="2", tracked=True)

    result = run_course_sync(lti_only_connector, course, site, monkeypatch)
    assert result.status == "succeeded", result
    assert ExternalUser.objects.get(external_user_id="4").user == learner
    assert ExternalUser.objects.get(external_user_id="5").user is None
    course.refresh_from_db()
    assert course.space is not None
    roles = dict(
        Membership.objects.filter(organization=course.space).values_list("user_id", "role")
    )
    assert roles == {learner.pk: Membership.Role.MEMBER, staff.pk: Membership.Role.OFFICER}


@pytest.mark.django_db
def test_provider_account_takes_precedence_over_lti_identity(
    registration: LTIRegistration, provider: LoginProvider
) -> None:
    """When both exist, the ProviderAccount user is the link."""
    connector = Connector.objects.create(
        kind=Connector.Kind.MOODLE,
        name="Moodle",
        login_provider=provider,
        registration=registration,
        base_url=ISSUER,
        client_secret_env="TEST_MOODLE_WS_TOKEN",
    )
    legacy = lti_user(registration, "4")
    oauth_user = User.objects.create_user(email="o@example.edu", display_name="O")
    ProviderAccount.objects.create(
        provider=provider, external_user_id="4", user=oauth_user, username="o"
    )
    ExternalUser.objects.create(connector=connector, external_user_id="4")
    link_external_users(connector, ["4"], lti_subject_is_user_id=True)
    assert ExternalUser.objects.get().user == oauth_user
    assert ExternalUser.objects.get().user != legacy
    # Re-running never flips it back to the identity's user.
    link_external_users(connector, ["4"], lti_subject_is_user_id=True)
    assert ExternalUser.objects.get().user == oauth_user


@pytest.mark.django_db
def test_link_follows_the_identity_after_adoption(
    lti_only_connector: Connector, registration: LTIRegistration
) -> None:
    """A row linked through the identity follows it when the identity moves to another user."""
    legacy = lti_user(registration, "4")
    ExternalUser.objects.create(connector=lti_only_connector, external_user_id="4")
    link_external_users(lti_only_connector, ["4"], lti_subject_is_user_id=True)
    assert ExternalUser.objects.get().user == legacy
    adopter = User.objects.create_user(email="a@example.edu", display_name="A")
    LTIIdentity.objects.filter(registration=registration, subject="4").update(user=adopter)
    link_external_users(lti_only_connector, ["4"], lti_subject_is_user_id=True)
    assert ExternalUser.objects.get().user == adopter


@pytest.mark.django_db
def test_no_link_without_the_capability_or_by_email_or_username(
    lti_only_connector: Connector, registration: LTIRegistration
) -> None:
    """Linking needs the capability and the exact subject; email and username never link."""
    victim = User.objects.create_user(email="alice@example.edu", display_name="Alice")
    lti_user(registration, "99", email=None)
    ExternalUser.objects.create(
        connector=lti_only_connector, external_user_id="4", username="alice@example.edu"
    )
    assert link_external_users(lti_only_connector, ["4"], lti_subject_is_user_id=True) == 0
    assert ExternalUser.objects.get().user is None
    ExternalUser.objects.create(connector=lti_only_connector, external_user_id="99")
    assert link_external_users(lti_only_connector, ["99"], lti_subject_is_user_id=False) == 0
    assert victim.pk is not None


@pytest.mark.django_db
def test_identity_of_another_registration_never_links(
    lti_only_connector: Connector, registration: LTIRegistration
) -> None:
    """Only identities of the connector's own registration count."""
    other = LTIRegistration.objects.create(
        issuer="https://other.example.edu",
        client_id="x",
        auth_login_url="https://other.example.edu/a",
        auth_token_url="https://other.example.edu/t",
        platform_jwks_url="https://other.example.edu/j",
    )
    lti_user(other, "4")
    ExternalUser.objects.create(connector=lti_only_connector, external_user_id="4")
    assert link_external_users(lti_only_connector, ["4"], lti_subject_is_user_id=True) == 0


@pytest.mark.django_db
def test_connector_clean_requires_provider_unless_lti_linking_applies(
    registration: LTIRegistration,
) -> None:
    """Only an LTI_SUBJECT_IS_USER_ID LMS may omit the provider, and needs a registration."""
    moodle_no_registration = Connector(
        kind=Connector.Kind.MOODLE, name="m", base_url=ISSUER, client_secret_env="X_TOKEN"
    )
    with pytest.raises(ValidationError) as excinfo:
        moodle_no_registration.full_clean()
    assert "registration" in excinfo.value.message_dict
    edx = Connector(
        kind=Connector.Kind.OPENEDX,
        name="e",
        base_url="https://lms.example.edu",
        registration=registration,
        client_secret_env="X_TOKEN",
    )
    with pytest.raises(ValidationError) as excinfo:
        edx.full_clean()
    assert "login_provider" in excinfo.value.message_dict
    ok = Connector(
        kind=Connector.Kind.MOODLE,
        name="m",
        base_url=ISSUER,
        registration=registration,
        client_secret_env="X_TOKEN",
    )
    ok.full_clean()


@pytest.mark.django_db
def test_connector_clean_refuses_a_registration_from_another_site(
    registration: LTIRegistration,
) -> None:
    """Site A's registration must not carry LTI identities for site B's roster (review 7)."""
    other = Connector(
        kind=Connector.Kind.MOODLE,
        name="m",
        base_url="https://staging.example.edu",
        registration=registration,
        client_secret_env="X_TOKEN",
    )
    with pytest.raises(ValidationError) as excinfo:
        other.full_clean()
    assert "registration" in excinfo.value.message_dict
    lookalike = Connector(
        kind=Connector.Kind.MOODLE,
        name="m",
        base_url=ISSUER.replace("https://", "https://x."),
        registration=registration,
        client_secret_env="X_TOKEN",
    )
    with pytest.raises(ValidationError):
        lookalike.full_clean()


@pytest.mark.django_db
def test_connector_clean_rejects_subdirectory_mismatch() -> None:
    """Two Moodle installs under different path prefixes on one host must not be linked."""
    reg = LTIRegistration.objects.create(
        issuer="https://moodle.example.edu/dept-a",
        client_id="lti-dept-a",
        auth_login_url="https://moodle.example.edu/dept-a/mod/lti/auth.php",
        auth_token_url="https://moodle.example.edu/dept-a/mod/lti/token.php",
        platform_jwks_url="https://moodle.example.edu/dept-a/mod/lti/certs.php",
    )
    mismatch = Connector(
        kind=Connector.Kind.MOODLE,
        name="Dept B",
        base_url="https://moodle.example.edu/dept-b",
        registration=reg,
        client_secret_env="X_TOKEN",
    )
    with pytest.raises(ValidationError) as excinfo:
        mismatch.full_clean()
    assert "registration" in excinfo.value.message_dict
    assert "must match the connector base URL" in excinfo.value.message_dict["registration"][0]

    matching = Connector(
        kind=Connector.Kind.MOODLE,
        name="Dept A",
        base_url="https://moodle.example.edu/dept-a/",
        registration=reg,
        client_secret_env="X_TOKEN",
    )
    matching.full_clean()


@pytest.mark.django_db
def test_moodle_connector_requires_https_outside_debug(
    registration: LTIRegistration, settings: Any
) -> None:
    """A plain-http Moodle URL would send the permanent token in clear (review 13)."""
    settings.DEBUG = False
    plain = Connector(
        kind=Connector.Kind.MOODLE,
        name="m",
        base_url=ISSUER.replace("https://", "http://"),
        registration=registration,
        client_secret_env="X_TOKEN",
    )
    with pytest.raises(ValidationError) as excinfo:
        plain.clean()
    assert "base_url" in excinfo.value.message_dict
    settings.DEBUG = True
    with pytest.raises(ValidationError) as excinfo:
        plain.clean()  # still refused: the registration issuer is https, so origins differ
    assert "registration" in excinfo.value.message_dict


@pytest.mark.django_db
def test_launch_of_an_unmirrored_lti_user_queues_a_sync(
    lti_only_connector: Connector, registration: LTIRegistration
) -> None:
    """A launching LTI-linked user who is not mirrored yet triggers a launch sync."""
    deployment = registration.deployments.get()
    context = LTIContext.objects.create(deployment=deployment, context_id="2", title="C")
    user = lti_user(registration, "4")
    course = Course.objects.create(
        connector=lti_only_connector,
        external_id="2",
        tracked=True,
        lti_context=context,
        synced_at=timezone.now(),
    )
    SyncJob.objects.create(
        connector=lti_only_connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.SUCCEEDED,
        finished_at=timezone.now() - datetime.timedelta(hours=1),
    )
    note_launch(context, user=user)
    assert SyncJob.objects.filter(
        course=course, reason=SyncJob.Reason.LAUNCH, status=SyncJob.Status.QUEUED
    ).exists()
    assert not Enrollment.objects.exists()

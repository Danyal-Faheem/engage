"""Tests for imported accounts that nobody has signed in to yet: no course spaces, no messages."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.models import Connector, Course, Enrollment, ExternalUser, SyncJob
from engage.connectors.services import link_external_users, sync_course
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import resolve_provider_user
from engage.jobs.models import Job
from engage.lti.models import LTIDeployment, LTIIdentity, LTIRegistration
from engage.notifications.models import (
    Notification,
    NotificationKind,
    OutboundEmail,
    PushSubscription,
)
from engage.notifications.services import notify_many, set_channel_preference
from engage.organizations.models import Membership, Organization, Term
from engage.organizations.services import (
    create_membership_for_staff,
    create_organization,
    end_expired_officer_terms,
    ensure_can_erase_account,
    leave_membership,
    needs_primary_contact,
    open_renewal_window_if_due,
)
from moodle_support import TOKEN, FakeMoodle, make_adapter, student, teacher

ISSUER = "https://moodle.example.edu"

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff() -> User:
    return User.objects.create_user(
        email="staff@example.edu", display_name="Campus Staff", is_staff=True
    )


@pytest.fixture
def registration() -> LTIRegistration:
    registration = LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id="lti",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
    )
    LTIDeployment.objects.create(registration=registration, deployment_id="1")
    return registration


@pytest.fixture
def provider() -> LoginProvider:
    return LoginProvider.objects.create(
        kind="moodle",
        name="Moodle",
        base_url=ISSUER,
        client_id="c",
        client_secret_env="TEST_MOODLE_SECRET",
    )


def _connector(registration: LTIRegistration, provider: LoginProvider | None) -> Connector:
    return Connector.objects.create(
        kind=Connector.Kind.MOODLE,
        name="Moodle",
        registration=registration,
        login_provider=provider,
        base_url=ISSUER,
        client_secret_env="TEST_MOODLE_WS_TOKEN",
    )


def _unclaimed(name: str = "KHAN S") -> User:
    return User.objects.create_user(display_name=name, unclaimed_since=timezone.now())


def _claim(user: User) -> None:
    User.objects.filter(pk=user.pk).update(unclaimed_since=None)


def test_a_sync_leaves_an_unclaimed_account_out_until_its_first_sign_in(
    registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_MOODLE_WS_TOKEN", TOKEN)
    connector = _connector(registration, None)
    site = FakeMoodle()
    site.rosters["2"] = [teacher(3), student(4)]
    imported = _unclaimed()
    LTIIdentity.objects.create(registration=registration, subject="4", user=imported)
    course = Course.objects.create(connector=connector, external_id="2", tracked=True)
    adapter = make_adapter(connector, site)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    def sync() -> None:
        job = SyncJob.objects.create(
            connector=connector,
            course=course,
            reason=SyncJob.Reason.MANUAL,
            status=SyncJob.Status.RUNNING,
            claimed_at=timezone.now(),
        )
        assert sync_course(job).status == "succeeded"

    sync()
    assert ExternalUser.objects.get(external_user_id="4").user is None
    assert not Membership.objects.filter(user=imported).exists()

    _claim(imported)
    sync()
    assert ExternalUser.objects.get(external_user_id="4").user == imported
    assert Membership.objects.get(user=imported).origin == Membership.Origin.SYNC


def test_an_unclaimed_provider_account_does_not_block_an_lti_account_in_use(
    registration: LTIRegistration, provider: LoginProvider
) -> None:
    connector = _connector(registration, provider)
    learner = User.objects.create_user(display_name="Learner")
    LTIIdentity.objects.create(registration=registration, subject="4", user=learner)
    imported = _unclaimed()
    ProviderAccount.objects.create(provider=provider, external_user_id="4", user=imported)
    row = ExternalUser.objects.create(connector=connector, external_user_id="4")

    assert link_external_users(connector, ["4"], lti_subject_is_user_id=True) == 1
    row.refresh_from_db()
    assert row.user == learner

    # Once the provider account is in use, a new row goes to it, as for any other account.
    _claim(imported)
    ExternalUser.objects.filter(pk=row.pk).update(user=None)
    link_external_users(connector, ["4"], lti_subject_is_user_id=True)
    row.refresh_from_db()
    assert row.user == imported


@pytest.mark.django_db(transaction=True)
def test_course_spaces_appear_at_the_first_sign_in(
    registration: LTIRegistration, provider: LoginProvider
) -> None:
    connector = _connector(registration, provider)
    course = Course.objects.create(
        connector=connector,
        external_id="2",
        title="Biology",
        tracked=True,
        synced_at=timezone.now(),
    )
    row = ExternalUser.objects.create(connector=connector, external_user_id="4")
    Enrollment.objects.create(course=course, external_user=row, is_active=True)
    imported = _unclaimed()
    ProviderAccount.objects.create(provider=provider, external_user_id="4", user=imported)

    user = resolve_provider_user(
        provider, Profile(external_user_id="4", username="s", email=None, name="Sara")
    )

    assert user == imported
    course.refresh_from_db()
    membership = Membership.objects.get(user=imported)
    assert (membership.organization_id, membership.state) == (
        course.space_id,
        Membership.State.ACTIVE,
    )


def test_no_channel_reaches_an_unclaimed_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("engage.notifications.services.push_enabled", lambda: True)
    imported = _unclaimed()
    member = User.objects.create_user(email="member@example.edu", display_name="Member")
    for user in (imported, member):
        PushSubscription.objects.create(
            user=user,
            endpoint=f"https://push.example.net/{user.pk}",
            p256dh="k",
            auth="a",
        )
        set_channel_preference(user, NotificationKind.NEW_EVENT, in_app=True, email=True, push=True)

    notify_many(
        [imported, member], NotificationKind.NEW_EVENT, title="New event", body="Body", url="/"
    )

    assert set(Notification.objects.values_list("user_id", flat=True)) == {member.pk}
    assert set(OutboundEmail.objects.values_list("user_id", flat=True)) == {member.pk}
    assert [job.payload["user_id"] for job in Job.objects.all()] == [str(member.pk)]


def _club(staff: User, name: str, *officers: User) -> Organization:
    club = create_organization(staff, slug=name.lower(), name=name)
    Organization.objects.filter(pk=club.pk).update(created_at=timezone.now() - timedelta(days=60))
    for officer in officers:
        create_membership_for_staff(staff, club, officer, role=Membership.Role.OFFICER)
    return club


def test_the_last_officer_who_signs_in_cannot_leave_the_club_to_unclaimed_ones(
    staff: User, settings: Any
) -> None:
    settings.ENGAGE_OFFICER_APPOINTMENTS = "primary_contact"
    officer = User.objects.create_user(email="officer@example.edu", display_name="Officer")
    imported = _unclaimed()
    club = _club(staff, "Chess", officer, imported)
    membership = Membership.objects.get(organization=club, user=officer)

    with pytest.raises(ValidationError, match="last active officer"):
        leave_membership(officer, membership)
    with pytest.raises(ValidationError, match="only officer of Chess"):
        ensure_can_erase_account(officer)
    assert needs_primary_contact(club)

    _claim(imported)
    ensure_can_erase_account(officer)
    leave_membership(officer, membership)


def test_staff_hear_about_clubs_that_only_unclaimed_officers_run(staff: User) -> None:
    today = timezone.localdate()
    term = Term.objects.create(
        name="Autumn", starts_on=today - timedelta(days=10), ends_on=today + timedelta(days=80)
    )
    officer = User.objects.create_user(email="officer@example.edu", display_name="Officer")
    _club(staff, "Chess", officer)
    _club(staff, "Art", _unclaimed())
    _club(staff, "Film", _unclaimed("LEE J"))

    assert open_renewal_window_if_due() == term

    notice = Notification.objects.get(user=staff)
    assert notice.kind == NotificationKind.CLUB_RENEWAL
    assert "Autumn: Art, Film." in notice.body
    assert "Chess" not in notice.body
    assert Notification.objects.filter(kind=NotificationKind.CLUB_RENEWAL).count() == 2


def test_staff_hear_when_a_term_end_leaves_only_unclaimed_officers(staff: User) -> None:
    officer = User.objects.create_user(email="officer@example.edu", display_name="Officer")
    club = _club(staff, "Chess", officer, _unclaimed())
    Membership.objects.filter(organization=club, user=officer).update(
        ends_on=timezone.localdate() - timedelta(days=1)
    )

    assert end_expired_officer_terms() == 1

    notice = Notification.objects.get(user=staff)
    assert notice.title == "Clubs with no officers"
    assert "Chess" in notice.body

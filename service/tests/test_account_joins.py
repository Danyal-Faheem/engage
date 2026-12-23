"""Tests for joining a launch-only account to the account that signed in, when both have history."""

from __future__ import annotations

import importlib
import io
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from django.apps import apps as global_apps
from django.core.management import call_command
from django.db import connection, transaction
from django.db.models import QuerySet
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from engage.accounts.models import ErasureRequest, User
from engage.accounts.privacy import (
    erase_own_account,
    erase_user,
    export_user_data,
    purge_joined_accounts,
)
from engage.audit.models import AuditEvent
from engage.audit.services import record
from engage.connectors.models import Connector, Course, ExternalUser, SyncJob
from engage.connectors.services import sync_course
from engage.events.models import Attendance, Event, EventInterest, RecordSource, Registration
from engage.events.services import cancel_registration, void_attendance
from engage.feedback.models import EventFeedback
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider
from engage.identity.services import (
    IdentityConflictError,
    _join_accounts,
    attach_lti_identity,
    resolve_provider_user,
)
from engage.imports.models import ImportedSeat
from engage.lti.models import LTIDeployment, LTIIdentity, LTIRegistration, PendingLaunch
from engage.notifications.models import NotificationKind, NotificationPreference
from engage.notifications.services import set_channel_preference
from engage.organizations.models import (
    STILL_IMPORTED,
    Announcement,
    ApplicationFounder,
    Follow,
    Membership,
    OfficerTermRecord,
    Organization,
    OrganizationApplication,
)
from engage.organizations.services import (
    _merge_club_memberships,
    _merge_space_memberships,
    appoint_officer,
    build_involvement_record,
    decline_membership,
    leave_membership,
    remove_member,
    request_membership,
)
from engage.reports.services import _campus_day_counts
from moodle_support import TOKEN, FakeMoodle, make_adapter, student, teacher

ISSUER = "https://moodle.example.edu"
SUBJECT = "4"
OLD_ACCOUNT = "adopted_from_user_id"

State = Membership.State
Origin = Membership.Origin
Role = Membership.Role

pytestmark = pytest.mark.django_db
needs_row_locks = pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks")


@dataclass
class Campus:
    """A Moodle course, its sign-in provider and its LTI registration."""

    registration: LTIRegistration
    provider: LoginProvider
    connector: Connector
    course: Course
    site: FakeMoodle
    staff: User

    def launch(self, subject: str = SUBJECT) -> PendingLaunch:
        return PendingLaunch.objects.create(
            token_hash=uuid.uuid4().hex,
            correlation_hash=uuid.uuid4().hex,
            registration=self.registration,
            deployment=self.registration.deployments.get(),
            subject=subject,
            resource_link_id="link",
            expires_at=timezone.now() + timedelta(minutes=5),
        )

    def launch_only_account(self, subject: str = SUBJECT, **fields: Any) -> User:
        user = User.objects.create_user(display_name="Launched", **fields)
        LTIIdentity.objects.create(registration=self.registration, subject=subject, user=user)
        return user

    def sign_in(self, subject: str = SUBJECT) -> User:
        return resolve_provider_user(
            self.provider,
            Profile(
                external_user_id=subject,
                username=f"user{subject}",
                email=f"user{subject}@example.edu",
                name=f"User {subject}",
            ),
        )

    def sync(self) -> None:
        job = SyncJob.objects.create(
            connector=self.connector,
            course=self.course,
            reason=SyncJob.Reason.MANUAL,
            status=SyncJob.Status.RUNNING,
            claimed_at=timezone.now(),
        )
        result = sync_course(job)
        assert result.status == "succeeded", result
        self.course.refresh_from_db()

    def space(self) -> Organization:
        self.course.refresh_from_db()
        assert self.course.space is not None
        return self.course.space


@pytest.fixture
def campus(monkeypatch: pytest.MonkeyPatch) -> Campus:
    monkeypatch.setenv("TEST_MOODLE_WS_TOKEN", TOKEN)
    registration = LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id="lti",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
    )
    LTIDeployment.objects.create(registration=registration, deployment_id="1")
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Moodle",
        base_url=ISSUER,
        client_id="c",
        client_secret_env="TEST_MOODLE_SECRET",
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.MOODLE,
        name="Moodle",
        registration=registration,
        login_provider=provider,
        base_url=ISSUER,
        client_secret_env="TEST_MOODLE_WS_TOKEN",
    )
    site = FakeMoodle()
    site.rosters["2"] = [teacher(3), student(4)]
    monkeypatch.setattr(
        "engage.connectors.services.get_adapter", lambda conn: make_adapter(connector, site)
    )
    return Campus(
        registration=registration,
        provider=provider,
        connector=connector,
        course=Course.objects.create(connector=connector, external_id="2", tracked=True),
        site=site,
        staff=User.objects.create_user(email="staff@example.edu", is_staff=True),
    )


def _club(name: str = "Chess", **fields: Any) -> Organization:
    return Organization.objects.create(slug=name.lower(), name=name, **fields)


def _member(user: User, club: Organization, origin: str = Origin.MANUAL, **fields: Any) -> Any:
    values: dict[str, Any] = {"state": State.ACTIVE, "decision_at": timezone.now()}
    return Membership.objects.create(
        user=user, organization=club, origin=origin, **{**values, **fields}
    )


def _past_event(club: Organization, source: str = RecordSource.IMPORTED) -> Event:
    now = timezone.now()
    return Event.objects.create(
        organization=club,
        title="Film night",
        creator=User.objects.get(is_staff=True),
        status=Event.Status.PUBLISHED,
        starts_at=now - timedelta(days=9, hours=2),
        ends_at=now - timedelta(days=9),
        source=source,
    )


# --- What two rows become -------------------------------------------------------------------------


def _row(description: str) -> Membership:
    """Read ``"imported active officer"`` as an unsaved membership.

    A file gives a join date before the row was made. Somebody who ``rejoined`` has a later one,
    and somebody who has ``withdrawn`` a request has none.
    """
    origin, state, *rest = description.split()
    made = timezone.now() - timedelta(days=30)
    joined = made + timedelta(days=9 if "rejoined" in rest else -700)
    return Membership(
        origin=origin,
        state=state,
        role=Role.OFFICER if "officer" in rest else Role.MEMBER,
        removed_by_id=uuid.uuid4() if "by-officer" in rest else None,
        created_at=made,
        decision_at=None if state == "pending" or "withdrawn" in rest else joined,
    )


@pytest.mark.parametrize(
    ("own", "other", "expected"),
    [
        # A file never removes anyone, so a person did, whichever row says so.
        ("manual active", "imported removed", ("other", "removed", None)),
        ("imported removed", "manual active", ("own", "removed", None)),
        ("imported active officer", "manual removed", ("other", "removed", None)),
        # Someone left or was turned down, and a file still lists them as a member.
        ("manual left", "imported active", ("own", "left", None)),
        ("imported active", "manual declined", ("other", "declined", None)),
        # Staff approved the imported officer, so the club has them.
        ("manual left", "imported active officer", ("other", "active", "other")),
        # An imported "left" says nothing about today.
        ("manual active", "imported left", ("own", "active", None)),
        ("imported left", "manual active", ("other", "active", None)),
        ("imported left", "imported active", ("other", "active", None)),
        # Both are members. A seat on either row is kept, and the own one wins.
        ("imported active", "imported active", ("own", "active", None)),
        ("manual active", "imported active officer", ("own", "active", "other")),
        ("imported active officer", "imported active officer", ("own", "active", "own")),
        # The one from a file is history, so the real one stays, with the seat of either.
        ("imported active", "manual active", ("other", "active", None)),
        ("manual active", "imported active", ("own", "active", None)),
        ("imported active officer", "manual active", ("other", "active", "own")),
        ("imported active", "manual active officer", ("other", "active", "other")),
        ("imported active", "imported active rejoined", ("other", "active", None)),
        ("imported active rejoined", "imported active", ("own", "active", None)),
        ("imported active rejoined", "manual active", ("own", "active", None)),
        # A past member who joined again in Engage is in the club, whatever the other one did.
        ("imported active rejoined", "manual left", ("own", "active", None)),
        ("manual left", "imported active rejoined", ("other", "active", None)),
        ("manual declined", "imported active rejoined", ("other", "active", None)),
        ("imported active rejoined", "manual declined", ("own", "active", None)),
        # Somebody who only took a request back never left the club.
        ("manual left withdrawn", "imported active", ("other", "active", None)),
        ("imported active", "manual left withdrawn", ("own", "active", None)),
        # Neither is a member now. The row stays without which the most would be lost.
        ("imported left", "manual pending", ("other", "pending", None)),
        ("manual declined", "imported pending", ("other", "pending", None)),
        ("imported left", "manual left", ("other", "left", None)),
        ("manual left", "imported left", ("own", "left", None)),
        ("manual declined", "imported left", ("other", "left", None)),
        ("manual left withdrawn", "imported left", ("other", "left", None)),
        ("imported left", "imported left", ("own", "left", None)),
        # No import explains it, so they may be two people.
        ("manual active", "manual active", None),
        ("manual left", "manual removed", None),
    ],
)
def test_what_two_club_memberships_become(own: str, other: str, expected: Any) -> None:
    rows = {"own": _row(own), "other": _row(other), None: None}
    result = _merge_club_memberships(rows["own"], rows["other"], left_by_choice=set())
    if expected is None:
        assert result is None
        return
    assert result is not None
    source, state, seat = expected
    assert result.source is rows[source]
    assert (result.state, result.seat) == (state, rows[seat])


@pytest.mark.parametrize(
    ("own", "other", "left", "expected"),
    [
        # An imported row says "imported" for good, also after its person left or asked again.
        ("imported left", "imported active", "own", ("own", "left", None)),
        ("imported active", "imported left", "other", ("other", "left", None)),
        ("imported active", "imported declined", "other", ("other", "declined", None)),
        ("imported declined", "imported active", "", ("own", "declined", None)),
        # The person left, and joined again later.
        ("imported active rejoined", "imported left", "own", ("own", "active", None)),
        ("imported left", "imported active rejoined", "own other", ("other", "active", None)),
        ("imported left", "manual active", "own", ("other", "active", None)),
        # A removal is stronger than a request that was turned down.
        ("imported declined", "imported removed", "", ("other", "removed", None)),
        # Staff approved the seat, so the club has them.
        ("imported left", "imported active officer", "own", ("other", "active", "other")),
    ],
)
def test_what_a_person_did_after_the_import_decides_in_a_club(
    own: str, other: str, left: str, expected: Any
) -> None:
    rows = {"own": _row(own), "other": _row(other), None: None}
    result = _merge_club_memberships(
        rows["own"], rows["other"], left_by_choice={rows[name].pk for name in left.split()}
    )
    assert result is not None
    source, state, seat = expected
    assert result.source is rows[source]
    assert (result.state, result.seat) == (state, rows[seat])


@pytest.mark.parametrize(
    ("own", "other", "left", "expected"),
    [
        # 1. Nobody has decided about one of the rows yet, or somebody said no.
        ("manual pending", "sync active", "", None),
        ("sync active", "manual declined", "", None),
        # 2. A person removed the member. A sync writes the same state, and that is no decision.
        ("sync active", "manual removed", "", ("other", "removed", None)),
        ("sync active", "sync removed by-officer", "", ("other", "removed", None)),
        ("manual removed", "manual active officer", "", ("own", "removed", None)),
        ("sync active", "sync removed", "", ("own", "active", None)),
        # A restored row still names who removed it.
        ("sync active by-officer", "sync removed", "", ("own", "active", None)),
        # 3. The person left, also when a sync has turned that into a removal.
        ("sync active", "sync left", "", ("other", "left", None)),
        ("sync active", "sync removed", "other", ("other", "left", None)),
        ("sync removed", "manual active officer", "own", ("own", "left", None)),
        # 4. Staff decided that this person is in the space, with this role.
        ("sync active officer", "manual active", "", ("other", "active", None)),
        ("sync active", "manual active officer", "", ("other", "active", "other")),
        # 5. The roster decides, and the launch-only account's role is not taken over.
        ("sync active officer", "sync active", "", ("own", "active", "own")),
        ("sync active", "sync active officer", "", ("own", "active", None)),
        ("sync removed", "sync active officer", "", ("other", "active", None)),
        # 6. Neither is on the roster. The next sync may bring the member back.
        ("sync removed", "sync removed", "", ("own", "removed", None)),
    ],
)
def test_what_two_course_space_memberships_become(
    own: str, other: str, left: str, expected: Any
) -> None:
    rows = {"own": _row(own), "other": _row(other), None: None}
    result = _merge_space_memberships(
        rows["own"], rows["other"], left_by_choice={rows[left].pk} if left else set()
    )
    if expected is None:
        assert result is None
        return
    assert result is not None
    source, state, seat = expected
    assert result.source is rows[source]
    assert (result.state, result.seat) == (state, rows[seat])


# --- Clubs and imported events --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("own", "other", "joins"),
    [
        (Origin.MANUAL, Origin.IMPORTED, True),
        (Origin.IMPORTED, Origin.MANUAL, True),
        (Origin.IMPORTED, Origin.IMPORTED, True),
        (Origin.MANUAL, Origin.MANUAL, False),
    ],
)
def test_accounts_that_share_a_club_join_only_when_an_import_explains_it(
    campus: Campus, own: str, other: str, joins: bool
) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club, second = _club(), _club("Film")
    kept = _member(user, club, own)
    lost = _member(launched, club, other)
    _member(launched, second)

    if not joins:
        with pytest.raises(IdentityConflictError, match="Conflicting organization memberships"):
            attach_lti_identity(campus.launch(), user)
        launched.refresh_from_db()
        assert launched.is_active
        assert Membership.objects.filter(user=launched).count() == 2
        assert LTIIdentity.objects.get().user == launched
        return

    attach_lti_identity(campus.launch(), user)

    assert set(Membership.objects.values_list("user_id", "organization_id")) == {
        (user.pk, club.pk),
        (user.pk, second.pk),
    }
    assert Membership.objects.get(organization=club).pk == kept.pk
    launched.refresh_from_db()
    assert not launched.is_active
    event = AuditEvent.objects.get(action="membership.merged")
    assert event.organization_id == club.pk
    assert event.changes["membership_id"] == str(kept.pk)
    assert event.changes["merged_membership_id"] == str(lost.pk)
    assert user.display_name not in str(event.changes)


def test_an_imported_person_who_signs_in_and_then_launches_keeps_one_account(
    campus: Campus,
) -> None:
    """The way an import made this common: imported by LMS id, then signed in, joined, launched."""
    club = _club()
    imported = campus.launch_only_account(unclaimed_since=timezone.now())
    _member(imported, club, Origin.IMPORTED)
    event = _past_event(club)
    attendance = Attendance.objects.create(
        registration=Registration.objects.create(event=event, user=imported),
        source=RecordSource.IMPORTED,
        checked_in_at=event.starts_at,
    )
    user = campus.sign_in()
    _member(user, club)

    assert attach_lti_identity(campus.launch(), user) == user
    assert attach_lti_identity(campus.launch(), user) == user

    assert Membership.objects.get().user == user
    attendance.refresh_from_db()
    assert attendance.registration.user == user
    imported.refresh_from_db()
    assert (imported.is_active, imported.unclaimed_since) == (False, None)


@pytest.mark.parametrize(
    ("then", "state"), [("", State.LEFT), ("joins", State.ACTIVE), ("is declined", State.DECLINED)]
)
def test_a_member_who_left_an_imported_club_is_not_put_back_by_a_join(
    campus: Campus, then: str, state: str
) -> None:
    """Both accounts are in the file. The row says "imported" whatever its person does later."""
    launched = campus.launch_only_account()
    user = campus.sign_in()
    policy = Organization.MembershipPolicy
    club = _club(membership_policy=policy.APPROVAL if then == "is declined" else policy.OPEN)
    kept = _member(user, club, Origin.IMPORTED)
    _member(launched, club, Origin.IMPORTED)
    leave_membership(user, kept)
    if then:
        request_membership(club, user)
    if then == "is declined":
        decline_membership(User.objects.get(is_staff=True), kept)

    attach_lti_identity(campus.launch(), user)

    kept.refresh_from_db()
    assert (kept.state, kept.origin) == (state, Origin.IMPORTED)
    assert Membership.objects.count() == 1


@pytest.mark.parametrize("rejoined", ["own", "other"])
def test_someone_who_joined_again_in_engage_is_still_no_history_after_a_join(
    campus: Campus, rejoined: str
) -> None:
    """The dates travel with the origin, whichever of the two accounts goes."""
    launched = campus.launch_only_account()
    rows = {"own": campus.sign_in(), "other": launched}
    club = _club()
    old = timezone.now() - timedelta(days=700)
    for account in rows.values():
        _member(account, club, Origin.IMPORTED, state=State.LEFT, decision_at=old)
    assert build_involvement_record(rows[rejoined])["imported"]
    request_membership(club, rows[rejoined])

    user = attach_lti_identity(campus.launch(), rows["own"])

    assert Membership.objects.get().is_active
    record = build_involvement_record(user)
    assert record["imported"] == []
    assert [entry["joined_on"] for term in record["terms"] for entry in term["clubs"]] == [
        timezone.localdate()
    ]
    now = timezone.now()
    day = _campus_day_counts(now - timedelta(hours=1), now + timedelta(hours=1))
    assert day["new_members"] == 1


@pytest.mark.parametrize("real", ["own", "other"])
@pytest.mark.parametrize("rejoined", [False, True])
def test_a_real_membership_does_not_become_history_in_a_join(
    campus: Campus, real: str, rejoined: bool
) -> None:
    """The person is in the club in Engage with one account, and a file lists the other one."""
    launched = campus.launch_only_account()
    rows = {"own": campus.sign_in(), "other": launched}
    club = _club()
    old = timezone.now() - timedelta(days=700)
    for name, account in rows.items():
        if name != real:
            _member(account, club, Origin.IMPORTED, decision_at=old)
        elif rejoined:
            _member(account, club, Origin.IMPORTED, state=State.LEFT, decision_at=old)
    request_membership(club, rows[real])

    user = attach_lti_identity(campus.launch(), rows["own"])

    record = build_involvement_record(user)
    assert record["imported"] == []
    assert [entry["joined_on"] for term in record["terms"] for entry in term["clubs"]] == [
        timezone.localdate()
    ]


@pytest.mark.parametrize("rejoined", ["own", "other"])
def test_an_earlier_leave_does_not_end_a_membership_that_was_renewed(
    campus: Campus, rejoined: str
) -> None:
    """A file has a past membership, and the person joined again with that account."""
    launched = campus.launch_only_account()
    rows = {"own": campus.sign_in(), "other": launched}
    left = rows["other" if rejoined == "own" else "own"]
    club = _club()
    old = timezone.now() - timedelta(days=700)
    _member(rows[rejoined], club, Origin.IMPORTED, state=State.LEFT, decision_at=old)
    leave_membership(left, request_membership(club, left))
    request_membership(club, rows[rejoined])

    user = attach_lti_identity(campus.launch(), rows["own"])

    kept = Membership.objects.get()
    assert (kept.user, kept.state) == (user, State.ACTIVE)


@pytest.mark.parametrize(
    ("description", "is_history"),
    [
        ("imported active", True),
        ("imported left", True),
        ("imported active rejoined", False),
        ("imported pending", False),
        ("manual active", False),
    ],
)
def test_a_row_and_the_database_agree_on_what_is_still_history(
    description: str, is_history: bool
) -> None:
    row = _row(description)
    row.user, row.organization = User.objects.create_user(display_name="Member"), _club()
    row.save()
    # The database sets the day a row is made.
    Membership.objects.update(created_at=timezone.now() - timedelta(days=30))
    row.refresh_from_db()

    assert row.is_imported_history is is_history
    assert Membership.objects.filter(STILL_IMPORTED).exists() is is_history


@pytest.mark.parametrize("imported", ["own", "other"])
def test_an_imported_membership_is_still_history_after_a_join(
    campus: Campus, imported: str
) -> None:
    """The other account has only a past membership from a file."""
    launched = campus.launch_only_account()
    rows = {"own": campus.sign_in(), "other": launched}
    club = _club()
    old = timezone.now() - timedelta(days=700)
    for name, account in rows.items():
        state = State.ACTIVE if name == imported else State.LEFT
        _member(account, club, Origin.IMPORTED, state=state, decision_at=old)

    user = attach_lti_identity(campus.launch(), rows["own"])

    assert Membership.objects.get().is_active
    record = build_involvement_record(user)
    assert record["terms"] == []
    assert len(record["imported"]) == 1
    now = timezone.now()
    day = _campus_day_counts(now - timedelta(days=3650), now + timedelta(hours=1))
    assert day["new_members"] == 0


def test_a_removed_member_stays_removed_with_who_removed_them(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    _member(user, club, Origin.IMPORTED)
    row = _member(launched, club)
    remove_member(campus.staff, row)
    row.refresh_from_db()

    attach_lti_identity(campus.launch(), user)

    kept = Membership.objects.get()
    assert (kept.user, kept.state, kept.origin) == (user, State.REMOVED, Origin.MANUAL)
    assert (kept.removed_by, kept.removed_at) == (campus.staff, row.removed_at)
    assert kept.updated_at == row.updated_at


@pytest.mark.parametrize("left_with", ["own", "other"])
def test_the_day_a_person_left_does_not_move(campus: Campus, left_with: str) -> None:
    """Badges and reports read it from the last change of the row."""
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    left, listed = (user, launched) if left_with == "own" else (launched, user)
    leave_membership(left, _member(left, club))
    day = timezone.now() - timedelta(days=150)
    Membership.objects.filter(user=left).update(updated_at=day)
    _member(listed, club, Origin.IMPORTED)

    attach_lti_identity(campus.launch(), user)

    kept = Membership.objects.get()
    assert (kept.user, kept.state, kept.updated_at) == (user, State.LEFT, day)


def test_a_person_who_left_stays_out_after_the_audit_entry_is_deleted(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    leave_membership(user, _member(user, club, Origin.IMPORTED))
    _member(launched, club, Origin.IMPORTED)
    AuditEvent.objects.filter(action="membership.left").delete()

    attach_lti_identity(campus.launch(), user)

    assert Membership.objects.get().state == State.LEFT


@pytest.mark.parametrize("real", ["own", "other"])
@pytest.mark.parametrize("then", ["asks again and takes it back", "has no join date"])
def test_a_person_who_left_stays_out_without_a_join_date(
    campus: Campus, then: str, real: str
) -> None:
    """A new request clears the date, and early releases did not store one for an open club."""
    launched = campus.launch_only_account()
    rows = {"own": campus.sign_in(), "other": launched}
    club = _club(membership_policy=Organization.MembershipPolicy.APPROVAL)
    row = _member(rows[real], club)
    if then == "has no join date":
        Membership.objects.filter(pk=row.pk).update(decision_at=None)
    leave_membership(rows[real], row)
    if then != "has no join date":
        leave_membership(rows[real], request_membership(club, rows[real]))
    _member(rows["other" if real == "own" else "own"], club, Origin.IMPORTED)

    attach_lti_identity(campus.launch(), rows["own"])

    assert Membership.objects.get().state == State.LEFT


@pytest.mark.parametrize("real", ["own", "other"])
@pytest.mark.parametrize(
    ("then", "state"),
    [
        ("", State.DECLINED),
        ("asks again", State.PENDING),
        ("asks again and takes it back", State.LEFT),
    ],
)
def test_a_declined_person_does_not_get_in_through_a_join(
    campus: Campus, then: str, state: str, real: str
) -> None:
    """The club turned the person down, and a file lists their other account as a member."""
    launched = campus.launch_only_account()
    rows = {"own": campus.sign_in(), "other": launched}
    club = _club(membership_policy=Organization.MembershipPolicy.APPROVAL)
    decline_membership(campus.staff, request_membership(club, rows[real]))
    if then:
        row = request_membership(club, rows[real])
        if state == State.LEFT:
            leave_membership(rows[real], row)
    _member(rows["other" if real == "own" else "own"], club, Origin.IMPORTED)

    attach_lti_identity(campus.launch(), rows["own"])

    kept = Membership.objects.get()
    assert (kept.user, kept.state) == (rows["own"], state)


@pytest.mark.parametrize("used", ["own", "other"])
def test_of_two_past_members_the_one_who_left_in_engage_stays(campus: Campus, used: str) -> None:
    """Both rows come from files. The file lists one as active, and the person left later."""
    launched = campus.launch_only_account()
    rows = {"own": campus.sign_in(), "other": launched}
    club = _club()
    joined_on, left_on = (timezone.now() - timedelta(days=days) for days in (700, 100))
    leave_membership(rows[used], _member(rows[used], club, Origin.IMPORTED, decision_at=joined_on))
    in_file = rows["other" if used == "own" else "own"]
    _member(in_file, club, Origin.IMPORTED, state=State.LEFT, decision_at=joined_on)
    Membership.objects.filter(user=in_file).update(updated_at=joined_on)
    Membership.objects.filter(user=rows[used]).update(updated_at=left_on)

    attach_lti_identity(campus.launch(), rows["own"])

    kept = Membership.objects.get()
    assert (kept.state, kept.updated_at) == (State.LEFT, left_on)


@pytest.mark.parametrize("is_listed", [False, True])
def test_a_person_who_left_stays_out_after_a_second_join(campus: Campus, is_listed: bool) -> None:
    """The row says who left, also when it came from an account that is joined by now."""
    launched = campus.launch_only_account()
    third = campus.launch_only_account("another-subject")
    user = campus.sign_in()
    club = _club()
    if is_listed:
        _member(user, club, Origin.IMPORTED)
    leave_membership(launched, _member(launched, club, Origin.IMPORTED))
    _member(third, club, Origin.IMPORTED)
    AuditEvent.objects.filter(action="membership.left").delete()

    attach_lti_identity(campus.launch(), user)
    attach_lti_identity(campus.launch("another-subject"), user)

    kept = Membership.objects.get()
    assert (kept.user, kept.state, kept.role_changed_by) == (user, State.LEFT, user)


def test_a_withdrawn_request_is_no_leave_after_a_second_join(campus: Campus) -> None:
    launched = campus.launch_only_account()
    third = campus.launch_only_account("another-subject")
    user = campus.sign_in()
    club = _club(membership_policy=Organization.MembershipPolicy.APPROVAL)
    leave_membership(user, request_membership(club, user))
    _member(launched, club, Origin.IMPORTED, state=State.LEFT)
    _member(third, club, Origin.IMPORTED)

    attach_lti_identity(campus.launch(), user)
    attach_lti_identity(campus.launch("another-subject"), user)

    assert Membership.objects.get().state == State.ACTIVE


def test_a_seat_moves_to_the_row_that_stays(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    row = _member(launched, club, Origin.IMPORTED)
    appoint_officer(campus.staff, row, title="Treasurer")
    _member(user, club)

    attach_lti_identity(campus.launch(), user)

    kept = Membership.objects.get()
    assert (kept.user, kept.role, kept.officer_title) == (user, Role.OFFICER, "Treasurer")
    assert kept.starts_on == timezone.localdate()
    assert kept.origin == Origin.MANUAL
    # The seat did not end, so nothing is added to the officer history.
    assert not OfficerTermRecord.objects.exists()


def test_a_seat_that_ends_with_the_join_is_kept_in_the_history(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    row = _member(launched, club, Origin.IMPORTED)
    appoint_officer(campus.staff, row, title="Treasurer")
    remove_member(campus.staff, _member(user, club))

    attach_lti_identity(campus.launch(), user)

    kept = Membership.objects.get()
    assert (kept.state, kept.role, kept.officer_title) == (State.REMOVED, Role.MEMBER, "")
    past = OfficerTermRecord.objects.get()
    assert (past.user, past.title) == (user, "Treasurer")


@pytest.mark.parametrize(
    ("own", "other", "kept"),
    [
        (None, "pending", "other"),
        ("pending", None, "own"),
        ("pending", "pending", "own"),
        ("declined", "pending", "other"),
        ("pending", "declined", "own"),
        ("appointed", "declined", "own"),
    ],
)
def test_a_seat_that_waits_for_staff_survives_the_join(
    campus: Campus, own: str | None, other: str | None, kept: str
) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    rows = {
        "own": _member(user, club, Origin.IMPORTED),
        "other": _member(launched, club, Origin.IMPORTED),
    }
    for name, outcome in (("own", own), ("other", other)):
        if outcome is not None:
            ImportedSeat.objects.create(membership=rows[name], officer_title=name, outcome=outcome)

    attach_lti_identity(campus.launch(), user)

    seat = ImportedSeat.objects.get()
    assert (seat.officer_title, seat.membership_id) == (kept, rows["own"].pk)


@pytest.mark.parametrize("own_attended", [False, True])
def test_an_imported_attendance_moves_unless_there_is_one(
    campus: Campus, own_attended: bool
) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    event = _past_event(_club())
    own = Registration.objects.create(event=event, user=user)
    other = Registration.objects.create(event=event, user=launched)
    moved = Attendance.objects.create(
        registration=other, source=RecordSource.IMPORTED, checked_in_at=event.starts_at
    )
    if own_attended:
        moved_away = moved
        moved = Attendance.objects.create(
            registration=own, source=RecordSource.IMPORTED, checked_in_at=event.starts_at
        )
        assert moved_away.pk != moved.pk

    attach_lti_identity(campus.launch(), user)

    assert Registration.objects.get().pk == own.pk
    assert Attendance.objects.get().pk == moved.pk
    assert Attendance.objects.get().registration_id == own.pk


@pytest.mark.parametrize(
    ("own", "other", "kept"),
    [
        # Staff said that the person was not there, whichever account they looked at.
        ("assumed", "voided", "other"),
        ("voided", "assumed", "own"),
        ("recorded", "voided", "other"),
        # A recorded time says more than the start of the event.
        ("assumed", "recorded", "other"),
        ("recorded", "assumed", "own"),
        ("assumed", "assumed", "own"),
        # The registration agrees with the attendance.
        ("cancelled", "assumed", "other"),
        ("assumed", "cancelled", "own"),
        # Reports leave out cancelled registrations, so the other check-in would not count.
        ("cancelled recorded", "assumed", "other"),
        ("assumed", "cancelled recorded", "own"),
        ("cancelled recorded", "voided", "other"),
    ],
)
def test_which_of_two_imported_attendances_stays(
    campus: Campus, own: str, other: str, kept: str
) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    event = _past_event(_club())
    attendances = {}
    for name, account, kind in (("own", user, own), ("other", launched, other)):
        row = Registration.objects.create(event=event, user=account)
        if "cancelled" in kind:
            Registration.objects.filter(pk=row.pk).update(status=Registration.Status.CANCELLED)
        if kind == "cancelled":
            continue
        attendances[name] = Attendance.objects.create(
            registration=row,
            source=RecordSource.IMPORTED,
            checked_in_at=event.starts_at,
            time_is_assumed="recorded" not in kind,
        )
        if kind == "voided":
            void_attendance(campus.staff, attendances[name])

    attach_lti_identity(campus.launch(), user)

    attendance = Attendance.objects.get()
    assert attendance.pk == attendances[kept].pk
    assert attendance.registration.user == user
    assert Registration.objects.get().status == Registration.Status.REGISTERED


@pytest.mark.parametrize("cancelled", ["own", "other"])
def test_a_registration_that_staff_cancelled_stays_cancelled(
    campus: Campus, cancelled: str
) -> None:
    launched = campus.launch_only_account()
    accounts = {"own": campus.sign_in(), "other": launched}
    event = _past_event(_club())
    for name, account in accounts.items():
        row = Registration.objects.create(event=event, user=account)
        if name == cancelled:
            cancel_registration(campus.staff, row)
        else:
            Attendance.objects.create(
                registration=row, source=RecordSource.IMPORTED, checked_in_at=event.starts_at
            )

    attach_lti_identity(campus.launch(), accounts["own"])

    kept = Registration.objects.get()
    assert (kept.user, kept.status) == (accounts["own"], Registration.Status.CANCELLED)
    assert (kept.cancelled_by, kept.cancelled_at is None) == (campus.staff, False)
    # An import adds no check-in to a cancelled registration, so a join adds none either.
    assert Attendance.objects.count() == (0 if cancelled == "own" else 1)


def test_accounts_that_share_an_event_from_engage_are_refused(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    _member(user, club, Origin.IMPORTED)
    _member(launched, club, Origin.IMPORTED)
    for event in (_past_event(club), _past_event(club, RecordSource.ENGAGE)):
        for account in (user, launched):
            Registration.objects.create(event=event, user=account)

    with pytest.raises(IdentityConflictError, match="Conflicting event registrations"):
        attach_lti_identity(campus.launch(), user)

    launched.refresh_from_db()
    assert launched.is_active
    assert Membership.objects.count() == 2
    assert Registration.objects.count() == 4


# --- Course spaces --------------------------------------------------------------------------------


def _launched_then_signed_in(campus: Campus) -> tuple[User, User]:
    """Launch first, sync, sign in at Engage directly, sync again. Today's later launches fail."""
    launched = campus.launch_only_account()
    campus.sync()
    assert Membership.objects.get(user=launched).state == State.ACTIVE
    user = campus.sign_in()
    campus.sync()
    assert Membership.objects.get(user=launched).state == State.REMOVED
    assert Membership.objects.get(user=user).state == State.ACTIVE
    SyncJob.objects.all().delete()
    return launched, user


def test_launch_sign_in_sync_and_launch_again_ends_in_one_account(campus: Campus) -> None:
    launched, user = _launched_then_signed_in(campus)

    attach_lti_identity(campus.launch(), user)

    row = Membership.objects.get(organization=campus.space())
    assert (row.user, row.state, row.role, row.origin) == (
        user,
        State.ACTIVE,
        Role.MEMBER,
        Origin.SYNC,
    )
    launched.refresh_from_db()
    assert not launched.is_active
    queued = SyncJob.objects.filter(status=SyncJob.Status.QUEUED)
    assert set(queued.values_list("course", "reason")) == {
        (campus.course.pk, SyncJob.Reason.LAUNCH)
    }
    # The next sync agrees with the result.
    campus.sync()
    assert Membership.objects.get(organization=campus.space()).state == State.ACTIVE


def test_a_removal_by_staff_survives_the_join_and_the_next_sync(campus: Campus) -> None:
    launched = campus.launch_only_account()
    campus.sync()
    remove_member(campus.staff, Membership.objects.get(user=launched))
    user = campus.sign_in()
    campus.sync()
    assert Membership.objects.get(user=user).state == State.ACTIVE

    attach_lti_identity(campus.launch(), user)
    campus.sync()

    row = Membership.objects.get(organization=campus.space())
    assert (row.user, row.state, row.origin) == (user, State.REMOVED, Origin.MANUAL)
    assert row.removed_by == campus.staff


def test_a_chosen_leave_survives_the_join_and_the_next_sync(campus: Campus) -> None:
    launched = campus.launch_only_account()
    campus.sync()
    leave_membership(launched, Membership.objects.get(user=launched))
    user = campus.sign_in()
    campus.sync()
    # The sync has turned the leave into a removal.
    assert Membership.objects.get(user=launched).state == State.REMOVED

    attach_lti_identity(campus.launch(), user)
    campus.sync()

    row = Membership.objects.get(organization=campus.space())
    assert (row.user, row.state) == (user, State.LEFT)


def test_a_leave_from_before_a_restore_does_not_count(campus: Campus) -> None:
    launched = campus.launch_only_account()
    campus.sync()
    row = Membership.objects.get(user=launched)
    leave_membership(launched, row)
    # The learner drops the course and enrols again, so the sync restores the row.
    campus.site.rosters["2"] = [teacher(3)]
    campus.sync()
    campus.site.rosters["2"] = [teacher(3), student(4)]
    campus.sync()
    row.refresh_from_db()
    assert (row.state, row.restored_at is not None) == (State.ACTIVE, True)
    user = campus.sign_in()
    campus.sync()

    attach_lti_identity(campus.launch(), user)

    assert Membership.objects.get(organization=campus.space()).state == State.ACTIVE


def test_a_seat_that_staff_gave_in_a_course_space_is_copied_whole(campus: Campus) -> None:
    launched = campus.launch_only_account()
    campus.sync()
    appoint_officer(campus.staff, Membership.objects.get(user=launched), title="Helper")
    user = campus.sign_in()
    campus.sync()

    attach_lti_identity(campus.launch(), user)
    campus.sync()

    row = Membership.objects.get(organization=campus.space())
    assert (row.user, row.role, row.officer_title) == (user, Role.OFFICER, "Helper")
    assert row.origin == Origin.MANUAL


def test_teaching_rights_of_the_launch_only_account_are_not_taken_over(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    campus.sync()
    space = campus.space()
    Membership.objects.filter(user=user).update(state=State.REMOVED)
    _member(launched, space, Origin.SYNC, role=Role.OFFICER)

    attach_lti_identity(campus.launch(), user)

    row = Membership.objects.get(organization=space)
    assert (row.user, row.state, row.role) == (user, State.ACTIVE, Role.MEMBER)


@pytest.mark.parametrize("imported", [False, True])
def test_two_classmates_on_one_browser_are_refused(campus: Campus, imported: bool) -> None:
    """A signs in, B's launch opens on the same browser, and their LMS lists both."""
    campus.site.rosters["2"] = [teacher(3), student(4), student(5)]
    classmate = campus.launch_only_account(
        "5", unclaimed_since=timezone.now() if imported else None
    )
    user = campus.sign_in("4")
    campus.sync()
    # An imported person who has never signed in is not linked to the roster yet.
    linked = ExternalUser.objects.get(external_user_id="5").user
    assert linked == (None if imported else classmate)
    club = _club()
    _member(user, club, Origin.IMPORTED)
    _member(classmate, club, Origin.IMPORTED)
    before = set(Membership.objects.values_list("pk", "user_id", "state"))

    with pytest.raises(IdentityConflictError, match="Conflicting organization memberships"):
        attach_lti_identity(campus.launch("5"), user)

    assert set(Membership.objects.values_list("pk", "user_id", "state")) == before
    assert ExternalUser.objects.get(external_user_id="5").user == linked
    classmate.refresh_from_db()
    assert classmate.is_active


def test_a_shared_event_refuses_a_shared_course_space(campus: Campus) -> None:
    launched, user = _launched_then_signed_in(campus)
    event = _past_event(_club())
    for account in (user, launched):
        Registration.objects.create(event=event, user=account)

    with pytest.raises(IdentityConflictError):
        attach_lti_identity(campus.launch(), user)
    assert Registration.objects.count() == 2


def test_an_account_erased_in_the_meantime_takes_nothing_over(campus: Campus) -> None:
    launched = campus.launch_only_account()
    _member(launched, _club())
    user = campus.sign_in()
    stale = User.objects.get(pk=user.pk)
    erase_user(user)

    with pytest.raises(IdentityConflictError, match="Open the link again"):
        attach_lti_identity(campus.launch(), stale)
    assert Membership.objects.get().user == launched


@pytest.mark.parametrize("closed_by", ["erasure", "staff"])
def test_an_account_closed_in_the_meantime_gets_no_identity(campus: Campus, closed_by: str) -> None:
    """The next launch of this person would find a closed account, and they could not get in."""
    user = campus.sign_in()
    if closed_by == "erasure":
        erase_user(User.objects.get(pk=user.pk))
    else:
        User.objects.filter(pk=user.pk).update(is_active=False)

    with pytest.raises(IdentityConflictError, match="Open the link again"):
        attach_lti_identity(campus.launch(), user)

    assert not LTIIdentity.objects.exists()
    assert not AuditEvent.objects.filter(action="identity.linked").exists()


# --- What stays under the account that goes ------------------------------------------------------


def _active_launch_only_account(campus: Campus) -> User:
    """A launch-only account that left traces which a join does not move."""
    launched = campus.launch_only_account()
    User.objects.filter(pk=launched.pk).update(display_name="Zoe Launched")
    launched.refresh_from_db()
    club = _club()
    event = _past_event(club, RecordSource.ENGAGE)
    leave_membership(launched, _member(launched, _club("Film")))
    Follow.objects.create(user=launched, organization=club)
    EventInterest.objects.create(user=launched, event=event)
    EventFeedback.objects.create(user=launched, event=event, rating=2, comment="Zoe was bored")
    Announcement.objects.create(organization=club, author=launched, title="Hello", body="All")
    OfficerTermRecord.objects.create(
        user=launched,
        organization=club,
        title="Treasurer",
        started_on=timezone.localdate(),
        ended_on=timezone.localdate(),
    )
    ApplicationFounder.objects.create(
        user=launched,
        application=OrganizationApplication.objects.create(
            proposed_name="Go", proposed_slug="go", submitted_by=campus.staff
        ),
    )
    return launched


def _models_with(text: str) -> list[str]:
    """Return every model that has a row with this text in it."""
    return [
        model._meta.label
        for model in global_apps.get_models()
        if any(text in str(row) for row in model._base_manager.values())
    ]


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("old", [True, False])
def test_an_opt_out_of_course_signals_survives_the_join(
    campus: Campus, own: bool, old: bool
) -> None:
    campus.launch_only_account(share_course_signals=old)
    user = campus.sign_in()
    User.objects.filter(pk=user.pk).update(share_course_signals=own)

    attach_lti_identity(campus.launch(), user)

    user.refresh_from_db()
    assert user.share_course_signals is (own and old)


@pytest.mark.parametrize("rated", ["own", "other", "both"])
def test_a_person_has_one_rating_after_a_join(campus: Campus, rated: str) -> None:
    """Two would let results show with four people, and the first one could not be changed."""
    launched = campus.launch_only_account()
    accounts = {"own": campus.sign_in(), "other": launched}
    event = _past_event(_club())
    for name, account in accounts.items():
        if rated in (name, "both"):
            EventFeedback.objects.create(user=account, event=event, rating=3, comment=name)

    attach_lti_identity(campus.launch(), accounts["own"])

    kept = EventFeedback.objects.get()
    assert (kept.user, kept.comment) == (accounts["own"], "own" if rated == "both" else rated)


def test_the_migration_moves_ratings_of_accounts_that_were_joined_before(campus: Campus) -> None:
    user, stranger = campus.sign_in(), campus.launch_only_account("another-subject")
    club = _club()
    alone, both = _past_event(club), _past_event(club)
    joined = [
        User.objects.create_user(display_name="Old", is_active=False, joined_into=user)
        for _ in range(2)
    ]
    for account, event, comment in (
        (user, both, "kept"),
        (joined[0], both, "older"),
        (joined[0], alone, "moved"),
        (joined[1], alone, "second"),
        (stranger, alone, "stranger"),
    ):
        EventFeedback.objects.create(user=account, event=event, rating=3, comment=comment)

    migration = importlib.import_module("engage.feedback.migrations.0002_one_rating_per_person")
    for _ in range(2):
        migration.move_ratings(global_apps, None)

    rows = EventFeedback.objects.values_list("user", "event", "comment")
    assert (user.pk, both.pk, "kept") in rows
    assert (stranger.pk, alone.pk, "stranger") in rows
    assert rows.filter(user=user, event=alone).count() == 1
    assert len(rows) == 3


def test_the_migration_leaves_ratings_that_the_purge_erases(campus: Campus) -> None:
    """The purge erases an account that is left of an erased person, with everything on it."""
    erased = campus.sign_in()
    old = User.objects.create_user(display_name="Old", is_active=False, joined_into=erased)
    EventFeedback.objects.create(user=old, event=_past_event(_club()), rating=1, comment="private")
    User.objects.filter(pk=erased.pk).update(deleted_at=timezone.now(), is_active=False)

    migration = importlib.import_module("engage.feedback.migrations.0002_one_rating_per_person")
    migration.move_ratings(global_apps, None)
    assert EventFeedback.objects.get().user == old

    call_command("engage_purge_expired")
    assert not EventFeedback.objects.exists()


def test_a_club_application_stays_with_its_author_after_a_join(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    draft = OrganizationApplication.objects.create(
        proposed_name="Go", proposed_slug="go", submitted_by=launched
    )
    day = timezone.now() - timedelta(days=2)
    for account, confirmed_at in ((launched, day), (user, None)):
        ApplicationFounder.objects.create(
            application=draft, user=account, confirmed_at=confirmed_at
        )

    attach_lti_identity(campus.launch(), user)

    draft.refresh_from_db()
    assert draft.submitted_by == user
    # One person counts as one founder.
    founder = ApplicationFounder.objects.get()
    assert (founder.user, founder.confirmed_at) == (user, day)


def test_a_notice_that_was_turned_off_stays_off_after_a_join(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    reminder, updated = NotificationKind.REMINDER_24H, NotificationKind.EVENT_UPDATED
    set_channel_preference(launched, reminder, email=False)
    set_channel_preference(launched, updated, push=False)
    set_channel_preference(user, updated, email=False)

    attach_lti_identity(campus.launch(), user)

    assert set(
        NotificationPreference.objects.values_list("user", "kind", "email", "in_app", "push")
    ) == {(user.pk, reminder, False, True, True), (user.pk, updated, False, True, False)}


def test_an_own_check_in_is_still_the_persons_own_after_a_join(campus: Campus) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    event = _past_event(_club(), RecordSource.ENGAGE)
    Attendance.objects.create(
        registration=Registration.objects.create(event=event, user=launched),
        checked_in_at=event.starts_at,
        checked_in_by=launched,
    )

    attach_lti_identity(campus.launch(), user)

    assert [row["method"] for row in export_user_data(user)["attendances"]] == ["self_checkin"]

    # Staff open the old account again, for example for a person who uses only that one.
    launched.refresh_from_db()
    launched.is_active = True
    launched.save()
    assert [row["method"] for row in export_user_data(user)["attendances"]] == ["manager_override"]


def test_an_export_covers_the_accounts_that_were_joined_into_this_one(campus: Campus) -> None:
    launched = _active_launch_only_account(campus)
    user = campus.sign_in()
    attach_lti_identity(campus.launch(), user)

    launched.refresh_from_db()
    assert (launched.joined_into, launched.display_name) == (user, "Zoe Launched")
    # Posts and founder lists still say who this was.
    assert Announcement.objects.get().author == launched
    [old] = export_user_data(user)["joined_accounts"]
    assert old["profile"]["display_name"] == "Zoe Launched"
    assert old["event_feedback"] == []
    new = export_user_data(user)["event_feedback"]
    assert [answer["comment"] for answer in new] == ["Zoe was bored"]
    for section in ("follows", "event_interests", "announcements", "officer_term_records"):
        assert len(old[section]) == 1, section
    assert old.keys() == export_user_data(user).keys()
    assert old["joined_accounts"] == []


@pytest.mark.parametrize("own_request", [True, False])
def test_an_erasure_covers_the_accounts_that_were_joined_into_this_one(
    campus: Campus, own_request: bool
) -> None:
    launched = _active_launch_only_account(campus)
    user = campus.sign_in()
    attach_lti_identity(campus.launch(), user)
    assert "audit.AuditEvent" in _models_with("Zoe")

    if own_request:
        erase_own_account(user)
    else:
        erase_user(user, requested_by=campus.staff, reason="asked")

    launched.refresh_from_db()
    assert launched.deleted_at is not None
    assert _models_with("Zoe") == []
    assert Announcement.objects.get().author is None
    for model in (Follow, EventInterest, EventFeedback, OfficerTermRecord, ApplicationFounder):
        assert not model._base_manager.exists(), model
    requests = ErasureRequest.objects.values_list("user", "requested_by")
    asked_by = user.pk if own_request else campus.staff.pk
    assert set(requests) == {(user.pk, asked_by), (launched.pk, asked_by)}


def test_an_account_that_was_opened_again_in_the_admin_stays_apart_when_it_is_closed_later(
    campus: Campus, admin_client: Client
) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    attach_lti_identity(campus.launch(), user)
    page = reverse("admin:accounts_user_change", args=[launched.pk])
    form = {"display_name": "Zoe Launched", "email": ""}

    # A change to an account that stays closed keeps the link.
    assert admin_client.post(page, form).status_code == 302
    launched.refresh_from_db()
    assert launched.joined_into == user

    for fields in ({**form, "is_active": "on"}, form):
        assert admin_client.post(page, fields).status_code == 302
    launched.refresh_from_db()

    assert (launched.is_active, launched.joined_into) == (False, None)
    assert export_user_data(user)["joined_accounts"] == []


def test_erasing_only_the_older_account_names_the_one_that_is_left(
    campus: Campus, admin_client: Client
) -> None:
    pairs = []
    for subject in ("11", "12"):
        launched, user = campus.launch_only_account(subject), campus.sign_in(subject)
        attach_lti_identity(campus.launch(subject), user)
        pairs.append((launched, user))
    out = io.StringIO()

    call_command("engage_erase_user", user_id=str(pairs[0][0].pk), yes=True, stdout=out)
    answer = admin_client.post(
        reverse("admin:accounts_user_changelist"),
        {"action": "erase_selected_users", "_selected_action": [str(pairs[1][0].pk)]},
        follow=True,
    )

    assert f"as account {pairs[0][1].pk}, which is not erased" in out.getvalue()
    assert f"as account {pairs[1][1].pk}, which is not erased" in answer.content.decode()
    # The other way round covers both, so there is nothing to say.
    out = io.StringIO()
    call_command("engage_erase_user", user_id=str(pairs[0][1].pk), yes=True, stdout=out)
    assert "not erased" not in out.getvalue()


def test_an_account_that_staff_opened_again_is_not_part_of_the_other_one(campus: Campus) -> None:
    launched = _active_launch_only_account(campus)
    user = campus.sign_in()
    attach_lti_identity(campus.launch(), user)
    User.objects.filter(pk=launched.pk).update(is_active=True)

    assert export_user_data(user)["joined_accounts"] == []
    erase_user(user)
    call_command("engage_purge_expired", stdout=io.StringIO())

    launched.refresh_from_db()
    assert (launched.deleted_at, launched.display_name) == (None, "Zoe Launched")


def test_the_purge_erases_what_was_joined_into_an_account_that_was_erased_before(
    campus: Campus, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("engage.accounts.privacy.ACCOUNTS_PER_RUN", 1)
    joined = []
    for subject in ("11", "12"):
        joined.append(campus.launch_only_account(subject))
        user = campus.sign_in(subject)
        attach_lti_identity(campus.launch(subject), user)
        # An earlier release knew nothing of the link.
        User.objects.filter(pk=joined[-1].pk).update(joined_into=None)
        erase_user(user)
        User.objects.filter(pk=joined[-1].pk).update(joined_into=user)
    here = campus.launch_only_account("13")
    attach_lti_identity(campus.launch("13"), campus.sign_in("13"))

    assert purge_joined_accounts(dry_run=True) == 2
    assert _models_with("Launched") == ["accounts.User"]
    assert [purge_joined_accounts() for _ in range(3)] == [1, 1, 0]

    assert not User.objects.filter(pk__in=[old.pk for old in joined], deleted_at=None).exists()
    here.refresh_from_db()
    assert here.deleted_at is None


def test_the_migration_links_the_accounts_that_were_joined_before(campus: Campus) -> None:
    links: dict[str, tuple[User, User]] = {}
    for subject in ("11", "12", "13", "16", "17", "18"):
        launched, user = campus.launch_only_account(subject), campus.sign_in(subject)
        attach_lti_identity(campus.launch(subject), user)
        links[subject] = (launched, user)
    User.objects.update(joined_into=None)
    User.objects.filter(pk=links["12"][0].pk).update(is_active=True)
    erase_user(links["13"][0])
    # Staff opened these again for someone, and closed them later for another reason.
    User.objects.filter(pk=links["16"][0].pk).update(email="someone@example.edu")
    User.objects.filter(pk=links["17"][0].pk).update(is_staff=True)
    LTIIdentity.objects.filter(subject="18").update(user=links["18"][0])
    # The other account can be erased already. Then the purge needs the link.
    erase_user(links["11"][1])
    # A first launch links an identity too, and takes no other account over.
    attach_lti_identity(campus.launch("14"), campus.sign_in("14"))
    gone = campus.launch_only_account("15", is_active=False)
    record("identity.linked", gone, changes={"user_id": uuid.uuid4(), OLD_ACCOUNT: gone.pk})

    migration = importlib.import_module("engage.accounts.migrations.0007_fill_joined_into")
    for _ in range(2):
        migration.fill_joined_into(global_apps, None)

    linked = User.objects.filter(joined_into__isnull=False).values_list("pk", "joined_into")
    assert list(linked) == [(links["11"][0].pk, links["11"][1].pk)]


def test_a_join_locks_rows_in_the_documented_order(
    campus: Campus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Erasures, syncs, approvals of a registration and club writes use the same order."""
    launched = campus.launch_only_account()
    campus.sync()
    user = campus.sign_in()
    club = _club()
    _member(user, club)
    _member(launched, club, Origin.IMPORTED)
    event = _past_event(club)
    for account in (user, launched):
        Registration.objects.create(event=event, user=account)
    locked: list[str] = []
    select_for_update = QuerySet.select_for_update

    def record(self: QuerySet[Any], *args: Any, **kwargs: Any) -> QuerySet[Any]:
        locked.append(self.model.__name__)
        return select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", record)
    attach_lti_identity(campus.launch(), user)

    assert list(dict.fromkeys(locked)) == [
        "User",
        "Connector",
        "LTIIdentity",
        "Event",
        "Organization",
        "Membership",
        "ImportedSeat",
        "Registration",
        "ExternalUser",
    ]


# --- At the same time -----------------------------------------------------------------------------


def _later(delay: float, call: Callable[[], object]) -> Callable[[], object]:
    def run() -> None:
        time.sleep(delay)
        call()

    return run


@pytest.mark.django_db(transaction=True)
@needs_row_locks
@pytest.mark.parametrize("delay", [0, 0.005, 0.01, 0.015, 0.02, 0.03, 0.04, 0.06])
def test_a_sync_that_overlaps_a_join_undoes_nothing(
    campus: Campus, race: Any, delay: float
) -> None:
    """The learner left the space with one account. No timing may bring them back."""
    launched = campus.launch_only_account()
    campus.sync()
    leave_membership(launched, Membership.objects.get(user=launched))
    user = campus.sign_in()
    # The roster row is linked to nobody yet, so the sync links it while the join runs.
    ExternalUser.objects.filter(external_user_id=SUBJECT).update(user=None)
    launch = campus.launch()

    outcomes = race(campus.sync, _later(delay, lambda: attach_lti_identity(launch, user)))

    assert outcomes == [None, None]
    campus.sync()
    row = Membership.objects.get(organization=campus.space())
    assert (row.user, row.state) == (user, State.LEFT)
    assert ExternalUser.objects.get(external_user_id=SUBJECT).user == user


@pytest.mark.django_db(transaction=True)
@needs_row_locks
@pytest.mark.parametrize("delay", [0, 0.005, 0.01, 0.02])
@pytest.mark.parametrize("erased", ["user", "launched"])
def test_a_join_racing_an_erasure_ends_in_one_of_the_two_orders(
    campus: Campus, race: Any, delay: float, erased: str
) -> None:
    accounts = {"launched": campus.launch_only_account(), "user": campus.sign_in()}
    launched, user = accounts["launched"], accounts["user"]
    club = _club(contact_email=user.email)
    _member(launched, club, Origin.IMPORTED)
    _member(user, club)
    launch = campus.launch()

    joined, erasure = race(
        lambda: attach_lti_identity(launch, user),
        _later(delay, lambda: erase_user(accounts[erased])),
    )

    assert erasure is None
    assert joined is None or isinstance(joined, IdentityConflictError)
    accounts[erased].refresh_from_db()
    assert accounts[erased].deleted_at is not None
    if joined is None and erased == "user":
        # The erasure waited for the join, and found out about the other account after it.
        launched.refresh_from_db()
        assert launched.deleted_at is not None
    assert not Membership.objects.filter(user=accounts[erased], state=State.ACTIVE).exists()
    assert not LTIIdentity.objects.filter(user=accounts[erased]).exists()


@pytest.mark.django_db(transaction=True)
@needs_row_locks
def test_a_first_launch_waits_for_an_erasure_that_is_still_running(
    campus: Campus, race: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The erasure has deleted the identities already, so it would miss a new one."""
    user = campus.sign_in()
    launch = campus.launch()
    at_the_end = threading.Event()

    def slow_record(action: str, *args: Any, **kwargs: Any) -> AuditEvent:
        if action == "user.erased":
            at_the_end.set()
            time.sleep(0.3)
        return record(action, *args, **kwargs)

    def link() -> None:
        assert at_the_end.wait(5)
        attach_lti_identity(launch, user)

    monkeypatch.setattr("engage.accounts.privacy.record", slow_record)
    linked, erasure = race(link, lambda: erase_user(user))

    assert erasure is None
    assert isinstance(linked, IdentityConflictError)
    assert not LTIIdentity.objects.exists()


@pytest.mark.django_db(transaction=True)
@needs_row_locks
@pytest.mark.parametrize("delay", [0, 0.002, 0.004, 0.006, 0.01])
@pytest.mark.parametrize("old_account", [1, 2**128 - 1])
def test_an_erasure_racing_a_second_opening_of_the_launch_ends_well(
    campus: Campus, race: Any, delay: float, old_account: int
) -> None:
    """Both lock the two accounts, and either account can be the first by primary key."""
    launched = campus.launch_only_account(id=uuid.UUID(int=old_account))
    user = campus.sign_in()
    read_before = LTIIdentity.objects.get()
    attach_lti_identity(campus.launch(), user)
    again = campus.launch()

    opened, erasure = race(
        _later(delay, transaction.atomic(lambda: _join_accounts(read_before, user, again))),
        lambda: erase_user(user),
    )

    assert erasure is None
    assert opened is None or isinstance(opened, IdentityConflictError)
    assert not User.objects.filter(pk__in=(user.pk, launched.pk), deleted_at=None).exists()


@pytest.mark.django_db(transaction=True)
@needs_row_locks
def test_two_joins_at_once_merge_once(campus: Campus, race: Any) -> None:
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    _member(launched, club, Origin.IMPORTED)
    _member(user, club)
    launches = [campus.launch() for _ in range(4)]

    outcomes = race(
        *[lambda launch=launch: attach_lti_identity(launch, user) for launch in launches]
    )

    assert outcomes == [None] * 4
    assert Membership.objects.get().user == user
    assert AuditEvent.objects.filter(action="membership.merged").count() == 1


@pytest.mark.django_db(transaction=True)
@needs_row_locks
def test_a_join_lets_a_seat_change_of_the_same_person_finish(
    campus: Campus, race: Any, wait_for_a_lock: Any
) -> None:
    """The seat change holds the registration, and names the club when it commits."""
    launched = campus.launch_only_account()
    user = campus.sign_in()
    club = _club()
    _member(launched, club)
    event = _past_event(club, RecordSource.ENGAGE)
    seat = Registration.objects.create(event=event, user=launched)
    launch = campus.launch()
    held = threading.Event()

    def cancel() -> None:
        with transaction.atomic():
            cancel_registration(launched, seat)
            held.set()
            wait_for_a_lock()

    def join() -> None:
        assert held.wait(10)
        attach_lti_identity(launch, user)

    assert race(cancel, join) == [None, None]
    seat.refresh_from_db()
    assert (seat.user, seat.status) == (user, Registration.Status.CANCELLED)
    assert Membership.objects.get().user == user

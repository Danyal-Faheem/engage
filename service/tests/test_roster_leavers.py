"""People an LMS still lists on a course, as inactive, after they left it.

Open edX lists everyone who ever enrolled. Moodle lists suspended and expired enrolments, and Canvas
and NRPS can list inactive members. A sync must end the enrolment, and then let retention remove
what Engage holds about the person.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.connectors.adapters.base import RemoteEnrollment, RemoteGroup, RemoteMember
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
)
from engage.connectors.services import SyncResult, sync_course
from engage.identity.models import ProviderAccount
from test_connectors_sync import (  # noqa: F401 (the last three are fixtures)
    _remote_course,
    _ResolveSpyAdapter,
    _running_job,
    connector,
    course,
    test_login_provider,
)

IDS = {"pat": "101", "amy": "102", "lee": "103"}


def _row(username: str, *, active: bool = True, role: str = "learner") -> RemoteEnrollment:
    """Build one roster row as Open edX sends it: a username, without an account id."""
    return RemoteEnrollment(
        member=RemoteMember(username=username),
        role=role,  # type: ignore[arg-type]
        is_active=active,
    )


class Lms:
    """A fake LMS with a clock, which syncs and purges one course after another."""

    def __init__(self, lms_connector: Connector, monkeypatch: pytest.MonkeyPatch) -> None:
        """Start the clock now and answer every sync from ``rosters`` and ``groups``."""
        self.connector = lms_connector
        self.now = timezone.now()
        self.adapter = _ResolveSpyAdapter(resolved_users=dict(IDS))
        monkeypatch.setattr(timezone, "now", lambda: self.now)
        monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: self.adapter)

    def sync(self, target: Course, *rows: RemoteEnrollment) -> SyncResult:
        """Sync one course whose roster is exactly ``rows``."""
        self.adapter._course = _remote_course(target)
        self.adapter._enrollments = list(rows)
        self.adapter.resolve_calls.clear()
        result = sync_course(_running_job(self.connector, target))
        assert result.status == "succeeded", result
        return result

    def days(self, count: int, step: Callable[[], object]) -> None:
        """Let days pass. On each one, run ``step`` and then the purge."""
        for _ in range(count):
            self.now += datetime.timedelta(days=1)
            step()
            call_command("engage_purge_expired", stdout=StringIO())


@pytest.fixture
def lms(connector: Connector, monkeypatch: pytest.MonkeyPatch) -> Lms:  # noqa: F811
    """Return the fake LMS behind the test connector."""
    return Lms(connector, monkeypatch)


def _account(connector: Connector, username: str) -> User:  # noqa: F811
    """Create the Engage account that signs in with an LMS account."""
    user = User.objects.create_user(email=f"{username}@example.edu", display_name=username)
    ProviderAccount.objects.create(
        provider=connector.login_provider, external_user_id=IDS[username], user=user
    )
    return user


def _person(username: str) -> ExternalUser | None:
    """Return what Engage holds about an LMS account, if anything."""
    return ExternalUser.objects.filter(external_user_id=IDS[username]).first()


@pytest.mark.django_db
def test_someone_who_already_left_is_never_stored_or_looked_up(
    lms: Lms,
    course: Course,  # noqa: F811
) -> None:
    """A first sync stores nothing about inactive people, and asks the LMS nothing about them."""
    result = lms.sync(course, _row("amy"), _row("pat", active=False))

    assert _person("pat") is None
    assert list(Enrollment.objects.values_list("external_user__username", flat=True)) == ["amy"]
    assert lms.adapter.resolve_calls == [["amy"]]
    assert result.counters["enrollments_total"] == 1
    assert result.counters["unresolved_users"] == 0


@pytest.mark.django_db
def test_a_person_who_left_is_deleted_after_the_retention_period(
    lms: Lms,
    course: Course,  # noqa: F811
) -> None:
    """Daily syncs that still list the person do not keep or restore their rows."""
    lms.sync(course, _row("amy"), _row("pat"))

    def step() -> None:
        lms.sync(course, _row("amy"), _row("pat", active=False))

    lms.days(1, step)
    left = Enrollment.objects.get(external_user__external_user_id="101")
    assert (left.is_active, left.ended_at) == (False, lms.now)

    lms.days(28, step)
    person = _person("pat")
    assert person is not None and person.username == "pat"
    lms.days(3, step)
    assert _person("pat") is None
    assert not Enrollment.objects.filter(is_active=False).exists()

    lms.days(35, step)
    assert _person("pat") is None
    assert _person("amy") is not None


@pytest.mark.django_db
def test_a_linked_person_who_left_loses_the_username_and_can_enrol_again(
    connector: Connector,  # noqa: F811
    lms: Lms,
    course: Course,  # noqa: F811
) -> None:
    """The username goes after the retention period. A new enrolment brings back the same link."""
    pat = _account(connector, "pat")
    lms.sync(course, _row("amy"), _row("pat"))
    first = _person("pat")
    assert first is not None and first.user == pat

    lms.days(40, lambda: lms.sync(course, _row("amy"), _row("pat", active=False)))
    person = _person("pat")
    assert person is not None
    assert (person.pk, person.username, person.user) == (first.pk, "", pat)
    assert not person.enrollments.exists()

    lms.sync(course, _row("amy"), _row("pat"))
    person.refresh_from_db()
    assert (person.username, person.user, person.last_seen_at) == ("pat", pat, lms.now)
    assert person.enrollments.get().is_active


@pytest.mark.django_db
def test_an_erased_persons_username_stays_away_once_they_unenrol(
    connector: Connector,  # noqa: F811
    lms: Lms,
    course: Course,  # noqa: F811
) -> None:
    """The next sync ends the enrolment without the username that erasure cleared."""
    pat = _account(connector, "pat")
    lms.sync(course, _row("pat"))
    erase_user(pat)

    lms.now += datetime.timedelta(days=2)
    # Pat is the only learner, so this must not be refused as an empty roster either.
    result = lms.sync(course, _row("pat", active=False))

    person = _person("pat")
    assert person is not None
    assert (person.username, person.user) == ("", None)
    assert not person.enrollments.get().is_active
    assert result.counters["enrollments_deactivated"] == 1


@pytest.mark.django_db
@pytest.mark.parametrize("still_enrolled", [False, True])
def test_a_forgotten_person_returns_only_while_enrolled(
    connector: Connector,  # noqa: F811
    lms: Lms,
    course: Course,  # noqa: F811
    still_enrolled: bool,
) -> None:
    """The erasure command lasts once the person unenrolled, although the LMS still lists them."""
    lms.sync(course, _row("amy"), _row("pat"))
    call_command("engage_forget_lms_user", str(connector.pk), IDS["pat"], stdout=StringIO())
    assert _person("pat") is None

    lms.sync(course, _row("amy"), _row("pat", active=still_enrolled))

    assert (_person("pat") is not None) is still_enrolled


@pytest.mark.django_db
def test_a_person_active_in_another_course_keeps_only_that_enrolment(
    connector: Connector,  # noqa: F811
    lms: Lms,
    course: Course,  # noqa: F811
) -> None:
    """The course they left is forgotten. The other one keeps the person and the username."""
    other = Course.objects.create(connector=connector, external_id="course-v1:B+B+B", tracked=True)
    lms.sync(course, _row("amy"), _row("pat"))

    def step() -> None:
        lms.sync(course, _row("amy"), _row("pat", active=False))
        lms.sync(other, _row("pat"))

    lms.days(40, step)

    person = _person("pat")
    assert person is not None and person.username == "pat"
    assert [(e.course, e.is_active) for e in person.enrollments.all()] == [(other, True)]


@pytest.mark.django_db
def test_an_active_row_counts_when_another_row_of_the_person_is_inactive(
    lms: Lms,
    course: Course,  # noqa: F811
) -> None:
    """Canvas has one row for each section, and only an active one says what the person is now."""
    lms.sync(
        course,
        _row("pat", active=False, role="teaching_staff"),
        _row("pat"),
        _row("amy"),
        _row("amy", active=False),
        _row("lee", role="teaching_staff"),
    )

    roles = Enrollment.objects.filter(is_active=True).values_list("external_user__username", "role")
    assert dict(roles) == {"pat": "learner", "amy": "learner", "lee": "teaching_staff"}


@pytest.mark.django_db
@pytest.mark.parametrize("others", [(), ("amy",)], ids=["only-group", "beside-another-group"])
def test_a_group_of_people_who_all_left_does_not_stop_the_sync(
    lms: Lms,
    course: Course,  # noqa: F811
    others: tuple[str, ...],
) -> None:
    """Open edX keeps people in their cohort. Such a cohort is not a failed groups response."""
    lms.adapter._groups = [
        RemoteGroup(
            kind="cohort",
            external_id=str(number),
            name=f"Cohort {number}",
            members=tuple(RemoteMember(username=name) for name in names),
        )
        for number, names in enumerate([("pat", "lee"), others])
        if names
    ]
    groups = len(lms.adapter._groups)
    lms.sync(course, _row("amy"), _row("pat"), _row("lee"))
    assert CourseGroupMembership.objects.count() == 2 + len(others)

    lms.now += datetime.timedelta(days=5)
    lms.sync(course, _row("amy"), _row("pat", active=False), _row("lee", active=False))

    assert CourseGroup.objects.count() == groups
    members = CourseGroupMembership.objects.values_list(
        "enrollment__external_user__username", flat=True
    )
    assert tuple(members) == others
    assert lms.adapter.resolve_calls == [["amy"]]


@pytest.mark.django_db
def test_a_roster_that_turns_inactive_is_refused_like_one_that_shrinks(
    connector: Connector,  # noqa: F811
    lms: Lms,
    course: Course,  # noqa: F811
) -> None:
    """Half of a large course cannot leave in one sync without an operator who allows it."""
    names = [f"learner{index}" for index in range(20)]
    lms.adapter._resolved_users.update({name: f"id-{name}" for name in names})
    lms.sync(course, *[_row(name) for name in names])

    lms.adapter._enrollments = [_row(name, active=index < 9) for index, name in enumerate(names)]
    refused = sync_course(_running_job(connector, course))

    assert (refused.status, refused.error_code) == ("failed", "suspicious_shrink")
    assert Enrollment.objects.filter(is_active=True).count() == 20


@pytest.mark.django_db
def test_enrolled_people_who_cannot_be_looked_up_still_stop_the_sync(
    connector: Connector,  # noqa: F811
    lms: Lms,
    course: Course,  # noqa: F811
) -> None:
    """A failed accounts lookup must not end every enrolment because one person really left."""
    lms.sync(course, _row("amy"), _row("pat"))

    lms.now += datetime.timedelta(days=3)
    lms.adapter._resolved_users.clear()
    lms.adapter._enrollments = [_row("amy"), _row("pat", active=False)]
    refused = sync_course(_running_job(connector, course))

    assert (refused.status, refused.error_code) == ("failed", "suspicious_empty")
    assert Enrollment.objects.filter(is_active=True).count() == 2

"""First launch of a course by a person whose enrolment Engage has not mirrored yet.

Access comes from the roster sync alone. Until that sync has run, the launch must land on a page
that can say so, and what it says may depend only on the person's own launch and course.
"""

from __future__ import annotations

import datetime
import secrets
import uuid
from dataclasses import dataclass
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.adapters import Capability, RemoteCourse, RemoteEnrollment, RemoteMember
from engage.connectors.models import Connector, Course, Enrollment, ExternalUser, SyncJob
from engage.connectors.services import claim_next_job, reconcile_spaces, sync_course
from engage.events.models import Event
from engage.identity.adapters import get_adapter as get_login_adapter
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import resolve_provider_user
from engage.lti.models import (
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.lti.services import CORRELATION_COOKIE, ROLE_PREFIX, _digest
from engage.organizations.models import Membership, Organization
from test_connectors_sync import FakeConnectorAdapter

pytestmark = pytest.mark.django_db

COURSE_KEY = "course-v1:Campus+CS101+2026_T1"
STUDENT_ID = "4021"
STUDENT = "yusuf"
LTI_SUBJECT = "lti-sub-yusuf"


class RosterAdapter(FakeConnectorAdapter):
    """Open edX stand-in whose roster a test can change between syncs."""

    extra_capabilities: frozenset[Capability] = frozenset()

    def capabilities(self) -> frozenset[Capability]:
        """Return the stand-in's capabilities, plus those a test adds for another LMS."""
        return super().capabilities() | self.extra_capabilities

    def external_course_id_for(self, context: LTIContext) -> str | None:
        """Map a launch context to its course key, as the Open edX adapter does."""
        return context.context_id or None

    def break_down(self) -> None:
        """Make every later roster request fail."""
        self._fail_with_http_error = "upstream_error"

    def enrol(self, *external_user_ids: str) -> None:
        """Replace the course roster with learners that have these LMS ids."""
        self._enrollments = [
            RemoteEnrollment(
                member=RemoteMember(username=f"user-{uid}", external_user_id=uid),
                role="learner",
                is_active=True,
            )
            for uid in external_user_ids
        ]


@dataclass
class Campus:
    """The course under test and the LMS wiring around it."""

    registration: LTIRegistration
    deployment: LTIDeployment
    context: LTIContext
    connector: Connector
    course: Course
    event: Event
    lms: RosterAdapter


def _member_event(space: Organization) -> Event:
    """Publish an event that only members of the space may see."""
    now = timezone.now()
    return Event.objects.create(
        organization=space,
        creator=User.objects.create_user(email=f"{uuid.uuid4().hex}@example.edu"),
        title="Lab orientation",
        status=Event.Status.PUBLISHED,
        audience=Event.Audience.MEMBER,
        starts_at=now + datetime.timedelta(days=2),
        ends_at=now + datetime.timedelta(days=2, hours=1),
    )


@pytest.fixture
def campus(monkeypatch: pytest.MonkeyPatch) -> Campus:
    """A course with a space and an event, last synced six minutes ago without the student."""
    monkeypatch.setenv("LMS_SECRET_ENV", "lms-test-secret")
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Campus LMS",
        base_url="https://lms.example.edu",
        client_id="oauth-client",
        client_secret_env="LMS_SECRET_ENV",
    )
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage-lti",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        login_provider=provider,
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="1")
    context = LTIContext.objects.create(
        deployment=deployment, context_id=COURSE_KEY, title="Intro to CS", label="CS101"
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Campus Open edX",
        login_provider=provider,
        registration=registration,
        base_url="https://lms.example.edu",
    )
    lms = RosterAdapter(
        course=RemoteCourse(
            external_id=COURSE_KEY,
            title="Intro to CS",
            short_code="CS101",
            starts_at=timezone.now(),
            ends_at=None,
        )
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda _connector: lms)
    course = Course.objects.create(
        connector=connector,
        external_id=COURSE_KEY,
        title="Intro to CS",
        tracked=True,
        lti_context=context,
        synced_at=timezone.now() - datetime.timedelta(minutes=6),
    )
    reconcile_spaces(course)
    course.refresh_from_db()
    assert course.space is not None
    return Campus(
        registration, deployment, context, connector, course, _member_event(course.space), lms
    )


def _launch(client: Client, campus: Campus, target: str, *, subject: str = LTI_SUBJECT) -> str:
    """Launch the course from the LMS as the student and sign in with the LMS account.

    Args:
        client: The student's browser.
        campus: The course under test.
        target: The ``engage_target`` the LMS link carries, or an empty string for the course home.
        subject: The LTI subject the LMS sends. Moodle sends its own user id.

    Returns:
        The path the launch ends on.
    """
    token, correlation = secrets.token_hex(32), secrets.token_hex(32)
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=campus.registration,
        deployment=campus.deployment,
        context=campus.context,
        subject=subject,
        lms_user_id=STUDENT,
        resource_link_id="res-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        engage_target=target,
        expires_at=timezone.now() + datetime.timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = correlation
    location: str = client.get(f"/lti/continue/{token}/")["Location"]
    if location.startswith("/"):
        return location  # The browser is signed in already, so there is no provider round trip.
    state = parse_qs(urlsplit(location).query)["state"][0]
    provider = campus.registration.login_provider
    assert provider is not None
    callback = reverse("identity:callback", kwargs={"provider_id": provider.pk})
    profile = Profile(external_user_id=STUDENT_ID, username=STUDENT, email=None, name="Yusuf")
    with patch.object(type(get_login_adapter(provider)), "exchange", return_value=profile):
        response = client.get(callback, {"code": "code", "state": state})
    assert response.status_code == 302
    landing: str = response["Location"]
    return landing


def _course_access(client: Client) -> str | None:
    """Return what the session says about the student's place in the launched course."""
    (context,) = client.get("/api/v1/auth/me/").json()["contexts"]
    access: str | None = context["course_access"]
    return access


def _event_status(client: Client, campus: Campus, event_id: object) -> int:
    """Return the status of the event page's API request under the launched course."""
    url = f"/api/v1/events/{event_id}/?context={campus.context.pk}"
    return client.get(url).status_code


def _mirror(
    course: Course,
    external_user_id: str,
    *,
    user: User | None = None,
    role: str = Enrollment.Role.LEARNER,
) -> None:
    """Put a person on the roster as the last sync left it, before any Engage sign-in."""
    person = ExternalUser.objects.create(
        connector=course.connector, external_user_id=external_user_id, user=user
    )
    Enrollment.objects.create(course=course, external_user=person, role=role)


def _set_synced(course: Course, ago: datetime.timedelta) -> None:
    """Date the course's last sync."""
    Course.objects.filter(pk=course.pk).update(synced_at=timezone.now() - ago)


def _is_member(course: Course, user: User) -> bool:
    """Tell whether the user is an active member of the course's space."""
    return Membership.objects.filter(
        organization_id=course.space_id, user=user, state=Membership.State.ACTIVE
    ).exists()


def _use_nrps(campus: Campus) -> None:
    """Key the roster by LTI subject, as the LTI names and roles service does."""
    campus.connector.kind = Connector.Kind.LTI_NRPS
    campus.connector.login_provider = None
    campus.connector.save(update_fields=["kind", "login_provider"])
    campus.context.nrps_memberships_url = "https://lms.example.edu/nrps/1"
    campus.context.save(update_fields=["nrps_memberships_url"])


def _queue_job(campus: Campus, *, not_before: datetime.datetime) -> None:
    """Leave one queued sync of the course, as another person's launch would."""
    SyncJob.objects.filter(course=campus.course, status=SyncJob.Status.QUEUED).delete()
    SyncJob.objects.create(
        connector=campus.connector,
        course=campus.course,
        reason=SyncJob.Reason.LAUNCH,
        not_before=not_before,
    )


def _run_worker() -> None:
    """Run every due sync job, as one pass of the worker does."""
    while (job := claim_next_job("worker-test")) is not None:
        sync_course(job)


def test_first_launch_waits_for_the_roster_and_then_opens_the_event(
    client: Client, campus: Campus
) -> None:
    """A student enrolled after the last sync lands on the event's page, not on a 404 page."""
    campus.lms.enrol(STUDENT_ID)

    landing = _launch(client, campus, f"event:{campus.event.pk}")

    assert landing == f"/c/{campus.context.pk}/events/{campus.event.pk}"
    assert _event_status(client, campus, campus.event.pk) == 404
    assert _course_access(client) == "waiting"

    _run_worker()

    assert _course_access(client) is None
    assert _event_status(client, campus, campus.event.pk) == 200


def test_the_wait_says_nothing_about_the_target(client: Client, campus: Campus) -> None:
    """Every id gives the same answer while waiting, and "not found" once the student is in."""
    campus.lms.enrol(STUDENT_ID)
    other_space = Organization.objects.create(
        slug="another-course",
        name="Another course",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.UNLISTED,
    )
    private_club = Organization.objects.create(
        slug="private-club", name="Private club", visibility=Organization.Visibility.UNLISTED
    )
    hidden = {
        "events": [_member_event(other_space).pk, _member_event(private_club).pk, uuid.uuid4()],
        "clubs": [other_space.pk, private_club.pk, uuid.uuid4()],
    }
    targets = [
        (f"event:{pk}", f"/c/{campus.context.pk}/events/{pk}") for pk in hidden["events"]
    ] + [(f"org:{pk}", f"/c/{campus.context.pk}/clubs/{pk}") for pk in hidden["clubs"]]

    for target, address in targets:
        assert _launch(client, campus, target) == address
        assert _course_access(client) == "waiting"

    _run_worker()

    assert _course_access(client) is None
    for pk in hidden["events"]:
        assert _event_status(client, campus, pk) == 404
    for pk in hidden["clubs"]:
        url = f"/api/v1/organizations/{pk}/?context={campus.context.pk}"
        assert client.get(url).status_code == 404
    for target, _address in targets:
        assert _launch(client, campus, target) == f"/c/{campus.context.pk}/404"


@pytest.mark.parametrize("target", ["event:not-an-id", "event:", "org:nope", "page:1"])
def test_a_malformed_target_is_never_waited_for(
    client: Client, campus: Campus, target: str
) -> None:
    """A target that names no page goes to the not-found page, also during the wait."""
    assert _launch(client, campus, target) == f"/c/{campus.context.pk}/404"


@pytest.mark.django_db(transaction=True)
def test_a_student_already_in_the_mirror_does_not_wait_when_a_sync_is_due(
    client: Client, campus: Campus
) -> None:
    """The first sign-in rebuilds the memberships at once, and the due sync still runs."""
    _mirror(campus.course, STUDENT_ID)

    landing = _launch(client, campus, f"event:{campus.event.pk}")

    assert landing == f"/c/{campus.context.pk}/events/{campus.event.pk}"
    assert _event_status(client, campus, campus.event.pk) == 200
    assert _course_access(client) is None
    assert SyncJob.objects.filter(course=campus.course, status=SyncJob.Status.QUEUED).exists()


@pytest.mark.django_db(transaction=True)
def test_a_sign_in_leaves_a_large_course_to_the_sync(
    client: Client, campus: Campus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rebuilding thousands of memberships would hold up the sign-in, so the worker does it."""
    monkeypatch.setattr("engage.connectors.services.SIGN_IN_REBUILD_LIMIT", 1)
    _mirror(campus.course, STUDENT_ID)
    _mirror(campus.course, "5555")
    _set_synced(campus.course, datetime.timedelta(minutes=1))
    campus.lms.enrol(STUDENT_ID, "5555")

    _launch(client, campus, f"event:{campus.event.pk}")

    assert _course_access(client) == "waiting"
    assert _event_status(client, campus, campus.event.pk) == 404

    _run_worker()

    assert _course_access(client) is None
    assert _event_status(client, campus, campus.event.pk) == 200


@pytest.mark.django_db(transaction=True)
def test_a_student_mirrored_by_lti_subject_does_not_wait(client: Client, campus: Campus) -> None:
    """A roster keyed by the LTI subject opens at once for a student with a provider account."""
    _use_nrps(campus)
    _mirror(campus.course, LTI_SUBJECT)

    _launch(client, campus, f"event:{campus.event.pk}")

    assert _event_status(client, campus, campus.event.pk) == 200
    assert _course_access(client) is None


@pytest.mark.parametrize("kind", [Connector.Kind.LTI_NRPS, Connector.Kind.MOODLE])
def test_a_student_without_a_login_provider_waits_and_gets_in(
    client: Client, campus: Campus, kind: str
) -> None:
    """An LTI-only launch is recognised by its LTI subject once the sync has run."""
    _use_nrps(campus)
    campus.connector.kind = kind
    campus.connector.save(update_fields=["kind"])
    campus.registration.login_provider = None
    campus.registration.save(update_fields=["login_provider"])
    campus.lms.extra_capabilities = frozenset({Capability.LTI_SUBJECT_IS_USER_ID})
    campus.lms.enrol(LTI_SUBJECT)

    landing = _launch(client, campus, f"event:{campus.event.pk}")

    assert landing == f"/c/{campus.context.pk}/events/{campus.event.pk}"
    assert _course_access(client) == "waiting"
    _run_worker()
    assert _course_access(client) is None
    assert _event_status(client, campus, campus.event.pk) == 200


@pytest.mark.parametrize("kind", [Connector.Kind.OPENEDX, Connector.Kind.CANVAS])
def test_a_person_no_sync_can_recognise_is_not_told_to_wait(
    client: Client, campus: Campus, kind: str
) -> None:
    """An LTI-only launch where the roster has no LTI subjects behaves as before."""
    campus.connector.kind = kind
    campus.connector.save(update_fields=["kind"])
    campus.registration.login_provider = None
    campus.registration.save(update_fields=["login_provider"])
    # Old enough for any launch to queue a sync, also one that cannot add the person who launched.
    Course.objects.filter(pk=campus.course.pk).update(
        synced_at=timezone.now() - datetime.timedelta(minutes=20)
    )

    landing = _launch(client, campus, f"event:{campus.event.pk}")

    assert SyncJob.objects.filter(course=campus.course, status=SyncJob.Status.QUEUED).exists()
    assert landing == f"/c/{campus.context.pk}/404"
    assert _course_access(client) is None


def test_a_person_the_roster_does_not_list_stops_waiting(client: Client, campus: Campus) -> None:
    """The wait ends with the first sync after the launch, whoever launches the course next."""
    campus.lms.enrol("9000")
    _launch(client, campus, f"event:{campus.event.pk}")
    assert _course_access(client) == "waiting"

    _run_worker()
    assert _course_access(client) == "unavailable"

    _queue_job(campus, not_before=timezone.now())
    assert _course_access(client) == "unavailable"
    assert _event_status(client, campus, campus.event.pk) == 404


def test_a_failing_sync_is_not_waited_for(client: Client, campus: Campus) -> None:
    """A sync that failed is retried later, so the student is told what to do instead."""
    campus.lms.break_down()
    _launch(client, campus, f"event:{campus.event.pk}")

    _run_worker()

    assert _course_access(client) == "unavailable"


def test_a_failed_sync_ends_the_wait_also_when_another_launch_queued_the_next(
    client: Client, campus: Campus
) -> None:
    """A failed job that a newer launch superseded is marked skipped, and it still ran."""
    campus.lms.break_down()
    _launch(client, campus, f"event:{campus.event.pk}")
    job = claim_next_job("worker-test")
    assert job is not None
    _queue_job(campus, not_before=timezone.now())

    assert sync_course(job).status == "skipped"

    assert _course_access(client) == "unavailable"


def test_a_stopped_worker_is_not_waited_for(client: Client, campus: Campus) -> None:
    """A job that nothing picked up for two minutes ends the wait."""
    _launch(client, campus, f"event:{campus.event.pk}")
    assert _course_access(client) == "waiting"

    SyncJob.objects.filter(course=campus.course).update(
        not_before=timezone.now() - datetime.timedelta(minutes=2, seconds=1)
    )

    assert _course_access(client) == "unavailable"


def test_nobody_waits_where_no_worker_runs(client: Client, campus: Campus) -> None:
    """Without a worker the course misses its scheduled syncs, and no launch is waited for."""
    Course.objects.filter(pk=campus.course.pk).update(
        synced_at=timezone.now() - 3 * campus.connector.sync_interval
    )
    _launch(client, campus, f"event:{campus.event.pk}")
    assert _course_access(client) == "unavailable"

    # A course that was never synced has no roster to wait for: the launch behaves as before.
    Course.objects.filter(pk=campus.course.pk).update(synced_at=None)
    assert _launch(client, campus, f"event:{campus.event.pk}") == f"/c/{campus.context.pk}/404"
    assert _course_access(client) is None


@pytest.mark.parametrize("case", ["staff", "member", "left", "disabled", "archived"])
def test_nothing_to_wait_for(client: Client, campus: Campus, case: str) -> None:
    """The state is empty for people a sync would not change, and for courses that get no sync."""
    _launch(client, campus, "")
    assert _course_access(client) == "waiting"
    student = User.objects.get(display_name="Yusuf")
    space = campus.course.space
    assert space is not None

    if case == "staff":
        User.objects.filter(pk=student.pk).update(is_staff=True)
    elif case == "member":
        # Added by hand: the roster does not list this member.
        Membership.objects.create(organization=space, user=student, state=Membership.State.ACTIVE)
    elif case == "left":
        _mirror(campus.course, STUDENT_ID, user=student)
        Membership.objects.create(organization=space, user=student, state=Membership.State.LEFT)
    elif case == "disabled":
        Connector.objects.filter(pk=campus.connector.pk).update(enabled=False)
    else:
        Organization.objects.filter(pk=space.pk).update(status=Organization.Status.ARCHIVED)

    assert _course_access(client) is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("role", [Enrollment.Role.LEARNER, Enrollment.Role.TEACHING_STAFF])
def test_an_old_mirror_gives_no_access_at_the_first_sign_in(
    client: Client, campus: Campus, role: str
) -> None:
    """A roster that missed two syncs may list people who left, so only a sync lets them in."""
    _mirror(campus.course, STUDENT_ID, role=role)
    _set_synced(campus.course, datetime.timedelta(days=60))
    campus.lms.enrol("9000")

    landing = _launch(client, campus, f"event:{campus.event.pk}")

    student = ProviderAccount.objects.get(external_user_id=STUDENT_ID).user
    assert landing == f"/c/{campus.context.pk}/events/{campus.event.pk}"
    assert not Membership.objects.filter(user=student).exists()
    assert _event_status(client, campus, campus.event.pk) == 404
    assert SyncJob.objects.filter(course=campus.course, status=SyncJob.Status.QUEUED).exists()
    # Two missed syncs mean that no worker is running, so the page does not promise a wait.
    assert _course_access(client) == "unavailable"

    _run_worker()

    assert not Membership.objects.filter(user=student).exists()
    assert _course_access(client) == "unavailable"


@pytest.mark.django_db(transaction=True)
def test_an_old_mirror_gives_no_access_through_the_lti_subject(
    client: Client, campus: Campus
) -> None:
    """The age limit also holds for a roster keyed by the LTI subject."""
    _use_nrps(campus)
    _mirror(campus.course, LTI_SUBJECT)
    _set_synced(campus.course, datetime.timedelta(days=60))

    _launch(client, campus, f"event:{campus.event.pk}")

    student = ProviderAccount.objects.get(external_user_id=STUDENT_ID).user
    assert not Membership.objects.filter(user=student).exists()
    assert SyncJob.objects.filter(course=campus.course, status=SyncJob.Status.QUEUED).exists()


@pytest.mark.django_db(transaction=True)
def test_every_course_opened_through_the_lti_subject_is_synced_soon(
    client: Client, campus: Campus
) -> None:
    """A launch also opens the student's other courses, and a sync corrects each within minutes."""
    _use_nrps(campus)
    other = Course.objects.create(
        connector=campus.connector,
        external_id="course-v1:Campus+CS202+2026_T1",
        title="Data structures",
        tracked=True,
        lti_context=LTIContext.objects.create(
            deployment=campus.deployment,
            context_id="course-v1:Campus+CS202+2026_T1",
            nrps_memberships_url="https://lms.example.edu/nrps/2",
        ),
        synced_at=timezone.now() - datetime.timedelta(hours=5),
    )
    reconcile_spaces(other)
    other.refresh_from_db()
    _mirror(other, LTI_SUBJECT)
    campus.lms.enrol("9000")

    _launch(client, campus, "")

    student = LTIIdentity.objects.get(subject=LTI_SUBJECT).user
    assert _is_member(other, student)
    assert SyncJob.objects.filter(course=other, status=SyncJob.Status.QUEUED).exists()

    _run_worker()

    assert not _is_member(other, student)


@pytest.mark.django_db(transaction=True)
def test_a_sign_in_that_takes_over_a_roster_row_waits_for_the_sync(campus: Campus) -> None:
    """Two accounts that share a course can no longer be joined, so nothing is rebuilt at once."""
    lti_only = User.objects.create_user(email=None, display_name="Yusuf")
    _mirror(campus.course, STUDENT_ID, user=lti_only)
    _set_synced(campus.course, datetime.timedelta(minutes=1))
    provider = campus.registration.login_provider
    assert provider is not None

    student = resolve_provider_user(
        provider, Profile(external_user_id=STUDENT_ID, username=STUDENT, email=None, name="Yusuf")
    )

    assert not Membership.objects.filter(user=student).exists()
    assert SyncJob.objects.filter(course=campus.course, status=SyncJob.Status.QUEUED).exists()


def _assert_joined(client: Client, campus: Campus, old_user: User, *, subject: str) -> None:
    """Check that one account is left, and that it is in the course without another sync."""
    student = ProviderAccount.objects.get(external_user_id=STUDENT_ID).user
    old_user.refresh_from_db()
    assert student != old_user
    assert LTIIdentity.objects.get(subject=subject).user == student
    assert not old_user.is_active
    assert not Membership.objects.filter(user=old_user).exists()
    assert Membership.objects.filter(user=student).count() == 1
    assert _is_member(campus.course, student)
    assert _event_status(client, campus, campus.event.pk) == 200
    assert _course_access(client) is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("minutes", [1, 6])
def test_an_lti_only_learner_keeps_the_course_when_a_login_provider_arrives(
    client: Client, campus: Campus, minutes: int
) -> None:
    """The first sign-in with Moodle joins the LTI-only account instead of a conflict."""
    provider = campus.registration.login_provider
    assert provider is not None
    LoginProvider.objects.filter(pk=provider.pk).update(kind="moodle")
    campus.connector.kind = Connector.Kind.MOODLE
    campus.connector.login_provider = None
    campus.connector.save(update_fields=["kind", "login_provider"])
    campus.registration.login_provider = None
    campus.registration.save(update_fields=["login_provider"])
    campus.lms.extra_capabilities = frozenset({Capability.LTI_SUBJECT_IS_USER_ID})
    campus.lms.enrol(STUDENT_ID)
    _launch(client, campus, "", subject=STUDENT_ID)
    _run_worker()
    lti_only = LTIIdentity.objects.get(subject=STUDENT_ID).user
    assert _is_member(campus.course, lti_only)

    provider.refresh_from_db()
    campus.registration.login_provider = provider
    campus.registration.save(update_fields=["login_provider"])
    campus.connector.login_provider = provider
    campus.connector.save(update_fields=["login_provider"])
    _set_synced(campus.course, datetime.timedelta(minutes=minutes))
    browser = Client()

    landing = _launch(browser, campus, f"event:{campus.event.pk}", subject=STUDENT_ID)

    assert landing == f"/c/{campus.context.pk}/events/{campus.event.pk}"
    _assert_joined(browser, campus, lti_only, subject=STUDENT_ID)

    _run_worker()

    _assert_joined(browser, campus, lti_only, subject=STUDENT_ID)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("minutes", [1, 6])
def test_an_lti_only_learner_keeps_the_course_when_a_native_connector_takes_it_over(
    client: Client, campus: Campus, minutes: int
) -> None:
    """The native roster does not know the LTI-only account, and the join still succeeds."""
    provider = campus.registration.login_provider
    assert provider is not None
    _use_nrps(campus)
    campus.registration.login_provider = None
    campus.registration.save(update_fields=["login_provider"])
    campus.lms.enrol(LTI_SUBJECT)
    _launch(client, campus, "")
    _run_worker()
    lti_only = LTIIdentity.objects.get(subject=LTI_SUBJECT).user
    assert _is_member(campus.course, lti_only)

    campus.registration.login_provider = provider
    campus.registration.save(update_fields=["login_provider"])
    native = Course.objects.create(
        connector=Connector.objects.create(
            kind=Connector.Kind.OPENEDX,
            name="Campus Open edX, native",
            login_provider=provider,
            registration=campus.registration,
            base_url="https://lms.example.edu",
        ),
        external_id=COURSE_KEY,
        title="Intro to CS",
        tracked=True,
    )
    campus.lms.enrol(STUDENT_ID)
    space_id = campus.course.space_id
    campus.course = native
    _queue_job(campus, not_before=timezone.now())
    SyncJob.objects.filter(course=native).update(connector=native.connector)
    _run_worker()
    native.refresh_from_db()
    assert native.space_id == space_id
    _set_synced(native, datetime.timedelta(minutes=minutes))
    browser = Client()

    landing = _launch(browser, campus, f"event:{campus.event.pk}")

    assert landing == f"/c/{campus.context.pk}/events/{campus.event.pk}"
    _assert_joined(browser, campus, lti_only, subject=LTI_SUBJECT)

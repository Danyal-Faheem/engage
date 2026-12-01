"""Tests for durable background jobs, email outbox, unified worker, purge, and healthz."""

from __future__ import annotations

import logging
import os
import signal
import time
from collections.abc import Iterator
from datetime import timedelta
from io import StringIO
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.models import Connector, Course, Program, SyncJob
from engage.events.models import Event
from engage.events.services import register_for_event
from engage.jobs import worker as worker_module
from engage.jobs.management.commands import engage_worker
from engage.jobs.models import Job
from engage.jobs.services import (
    claim_next_job,
    enqueue,
    get_handler,
    process_next_job,
    recover_hung_jobs,
    register_handler,
    unregister_handler,
)
from engage.lti.advantage import AdvantageResponse
from engage.lti.models import (
    AgsScoreJob,
    EventLineItem,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
)
from engage.notifications.models import OutboundEmail
from engage.notifications.services import (
    EmailMultiAlternatives,
    process_next_outbound_email,
    queue_email,
    recover_hung_outbound_emails,
)
from engage.notifications.services import (
    logger as notifications_logger,
)
from engage.organizations.models import Membership, Organization


@pytest.fixture
def registered_kind() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Register a temporary job handler and unregister it after the test."""
    seen: list[dict[str, Any]] = []
    kind = "test.echo"

    def handler(payload: dict[str, Any]) -> None:
        seen.append(payload)

    register_handler(kind, handler)
    try:
        yield kind, seen
    finally:
        unregister_handler(kind)


# ---------------------------------------------------------------------------
# 1. Generic Job queue tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_job_lifecycle_success_and_not_before(
    registered_kind: tuple[str, list[dict[str, Any]]],
) -> None:
    kind, seen = registered_kind
    now = timezone.now()
    future_job = enqueue(kind, {"seq": 2}, not_before=now + timedelta(minutes=5))
    due_job = enqueue(kind, {"seq": 1}, not_before=now - timedelta(seconds=1))

    assert get_handler(kind) is not None
    assert future_job.status == Job.Status.QUEUED

    processed = process_next_job("worker-1", now=now)
    assert processed is not None
    assert processed.pk == due_job.pk
    assert processed.status == Job.Status.SUCCEEDED
    assert processed.finished_at == now
    assert processed.claimed_at is None
    assert processed.claimed_by == ""
    assert processed.attempts == 0
    assert seen == [{"seq": 1}]

    # Future job is not due yet at `now`
    assert process_next_job("worker-1", now=now) is None
    # Claimable once time reaches `not_before`
    processed_future = process_next_job("worker-1", now=now + timedelta(minutes=6))
    assert processed_future is not None
    assert processed_future.pk == future_job.pk
    assert processed_future.status == Job.Status.SUCCEEDED
    assert seen == [{"seq": 1}, {"seq": 2}]


@pytest.mark.django_db
def test_job_enqueue_dedupe_key_inside_outer_transaction_does_not_poison() -> None:
    with transaction.atomic():
        first = enqueue("test.dedupe", {"v": 1}, dedupe_key="same-key")
        second = enqueue("test.dedupe", {"v": 2}, dedupe_key="same-key")
        other = enqueue("test.dedupe", {"v": 3}, dedupe_key="other-key")

    assert first.pk == second.pk
    assert second.payload == {"v": 1}
    assert other.pk != first.pk
    assert Job.objects.count() == 2


@pytest.mark.django_db
def test_job_enqueue_validates_max_attempts() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        enqueue("test.invalid", max_attempts=0)


@pytest.mark.django_db
def test_job_unknown_kind_fails_terminally() -> None:
    now = timezone.now()
    job = enqueue("missing.handler", {"a": 1}, not_before=now)
    processed = process_next_job("worker-1", now=now)

    assert processed is not None
    assert processed.pk == job.pk
    assert processed.status == Job.Status.FAILED
    assert processed.attempts == 1
    assert processed.last_error_code == "unknown_kind"
    assert processed.finished_at == now
    assert processed.claimed_at is None
    assert processed.claimed_by == ""


@pytest.mark.django_db
def test_job_exponential_backoff_and_max_attempts() -> None:
    kind = "test.always_fail"

    def boom(_payload: dict[str, Any]) -> None:
        raise RuntimeError("transient error")

    register_handler(kind, boom)
    try:
        t0 = timezone.now().replace(microsecond=0)
        enqueue(kind, {}, not_before=t0, max_attempts=3)

        # Attempt 1 -> requeued with 30s backoff
        r1 = process_next_job("w1", now=t0)
        assert r1 is not None
        assert r1.status == Job.Status.QUEUED
        assert r1.attempts == 1
        assert r1.last_error_code == "RuntimeError"
        assert r1.not_before == t0 + timedelta(seconds=30)
        assert r1.claimed_at is None
        assert r1.claimed_by == ""
        assert r1.finished_at is None

        # Not due at +29s
        assert claim_next_job("w1", now=t0 + timedelta(seconds=29)) is None

        # Attempt 2 at +30s -> requeued with 60s backoff
        t1 = t0 + timedelta(seconds=30)
        r2 = process_next_job("w1", now=t1)
        assert r2 is not None
        assert r2.status == Job.Status.QUEUED
        assert r2.attempts == 2
        assert r2.not_before == t1 + timedelta(seconds=60)

        # Attempt 3 at +90s -> terminal FAILED
        t2 = t1 + timedelta(seconds=60)
        r3 = process_next_job("w1", now=t2)
        assert r3 is not None
        assert r3.status == Job.Status.FAILED
        assert r3.attempts == 3
        assert r3.finished_at == t2
        assert r3.claimed_at is None
        assert r3.claimed_by == ""

        # Verify backoff cap at 3600s for high attempt counts
        capped_job = enqueue(kind, {}, not_before=t0, max_attempts=20)
        Job.objects.filter(pk=capped_job.pk).update(attempts=10)
        r_cap = process_next_job("w1", now=t0)
        assert r_cap is not None
        assert r_cap.status == Job.Status.QUEUED
        assert r_cap.not_before == t0 + timedelta(seconds=3600)
    finally:
        unregister_handler(kind)


@pytest.mark.django_db
def test_recover_hung_jobs_runs_the_final_failure_hook_for_each_job_it_fails(
    django_capture_on_commit_callbacks: Any,
) -> None:
    """A hung job with no attempts left is failed for good, so its kind's final-failure hook runs.

    A job it only requeues does not run the hook. Each hook gets its own job's payload.
    """
    kind = "test.hung_final_hook"
    hooked: list[dict[str, Any]] = []
    register_handler(kind, lambda _payload: None, on_final_failure=hooked.append)
    try:
        now = timezone.now()
        Job.objects.create(
            kind=kind,
            payload={"n": 1},
            status=Job.Status.RUNNING,
            attempts=4,
            max_attempts=5,
            claimed_at=now - timedelta(minutes=31),
            claimed_by="w1",
        )
        Job.objects.create(
            kind=kind,
            payload={"n": 2},
            status=Job.Status.RUNNING,
            attempts=4,
            max_attempts=5,
            claimed_at=now - timedelta(minutes=32),
            claimed_by="w2",
        )
        Job.objects.create(
            kind=kind,
            payload={"n": 3},
            status=Job.Status.RUNNING,
            attempts=1,
            max_attempts=5,
            claimed_at=now - timedelta(minutes=33),
            claimed_by="w3",
        )

        with django_capture_on_commit_callbacks(execute=True):
            recovered = recover_hung_jobs(now=now)

        assert recovered == 3
        assert hooked == [{"n": 2}, {"n": 1}]
    finally:
        unregister_handler(kind)


@pytest.mark.django_db
def test_recover_hung_jobs() -> None:
    now = timezone.now()
    fresh = Job.objects.create(
        kind="k",
        status=Job.Status.RUNNING,
        claimed_at=now - timedelta(minutes=10),
        claimed_by="w1",
    )
    hung_requeue = Job.objects.create(
        kind="k",
        status=Job.Status.RUNNING,
        attempts=1,
        max_attempts=5,
        claimed_at=now - timedelta(minutes=31),
        claimed_by="w1",
    )
    hung_exhausted = Job.objects.create(
        kind="k",
        status=Job.Status.RUNNING,
        attempts=4,
        max_attempts=5,
        claimed_at=now - timedelta(minutes=30),
        claimed_by="w2",
    )

    recovered = recover_hung_jobs(now=now)
    assert recovered == 2

    fresh.refresh_from_db()
    assert fresh.status == Job.Status.RUNNING
    assert fresh.claimed_by == "w1"

    hung_requeue.refresh_from_db()
    assert hung_requeue.status == Job.Status.QUEUED
    assert hung_requeue.attempts == 2
    assert hung_requeue.claimed_at is None
    assert hung_requeue.claimed_by == ""
    assert hung_requeue.not_before == now

    hung_exhausted.refresh_from_db()
    assert hung_exhausted.status == Job.Status.FAILED
    assert hung_exhausted.attempts == 5
    assert hung_exhausted.last_error_code == "hung_timeout"
    assert hung_exhausted.finished_at == now
    assert hung_exhausted.claimed_at is None
    assert hung_exhausted.claimed_by == ""


# ---------------------------------------------------------------------------
# 2. OutboundEmail durability, MIME, backoff, logging, and hung recovery
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_outbound_email_transaction_durability() -> None:
    assert queue_email(recipient=None, subject="Skip", body="Nope") is None
    assert queue_email(recipient="  ", subject="Skip", body="Nope") is None

    with pytest.raises(RuntimeError, match="abort"):
        with transaction.atomic():
            queue_email(recipient="rollback@example.edu", subject="Rolled back", body="Body")
            raise RuntimeError("abort")

    assert OutboundEmail.objects.count() == 0

    with transaction.atomic():
        queued = queue_email(
            recipient="committed@example.edu",
            subject="Committed",
            body="Plain body",
            html="<p>HTML body</p>",
            kind="test_kind",
        )
    assert queued is not None
    assert OutboundEmail.objects.count() == 1

    sent = process_next_outbound_email("email-worker")
    assert sent is not None
    assert sent.status == OutboundEmail.Status.SENT
    assert sent.sent_at is not None
    assert sent.claimed_at is None
    assert sent.claimed_by == ""
    [msg] = mail.outbox
    assert msg.to == ["committed@example.edu"]
    assert msg.subject == "Committed"
    assert msg.body == "Plain body"
    assert isinstance(msg, EmailMultiAlternatives)
    assert msg.alternatives == [("<p>HTML body</p>", "text/html")]


@pytest.mark.django_db
def test_outbound_email_dedupe_inside_transaction() -> None:
    with transaction.atomic():
        first = queue_email(
            recipient="a@example.edu",
            subject="One",
            body="Body 1",
            dedupe_key="welcome:1",
        )
        second = queue_email(
            recipient="a@example.edu",
            subject="Two",
            body="Body 2",
            dedupe_key="welcome:1",
        )
        third = queue_email(
            recipient="b@example.edu",
            subject="Three",
            body="Body 3",
            dedupe_key="welcome:2",
        )

    assert first is not None and second is not None and third is not None
    assert first.pk == second.pk
    assert third.pk != first.pk
    assert OutboundEmail.objects.count() == 2


@pytest.mark.django_db
def test_outbound_email_backoff_failure_and_safe_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    t0 = timezone.now().replace(microsecond=0)
    queued = queue_email(
        recipient="secret-learner@example.edu",
        subject="Update",
        body="Body",
        not_before=t0,
        max_attempts=2,
    )
    assert queued is not None

    with (
        mock.patch.object(
            EmailMultiAlternatives,
            "send",
            side_effect=OSError("550 relay denied for secret-learner@example.edu"),
        ),
        caplog.at_level(logging.ERROR, logger=notifications_logger.name),
    ):
        r1 = process_next_outbound_email("w1", now=t0)
        assert r1 is not None
        assert r1.status == OutboundEmail.Status.QUEUED
        assert r1.attempts == 1
        assert r1.last_error_code == "OSError"
        assert r1.not_before == t0 + timedelta(seconds=30)

        r2 = process_next_outbound_email("w1", now=t0 + timedelta(seconds=30))
        assert r2 is not None
        assert r2.status == OutboundEmail.Status.FAILED
        assert r2.attempts == 2
        assert r2.last_error_code == "OSError"
        assert r2.claimed_at is None
        assert r2.claimed_by == ""

    assert "OSError" in caplog.text
    assert "secret-learner@example.edu" not in caplog.text
    assert "550 relay denied" not in caplog.text


@pytest.mark.django_db
def test_recover_hung_outbound_emails() -> None:
    now = timezone.now()
    hung_requeue = OutboundEmail.objects.create(
        to="a@example.edu",
        subject="S",
        text="T",
        status=OutboundEmail.Status.RUNNING,
        attempts=0,
        max_attempts=3,
        claimed_at=now - timedelta(minutes=31),
        claimed_by="w1",
    )
    hung_fail = OutboundEmail.objects.create(
        to="b@example.edu",
        subject="S",
        text="T",
        status=OutboundEmail.Status.RUNNING,
        attempts=2,
        max_attempts=3,
        claimed_at=now - timedelta(minutes=30),
        claimed_by="w2",
    )

    assert recover_hung_outbound_emails(now=now) == 2

    hung_requeue.refresh_from_db()
    assert hung_requeue.status == OutboundEmail.Status.QUEUED
    assert hung_requeue.attempts == 1
    assert hung_requeue.claimed_at is None
    assert hung_requeue.claimed_by == ""
    assert hung_requeue.not_before == now

    hung_fail.refresh_from_db()
    assert hung_fail.status == OutboundEmail.Status.FAILED
    assert hung_fail.attempts == 3
    assert hung_fail.last_error_code == "hung_timeout"
    assert hung_fail.claimed_at is None
    assert hung_fail.claimed_by == ""


# ---------------------------------------------------------------------------
# 3. PostgreSQL SKIP LOCKED concurrency tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="requires PostgreSQL row-lock semantics",
)
def test_postgres_skip_locked_prevents_double_job_execution(race: Any) -> None:
    executed: list[int] = []
    kind = "test.pg_race"

    def handler(payload: dict[str, Any]) -> None:
        executed.append(int(payload["n"]))

    register_handler(kind, handler)
    try:
        job = enqueue(kind, {"n": 42})
        outcomes = race(
            lambda: process_next_job("pg-w1"),
            lambda: process_next_job("pg-w2"),
        )
        assert outcomes == [None, None]
        assert executed == [42]
        job.refresh_from_db()
        assert job.status == Job.Status.SUCCEEDED
    finally:
        unregister_handler(kind)


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="requires PostgreSQL row-lock semantics",
)
def test_postgres_skip_locked_prevents_double_email_send(race: Any) -> None:
    email = queue_email(
        recipient="race@example.edu",
        subject="Single send",
        body="Only once",
    )
    assert email is not None

    outcomes = race(
        lambda: process_next_outbound_email("pg-w1"),
        lambda: process_next_outbound_email("pg-w2"),
    )
    assert outcomes == [None, None]
    assert len(mail.outbox) == 1
    email.refresh_from_db()
    assert email.status == OutboundEmail.Status.SENT


# ---------------------------------------------------------------------------
# 4. Unified worker (fair round-robin, loop, heartbeat, periodic purge)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_engage_worker_once_fair_round_robin() -> None:
    order: list[str] = []
    kind = "test.order"

    def handler(payload: dict[str, Any]) -> None:
        order.append(f"job:{payload['i']}")

    register_handler(kind, handler)
    try:
        base = timezone.now() - timedelta(minutes=5)
        for i in range(15):
            enqueue(kind, {"i": i}, not_before=base + timedelta(seconds=i))
        for j in range(2):
            queue_email(
                recipient=f"u{j}@example.edu",
                subject=f"S{j}",
                body="B",
                not_before=base + timedelta(seconds=j),
            )

        orig_send = EmailMultiAlternatives.send

        def record_send(self: EmailMultiAlternatives, fail_silently: bool = False) -> int:
            order.append(f"email:{self.to[0]}")
            return orig_send(self, fail_silently=fail_silently)

        out = StringIO()
        with mock.patch.object(EmailMultiAlternatives, "send", record_send):
            call_command("engage_worker", "--once", stdout=out)

        # Budget is 10 per queue per round: first 10 jobs, then 2 emails, then remaining 5 jobs.
        assert order[:10] == [f"job:{i}" for i in range(10)]
        assert order[10:12] == ["email:u0@example.edu", "email:u1@example.edu"]
        assert order[12:] == [f"job:{i}" for i in range(10, 15)]
        assert "Drained 0 sync, 0 AGS, 15 job(s), 2 email(s)." in out.getvalue()
    finally:
        unregister_handler(kind)


@pytest.mark.django_db
def test_engage_worker_loop_heartbeat_periodic_purge_and_sigterm(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    heartbeat = tmp_path / "worker-heartbeat"
    monkeypatch.setattr(engage_worker, "WORKER_HEARTBEAT_PATH", str(heartbeat))

    # Create a stale succeeded job that periodic purge should remove.
    old_job = Job.objects.create(
        kind="test.old",
        status=Job.Status.SUCCEEDED,
        finished_at=timezone.now() - timedelta(days=35),
    )

    kind = "test.loop_stop"
    calls = 0

    def work_handler(_payload: dict[str, Any]) -> None:
        nonlocal calls
        calls += 1

    register_handler(kind, work_handler)
    try:
        enqueue(kind, {})
        # First monotonic() call sets last_purge_at=0.0; second call returns 3601.0 -> purge runs.
        mono_values = iter([0.0, 3601.0, 3602.0])
        monkeypatch.setattr(worker_module.time, "monotonic", lambda: next(mono_values, 3602.0))

        def stop_on_sleep(_seconds: float) -> None:
            os.kill(os.getpid(), signal.SIGTERM)

        monkeypatch.setattr(worker_module.time, "sleep", stop_on_sleep)

        out = StringIO()
        call_command(
            "engage_worker",
            "--loop",
            "--interval",
            "1",
            "--purge-interval",
            "3600",
            stdout=out,
        )

        assert calls == 1
        assert heartbeat.exists()
        assert time.time() - heartbeat.stat().st_mtime < 60
        assert not Job.objects.filter(pk=old_job.pk).exists()
        assert "Engage worker stopped." in out.getvalue()
    finally:
        unregister_handler(kind)


# ---------------------------------------------------------------------------
# 5. engage_purge_expired for Job and OutboundEmail
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_engage_purge_expired_purges_old_terminal_jobs_and_emails() -> None:
    now = timezone.now()
    stale = now - timedelta(days=35)
    recent = now - timedelta(days=5)

    old_job_ok = Job.objects.create(kind="k", status=Job.Status.SUCCEEDED, finished_at=stale)
    old_job_fail = Job.objects.create(kind="k", status=Job.Status.FAILED, finished_at=stale)
    recent_job = Job.objects.create(kind="k", status=Job.Status.SUCCEEDED, finished_at=recent)
    queued_job = Job.objects.create(kind="k", status=Job.Status.QUEUED)

    old_email_sent = OutboundEmail.objects.create(
        to="a@example.edu", subject="S", text="T", status=OutboundEmail.Status.SENT
    )
    OutboundEmail.objects.filter(pk=old_email_sent.pk).update(updated_at=stale)
    old_email_fail = OutboundEmail.objects.create(
        to="b@example.edu", subject="S", text="T", status=OutboundEmail.Status.FAILED
    )
    OutboundEmail.objects.filter(pk=old_email_fail.pk).update(updated_at=stale)
    recent_email = OutboundEmail.objects.create(
        to="c@example.edu", subject="S", text="T", status=OutboundEmail.Status.SENT
    )
    OutboundEmail.objects.filter(pk=recent_email.pk).update(updated_at=recent)
    queued_email = OutboundEmail.objects.create(
        to="d@example.edu", subject="S", text="T", status=OutboundEmail.Status.QUEUED
    )
    OutboundEmail.objects.filter(pk=queued_email.pk).update(updated_at=stale)

    out = StringIO()
    call_command("engage_purge_expired", stdout=out)
    output = out.getvalue()

    assert "Job: 2 row(s) purged." in output
    assert "OutboundEmail: 2 row(s) purged." in output

    assert not Job.objects.filter(pk__in=[old_job_ok.pk, old_job_fail.pk]).exists()
    assert Job.objects.filter(pk__in=[recent_job.pk, queued_job.pk]).exists()

    assert not OutboundEmail.objects.filter(pk__in=[old_email_sent.pk, old_email_fail.pk]).exists()
    assert OutboundEmail.objects.filter(pk__in=[recent_email.pk, queued_email.pk]).exists()


# ---------------------------------------------------------------------------
# 6. /healthz and /healthz?detail=1
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_healthz_plain_and_detail_permissions_and_queue_lag(client: Any) -> None:
    # Anonymous GET /healthz -> zero DB queries
    with CaptureQueriesContext(connection) as queries:
        res = client.get("/healthz")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
    assert len(queries) == 0

    # Anonymous GET /healthz?detail=1 -> zero DB queries, no queue data
    with CaptureQueriesContext(connection) as queries:
        res_anon_detail = client.get("/healthz?detail=1")
    assert res_anon_detail.status_code == 200
    assert res_anon_detail.json() == {"status": "ok"}
    assert len(queries) == 0

    # Authenticated non-staff -> plain {"status": "ok"}
    learner = User.objects.create_user(email="learner-hz@example.edu", is_staff=False)
    client.force_login(learner)
    res_learner = client.get("/healthz?detail=1")
    assert res_learner.status_code == 200
    assert res_learner.json() == {"status": "ok"}

    # Staff user with empty queues -> oldest_queued_age_seconds is None
    staff = User.objects.create_user(email="staff-hz@example.edu", is_staff=True)
    client.force_login(staff)
    res_empty = client.get("/healthz?detail=1")
    assert res_empty.status_code == 200
    assert res_empty.json() == {
        "status": "ok",
        "queues": {
            "sync": {"queued": 0, "running": 0, "failed": 0, "oldest_queued_age_seconds": None},
            "ags": {"queued": 0, "running": 0, "failed": 0, "oldest_queued_age_seconds": None},
            "jobs": {"queued": 0, "running": 0, "failed": 0, "oldest_queued_age_seconds": None},
            "email": {"queued": 0, "running": 0, "failed": 0, "oldest_queued_age_seconds": None},
        },
    }

    # Populate all four queues
    now = timezone.now()
    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Health Connector",
        base_url="https://lms.example.edu",
        client_id="hz-client",
        client_secret_env="HZ_SECRET",
    )
    course = Course.objects.create(connector=connector, external_id="course-hz")
    sj = SyncJob.objects.create(connector=connector, course=course, status=SyncJob.Status.QUEUED)
    SyncJob.objects.filter(pk=sj.pk).update(created_at=now - timedelta(seconds=120))

    org = Organization.objects.create(slug="hz-org", name="HZ Org", created_by=staff)
    from engage.events.models import Event

    event = Event.objects.create(
        organization=org,
        creator=staff,
        title="HZ Event",
        starts_at=now + timedelta(hours=1),
        ends_at=now + timedelta(hours=2),
    )
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="hz-lti",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="hz-dep")
    ctx = LTIContext.objects.create(deployment=dep, context_id="hz-ctx", title="HZ")
    li = EventLineItem.objects.create(
        event=event,
        context=ctx,
        lineitem_url="https://lms.example.edu/ags/1",
        status=EventLineItem.Status.ACTIVE,
    )
    AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now,
        status=AgsScoreJob.Status.RUNNING,
    )

    j_queued = Job.objects.create(kind="k", status=Job.Status.QUEUED)
    Job.objects.filter(pk=j_queued.pk).update(created_at=now - timedelta(seconds=45))
    Job.objects.create(kind="k", status=Job.Status.FAILED)

    e_queued = OutboundEmail.objects.create(
        to="q@example.edu", subject="S", text="T", status=OutboundEmail.Status.QUEUED
    )
    OutboundEmail.objects.filter(pk=e_queued.pk).update(created_at=now - timedelta(seconds=15))
    OutboundEmail.objects.create(
        to="r@example.edu", subject="S", text="T", status=OutboundEmail.Status.RUNNING
    )

    res_populated = client.get("/healthz?detail=1")
    assert res_populated.status_code == 200
    body = res_populated.json()
    assert body["status"] == "ok"
    queues = body["queues"]
    assert queues["sync"]["queued"] == 1
    assert queues["sync"]["oldest_queued_age_seconds"] >= 119.0
    assert queues["ags"]["running"] == 1
    assert queues["ags"]["oldest_queued_age_seconds"] is None
    assert queues["jobs"]["queued"] == 1
    assert queues["jobs"]["failed"] == 1
    assert queues["jobs"]["oldest_queued_age_seconds"] >= 44.0
    assert queues["email"]["queued"] == 1
    assert queues["email"]["running"] == 1
    assert queues["email"]["oldest_queued_age_seconds"] >= 14.0


# ---------------------------------------------------------------------------
# 7. Edge-case coverage (validation, stale claims, retry reset, SIGQUIT, DB recovery)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_dedupe_key_validation_and_retry_clears_last_error_code() -> None:
    for bad_key in ("", "k" * 256):
        with pytest.raises(ValueError, match="dedupe_key"):
            enqueue("test.bad_dedupe", dedupe_key=bad_key)
        with pytest.raises(ValueError, match="dedupe_key"):
            queue_email(recipient="u@example.edu", subject="S", body="B", dedupe_key=bad_key)

    kind = "test.flaky_once"
    attempts_seen = 0

    def flaky(_payload: dict[str, Any]) -> None:
        nonlocal attempts_seen
        attempts_seen += 1
        if attempts_seen == 1:
            raise TimeoutError("transient timeout")

    register_handler(kind, flaky)
    try:
        t0 = timezone.now().replace(microsecond=0)
        job = enqueue(kind, {}, not_before=t0, max_attempts=3)

        first = process_next_job("w1", now=t0)
        assert first is not None
        assert first.status == Job.Status.QUEUED
        assert first.last_error_code == "TimeoutError"

        second = process_next_job("w1", now=t0 + timedelta(seconds=30))
        assert second is not None
        assert second.pk == job.pk
        assert second.status == Job.Status.SUCCEEDED
        assert second.last_error_code == ""
    finally:
        unregister_handler(kind)


@pytest.mark.django_db
def test_stale_claim_protection_leaves_reclaimed_job_and_email_untouched() -> None:
    # 1. Job reclaimed mid-execution (success and failure paths)
    kind = "test.reclaim"
    reclaim_mode = "success"

    def handler(payload: dict[str, Any]) -> None:
        Job.objects.filter(pk=payload["id"]).update(
            status=Job.Status.QUEUED,
            claimed_at=None,
            claimed_by="w2",
        )
        if reclaim_mode == "fail":
            raise RuntimeError("late failure")

    register_handler(kind, handler)
    try:
        j1 = enqueue(kind, {})
        Job.objects.filter(pk=j1.pk).update(payload={"id": str(j1.pk)})
        res1 = process_next_job("w1")
        assert res1 is not None
        j1.refresh_from_db()
        assert j1.status == Job.Status.QUEUED
        assert j1.claimed_by == "w2"
        assert j1.finished_at is None

        reclaim_mode = "fail"
        Job.objects.filter(pk=j1.pk).update(claimed_by="")
        res2 = process_next_job("w1")
        assert res2 is not None
        j1.refresh_from_db()
        assert j1.status == Job.Status.QUEUED
        assert j1.claimed_by == "w2"
        assert j1.attempts == 0
    finally:
        unregister_handler(kind)

    # 2. OutboundEmail reclaimed mid-send (success and failure paths)
    e1 = queue_email(recipient="stale@example.edu", subject="S", body="B")
    assert e1 is not None

    def hijack_and_succeed(self: EmailMultiAlternatives, fail_silently: bool = False) -> int:
        OutboundEmail.objects.filter(pk=e1.pk).update(
            status=OutboundEmail.Status.QUEUED,
            claimed_at=None,
            claimed_by="w2",
        )
        return 1

    with mock.patch.object(EmailMultiAlternatives, "send", hijack_and_succeed):
        process_next_outbound_email("w1")
    e1.refresh_from_db()
    assert e1.status == OutboundEmail.Status.QUEUED
    assert e1.claimed_by == "w2"
    assert e1.sent_at is None

    OutboundEmail.objects.filter(pk=e1.pk).update(claimed_by="")

    def hijack_and_fail(self: EmailMultiAlternatives, fail_silently: bool = False) -> int:
        OutboundEmail.objects.filter(pk=e1.pk).update(
            status=OutboundEmail.Status.QUEUED,
            claimed_at=None,
            claimed_by="w2",
        )
        raise OSError("smtp error")

    with mock.patch.object(EmailMultiAlternatives, "send", hijack_and_fail):
        process_next_outbound_email("w1")
    e1.refresh_from_db()
    assert e1.status == OutboundEmail.Status.QUEUED
    assert e1.claimed_by == "w2"
    assert e1.attempts == 0


@pytest.mark.django_db
def test_engage_worker_once_drains_all_four_queues_and_validates_flags() -> None:
    with pytest.raises(CommandError, match="Specify either --once or --loop"):
        call_command("engage_worker", "--once", "--loop")
    with pytest.raises(CommandError, match="Please specify --once or --loop"):
        call_command("engage_worker")
    with pytest.raises(CommandError, match="--interval"):
        call_command("engage_worker", "--once", "--interval", "0")
    with pytest.raises(CommandError, match="--purge-interval"):
        call_command("engage_worker", "--once", "--purge-interval", "-1")

    now = timezone.now()
    staff = User.objects.create_user(email="w4-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(email="w4-learner@example.edu")
    org = Organization.objects.create(slug="w4-org", name="W4 Org", created_by=staff)
    Membership.objects.create(organization=org, user=learner, state=Membership.State.ACTIVE)

    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="W4 Connector",
        base_url="https://lms.example.edu",
        client_id="w4-client",
        client_secret_env="W4_SECRET",
    )
    program = Program.objects.create(name="W4 Program")
    sync_job = SyncJob.objects.create(
        connector=connector,
        program=program,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )

    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="w4-lti",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="w4-dep")
    ctx = LTIContext.objects.create(deployment=dep, context_id="w4-ctx", title="W4")
    Course.objects.create(connector=connector, external_id="w4-course", lti_context=ctx, space=org)
    LTIIdentity.objects.create(registration=reg, subject="w4-sub", user=learner)
    event = Event.objects.create(
        organization=org,
        creator=staff,
        title="W4 Event",
        starts_at=now + timedelta(hours=1),
        ends_at=now + timedelta(hours=2),
    )
    li = EventLineItem.objects.create(
        event=event,
        context=ctx,
        lineitem_url="https://lms.example.edu/ags/w4",
        status=EventLineItem.Status.ACTIVE,
    )
    ags_job = AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now,
        not_before=now,
    )

    kind = "test.w4_job"
    ran: list[dict[str, Any]] = []
    register_handler(kind, ran.append)
    try:
        bg_job = enqueue(kind, {"ok": True}, not_before=now)
        email = queue_email(
            recipient="w4@example.edu",
            subject="All 4",
            body="Body",
            not_before=now,
        )
        assert email is not None

        out = StringIO()
        with mock.patch(
            "engage.lti.ags.advantage_request",
            return_value=AdvantageResponse(status_code=200, headers={}, body=b"{}"),
        ):
            call_command("engage_worker", "--once", stdout=out)

        sync_job.refresh_from_db()
        ags_job.refresh_from_db()
        bg_job.refresh_from_db()
        email.refresh_from_db()
        assert sync_job.status == SyncJob.Status.SUCCEEDED
        assert ags_job.status == AgsScoreJob.Status.SUCCEEDED
        assert bg_job.status == Job.Status.SUCCEEDED
        assert email.status == OutboundEmail.Status.SENT
        assert ran == [{"ok": True}]
        assert "Drained 1 sync, 1 AGS, 1 job(s), 1 email(s)." in out.getvalue()
    finally:
        unregister_handler(kind)


@pytest.mark.django_db
def test_failing_queue_is_logged_by_class_name_and_other_queues_still_drain(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An unexpected error in one queue is logged by class name only; the others still drain."""
    now = timezone.now()
    kind = "test.isolation_job"
    ran: list[dict[str, Any]] = []
    register_handler(kind, ran.append)
    try:
        bg_job = enqueue(kind, {"ok": True}, not_before=now)
        email = queue_email(
            recipient="isolation@example.edu", subject="Isolation", body="Body", not_before=now
        )
        assert email is not None

        def broken_ags() -> None:
            raise RuntimeError("upstream refused https://lms.example.test/?token=secret-token-1")

        monkeypatch.setattr(worker_module, "process_next_ags_score_job", broken_ags)
        with caplog.at_level(logging.ERROR, logger=worker_module.logger.name):
            counts = worker_module.drain_all_queues("w-isolation")

        bg_job.refresh_from_db()
        email.refresh_from_db()
        assert bg_job.status == Job.Status.SUCCEEDED
        assert email.status == OutboundEmail.Status.SENT
        assert ran == [{"ok": True}]
        # The AGS queue raises in round one, and again in round two because round one drained
        # other items. Each raised turn is counted and logged.
        assert (counts.ags, counts.jobs, counts.email, counts.failures) == (0, 1, 1, 2)
        assert "Worker AGS queue failed (RuntimeError)" in caplog.text
        assert "secret-token-1" not in caplog.text
    finally:
        unregister_handler(kind)


@pytest.mark.django_db
def test_failing_recovery_step_is_logged_and_enqueue_still_runs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A recovery step that raises is logged and counted; the remaining steps still run."""
    calls: list[str] = []

    def broken_recovery() -> int:
        calls.append("recover_hung_outbound_emails")
        raise OSError("could not reach https://internal.example.test/mail")

    def spy_enqueue() -> list[SyncJob]:
        calls.append("enqueue_due")
        return []

    monkeypatch.setattr(worker_module, "recover_hung_outbound_emails", broken_recovery)
    monkeypatch.setattr(worker_module, "enqueue_due", spy_enqueue)
    recovery = worker_module.DrainCounts()
    with caplog.at_level(logging.ERROR, logger=worker_module.logger.name):
        assert worker_module.recover_and_enqueue(recovery) == []

    assert calls == ["recover_hung_outbound_emails", "enqueue_due"]
    assert recovery.failures == 1
    assert "Worker recover_hung_outbound_emails failed (OSError)" in caplog.text
    assert "internal.example.test" not in caplog.text


@pytest.mark.django_db
def test_keyboard_interrupt_is_not_swallowed_by_queue_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Queue isolation catches Exception only, so an operator interrupt still stops the drain."""

    def interrupted() -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(worker_module, "process_next_ags_score_job", interrupted)
    with pytest.raises(KeyboardInterrupt):
        worker_module.drain_all_queues("w-interrupt")


@pytest.mark.django_db
def test_worker_and_sync_once_drain_then_exit_nonzero_when_a_step_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both --once commands still drain the other queues, then fail so cron and CI notice."""

    def broken_ags() -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(worker_module, "process_next_ags_score_job", broken_ags)
    now = timezone.now()
    for command in ("engage_worker", "engage_sync"):
        email = queue_email(
            recipient=f"{command}-fail@example.edu", subject="Once", body="Body", not_before=now
        )
        assert email is not None
        with pytest.raises(CommandError, match="worker step"):
            call_command(command, "--once", stdout=StringIO())
        email.refresh_from_db()
        assert email.status == OutboundEmail.Status.SENT


@pytest.mark.django_db
def test_worker_loop_handles_sigquit_and_recovers_db_without_false_heartbeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not hasattr(signal, "SIGQUIT"):
        pytest.skip("SIGQUIT unavailable on this platform")

    beats: list[str] = []
    closed_calls: list[str] = []
    attempt = 0

    def fake_recover() -> list[SyncJob]:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            raise OSError("db connection dropped")
        return []

    def fake_close() -> None:
        closed_calls.append("closed")

    def fake_sleep(_seconds: float) -> None:
        if attempt >= 2:
            os.kill(os.getpid(), signal.SIGQUIT)

    monkeypatch.setattr(worker_module, "recover_and_enqueue", fake_recover)
    monkeypatch.setattr(worker_module, "_close_unusable_connections", fake_close)
    monkeypatch.setattr(worker_module.time, "sleep", fake_sleep)

    stopped = False

    def mark_stopped() -> None:
        nonlocal stopped
        stopped = True

    worker_module.run_worker_loop(
        "w-sigquit",
        interval=1,
        purge_interval=0,
        heartbeat_fn=lambda: beats.append("beat"),
        on_stop=mark_stopped,
    )

    assert stopped is True
    # Startup beat + 1 post-recovery beat (failed attempt 1 did NOT beat).
    assert len(beats) == 2
    # Iteration 1 pre-call + Iteration 1 except-call + Iteration 2 pre-call.
    assert len(closed_calls) == 3


@pytest.mark.django_db
def test_worker_loop_failures_log_the_class_at_error_and_the_traceback_at_debug(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Outer-loop failures match queue failures: class name at ERROR, traceback only at DEBUG.

    Both the loop iteration and the periodic purge fail in one iteration. Their messages carry
    URLs with tokens, which must not reach an ERROR line.
    """
    if not hasattr(signal, "SIGQUIT"):
        pytest.skip("SIGQUIT unavailable on this platform")

    def broken_recover() -> list[SyncJob]:
        raise OSError("database dropped https://lms.example.test/?token=secret-iteration")

    def broken_purge(*_args: object) -> None:
        raise RuntimeError("purge failed for https://lms.example.test/?token=secret-purge")

    def fake_sleep(_seconds: float) -> None:
        os.kill(os.getpid(), signal.SIGQUIT)

    # The first reading starts the purge clock at zero, and every later reading is ten seconds on,
    # so the purge runs in the first iteration.
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(worker_module, "recover_and_enqueue", broken_recover)
    monkeypatch.setattr(
        worker_module, "drain_all_queues", lambda *_a, **_k: worker_module.DrainCounts()
    )
    monkeypatch.setattr(worker_module, "_close_unusable_connections", lambda: None)
    monkeypatch.setattr(worker_module, "call_command", broken_purge)
    monkeypatch.setattr(worker_module.time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(worker_module.time, "sleep", fake_sleep)

    caplog.set_level(logging.DEBUG, logger=worker_module.logger.name)
    worker_module.run_worker_loop("w-outer", interval=1, purge_interval=1)

    error_records = [record for record in caplog.records if record.levelno >= logging.ERROR]
    messages = [record.getMessage() for record in error_records]
    assert messages == [
        "Worker loop iteration failed (OSError)",
        "Worker engage_purge_expired failed (RuntimeError)",
    ]
    assert all(record.exc_info is None for record in error_records)
    assert "secret-" not in "\n".join(messages)
    # The traceback is still written, at DEBUG, for the people who need it.
    debug_tracebacks = [
        record for record in caplog.records if record.levelno == logging.DEBUG and record.exc_info
    ]
    assert len(debug_tracebacks) == 2


@pytest.mark.django_db
def test_healthz_excludes_future_not_before_and_disabled_connector_from_lag(client: Any) -> None:
    staff = User.objects.create_user(email="lag-staff@example.edu", is_staff=True)
    client.force_login(staff)

    now = timezone.now()
    future = now + timedelta(minutes=10)

    disabled_conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Disabled Conn",
        base_url="https://lms.example.edu",
        client_id="lag-client",
        client_secret_env="LAG_SECRET",
        enabled=False,
    )
    course = Course.objects.create(connector=disabled_conn, external_id="lag-course")
    sj = SyncJob.objects.create(
        connector=disabled_conn,
        course=course,
        status=SyncJob.Status.QUEUED,
        not_before=now - timedelta(minutes=5),
    )
    SyncJob.objects.filter(pk=sj.pk).update(created_at=now - timedelta(minutes=5))

    j_future = Job.objects.create(kind="k", status=Job.Status.QUEUED, not_before=future)
    Job.objects.filter(pk=j_future.pk).update(created_at=now - timedelta(minutes=5))

    e_future = OutboundEmail.objects.create(
        to="future@example.edu",
        subject="Future",
        text="Body",
        status=OutboundEmail.Status.QUEUED,
        not_before=future,
    )
    OutboundEmail.objects.filter(pk=e_future.pk).update(created_at=now - timedelta(minutes=5))

    res = client.get("/healthz?detail=1")
    assert res.status_code == 200
    queues = res.json()["queues"]
    assert queues["sync"]["queued"] == 1
    assert queues["sync"]["oldest_queued_age_seconds"] is None
    assert queues["jobs"]["queued"] == 1
    assert queues["jobs"]["oldest_queued_age_seconds"] is None
    assert queues["email"]["queued"] == 1
    assert queues["email"]["oldest_queued_age_seconds"] is None


@pytest.mark.django_db
def test_event_registration_email_links_outbound_email_user() -> None:
    staff = User.objects.create_user(email="ev-staff@example.edu", is_staff=True)
    learner = User.objects.create_user(email="ev-learner@example.edu")
    org = Organization.objects.create(slug="ev-org", name="Event Org", created_by=staff)
    now = timezone.now()
    event = Event.objects.create(
        organization=org,
        creator=staff,
        title="Launch Party",
        status=Event.Status.PUBLISHED,
        starts_at=now + timedelta(hours=2),
        ends_at=now + timedelta(hours=4),
    )
    register_for_event(event, learner)

    queued = OutboundEmail.objects.get(to=learner.email)
    assert queued.kind == "registration_confirmed"
    assert queued.user_id == learner.pk


@pytest.mark.django_db
def test_final_failure_hook_runs_once_and_its_own_errors_stay_inside() -> None:
    """The hook sees a payload only when its job fails for good, and a hook error is logged."""
    kind = "test.final_hook"
    hooked: list[dict[str, Any]] = []

    def failing(payload: dict[str, Any]) -> None:
        raise RuntimeError("delivery refused")

    def hook(payload: dict[str, Any]) -> None:
        hooked.append(payload)
        raise RuntimeError("hook broke")

    register_handler(kind, failing, on_final_failure=hook)
    try:
        t0 = timezone.now()
        job = enqueue(kind, {"n": 1}, not_before=t0, max_attempts=2)

        process_next_job("w1", now=t0)
        assert hooked == []
        assert Job.objects.get(pk=job.pk).status == Job.Status.QUEUED

        failed = process_next_job("w1", now=t0 + timedelta(hours=1))

        assert failed is not None
        assert failed.status == Job.Status.FAILED
        assert hooked == [{"n": 1}]
        assert process_next_job("w1", now=t0 + timedelta(hours=2)) is None
        assert hooked == [{"n": 1}]
    finally:
        unregister_handler(kind)

"""How an import moves from step to step, and which job may write at any moment."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import timedelta
from itertools import chain, repeat
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError, connection
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.imports import jobs, records, services
from engage.imports.models import ImportBatch, ImportRow, ImportUpload
from engage.imports.services import (
    cancel_batch,
    create_batch,
    read_again,
    set_mapping,
)
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.jobs.worker import drain_all_queues
from engage.notifications.services import queue_email
from engage.organizations.models import Organization
from imports_support import start_apply

CLUBS = "source_id,name,about\nc-1,Chess,Old\nc-2,Go,New\nc-3,Bridge,Newest\n"

_race_guarantee = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs two connections at the same time, so PostgreSQL only",
)


@pytest.fixture
def staff(db: None) -> User:
    """The staff member who uploads files."""
    return User.objects.create_user(email="imp-staff@example.edu", is_staff=True)


def upload(staff: User, text: str = CLUBS, **extra: Any) -> ImportBatch:
    """Upload a club file without running its job."""
    options: dict[str, Any] = {"kind": "clubs", "source_key": "old", "source_label": "Old"}
    return create_batch(
        staff, upload=SimpleUploadedFile("Clubs 2024.csv", text.encode()), **options | extra
    )


def advance(batch: ImportBatch) -> ImportBatch:
    """Run the queued jobs and return the batch as it is now."""
    run_pending_jobs()
    batch.refresh_from_db()
    return batch


def validated(staff: User, text: str = CLUBS, **extra: Any) -> ImportBatch:
    """Take a file as far as staff can review it."""
    batch = advance(upload(staff, text, **extra))
    assert batch.status == "uploaded", batch.error_message
    batch = advance(set_mapping(staff, batch, batch.mapping))
    assert batch.status == "validated", batch.error_message
    return batch


def _crash(*args: Any, **kwargs: Any) -> None:
    raise RuntimeError("secret value")


def fail_every_job(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, crash: Callable[..., Any] = _crash
) -> None:
    """Make a step crash each time until its job has failed for good."""
    monkeypatch.setattr(module, name, crash)
    while Job.objects.filter(status=Job.Status.QUEUED).exists():
        Job.objects.filter(status=Job.Status.QUEUED).update(not_before=timezone.now())
        run_pending_jobs()
    monkeypatch.undo()


# From step to step


def test_a_file_goes_from_upload_to_applied(staff: User) -> None:
    batch = upload(staff)
    assert (batch.status, batch.attempt, batch.original_filename) == (
        "reading",
        1,
        "Clubs 2024.csv",
    )

    batch = advance(batch)
    assert batch.status == "uploaded"
    assert batch.headers == ["source_id", "name", "about"]
    assert batch.mapping == {"source_id": "source_id", "name": "name"}

    batch = advance(set_mapping(staff, batch, {**batch.mapping, "about": "description"}))
    assert batch.status == "validated"
    assert batch.counts == {
        "create": 3,
        "update": 0,
        "unchanged": 0,
        "skip": 0,
        "error": 0,
        "officer_pending": 0,
        "remarks": 0,
        "written": 0,
    }
    assert not Organization.objects.exists()
    assert ImportUpload.objects.filter(pk=batch.pk).exists()

    batch = advance(start_apply(staff, batch))
    assert batch.status == "applied"
    assert batch.applied_at == batch.finished_at is not None
    assert Organization.objects.get(name="Chess").description == "Old"
    assert not ImportUpload.objects.exists()
    changes = {"kind": "clubs", "source": "old", "counts": batch.counts}
    assert list(
        AuditEvent.objects.filter(action__startswith="import.")
        .order_by("at")
        .values_list("action", "actor", "changes")
    ) == [
        ("import.created", staff.pk, {"kind": "clubs", "source": "old"}),
        ("import.validated", staff.pk, {**changes, "counts": {**batch.counts, "written": 0}}),
        ("import.applied", staff.pk, changes),
    ]


def test_the_next_file_of_a_source_starts_with_the_columns_chosen_last_time(staff: User) -> None:
    first = advance(upload(staff))
    chosen = {"source_id": "source_id", "about": "name", "name": ""}
    set_mapping(staff, first, chosen)
    other = advance(upload(staff, source_key="other", source_label="Other"))
    again = advance(upload(staff))

    # A column that was left out stays out, although its name is that of a field.
    assert again.mapping == chosen
    assert other.mapping == {"source_id": "source_id", "name": "name"}

    # A column that is new gets a suggestion. One that the request does not name is left out too.
    wider = "source_id,name,about,slug\nc-1,Chess,Old,chess\n"
    more = advance(upload(staff, wider))
    assert more.mapping == {**chosen, "slug": "slug"}
    set_mapping(staff, more, {"source_id": "source_id", "about": "name"})
    assert advance(upload(staff, wider)).mapping == {**chosen, "slug": ""}


def test_a_column_that_is_left_out_is_never_stored(staff: User) -> None:
    """Also not for a row with an error, which keeps what the file says."""
    batch = advance(upload(staff, "source_id,name,about\nc-1,,Private\nc-2,Go,Private\n"))
    chosen = {"source_id": "source_id", "name": "name", "about": ""}

    batch = advance(set_mapping(staff, batch, chosen))

    assert batch.mapping == chosen
    assert [row.values for row in batch.rows.order_by("row_number")] == [
        {"source_id": "c-1"},
        {"source_id": "c-2", "name": "Go"},
    ]


def test_changing_the_columns_and_changing_them_back_checks_the_rows_each_time(
    staff: User,
) -> None:
    """A job key made from the columns would match a finished job, and the check would never run."""
    batch = advance(upload(staff))
    by_name = {"source_id": "source_id", "name": "name"}
    by_about = {"source_id": "source_id", "about": "name"}

    seen = []
    for mapping in (by_name, by_about, by_name):
        batch = advance(set_mapping(staff, batch, mapping))
        seen.append((batch.status, batch.rows.get(row_number=2).values["name"], batch.rows.count()))

    assert seen == [("validated", "Chess", 3), ("validated", "Old", 3), ("validated", "Chess", 3)]


@pytest.mark.parametrize(
    ("mapping", "message"),
    [
        ({"source_id": "source_id", "about": ""}, "Choose a column for: name"),
        ({"source_id": "source_id", "name": "name", "about": "name"}, "same field"),
        ({"source_id": "source_id", "name": "name", "about": "owner"}, "does not exist"),
        ({"source_id": "source_id", "name": "name", "nope": "slug"}, "does not have"),
    ],
)
def test_columns_that_cannot_be_used_are_refused(
    staff: User, mapping: dict[str, str], message: str
) -> None:
    batch = advance(upload(staff))

    with pytest.raises(ValidationError, match=message):
        set_mapping(staff, batch, mapping)

    batch.refresh_from_db()
    assert (batch.status, batch.attempt) == ("uploaded", 1)


def test_an_upload_is_checked_before_it_is_stored(staff: User) -> None:
    big = SimpleUploadedFile("big.csv", b"x" * (5 * 1024 * 1024 + 1))
    old = SimpleUploadedFile("old.xls", b"\xd0\xcf\x11\xe0" + b"\0" * 100)
    options: dict[str, Any] = {"source_key": "old", "source_label": "Old"}

    with pytest.raises(ValidationError, match="over 5 MB"):
        create_batch(staff, kind="clubs", upload=big, **options)
    with pytest.raises(ValidationError, match="password"):
        create_batch(staff, kind="clubs", upload=old, **options)
    with pytest.raises(ValidationError, match="cannot be imported"):
        create_batch(staff, kind="rooms", upload=big, **options)

    assert not ImportBatch.objects.exists()
    assert not Job.objects.exists()


def test_the_file_never_goes_into_media_storage(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("an import wrote to media storage")

    monkeypatch.setattr("django.core.files.storage.base.Storage.save", refuse)

    assert advance(start_apply(staff, validated(staff))).status == "applied"


@pytest.mark.parametrize("account", [{"is_staff": False}, {"is_staff": True, "is_active": False}])
def test_only_open_staff_accounts_can_run_an_import(staff: User, account: dict[str, bool]) -> None:
    batch = validated(staff)
    actor = User.objects.create_user(email="other@example.edu", **account)

    for call in (
        lambda: upload(actor),
        lambda: read_again(actor, batch),
        lambda: set_mapping(actor, batch, batch.mapping),
        lambda: start_apply(actor, batch),
        lambda: cancel_batch(actor, batch),
    ):
        with pytest.raises(PermissionDenied):
            call()

    batch.refresh_from_db()
    assert (batch.status, batch.attempt) == ("validated", 2)


@pytest.mark.parametrize("step", ["check", "apply"])
def test_a_job_stops_when_the_person_who_started_it_is_no_longer_staff(
    staff: User, step: str
) -> None:
    batch = validated(staff)
    if step == "check":
        set_mapping(staff, batch, batch.mapping)
    else:
        start_apply(staff, batch)
    User.objects.filter(pk=staff.pk).update(is_staff=False)

    batch = advance(batch)

    assert batch.status == "failed"
    assert "no longer campus staff" in batch.error_message
    assert not Organization.objects.exists()


@pytest.mark.parametrize("who_left", ["uploader", "colleague"])
def test_the_check_runs_in_the_name_of_the_person_who_chose_the_columns(
    staff: User, who_left: str
) -> None:
    colleague = User.objects.create_user(email="colleague@example.edu", is_staff=True)
    batch = advance(upload(staff))
    batch = set_mapping(colleague, batch, batch.mapping)
    left = staff if who_left == "uploader" else colleague
    User.objects.filter(pk=left.pk).update(is_staff=False)

    batch = advance(batch)

    checked = AuditEvent.objects.filter(action="import.validated", actor=colleague)
    if who_left == "uploader":
        assert (batch.status, checked.count()) == ("validated", 1)
    else:
        assert (batch.status, checked.count()) == ("failed", 0)
        assert "no longer campus staff" in batch.error_message


# Failures


def test_a_file_that_cannot_be_read_fails_at_once_and_can_be_read_again(staff: User) -> None:
    batch = advance(upload(staff, "source_id,source_id\n1,2\n"))

    assert batch.status == "failed"
    assert "same name" in batch.error_message
    assert batch.finished_at is not None
    assert Job.objects.get().status == Job.Status.SUCCEEDED
    with pytest.raises(ValidationError, match="not been read"):
        set_mapping(staff, batch, {})

    batch = read_again(staff, batch)
    assert (batch.status, batch.error_message, batch.finished_at) == ("reading", "", None)


@pytest.mark.parametrize(
    ("step", "module", "name", "retry"),
    [
        ("read", jobs, "read_sheet", read_again),
        (
            "check",
            jobs,
            "read_sheet",
            lambda staff, batch: set_mapping(staff, batch, batch.mapping),
        ),
        ("apply", jobs, "_rows_to_apply", start_apply),
    ],
)
def test_a_step_that_crashes_ends_as_failed_and_can_be_started_again(
    staff: User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    step: str,
    module: Any,
    name: str,
    retry: Callable[[User, ImportBatch], ImportBatch],
) -> None:
    if step == "read":
        batch = upload(staff)
    else:
        batch = advance(upload(staff))
        batch = set_mapping(staff, batch, batch.mapping)
        if step == "apply":
            batch = start_apply(staff, advance(batch))
    working = batch.status

    fail_every_job(monkeypatch, module, name)

    batch.refresh_from_db()
    assert batch.status == "failed"
    assert "technical problem" in batch.error_message
    assert batch.finished_at is not None
    assert "secret value" not in batch.error_message + caplog.text

    batch = retry(staff, batch)
    assert (batch.status, batch.error_message) == (working, "")
    assert advance(batch).status in {"uploaded", "validated", "applied"}


def test_a_late_failure_of_an_old_job_does_not_touch_the_new_one(staff: User) -> None:
    batch = advance(upload(staff))
    batch = set_mapping(staff, batch, batch.mapping)
    old = {"batch_id": str(batch.pk), "attempt": batch.attempt - 1}

    jobs.fail_validate(old)
    jobs.fail_parse({**old, "attempt": batch.attempt})
    batch.refresh_from_db()
    assert batch.status == "validating"

    jobs.fail_validate({**old, "attempt": batch.attempt})
    batch.refresh_from_db()
    assert batch.status == "failed"


# Cancelling


def test_cancelling_deletes_the_file_and_stops_the_queued_job(staff: User) -> None:
    batch = upload(staff)

    cancel_batch(staff, batch)
    batch = advance(cancel_batch(staff, batch))

    assert batch.status == "cancelled"
    assert batch.headers == []
    assert batch.finished_at is not None
    assert not ImportUpload.objects.exists()
    assert AuditEvent.objects.filter(action="import.cancelled").count() == 1
    with pytest.raises(ValidationError):
        set_mapping(staff, batch, {})
    with pytest.raises(ValidationError):
        start_apply(staff, batch)


@pytest.mark.parametrize("then", ["cancel", "resume"])
def test_an_import_that_fails_half_way_says_how_much_it_wrote(
    staff: User, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    Organization.objects.create(name="Go", slug="go")
    batch = validated(staff)
    assert (batch.counts["create"], batch.counts["error"]) == (2, 1)
    batch = start_apply(staff, batch)
    real = records.import_organization

    def lose_the_database(actor: User, club: Any, fields: Any) -> Organization:
        """Work for the first club only."""
        if fields["name"] == "Bridge":
            raise OperationalError("the database is away")
        return real(actor, club, fields)

    fail_every_job(monkeypatch, records, "import_organization", lose_the_database)
    batch.refresh_from_db()
    assert (batch.status, batch.counts["create"], batch.counts["written"]) == ("failed", 2, 1)
    # With other columns the rest of the file would mean something else than what is there.
    with pytest.raises(ValidationError, match="Some rows are imported already"):
        set_mapping(staff, batch, batch.mapping)

    if then == "cancel":
        batch = cancel_batch(staff, batch)
        event = AuditEvent.objects.get(action="import.cancelled")
        assert event.changes == {"kind": "clubs", "source": "old", "written": 1}
        assert (batch.status, batch.counts["written"]) == ("cancelled", 1)
        # The message asked staff to apply it again, and that is not possible any more.
        assert batch.error_message == ""
        return
    batch = advance(start_apply(staff, batch))
    assert (batch.status, batch.counts["written"]) == ("applied", 2)
    assert Organization.objects.count() == 3


def test_an_import_that_started_cannot_be_cancelled_or_applied_twice(staff: User) -> None:
    batch = start_apply(staff, validated(staff))

    for _ in range(2):
        with pytest.raises(ValidationError, match="already started"):
            cancel_batch(staff, batch)
        with pytest.raises(ValidationError, match="already started"):
            start_apply(staff, batch)
        with pytest.raises(ValidationError, match="cannot be changed"):
            set_mapping(staff, batch, batch.mapping)
        batch = advance(batch)
    assert batch.status == "applied"


# One owner


def test_a_check_that_was_overtaken_writes_nothing(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = advance(upload(staff))
    batch = set_mapping(staff, batch, {"source_id": "source_id", "about": "name"})
    stale = {"batch_id": str(batch.pk), "attempt": batch.attempt, "actor_id": str(staff.pk)}
    real = jobs._checked_rows

    def overtaken(*args: Any) -> list[ImportRow]:
        """Finish the slow check only after staff chose other columns."""
        rows = real(*args)
        monkeypatch.setattr(jobs, "_checked_rows", real)
        jobs.fail_validate(stale)
        batch.refresh_from_db()
        set_mapping(staff, batch, {"source_id": "source_id", "name": "name"})
        return rows

    monkeypatch.setattr(jobs, "_checked_rows", overtaken)
    jobs.validate_batch(stale)

    batch.refresh_from_db()
    assert (batch.status, batch.rows.count()) == ("validating", 0)
    batch = advance(batch)
    assert batch.status == "validated"
    assert [row.values["name"] for row in batch.rows.all()] == ["Chess", "Go", "Bridge"]


def test_a_job_with_an_old_attempt_number_applies_nothing(staff: User) -> None:
    batch = start_apply(staff, validated(staff))

    jobs.run_apply({"batch_id": str(batch.pk), "attempt": batch.attempt - 1})

    assert not Organization.objects.exists()
    batch.refresh_from_db()
    assert batch.status == "applying"


def test_a_job_that_was_taken_over_leaves_the_rows_that_are_done(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one that takes over has the same attempt number, so that number does not stop it."""
    batch = start_apply(staff, validated(staff))
    payload = {"batch_id": str(batch.pk), "attempt": batch.attempt}
    real = jobs._apply_rows
    calls: list[list[int]] = []

    def with_takeover(batch_id: uuid.UUID, attempt: int, row_ids: list[int]) -> bool:
        """Let a second job do each row just before the first job does."""
        calls.append(row_ids)
        return real(batch_id, attempt, row_ids) and real(batch_id, attempt, row_ids)

    monkeypatch.setattr(jobs, "_apply_rows", with_takeover)
    jobs.run_apply(payload)

    batch.refresh_from_db()
    assert batch.status == "applied"
    assert len(calls) == 3
    # A row that is done twice would say that nothing changed.
    assert batch.counts["create"] == 3
    assert Organization.objects.count() == 3
    assert AuditEvent.objects.filter(action="import.applied").count() == 1


def test_a_long_import_continues_in_the_next_job(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = start_apply(staff, validated(staff))
    clock = chain([0.0, 0.0, 61.0], repeat(100.0))
    monkeypatch.setattr(jobs, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    jobs.run_apply({"batch_id": str(batch.pk), "attempt": batch.attempt})
    first = batch.attempt
    batch.refresh_from_db()
    assert (batch.status, batch.attempt) == ("applying", first + 1)
    assert Organization.objects.count() == 1

    Job.objects.filter(status=Job.Status.QUEUED).update(not_before=timezone.now())
    batch = advance(batch)
    assert batch.status == "applied"
    assert batch.counts["create"] == 3
    assert Organization.objects.count() == 3


def test_one_import_runs_at_a_time(staff: User) -> None:
    """Two would take turns without a break, and nothing else would get one."""
    checked = [
        validated(staff),
        validated(staff, "source_id,name\nother,Other\n", source_key="b"),
    ]
    first, later = [start_apply(staff, batch) for batch in checked]

    jobs.run_apply({"batch_id": str(later.pk), "attempt": later.attempt})

    waiting = ImportBatch.objects.get(pk=later.pk)
    assert (waiting.status, waiting.attempt) == ("applying", later.attempt + 1)
    assert Organization.objects.count() == 0
    [again] = Job.objects.filter(payload__attempt=waiting.attempt, payload__batch_id=str(later.pk))
    assert again.not_before > timezone.now()

    jobs.run_apply({"batch_id": str(first.pk), "attempt": first.attempt})
    jobs.run_apply(again.payload)

    assert set(ImportBatch.objects.values_list("status", flat=True)) == {"applied"}
    assert Organization.objects.count() == 4


def test_a_waiting_email_is_sent_between_two_pieces_of_a_long_import(
    staff: User, monkeypatch: pytest.MonkeyPatch, mailoutbox: list[Any]
) -> None:
    batch = start_apply(staff, validated(staff))
    assert Job.objects.get(status=Job.Status.QUEUED).not_before <= timezone.now()
    queue_email(recipient="student@example.edu", subject="Your event is tomorrow", body="See you.")
    clock = chain([0.0, 0.0, 61.0], repeat(100.0))
    monkeypatch.setattr(jobs, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    drain_all_queues("worker")

    assert len(mailoutbox) == 1
    assert Organization.objects.count() == 1
    batch.refresh_from_db()
    assert batch.status == "applying"
    waits = Job.objects.get(status=Job.Status.QUEUED).not_before - timezone.now()
    assert timedelta(0) < waits <= timedelta(seconds=10)


def test_a_lost_connection_makes_the_job_try_again_and_never_marks_the_row(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = start_apply(staff, validated(staff))
    real = records.import_organization
    names: list[str] = []

    def deadlock_once(actor: User, club: Any, fields: Any) -> Organization:
        names.append(fields["name"])
        if len(names) == 2:
            raise OperationalError("deadlock detected")
        return real(actor, club, fields)

    monkeypatch.setattr(records, "import_organization", deadlock_once)
    batch = advance(batch)
    assert batch.status == "applying"
    assert (
        list(batch.rows.order_by("row_number").values_list("action", "errors"))
        == [("create", [])] * 3
    )
    assert batch.rows.filter(applied_at__isnull=False).count() == 1

    Job.objects.filter(status=Job.Status.QUEUED).update(not_before=timezone.now())
    batch = advance(batch)
    assert batch.status == "applied"
    assert names == ["Chess", "Go", "Go", "Bridge"]


def test_a_row_that_cannot_be_written_does_not_stop_the_others(
    staff: User, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    batch = start_apply(staff, validated(staff))
    real = records.import_organization

    def fail_one(actor: User, club: Any, fields: Any) -> Organization:
        saved = real(actor, club, fields)
        if fields["name"] == "Go":
            raise RuntimeError(f"cannot write {fields['name']}")
        return saved

    monkeypatch.setattr(records, "import_organization", fail_one)
    with caplog.at_level(logging.DEBUG):
        batch = advance(batch)

    assert batch.status == "applied"
    assert batch.counts == {
        "create": 2,
        "update": 0,
        "unchanged": 0,
        "skip": 0,
        "error": 1,
        "officer_pending": 0,
        "remarks": 0,
        "written": 2,
    }
    failed = batch.rows.get(action="error")
    assert (failed.row_number, failed.errors[0]["code"]) == (3, "failed")
    assert failed.applied_at is not None
    # What the row had written before it failed is gone too.
    assert not Organization.objects.filter(name="Go").exists()
    assert "RuntimeError" in caplog.text
    assert "cannot write" not in caplog.text


def test_nothing_from_a_row_is_kept_outside_the_working_data(
    staff: User, caplog: pytest.LogCaptureFixture
) -> None:
    text = (
        "source_id,name,contact_email\n"
        "zq-1,Zqname one,zqmail@example.edu\n"
        "zq-1,Zqname two,zqbad\n"
        "zq-3,Zqname one,\n"
    )
    with caplog.at_level(logging.DEBUG):
        batch = advance(start_apply(staff, validated(staff, text)))

    assert batch.counts["error"] == 2
    kept = [
        batch.error_message,
        str(batch.counts),
        *(str(row.errors) for row in batch.rows.all()),
        *(str(job.payload) + job.last_error_code + job.dedupe_key for job in Job.objects.all()),
        *(str(e.changes) for e in AuditEvent.objects.filter(action__startswith="import.")),
        caplog.text,
    ]
    assert not [text for text in kept if "zq" in text.lower()]


@pytest.mark.django_db(transaction=True)
@_race_guarantee
def test_two_apply_jobs_at_once_create_each_club_once(
    race: Callable[..., list[BaseException | None]],
) -> None:
    """This is what happens when a slow job is taken over while it still works."""
    staff = User.objects.create_user(email="race@example.edu", is_staff=True)
    text = "source_id,name\n" + "".join(f"c-{n},Club {n}\n" for n in range(40))
    batch = start_apply(staff, validated(staff, text))
    payload = {"batch_id": str(batch.pk), "attempt": batch.attempt}

    outcomes = race(lambda: jobs.run_apply(payload), lambda: jobs.run_apply(payload))

    assert outcomes == [None, None]
    batch.refresh_from_db()
    assert batch.status == "applied"
    assert batch.counts == {
        "create": 40,
        "update": 0,
        "unchanged": 0,
        "skip": 0,
        "error": 0,
        "officer_pending": 0,
        "remarks": 0,
        "written": 40,
    }
    assert Organization.objects.count() == 40
    assert AuditEvent.objects.filter(action="import.applied").count() == 1


@pytest.mark.django_db(transaction=True)
@_race_guarantee
def test_apply_and_cancel_at_once_have_one_winner(
    race: Callable[..., list[BaseException | None]],
) -> None:
    staff = User.objects.create_user(email="race@example.edu", is_staff=True)
    batch = validated(staff)

    outcomes = race(lambda: start_apply(staff, batch), lambda: cancel_batch(staff, batch))

    assert sorted(type(outcome).__name__ for outcome in outcomes) == ["NoneType", "ValidationError"]
    batch.refresh_from_db()
    waiting = Job.objects.filter(kind=services.IMPORT_APPLY_JOB, status=Job.Status.QUEUED).exists()
    assert (batch.status, waiting) in {("applying", True), ("cancelled", False)}


@pytest.mark.django_db(transaction=True)
@_race_guarantee
def test_pressing_apply_twice_queues_one_job(
    race: Callable[..., list[BaseException | None]],
) -> None:
    staff = User.objects.create_user(email="race@example.edu", is_staff=True)
    batch = validated(staff)

    outcomes = race(lambda: start_apply(staff, batch), lambda: start_apply(staff, batch))

    assert sorted(type(outcome).__name__ for outcome in outcomes) == ["NoneType", "ValidationError"]
    assert Job.objects.filter(kind=services.IMPORT_APPLY_JOB).count() == 1

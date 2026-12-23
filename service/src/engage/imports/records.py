"""What an import does with a club or past event: create it, change it or leave it alone.

Each kind has two halves that follow the same rules. A check decides for the whole file at once,
from what it reads up front, and writes nothing. An apply step repeats the decision for one row
under locks, because Engage can have changed since the check.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypeVar

from django.core.exceptions import ValidationError
from django.db.models import Model
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import Event
from engage.events.services import UPCOMING_EVENT_REFUSAL, import_past_event
from engage.organizations.models import Organization, OrganizationApplication
from engage.organizations.services import import_organization, slug_for_club_name

from .models import ImportBatch, ImportedRecord, ImportKind, ImportRow
from .rows import error, stored_value

_EVENT_TIMES = ("starts_at", "ends_at")
_KEPT = "This was changed in Engage, so the file does not change it."
# Someone can have filled it in, or Engage made it, such as the web address of a new club.
_NOT_FROM_A_FILE = (
    "Engage has a value here that did not come from a file, so the file does not change it."
)
# An event is wrong with a time from one place and a time or zone from another.
_SCHEDULE = (*_EVENT_TIMES, "timezone")
_SCHEDULE_KEPT = (
    "The start, the end or the time zone was changed in Engage, so the file changes none of them."
)


@dataclass(frozen=True)
class Outcome:
    """What happens, or happened, to one row.

    Attributes:
        action: The action to store on the row.
        target: The record the row created or matched.
        notes: Entries for ``ImportRow.errors`` that do not stop the row.
        changed: The names of the fields that an update writes.
        forget: Whether to empty the row, because Engage must not keep what the file says.
    """

    action: ImportRow.Action
    target: Model | None = None
    notes: list[dict[str, str]] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    forget: bool = False

    @property
    def target_ref(self) -> str:
        """Return the target as ``app.Model:<pk>``, or an empty string."""
        if self.target is None:
            return ""
        return f"{self.target._meta.label}:{self.target.pk}"


RowCheck = Callable[[Mapping[str, Any]], Outcome]
_Target = TypeVar("_Target", bound=Model)


def refusal(field_name: str, code: str, message: str) -> ValidationError:
    """Build the error that turns a row into an error row."""
    return ValidationError({field_name: ValidationError(message, code=code)})


def records_of(source_key: str, kind: str) -> dict[str, ImportedRecord]:
    """Return everything one source has imported of a kind, by source id."""
    return {
        record.source_id: record
        for record in ImportedRecord.objects.filter(source_key=source_key, kind=kind)
    }


def record_targets(model: type[_Target], records: Iterable[ImportedRecord]) -> dict[str, _Target]:
    """Return the records' targets that still exist, by primary key as text."""
    found = model._default_manager.in_bulk([record.target_pk for record in records])
    return {str(pk): target for pk, target in found.items()}


def imported_target(
    model: type[_Target], batch: ImportBatch, kind: str, source_id: str
) -> _Target | None:
    """Return the club or event that a source id became, or None when there is none.

    Args:
        model: The model of the kind.
        batch: The import, which names the source.
        kind: The kind of file that brought the record.
        source_id: The id in the other system.

    Returns:
        The record, not locked.
    """
    record = ImportedRecord.objects.filter(
        source_key=batch.source_key, kind=kind, source_id=source_id
    ).first()
    if record is None:
        return None
    return model._default_manager.filter(pk=record.target_pk).first()


def _compare(
    record: ImportedRecord, target: Model | None, fields: Mapping[str, Any]
) -> tuple[dict[str, Any], Outcome]:
    """Find what a file changes on a record that was imported before.

    A field changes only when the file has a new value and nobody edited the field since the last
    import. The start, end and time zone of an event count as one field. A field that no import has
    written counts as edited unless it still has the default. A null means that an erasure removed
    the value. No import writes over a stored one, and one in the row is not written.

    Args:
        record: What the last import wrote.
        target: The live record, or None when it was deleted in Engage.
        fields: The values in the file.

    Returns:
        The changes to write, and the outcome.
    """
    if target is None:
        deleted = error("", "deleted", "This was deleted in Engage, so the file does not add it.")
        return {}, Outcome(ImportRow.Action.SKIP, notes=[deleted])
    changes: dict[str, Any] = {}
    kept: list[dict[str, str]] = []
    previous, live = {}, {}
    for name in fields:
        if name in record.imported_values:
            previous[name] = record.imported_values[name]
        else:
            model_field: Any = target._meta.get_field(name)
            previous[name] = stored_value(model_field.get_default())
        live[name] = stored_value(getattr(target, name))
    edited = {name for name in fields if live[name] != previous[name]}
    if edited.intersection(_SCHEDULE):
        edited.update(_SCHEDULE)
    for name, value in fields.items():
        if value is None or value in (previous[name], live[name]):
            continue
        if name not in edited:
            changes[name] = value
        elif name in _SCHEDULE:
            note = error("", "kept", _SCHEDULE_KEPT)
            if note not in kept:
                kept.append(note)
        else:
            was_imported = name in record.imported_values
            kept.append(error(name, "kept", _KEPT if was_imported else _NOT_FROM_A_FILE))
    if changes:
        action = ImportRow.Action.UPDATE
    else:
        # Staff look for the values that a file did not correct among the skipped rows.
        action = ImportRow.Action.SKIP if kept else ImportRow.Action.UNCHANGED
    return changes, Outcome(action, target, kept, changed=list(changes))


def _overtaken(batch: ImportBatch, record: ImportedRecord, target: Model | None) -> Outcome | None:
    """Skip a row when its record has changed since the rows were checked.

    Another import or an erasure did that. Staff reviewed the row against the older values, and it
    could undo a newer correction.

    Args:
        batch: The import that is applied.
        record: What the last import wrote, locked.
        target: The live record.

    Returns:
        The outcome, or None when nothing has happened in between.
    """
    if (
        record.last_batch_id == batch.pk
        or batch.validated_at is None
        or record.updated_at < batch.validated_at
    ):
        return None
    note = error(
        "",
        "overtaken",
        "This changed after these rows were checked. If this file is right, upload it again.",
    )
    return Outcome(ImportRow.Action.SKIP, target, [note])


def _remember(
    batch: ImportBatch, source_id: str, target: Model, written: Mapping[str, Any]
) -> None:
    """Store which record a source id became, and the values the import wrote."""
    ImportedRecord.objects.create(
        source_key=batch.source_key,
        kind=batch.kind,
        source_id=source_id,
        target_model=target._meta.label,
        target_pk=str(target.pk),
        imported_values=dict(written),
        first_batch=batch,
        last_batch=batch,
    )


def _locked_record(record: ImportedRecord) -> ImportedRecord:
    """Lock the stored values. The caller has locked the target first, as an erasure does."""
    return ImportedRecord.objects.select_for_update().get(pk=record.pk)


def _update_record(batch: ImportBatch, record: ImportedRecord, changes: Mapping[str, Any]) -> None:
    """Store the values that were written and the batch that did it.

    Without changes the time of the last change stays, because ``_overtaken`` reads it.
    """
    record.last_batch = batch
    if changes:
        record.imported_values = {**record.imported_values, **changes}
        record.save(update_fields=["imported_values", "last_batch", "updated_at"])
    else:
        record.save(update_fields=["last_batch"])


# Clubs


def check_clubs(batch: ImportBatch, rows: Iterable[Mapping[str, Any]]) -> RowCheck:
    """Prepare the check of a club file.

    Args:
        batch: The import.
        rows: The values of every row without errors.

    Returns:
        The check for one row.
    """
    records = records_of(batch.source_key, ImportKind.CLUBS)
    in_file = {row["source_id"] for row in rows}
    clubs = record_targets(
        Organization, (record for key, record in records.items() if key in in_file)
    )
    taken: dict[tuple[str, str], str] = {}
    for pk, name, slug in Organization.objects.values_list("pk", "name", "slug"):
        taken[("name", name.lower())] = taken[("slug", slug.lower())] = str(pk)
    applications = OrganizationApplication.objects.filter(
        status__in=OrganizationApplication.OPEN_STATUSES
    )
    for pk, name, slug in applications.values_list("pk", "proposed_name", "proposed_slug"):
        taken[("name", name.lower())] = taken[("slug", slug.lower())] = str(pk)

    def claim(name: str, value: str, owner: str) -> None:
        """Reserve a name or web address for a row, or refuse one that is in use."""
        holder = taken.setdefault((name, value.lower()), owner)
        if holder != owner:
            raise refusal(
                name,
                "taken",
                "Another club, application or row already has this "
                + ("name." if name == "name" else "web address."),
            )

    def check(values: Mapping[str, Any]) -> Outcome:
        """Decide what one row does."""
        source_id = values["source_id"]
        fields = {name: value for name, value in values.items() if name != "source_id"}
        record = records.get(source_id)
        if record is None:
            slug = values.get("slug") or slug_for_club_name(values["name"])
            if not slug:
                raise refusal(
                    "slug", "required", "Give this club a web address, such as chess-club."
                )
            claim("name", values["name"], source_id)
            claim("slug", slug, source_id)
            return Outcome(ImportRow.Action.CREATE)
        changes, outcome = _compare(record, clubs.get(record.target_pk), fields)
        for name in ("name", "slug"):
            if name in changes:
                claim(name, changes[name], record.target_pk)
        return outcome

    return check


def apply_club(actor: User, batch: ImportBatch, values: Mapping[str, Any]) -> Outcome:
    """Create or change the club of one row.

    Args:
        actor: The staff member who applied the import.
        batch: The import, locked.
        values: The stored values of the row.

    Returns:
        What happened.
    """
    source_id = values["source_id"]
    fields = {name: value for name, value in values.items() if name != "source_id"}
    record = ImportedRecord.objects.filter(
        source_key=batch.source_key, kind=batch.kind, source_id=source_id
    ).first()
    if record is None:
        club = import_organization(actor, None, {k: v for k, v in fields.items() if v is not None})
        _remember(batch, source_id, club, fields)
        return Outcome(ImportRow.Action.CREATE, club)
    target = Organization.objects.select_for_update().filter(pk=record.target_pk).first()
    record = _locked_record(record)
    changes, outcome = _compare(record, target, fields)
    if changes:
        if overtaken := _overtaken(batch, record, target):
            return overtaken
        import_organization(actor, target, changes)
    _update_record(batch, record, changes)
    return outcome


# Past events


def check_events(batch: ImportBatch, rows: Iterable[Mapping[str, Any]]) -> RowCheck:
    """Prepare the check of a past-event file.

    Args:
        batch: The import.
        rows: The values of every row without errors.

    Returns:
        The check for one row.
    """
    records = records_of(batch.source_key, ImportKind.EVENTS)
    in_file = {row["source_id"] for row in rows}
    events = record_targets(Event, (record for key, record in records.items() if key in in_file))
    clubs = records_of(batch.source_key, ImportKind.CLUBS)
    live_clubs = record_targets(Organization, clubs.values())
    now = timezone.now()

    def check(values: Mapping[str, Any]) -> Outcome:
        """Decide what one row does."""
        club = clubs.get(values["club_source_id"])
        if club is None:
            raise refusal("club_source_id", "unknown", "Import clubs first.")
        if club.target_pk not in live_clubs:
            raise refusal("club_source_id", "deleted", "This club was deleted in Engage.")
        if datetime.fromisoformat(values["ends_at"]) > now:
            raise refusal("ends_at", "upcoming", UPCOMING_EVENT_REFUSAL)
        record = records.get(values["source_id"])
        if record is None:
            return Outcome(ImportRow.Action.CREATE)
        _, outcome = _compare(
            record, events.get(record.target_pk), _event_fields(values, record.imported_values)
        )
        return outcome

    return check


def _event_fields(values: Mapping[str, Any], imported: Mapping[str, Any]) -> dict[str, Any]:
    """Return the event fields of a row, or refuse a row that moves an event to another club."""
    if imported and imported["club_source_id"] != values["club_source_id"]:
        raise refusal(
            "club_source_id", "changed", "This event was imported for another club before."
        )
    return {k: v for k, v in values.items() if k not in {"source_id", "club_source_id"}}


def apply_event(actor: User, batch: ImportBatch, values: Mapping[str, Any]) -> Outcome:
    """Create or change the past event of one row.

    Args:
        actor: The staff member who applied the import.
        batch: The import, locked.
        values: The stored values of the row.

    Returns:
        What happened.
    """
    source_id = values["source_id"]
    club = imported_target(Organization, batch, ImportKind.CLUBS, values["club_source_id"])
    if club is None:
        raise refusal("club_source_id", "unknown", "Import clubs first.")

    def write(event: Event | None, fields: Mapping[str, Any]) -> Event:
        """Save the event, with its stored times read back as dates."""
        times = {k: datetime.fromisoformat(fields[k]) for k in _EVENT_TIMES if k in fields}
        return import_past_event(actor, club, event, {**fields, **times})

    record = ImportedRecord.objects.filter(
        source_key=batch.source_key, kind=batch.kind, source_id=source_id
    ).first()
    if record is None:
        fields = _event_fields(values, {})
        event = write(None, fields)
        _remember(batch, source_id, event, {**fields, "club_source_id": values["club_source_id"]})
        return Outcome(ImportRow.Action.CREATE, event)
    target = Event.objects.select_for_update().filter(pk=record.target_pk).first()
    record = _locked_record(record)
    changes, outcome = _compare(record, target, _event_fields(values, record.imported_values))
    if changes:
        if overtaken := _overtaken(batch, record, target):
            return overtaken
        write(target, changes)
    _update_record(batch, record, changes)
    return outcome

"""What Engage has now for the IDs in the rows that staff review.

A file that was uploaded under the wrong system can have IDs that exist there too, so its rows look
right. Only the names show that they are about other clubs and people.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from django.db.models import OuterRef, Subquery
from django.db.models.functions import Coalesce

from engage.events.models import Event
from engage.identity.models import ProviderAccount
from engage.lti.models import LTIIdentity
from engage.organizations.models import Organization

from .models import ImportBatch, ImportedPerson, ImportedRecord, ImportKind, ImportRow
from .records import record_targets

Names = dict[str, str]


def _records(source_key: str, kind: str, source_ids: set[str]) -> list[ImportedRecord]:
    """Return what some ids of a source became."""
    return list(
        ImportedRecord.objects.filter(source_key=source_key, kind=kind, source_id__in=source_ids)
    )


def _club_names(batch: ImportBatch, source_ids: set[str]) -> Names:
    """Return the names of the clubs that some ids became."""
    records = _records(batch.source_key, ImportKind.CLUBS, source_ids)
    clubs = record_targets(Organization, records)
    return {r.source_id: clubs[r.target_pk].name for r in records if r.target_pk in clubs}


def _event_titles(batch: ImportBatch, source_ids: set[str]) -> Names:
    """Return the titles of the events that some ids became."""
    records = _records(batch.source_key, ImportKind.EVENTS, source_ids)
    events = record_targets(Event, records)
    return {r.source_id: events[r.target_pk].title for r in records if r.target_pk in events}


def _imported_people(batch: ImportBatch, source_ids: set[str]) -> Names:
    """Return the names of people who were imported before, by their id in the other system."""
    people = ImportedPerson.objects.filter(source_key=batch.source_key, source_id__in=source_ids)
    by_provider = ProviderAccount.objects.filter(
        provider=OuterRef("login_provider"), external_user_id=OuterRef("subject")
    )
    by_platform = LTIIdentity.objects.filter(
        registration=OuterRef("lti_registration"), subject=OuterRef("subject")
    )
    name = Coalesce(
        Subquery(by_provider.values("user__display_name")[:1]),
        Subquery(by_platform.values("user__display_name")[:1]),
    )
    return dict(people.annotate(account_name=name).values_list("source_id", "account_name"))


def _people_who_sign_in(batch: ImportBatch, subjects: set[str]) -> Names:
    """Return the names of the people who use some sign-in IDs, imported or not."""
    if batch.login_provider_id is not None:
        return dict(
            ProviderAccount.objects.filter(
                provider=batch.login_provider_id, external_user_id__in=subjects
            ).values_list("external_user_id", "user__display_name")
        )
    return dict(
        LTIIdentity.objects.filter(
            registration=batch.lti_registration_id, subject__in=subjects
        ).values_list("subject", "user__display_name")
    )


# For each kind of file what a row can match, the field with its ID, and how to find the names.
_LOOKUPS: dict[str, dict[str, tuple[str, Callable[[ImportBatch, set[str]], Names]]]] = {
    ImportKind.CLUBS: {"club": ("source_id", _club_names)},
    ImportKind.PEOPLE: {"person": ("subject", _people_who_sign_in)},
    ImportKind.MEMBERSHIPS: {
        "club": ("club_source_id", _club_names),
        "person": ("person_source_id", _imported_people),
    },
    ImportKind.EVENTS: {
        "event": ("source_id", _event_titles),
        "club": ("club_source_id", _club_names),
    },
    ImportKind.ATTENDANCE: {
        "event": ("event_source_id", _event_titles),
        "person": ("person_source_id", _imported_people),
    },
}


def matches_of(batch: ImportBatch, rows: Sequence[ImportRow]) -> dict[int, dict[str, str]]:
    """Name what Engage has now for the IDs in some rows of an import.

    The number of queries does not depend on the number of rows.

    Args:
        batch: The import.
        rows: Its rows, as many as a page shows.

    Returns:
        For each row, by primary key, the names under ``club``, ``person`` and ``event``. A name
        that was not found is left out.
    """
    matches: dict[int, dict[str, str]] = {row.pk: {} for row in rows}
    for key, (field, find) in _LOOKUPS[batch.kind].items():
        ids = {row.pk: str(row.values.get(field) or "") for row in rows}
        names = find(batch, {source_id for source_id in ids.values() if source_id})
        for pk, source_id in ids.items():
            if name := names.get(source_id):
                matches[pk][key] = name
    return matches

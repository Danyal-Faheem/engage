"""What an import does with people, their club memberships and their attendance.

Only a file of people creates accounts. The other files name a person by the id of the other system,
and the account is looked up through the person's sign-in identity each time. The two halves of
each kind follow the rules in ``records.py``.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models.functions import Lower
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.services import record as audit
from engage.events.models import Attendance, Event, RecordSource, Registration
from engage.events.services import _zone_for, import_attendance
from engage.identity.models import (
    EMAIL_ADDRESS_NAMEID_FORMAT,
    PERSISTENT_NAMEID_FORMAT,
    LoginProvider,
    ProviderAccount,
    SAMLProviderConfig,
)
from engage.identity.saml import identifies_by_mail_attribute
from engage.identity.services import create_imported_account
from engage.lti.models import LTIIdentity, LTIRegistration
from engage.organizations.models import Membership, OfficerPosition, Organization, Term
from engage.organizations.services import import_membership

from .erased import ErasedPersonError, kept_out, lti_key, provider_key
from .models import ImportBatch, ImportedPerson, ImportedSeat, ImportKind, ImportRow
from .records import Outcome, RowCheck, imported_target, record_targets, records_of, refusal
from .rows import error, errors_from

_PROVIDER_SUBJECT_LENGTH = 255
_ATTENDED = "This person's attendance is recorded already, so the file does not change it."
_MEMBER = "This person has a membership in this club already, so the file does not change it."
_SEAT = (
    "This person has another officer title or term in Engage, and the file does not change it. "
    "Change it in Engage if the file is right."
)
# The code of the remark about every new officer. It is never beside another one.
SEAT_WAITS = "seat_waits"
# The code of the note about a person who had an account before a file named them.
IN_USE = "in_use"
# A check-in further from its event than this is probably a wrong date.
_CLOSE_TO_EVENT = timedelta(days=1)


@dataclass(frozen=True)
class _Account:
    """The account behind a sign-in identity, as a check reads it."""

    user_id: uuid.UUID
    is_open: bool


def closed_sign_in(source: LoginProvider | LTIRegistration | None) -> str:
    """Say what to do about a sign-in that is turned off.

    Nobody can open an account that is made for it. An LTI registration is also turned off while it
    waits for approval. An account made for it then would keep the one that the person has at the
    old registration from moving there with the approval.

    Args:
        source: The sign-in that a file of people names.

    Returns:
        What staff read, or an empty text when the sign-in works.
    """
    if source is None or source.enabled:
        return ""
    if isinstance(source, LoginProvider):
        return "This login provider is turned off. Enable it, then try again."
    return "This LTI registration is turned off. Enable it or approve it, then try again."


def identifies_by_address(provider: LoginProvider | None) -> bool:
    """Check whether a provider is set up to identify people by their email address.

    A campus can give a former student's address to someone new, and an account made for the address
    would then go to that person.

    Args:
        provider: The login provider, or None for an LTI platform.

    Returns:
        True for a SAML provider that sends an address and no other identifier.
    """
    return _nameid_format(provider) == EMAIL_ADDRESS_NAMEID_FORMAT


def addresses_can_be_reused(provider: LoginProvider | None) -> bool:
    """Check whether an identifier that looks like an address could be one.

    Args:
        provider: The login provider, or None for an LTI platform.

    Returns:
        True for a SAML provider that does not promise a permanent identifier.
    """
    return _nameid_format(provider) not in (None, PERSISTENT_NAMEID_FORMAT)


def _nameid_format(provider: LoginProvider | None) -> str | None:
    """Return the format of the NameID that identifies people, or None when no NameID does.

    An attribute with the email address counts as the NameID that is one.
    """
    config = SAMLProviderConfig.objects.filter(provider=provider).first() if provider else None
    if config is None:
        return None
    if identifies_by_mail_attribute(config):
        return EMAIL_ADDRESS_NAMEID_FORMAT
    return None if config.subject_attribute.strip() else config.nameid_format.strip()


# People


def _identities(
    provider_id: uuid.UUID | None, registration_id: uuid.UUID | None, subjects: Iterable[str]
) -> dict[str, _Account]:
    """Return the accounts that sign in with some identifiers of one provider or LTI platform."""
    wanted = set(subjects)
    found = (
        ProviderAccount.objects.filter(
            provider_id=provider_id, external_user_id__in=wanted
        ).values_list("external_user_id", "user_id", "user__is_active")
        if provider_id is not None
        else LTIIdentity.objects.filter(
            registration_id=registration_id, subject__in=wanted
        ).values_list("subject", "user_id", "user__is_active")
    )
    return {subject: _Account(user_id, is_open) for subject, user_id, is_open in found}


def _require_same_identity(batch: ImportBatch, person: ImportedPerson | None, subject: str) -> None:
    """Refuse a row that gives a known person another sign-in identity."""
    if person is not None and (
        person.login_provider_id,
        person.lti_registration_id,
        person.subject,
    ) != (batch.login_provider_id, batch.lti_registration_id, subject):
        raise refusal("subject", "changed", "This person was imported with another sign-in ID.")


def _require_usable_subject(batch: ImportBatch, subject: str, *, no_addresses: bool) -> None:
    """Refuse a sign-in ID that the provider cannot send, or can give to someone else later."""
    if batch.login_provider_id is None:
        return
    if len(subject) > _PROVIDER_SUBJECT_LENGTH:
        raise refusal("subject", "max_length", "This sign-in ID is longer than 255 characters.")
    if no_addresses and "@" in subject:
        raise refusal(
            "subject",
            "reusable",
            "This is an email address, which can be given to someone else later. Use a permanent "
            "ID from the identity provider.",
        )


def _person_outcome(*, is_new: bool, is_known: bool) -> Outcome:
    """Return the outcome for a person whose account is open or does not exist yet.

    Args:
        is_new: True when the row makes the account.
        is_known: True when an earlier file had this person.

    Returns:
        The outcome, without its target.
    """
    if is_new:
        return Outcome(ImportRow.Action.CREATE)
    note = error("", IN_USE, "This person has an account, and the file does not change it.")
    return Outcome(ImportRow.Action.UNCHANGED, notes=[] if is_known else [note])


def _closed_outcome() -> Outcome:
    """Return the outcome for a person whose account is closed."""
    return Outcome(
        ImportRow.Action.SKIP, notes=[error("", "closed", "This person's account is closed.")]
    )


def erased_outcome() -> Outcome:
    """Return the outcome for a person who was erased. It gives no reason."""
    note = error("", "refused", "This person can't be imported.")
    return Outcome(ImportRow.Action.ERROR, notes=[note], forget=True)


def rows_of_erased_people(batch: ImportBatch, rows: Iterable[ImportRow]) -> list[ImportRow]:
    """Return the rows about people who were erased and have not signed in since.

    The accounts that the rows name stay locked until the end of the transaction, so the caller
    stores the rows in the same one, and deletes older rows only after this. An erasure deletes
    the rows that it finds. One that is running has ended before this returns, and a later one
    finds the new rows.

    Args:
        batch: The import of a file of people.
        rows: The rows of the file, also those with errors, because they hold personal data too.

    Returns:
        The rows that must not be kept as they are.
    """
    named = [(row, str(row.values.get("subject", ""))) for row in rows]
    subjects = {subject for _, subject in named if subject}
    sign_in = (batch.login_provider_id, batch.lti_registration_id)
    accounts = {account.user_id for account in _identities(*sign_in, subjects).values()}
    users = User.objects.select_for_update(no_key=True).filter(pk__in=accounts)
    list(users.order_by("pk").values("pk"))
    subjects -= _identities(*sign_in, subjects).keys()
    if batch.lti_registration is not None:
        issuer = batch.lti_registration.issuer
        keys = {lti_key(issuer, subject): subject for subject in subjects}
    elif batch.login_provider_id is not None:
        keys = {provider_key(batch.login_provider_id, subject): subject for subject in subjects}
    else:
        keys = {}
    erased = {keys[key] for key in kept_out(keys)}
    return [row for row, subject in named if subject in erased]


def _shared_subject() -> ValidationError:
    """Return the error for a sign-in ID that two people of one source have."""
    return refusal("subject", "repeated", "Another person of this source has this sign-in ID.")


def check_people(batch: ImportBatch, rows: Iterable[Mapping[str, Any]]) -> RowCheck:
    """Prepare the check of a file of people.

    Args:
        batch: The import.
        rows: The values of every row without errors.

    Returns:
        The check for one row.
    """
    rows = list(rows)
    no_addresses = addresses_can_be_reused(batch.login_provider)
    known = {
        person.source_id: person
        for person in ImportedPerson.objects.filter(source_key=batch.source_key)
    }
    owners = {
        person.subject: person.source_id
        for person in known.values()
        if (person.login_provider_id, person.lti_registration_id)
        == (batch.login_provider_id, batch.lti_registration_id)
    }
    accounts = _identities(
        batch.login_provider_id, batch.lti_registration_id, (row["subject"] for row in rows)
    )
    addresses = set(
        User.objects.annotate(address=Lower("email"))
        .filter(address__in={row["email_hint"].lower() for row in rows if "email_hint" in row})
        .values_list("address", flat=True)
    )

    def check(values: Mapping[str, Any]) -> Outcome:
        """Decide what one row does."""
        source_id, subject = values["source_id"], values["subject"]
        person = known.get(source_id)
        _require_usable_subject(batch, subject, no_addresses=no_addresses)
        _require_same_identity(batch, person, subject)
        if owners.setdefault(subject, source_id) != source_id:
            raise _shared_subject()
        account = accounts.get(subject)
        if account is not None and not account.is_open:
            return _closed_outcome()
        outcome = _person_outcome(is_new=account is None, is_known=person is not None)
        if account is None and values.get("email_hint", "").lower() in addresses:
            outcome.notes.append(
                error(
                    "email_hint",
                    "possible_duplicate",
                    "Someone with this address already has an account and signs in another way. "
                    "This row creates a second account.",
                )
            )
        return outcome

    return check


def apply_person(actor: User, batch: ImportBatch, values: Mapping[str, Any]) -> Outcome:
    """Give the person of one row an account, unless they have one.

    Args:
        actor: The staff member who applied the import.
        batch: The import, locked.
        values: The stored values of the row.

    Returns:
        What happened.
    """
    source_id, subject = values["source_id"], values["subject"]
    people = ImportedPerson.objects.filter(source_key=batch.source_key)
    person = people.filter(source_id=source_id).first()
    no_addresses = addresses_can_be_reused(batch.login_provider)
    _require_usable_subject(batch, subject, no_addresses=no_addresses)
    _require_same_identity(batch, person, subject)
    binding = {
        "login_provider_id": batch.login_provider_id,
        "lti_registration_id": batch.lti_registration_id,
        "subject": subject,
    }
    if people.filter(**binding).exclude(source_id=source_id).exists():
        raise _shared_subject()
    try:
        user, is_new = create_imported_account(
            display_name=values["display_name"],
            subject=subject,
            provider=batch.login_provider,
            registration=batch.lti_registration,
        )
    except ErasedPersonError:
        return erased_outcome()
    if not user.is_active:
        return _closed_outcome()
    if is_new:
        audit("account.imported", user, actor=actor, changes={"batch_id": str(batch.pk)})
    latest = {"last_batch": batch, "last_imported_at": timezone.now()}
    people.update_or_create(
        source_key=batch.source_key,
        source_id=source_id,
        defaults=latest,
        create_defaults={**binding, **latest, "first_batch": batch},
    )
    outcome = _person_outcome(is_new=is_new, is_known=person is not None)
    return Outcome(outcome.action, user, outcome.notes)


# The person that a membership or an attendance is about


def _accounts_by_person(source_key: str, source_ids: set[str]) -> dict[str, _Account]:
    """Return the accounts of people who were imported before, by their id in the other system."""
    subjects: dict[tuple[uuid.UUID | None, uuid.UUID | None], dict[str, str]] = defaultdict(dict)
    for source_id, provider_id, registration_id, subject in ImportedPerson.objects.filter(
        source_key=source_key, source_id__in=source_ids
    ).values_list("source_id", "login_provider_id", "lti_registration_id", "subject"):
        subjects[provider_id, registration_id][subject] = source_id
    return {
        owners[subject]: account
        for (provider_id, registration_id), owners in subjects.items()
        for subject, account in _identities(provider_id, registration_id, owners).items()
    }


def _require_open(account: _Account | None) -> _Account:
    """Return the account of a person, or refuse the row when there is none to use."""
    if account is None:
        raise refusal("person_source_id", "unknown", "Import people first.")
    if not account.is_open:
        raise refusal("person_source_id", "closed", "This person's account is closed.")
    return account


@dataclass(frozen=True)
class _LockedPeople:
    """The accounts of some people who were imported before, locked in one order.

    The identities are read again under the locks, because an account can have been erased or
    joined to another one since the first read.
    """

    accounts: Mapping[str, _Account]
    users: Mapping[uuid.UUID, User]

    @classmethod
    def lock(cls, batch: ImportBatch, source_ids: set[str]) -> _LockedPeople:
        """Lock the accounts of people, by their ids in the other system."""
        before = _accounts_by_person(batch.source_key, source_ids)
        users = User.objects.select_for_update(no_key=True).order_by("pk")
        locked = {
            user.pk: user
            for user in users.filter(pk__in={account.user_id for account in before.values()})
        }
        return cls(accounts=_accounts_by_person(batch.source_key, source_ids), users=locked)

    def get(self, source_id: str) -> User:
        """Return the locked, open account of a person, or refuse the row."""
        account = _require_open(self.accounts.get(source_id))
        user = self.users.get(account.user_id)
        if user is None:
            raise refusal(
                "person_source_id",
                "moved",
                "This person signed in just now. Import this row again.",
            )
        return user


# Memberships


@dataclass(frozen=True)
class _Seats:
    """The terms and club positions that officer rows can name."""

    terms: Mapping[str, Term]
    positions: Mapping[tuple[uuid.UUID, str], OfficerPosition]

    @classmethod
    def read(cls, clubs: Iterable[Organization]) -> _Seats:
        """Read every term, and the positions of some clubs."""
        return cls(
            terms={term.name.casefold(): term for term in Term.objects.all()},
            positions={
                (position.organization_id, position.title.casefold()): position
                for position in OfficerPosition.objects.filter(organization__in=clubs)
            },
        )

    def seat(
        self, club: Organization, values: Mapping[str, Any]
    ) -> tuple[str, OfficerPosition | None, Term | None]:
        """Return the title, position and term of an officer row, or refuse an unknown one."""
        position = term = None
        if "position" in values:
            position = self.positions.get((club.pk, values["position"].casefold()))
            if position is None:
                raise refusal(
                    "position",
                    "unknown",
                    "This club has no position with this title. Add it to the club, or use the "
                    "officer_title column.",
                )
        if "term" in values:
            term = self.terms.get(values["term"].casefold())
            if term is None:
                raise refusal(
                    "term", "unknown", "There is no term with this name. Campus staff can add it."
                )
        title = position.title if position is not None else values.get("officer_title", "")
        return title, position, term


def _is_officer_row(values: Mapping[str, Any]) -> bool:
    """Check whether a row names an officer."""
    return bool(values.get("role") == Membership.Role.OFFICER)


def _new_member_outcome(values: Mapping[str, Any]) -> Outcome:
    """Return the outcome for a person who is not in the club yet."""
    notes = []
    if _is_officer_row(values):
        notes.append(
            error("role", "no_seat", "This person has left, so they do not become an officer.")
            if "left_on" in values
            else error(
                "role",
                SEAT_WAITS,
                "This person joins as a member. The officer role waits for staff to approve it.",
            )
        )
    return Outcome(ImportRow.Action.CREATE, notes=notes)


def _has_another_seat(values: Mapping[str, Any], membership: Membership) -> bool:
    """Check whether an officer has another title or term than the file says.

    Args:
        values: The values of an officer row. A position counts as the title it gives.
        membership: Their membership, with a seat in Engage or one that came from a file.

    Returns:
        True when the file names a title or term that is not the one of the seat.
    """
    seat: Membership | ImportedSeat = (
        membership if membership.role == Membership.Role.OFFICER else membership.imported_seat
    )
    title, term = values.get("position") or values.get("officer_title"), values.get("term")
    current_term = seat.term.name if seat.term is not None else ""
    return (title is not None and title.casefold() != seat.officer_title.casefold()) or (
        term is not None and term.casefold() != current_term.casefold()
    )


def _member_outcome(values: Mapping[str, Any], membership: Membership) -> Outcome:
    """Return the outcome for a person who has a membership in the club, in any state."""
    state = Membership.State.LEFT if "left_on" in values else Membership.State.ACTIVE
    is_officer = membership.role == Membership.Role.OFFICER or hasattr(membership, "imported_seat")
    joined_at = membership.decision_at
    same = (
        membership.state == state
        and ("left_on" in values or "role" not in values or _is_officer_row(values) == is_officer)
        and (
            "joined_on" not in values
            or joined_at is None
            or timezone.localdate(joined_at).isoformat() == values["joined_on"]
        )
    )
    if not same:
        return Outcome(ImportRow.Action.SKIP, membership, [error("", "kept", _MEMBER)])
    if (
        _is_officer_row(values)
        and "left_on" not in values
        and _has_another_seat(values, membership)
    ):
        return Outcome(ImportRow.Action.SKIP, membership, [error("role", "kept", _SEAT)])
    return Outcome(ImportRow.Action.UNCHANGED, membership)


def _require_club(club: Organization | None) -> Organization:
    """Return the club of a row, or refuse the row when there is none."""
    if club is None:
        raise refusal("club_source_id", "unknown", "Import clubs first.")
    return club


def check_memberships(batch: ImportBatch, rows: Iterable[Mapping[str, Any]]) -> RowCheck:
    """Prepare the check of a file of memberships.

    Args:
        batch: The import.
        rows: The values of every row without errors.

    Returns:
        The check for one row.
    """
    rows = list(rows)
    in_file = {row["club_source_id"] for row in rows}
    records = {
        source_id: record
        for source_id, record in records_of(batch.source_key, ImportKind.CLUBS).items()
        if source_id in in_file
    }
    clubs = record_targets(Organization, records.values())
    accounts = _accounts_by_person(batch.source_key, {row["person_source_id"] for row in rows})
    members = {
        (membership.organization_id, membership.user_id): membership
        for membership in Membership.objects.filter(organization__in=clubs.values()).select_related(
            "term", "imported_seat__term"
        )
    }
    seats = _Seats.read(clubs.values())

    def check(values: Mapping[str, Any]) -> Outcome:
        """Decide what one row does."""
        record = records.get(values["club_source_id"])
        club = _require_club(clubs.get(record.target_pk) if record is not None else None)
        account = _require_open(accounts.get(values["person_source_id"]))
        membership = members.get((club.pk, account.user_id))
        if membership is not None:
            return _member_outcome(values, membership)
        if club.status == Organization.Status.ARCHIVED:
            raise refusal("club_source_id", "archived", "This club is archived.")
        if _is_officer_row(values):
            seats.seat(club, values)
        return _new_member_outcome(values)

    return check


def apply_membership(actor: User, batch: ImportBatch, values: Mapping[str, Any]) -> Outcome:
    """Make the person of one row a member of the club, unless they have a membership in it.

    Args:
        actor: The staff member who applied the import.
        batch: The import, locked.
        values: The stored values of the row.

    Returns:
        What happened.
    """
    club = _require_club(
        imported_target(Organization, batch, ImportKind.CLUBS, values["club_source_id"])
    )
    person_id = values["person_source_id"]
    user = _LockedPeople.lock(batch, {person_id}).get(person_id)
    joined_on, has_left = values.get("joined_on"), "left_on" in values
    membership, is_new = import_membership(
        actor,
        club,
        user,
        batch_id=batch.pk,
        joined_on=date.fromisoformat(joined_on) if joined_on else None,
        has_left=has_left,
    )
    if not is_new:
        return _member_outcome(values, membership)
    if _is_officer_row(values) and not has_left:
        title, position, term = _Seats.read([club]).seat(club, values)
        ImportedSeat.objects.create(
            membership=membership,
            source_label=batch.source_label,
            officer_title=title,
            position=position,
            term=term,
        )
    outcome = _new_member_outcome(values)
    return Outcome(outcome.action, membership, outcome.notes)


# Attendance


def _check_in_time(values: Mapping[str, Any], event: Event) -> datetime | None:
    """Return when the person of a row arrived, or None when the file does not say.

    A time without an offset is in the event's own time zone.
    """
    if "checked_in_at" not in values:
        return None
    moment = datetime.fromisoformat(values["checked_in_at"])
    if timezone.is_naive(moment):
        moment = moment.replace(tzinfo=_zone_for(event.timezone))
    try:
        moment = moment.astimezone(UTC)
    except OverflowError:
        raise refusal("checked_in_at", "invalid", "This date is out of range.") from None
    if moment > timezone.now():
        raise refusal("checked_in_at", "upcoming", "This time is in the future.")
    return moment


def _new_attendance_outcome(values: Mapping[str, Any], event: Event) -> Outcome:
    """Return the outcome for a person who is not recorded at the event yet."""
    arrived_at = _check_in_time(values, event)
    notes = []
    if arrived_at is not None and not (
        event.starts_at - _CLOSE_TO_EVENT <= arrived_at <= event.ends_at + _CLOSE_TO_EVENT
    ):
        notes.append(
            error(
                "checked_in_at",
                "far_from_event",
                "This is more than a day before or after the event. Check the date.",
            )
        )
    return Outcome(ImportRow.Action.CREATE, notes=notes)


def _attendance_outcome(
    values: Mapping[str, Any], event: Event, attendance: Attendance | None
) -> Outcome:
    """Return the outcome for a person who is registered for the event already."""
    arrived_at = _check_in_time(values, event)
    if (
        attendance is not None
        and not attendance.is_voided
        and arrived_at in (None, attendance.checked_in_at)
    ):
        return Outcome(ImportRow.Action.UNCHANGED, attendance)
    return Outcome(ImportRow.Action.SKIP, attendance, [error("", "kept", _ATTENDED)])


def _require_event(event: Event | None) -> Event:
    """Return the event of a row, or refuse a row whose event cannot take attendance."""
    if event is None:
        raise refusal("event_source_id", "unknown", "Import events first.")
    if event.source != RecordSource.IMPORTED or event.status != Event.Status.PUBLISHED:
        raise refusal("event_source_id", "cancelled", "This event was cancelled in Engage.")
    return event


def check_attendance(batch: ImportBatch, rows: Iterable[Mapping[str, Any]]) -> RowCheck:
    """Prepare the check of a file of attendance.

    Args:
        batch: The import.
        rows: The values of every row without errors.

    Returns:
        The check for one row.
    """
    rows = list(rows)
    in_file = {row["event_source_id"] for row in rows}
    records = {
        source_id: record
        for source_id, record in records_of(batch.source_key, ImportKind.EVENTS).items()
        if source_id in in_file
    }
    events = record_targets(Event, records.values())
    accounts = _accounts_by_person(batch.source_key, {row["person_source_id"] for row in rows})
    registrations = {
        (registration.event_id, registration.user_id): registration
        for registration in Registration.objects.filter(event__in=events.values()).select_related(
            "attendance"
        )
    }

    def check(values: Mapping[str, Any]) -> Outcome:
        """Decide what one row does."""
        record = records.get(values["event_source_id"])
        event = _require_event(events.get(record.target_pk) if record is not None else None)
        account = _require_open(accounts.get(values["person_source_id"]))
        registration = registrations.get((event.pk, account.user_id))
        attendance = getattr(registration, "attendance", None)
        if attendance is None and (
            registration is None or registration.status == Registration.Status.REGISTERED
        ):
            return _new_attendance_outcome(values, event)
        return _attendance_outcome(values, event, attendance)

    return check


def apply_attendance(actor: User, batch: ImportBatch, values: Mapping[str, Any]) -> Outcome:
    """Record that the person of one row was at the event, unless that is recorded already.

    Args:
        actor: The staff member who applied the import.
        batch: The import, locked.
        values: The stored values of the row.

    Returns:
        What happened.
    """
    return apply_attendance_group(actor, batch, [values])[0]


def apply_attendance_group(
    actor: User, batch: ImportBatch, rows: Sequence[Mapping[str, Any]]
) -> list[Outcome]:
    """Record who was at one event. A row that is refused does not stop the others.

    Args:
        actor: The staff member who applied the import.
        batch: The import, locked.
        rows: The stored values of rows about the same event.

    Returns:
        What happened to each row.
    """
    event_id = rows[0]["event_source_id"]
    event = _require_event(imported_target(Event, batch, ImportKind.EVENTS, event_id))
    people = _LockedPeople.lock(batch, {values["person_source_id"] for values in rows})
    arrivals: dict[uuid.UUID, datetime | None] = {}
    accounts: list[uuid.UUID | ValidationError] = []
    for values in rows:
        try:
            user = people.get(values["person_source_id"])
            arrived_at = _check_in_time(values, event)
        except ValidationError as exc:
            accounts.append(exc)
        else:
            arrivals.setdefault(user.pk, arrived_at)
            accounts.append(user.pk)
    recorded = import_attendance(actor, event, arrivals)
    outcomes = []
    for values, account in zip(rows, accounts, strict=True):
        if isinstance(account, ValidationError):
            outcomes.append(Outcome(ImportRow.Action.ERROR, notes=errors_from(account)))
            continue
        attendance, is_new = recorded[account]
        # Two people of the source can have been joined into one account.
        recorded[account] = (attendance, False)
        outcomes.append(
            replace(_new_attendance_outcome(values, event), target=attendance)
            if is_new
            else _attendance_outcome(values, event, attendance)
        )
    return outcomes

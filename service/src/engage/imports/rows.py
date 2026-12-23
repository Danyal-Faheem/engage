"""The columns of each kind of import file, and the checks for one row.

A serializer cleans the cells of one row without reading the database. A blank cell says nothing,
so it is left out of the result: a new record gets the default, and an existing one keeps its value.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import serializers

from engage.events.models import Event
from engage.events.services import _zone_for
from engage.organizations.models import Membership, Organization

from .files import CellError
from .models import ImportKind

# Some systems write a very early date when they have none, and SQL Server writes this one.
_EMPTY_DAY = date(1900, 1, 1)
_NO_DATE = "This date seems to stand for an empty one. Engage takes dates after 1900-01-01."
# How a spreadsheet writes a long number. An id such as 12E4 has no plus sign.
_SHORTENED_NUMBER = re.compile(r"-?\d+([.,]\d+)?E\+\d+", re.IGNORECASE)
# The code of a remark about the cell itself, which stays true whatever the import does.
MIDNIGHT = "midnight"
_MIDNIGHT_REMARK = "Engage reads this as midnight. If the time is missing, add it to the file."
_CELL_ERROR = "This cell shows a spreadsheet error. Correct it and upload the file again."


class TextCell(serializers.CharField):
    """Text. A number or a date from a workbook is written out as text."""

    def to_internal_value(self, data: Any) -> str:
        """Return the cell as text."""
        if isinstance(data, float) and data.is_integer():
            data = int(data)
        elif isinstance(data, date):
            data = data.isoformat()
        return super().to_internal_value(data)


class IdentifierCell(serializers.CharField):
    """An id from another system, which must be a text cell.

    A spreadsheet drops leading zeros from a number and rounds a long one, so a number cell could
    name the wrong person. In a CSV only the rounded form shows, such as 1.23457E+11.
    """

    default_error_messages = {
        "not_text": "Format this column as text.",
        "shortened": (
            "The spreadsheet shortened this number. Format the column as text, enter the IDs again "
            "and save the file."
        ),
    }

    def __init__(self, **kwargs: Any) -> None:
        """Set the length of a source id, unless the field gives its own.

        Args:
            **kwargs: Field options.
        """
        kwargs.setdefault("max_length", 255)
        super().__init__(**kwargs)

    def to_internal_value(self, data: Any) -> str:
        """Return the id, or refuse a cell that is not text."""
        if not isinstance(data, str):
            self.fail("not_text")
        if _SHORTENED_NUMBER.fullmatch(data):
            self.fail("shortened")
        return super().to_internal_value(data)


class ChoiceCell(serializers.ChoiceField):
    """One of a fixed list, written as its value or its label, in any case."""

    default_error_messages = {"not_listed": "Use one of these: {options}."}

    def to_internal_value(self, data: Any) -> str:
        """Return the value of the choice the cell names."""
        wanted = str(data).casefold()
        for value, label in self.choices.items():
            if wanted in {str(value).casefold(), str(label).casefold()}:
                return str(value)
        self.fail("not_listed", options=", ".join(str(value) for value in self.choices))


class DateCell(serializers.Field[date, Any, str, Any]):
    """A day: a date cell, or text such as 2024-09-01."""

    default_error_messages = {"invalid": "Write the date as 2024-09-01."}

    def to_internal_value(self, data: Any) -> date:
        """Return the day."""
        if isinstance(data, datetime):
            return data.date()
        if isinstance(data, date):
            return data
        try:
            parsed = parse_date(data) if isinstance(data, str) else None
        except ValueError:
            parsed = None
        if parsed is None:
            self.fail("invalid")
        return parsed


def _moment(cell: Any) -> datetime | None:
    """Read a date and time from a cell, or return None when it is not one."""
    if isinstance(cell, datetime):
        return cell
    try:
        # A day alone would parse as midnight.
        is_moment = isinstance(cell, str) and parse_date(cell) is None
        return parse_datetime(cell) if is_moment else None
    except ValueError:
        return None


class MomentCell(serializers.Field[datetime, Any, str, Any]):
    """A date and time: a date cell, or text such as 2024-09-01 18:00.

    Text that gives only a day is refused. A date without a time often comes out as midnight, of a
    workbook and of a database, so ``RowCleaner.remarks`` points that out.

    The result has no zone unless the text gives an offset. The row's own time zone is applied
    later, because it is in another column.
    """

    default_error_messages = {
        "invalid": "Write the date and time as 2024-09-01 18:00.",
        "too_early": _NO_DATE,
    }

    def to_internal_value(self, data: Any) -> datetime:
        """Return the moment."""
        parsed = _moment(data)
        if parsed is None:
            self.fail("invalid")
        if parsed.date() <= _EMPTY_DAY:
            self.fail("too_early")
        return parsed


class ClubRowSerializer(serializers.Serializer[Any]):
    """A club."""

    source_id = IdentifierCell()
    name = TextCell(max_length=255)
    slug = serializers.SlugField(max_length=120, required=False)
    category = ChoiceCell(Organization.Category.choices, required=False)
    description = TextCell(required=False)
    membership_policy = ChoiceCell(Organization.MembershipPolicy.choices, required=False)
    visibility = ChoiceCell(Organization.Visibility.choices, required=False)
    status = ChoiceCell(
        [
            (choice.value, choice.label)
            for choice in (Organization.Status.ACTIVE, Organization.Status.INACTIVE)
        ],
        required=False,
    )
    contact_email = serializers.EmailField(max_length=254, required=False)
    website_url = serializers.URLField(max_length=500, required=False)

    def validate_slug(self, value: str) -> str:
        """Write a web address in lower case."""
        return value.lower()


class PersonRowSerializer(serializers.Serializer[Any]):
    """A person and the id their sign-in sends."""

    source_id = IdentifierCell()
    subject = IdentifierCell(max_length=512)
    display_name = TextCell(max_length=255)
    email_hint = TextCell(max_length=254, required=False)


class MembershipRowSerializer(serializers.Serializer[Any]):
    """One person's membership of one club."""

    club_source_id = IdentifierCell()
    person_source_id = IdentifierCell()
    role = ChoiceCell(Membership.Role.choices, required=False)
    officer_title = TextCell(max_length=120, required=False)
    position = TextCell(max_length=120, required=False)
    term = TextCell(max_length=120, required=False)
    joined_on = DateCell(required=False)
    left_on = DateCell(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Refuse impossible dates, and officer columns that say two different things."""
        joined_on, left_on = attrs.get("joined_on"), attrs.get("left_on")
        for field, day in (("joined_on", joined_on), ("left_on", left_on)):
            if day and day <= _EMPTY_DAY:
                raise serializers.ValidationError({field: _NO_DATE})
            if day and day > timezone.localdate():
                raise serializers.ValidationError({field: "This date is in the future."})
        if left_on and not joined_on:
            raise serializers.ValidationError(
                {"joined_on": "Add the day they joined. A past membership needs both dates."}
            )
        if joined_on and left_on and left_on < joined_on:
            raise serializers.ValidationError({"left_on": "This is before the join date."})
        title, position = attrs.get("officer_title"), attrs.get("position")
        if (title or position) and attrs.get("role") != Membership.Role.OFFICER:
            raise serializers.ValidationError(
                {"role": "Write officer here, or leave the officer title and position empty."}
            )
        if title and position and title.casefold() != position.casefold():
            raise serializers.ValidationError(
                {"officer_title": "The position already gives the title. Leave this empty."}
            )
        return attrs


class EventRowSerializer(serializers.Serializer[Any]):
    """A past event."""

    source_id = IdentifierCell()
    club_source_id = IdentifierCell()
    title = TextCell(max_length=255)
    starts_at = MomentCell()
    ends_at = MomentCell()
    timezone = TextCell(max_length=64, required=False)
    location = TextCell(max_length=255, required=False)
    description = TextCell(required=False)
    category = ChoiceCell(Event.Category.choices, required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Place the times in the row's zone, or in the campus zone when it has none.

        The zone is always stored with the times. So the event gets the one that the check used,
        and a file that is imported again after the campus zone was corrected corrects it.
        """
        attrs["timezone"] = attrs.get("timezone") or settings.TIME_ZONE
        zone = _zone_for(attrs["timezone"])
        for field in ("starts_at", "ends_at"):
            moment: datetime = attrs[field]
            if timezone.is_naive(moment):
                moment = moment.replace(tzinfo=zone)
            try:
                attrs[field] = moment.astimezone(UTC)
            except OverflowError:
                raise serializers.ValidationError({field: "This date is out of range."}) from None
        if attrs["ends_at"] <= attrs["starts_at"]:
            raise serializers.ValidationError({"ends_at": "The event must end after it starts."})
        return attrs


class AttendanceRowSerializer(serializers.Serializer[Any]):
    """One person's attendance at one event."""

    event_source_id = IdentifierCell()
    person_source_id = IdentifierCell()
    checked_in_at = MomentCell(required=False)


ROW_SERIALIZERS: dict[str, type[serializers.Serializer[Any]]] = {
    ImportKind.CLUBS: ClubRowSerializer,
    ImportKind.PEOPLE: PersonRowSerializer,
    ImportKind.MEMBERSHIPS: MembershipRowSerializer,
    ImportKind.EVENTS: EventRowSerializer,
    ImportKind.ATTENDANCE: AttendanceRowSerializer,
}


def import_fields(kind: str) -> dict[str, bool]:
    """Return the columns of a kind of file in template order, and whether each is required.

    Args:
        kind: The import kind.

    Returns:
        Field name to required flag.
    """
    return {name: field.required for name, field in ROW_SERIALIZERS[kind]().fields.items()}


def _normalized(header: str) -> str:
    """Return a column name as a field name would be written: ``Club Source ID`` and so on."""
    plain = unicodedata.normalize("NFKD", header).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")


def suggest_mapping(kind: str, headers: Sequence[str]) -> dict[str, str]:
    """Match the column names of a file to the fields of its kind.

    Args:
        kind: The import kind.
        headers: The column names.

    Returns:
        Column name to field, for the columns whose name is a field's name.
    """
    fields = import_fields(kind)
    mapping: dict[str, str] = {}
    for header in headers:
        field = _normalized(header)
        if field in fields and field not in mapping.values():
            mapping[header] = field
    return mapping


def error(field: str, code: str, message: str) -> dict[str, str]:
    """Return one entry for ``ImportRow.errors``."""
    return {"field": field, "code": code, "message": message}


def errors_from(exc: serializers.ValidationError | DjangoValidationError) -> list[dict[str, str]]:
    """Turn a validation error into entries for ``ImportRow.errors``.

    Args:
        exc: The error of a row serializer or of a domain service.

    Returns:
        One entry for each message.
    """
    detail = serializers.as_serializer_error(exc)
    return [
        error("" if field == "non_field_errors" else field, str(item.code), str(item))
        for field, items in detail.items()
        for item in items
    ]


def stored_value(value: Any) -> Any:
    """Return a value as ``ImportRow.values`` keeps it, which is JSON.

    Args:
        value: A cleaned value or a cell.

    Returns:
        Text for dates and spreadsheet errors. Other values are returned as they are.
    """
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, CellError):
        return value.text
    return value


class RowCleaner:
    """Checks the rows of one file. One serializer is reused, which is much faster than one each."""

    def __init__(self, kind: str) -> None:
        """Prepare the checks for one kind of file.

        Args:
            kind: The import kind.
        """
        self._serializer = ROW_SERIALIZERS[kind]()

    def clean(self, cells: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
        """Check one row.

        Args:
            cells: The mapped cells, by field.

        Returns:
            The values to store and the errors. With errors, the values are what the file says, so
            that staff see what to correct.
        """
        filled = {field: cell for field, cell in cells.items() if cell is not None}
        broken = [field for field, cell in filled.items() if isinstance(cell, CellError)]
        raw = {field: str(stored_value(cell)) for field, cell in filled.items()}
        if broken:
            return raw, [error(field, "cell_error", _CELL_ERROR) for field in broken]
        try:
            cleaned = self._serializer.run_validation(filled)
        except serializers.ValidationError as exc:
            return raw, errors_from(exc)
        return {field: stored_value(value) for field, value in cleaned.items()}, []

    def remarks(self, cells: Mapping[str, Any]) -> list[dict[str, str]]:
        """Return what staff should look at in a row although it has no error.

        Args:
            cells: The mapped cells, by field.

        Returns:
            One entry for each start or check-in at midnight without an offset. Many events end at
            midnight, so an end gets none. When its time is missing, so is that of the start.
        """
        moments = {
            field: _moment(cell)
            for field, cell in cells.items()
            if field != "ends_at" and isinstance(self._serializer.fields[field], MomentCell)
        }
        return [
            error(field, MIDNIGHT, _MIDNIGHT_REMARK)
            for field, moment in moments.items()
            if moment is not None and moment.tzinfo is None and moment.time() == time.min
        ]

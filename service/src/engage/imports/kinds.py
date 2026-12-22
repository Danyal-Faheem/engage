"""The kinds of file that can be imported, and the rules for the rows of each."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from engage.accounts.models import User

from .models import ImportBatch, ImportKind
from .people import (
    apply_attendance,
    apply_attendance_group,
    apply_membership,
    apply_person,
    check_attendance,
    check_memberships,
    check_people,
)
from .records import Outcome, RowCheck, apply_club, apply_event, check_clubs, check_events


@dataclass(frozen=True)
class KindRules:
    """How the rows of one kind of file are checked and applied.

    Attributes:
        check: Prepares the check of a whole file.
        apply: Applies one row.
        apply_group: Applies rows with the same source id at once, for kinds with very many rows.
    """

    check: Callable[[ImportBatch, Iterable[Mapping[str, Any]]], RowCheck]
    apply: Callable[[User, ImportBatch, Mapping[str, Any]], Outcome]
    apply_group: (
        Callable[[User, ImportBatch, Sequence[Mapping[str, Any]]], list[Outcome]] | None
    ) = None


KINDS: dict[str, KindRules] = {
    ImportKind.CLUBS: KindRules(check=check_clubs, apply=apply_club),
    ImportKind.PEOPLE: KindRules(check=check_people, apply=apply_person),
    ImportKind.MEMBERSHIPS: KindRules(check=check_memberships, apply=apply_membership),
    ImportKind.EVENTS: KindRules(check=check_events, apply=apply_event),
    ImportKind.ATTENDANCE: KindRules(
        check=check_attendance, apply=apply_attendance, apply_group=apply_attendance_group
    ),
}

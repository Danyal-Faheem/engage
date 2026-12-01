"""Backfill the daily analytics rollups for a range of complete campus days."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from engage.reports.services import complete_days_end, roll_up_day


def _parse_day(value: str, flag: str) -> date:
    """Parse a YYYY-MM-DD argument.

    Args:
        value: The raw argument.
        flag: The flag name, for the error message.

    Returns:
        The parsed date.

    Raises:
        CommandError: If the value is not an ISO date.
    """
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CommandError(f"{flag} must be a date in YYYY-MM-DD form.") from exc


class Command(BaseCommand):
    """Recompute the rollups for every complete day in an inclusive range.

    Today and later days are refused, because they are not complete. Running the command twice
    gives the same rows.
    """

    help = "Compute the daily analytics rollups for complete campus days in a range."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register the inclusive date range flags.

        Args:
            parser: The argument parser to extend.
        """
        parser.add_argument("--from", dest="from_day", required=True, help="First day, YYYY-MM-DD.")
        parser.add_argument("--to", dest="to_day", required=True, help="Last day, YYYY-MM-DD.")

    def handle(self, *args: Any, **options: Any) -> None:
        """Roll up each day in the range, oldest first.

        Args:
            *args: Unused positional arguments.
            **options: Parsed flags, including ``from_day`` and ``to_day``.

        Raises:
            CommandError: If the dates are malformed, out of order, or not complete days.
        """
        first = _parse_day(options["from_day"], "--from")
        last = _parse_day(options["to_day"], "--to")
        if first > last:
            raise CommandError("--from must be on or before --to.")
        yesterday = complete_days_end(timezone.localdate())
        if last > yesterday:
            raise CommandError(f"--to must be yesterday ({yesterday}) or earlier.")
        day = first
        count = 0
        while day <= last:
            roll_up_day(day)
            count += 1
            day += timedelta(days=1)
        self.stdout.write(f"Rolled up {count} day(s) from {first} to {last}.")

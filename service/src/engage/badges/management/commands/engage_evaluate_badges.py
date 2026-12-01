"""Management command that evaluates badge rules now, outside the nightly worker step."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from engage.badges.services import evaluate_badges


class Command(BaseCommand):
    """Award every badge whose rule is met today. Running it again gives no badge twice."""

    help = "Award badges whose rules are met now. Safe to run again; no badge is given twice."

    def handle(self, *args: Any, **options: Any) -> None:
        """Evaluate every active badge and print how many awards were written.

        Args:
            *args: Unused positional arguments.
            **options: Unused options.
        """
        awarded = evaluate_badges()
        self.stdout.write(f"Awarded {awarded} badge(s).")

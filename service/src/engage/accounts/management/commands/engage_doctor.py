"""Operational health and readiness doctor command."""

from __future__ import annotations

import sys
from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from engage.health.services import run_checks


class Command(BaseCommand):
    """Print what the checks in ``engage.health`` find. The setup page shows the same checks."""

    help = "Run operational readiness and configuration diagnostics."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options for strict mode and network probe bypass.

        Args:
            parser: Command line argument parser.
        """
        parser.add_argument(
            "--strict",
            action="store_true",
            default=False,
            help="Exit with code 1 if any warning or failure is found.",
        )
        parser.add_argument(
            "--skip-network",
            action="store_true",
            default=False,
            help="Skip external HTTP reachability probes.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute doctor diagnostic suite and evaluate exit conditions.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.

        Raises:
            CommandError: If a check found a failure.
        """
        strict: bool = bool(options.get("strict", False))
        skip_network: bool = bool(options.get("skip_network", False))
        labels = {
            "ok": self.style.SUCCESS("[OK]  "),
            "warn": self.style.WARNING("[WARN]"),
            "fail": self.style.ERROR("[FAIL]"),
            "info": "[INFO]",
        }

        self.stdout.write("Running Engage operational doctor diagnostics...")
        counts: Counter[str] = Counter()
        for _check, result in run_checks(network=not skip_network):
            counts[result.level] += 1
            self.stdout.write(f"{labels[result.level]} {result.command}")

        self.stdout.write(
            f"\nDoctor diagnostics complete: "
            f"{counts['ok']} passed, {counts['warn']} warnings, {counts['fail']} failures."
        )

        if counts["fail"]:
            raise CommandError(f"Doctor diagnostics found {counts['fail']} failure(s).")
        if strict and counts["warn"]:
            sys.exit(1)

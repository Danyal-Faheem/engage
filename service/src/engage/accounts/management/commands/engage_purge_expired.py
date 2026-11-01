"""Management command to purge expired transient rows across Engage models."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from engage.events.models import CheckInAttempt
from engage.identity.models import OAuthAttempt
from engage.lti.models import OIDCLoginAttempt, PendingLaunch


class Command(BaseCommand):
    """Purge expired or consumed transient records from database."""

    help = "Purge expired or consumed transient records (OAuth, LTI, CheckIn)."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options for dry-run execution.

        Args:
            parser: Command line argument parser.
        """
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Report rows eligible for deletion without deleting them.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute purge queries and log counts per model.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.
        """
        dry_run: bool = bool(options.get("dry_run", False))
        now = timezone.now()
        checkin_cutoff = now - timedelta(hours=24)

        pending_qs = PendingLaunch.objects.filter(
            Q(expires_at__lte=now) | Q(consumed_at__isnull=False)
        )
        oidc_qs = OIDCLoginAttempt.objects.filter(
            Q(expires_at__lte=now) | Q(consumed_at__isnull=False)
        )
        oauth_qs = OAuthAttempt.objects.filter(
            Q(expires_at__lte=now) | Q(consumed_at__isnull=False)
        )
        checkin_qs = CheckInAttempt.objects.filter(
            Q(window_start__lte=checkin_cutoff)
            | (Q(window_start__isnull=True) & Q(event__ends_at__lte=now))
        )

        models_and_queries = [
            ("PendingLaunch", pending_qs),
            ("OIDCLoginAttempt", oidc_qs),
            ("OAuthAttempt", oauth_qs),
            ("CheckInAttempt", checkin_qs),
        ]

        total_count = 0
        prefix = "[DRY-RUN] " if dry_run else ""

        with transaction.atomic():
            for name, qs in models_and_queries:
                count = qs.count()
                total_count += count
                if not dry_run and count > 0:
                    qs.delete()
                action = "would be purged" if dry_run else "purged"
                self.stdout.write(f"{prefix}{name}: {count} row(s) {action}.")

        summary = "would be purged" if dry_run else "purged"
        self.stdout.write(f"{prefix}Total: {total_count} row(s) {summary}.")

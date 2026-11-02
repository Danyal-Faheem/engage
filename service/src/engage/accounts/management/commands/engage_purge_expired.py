"""Management command to purge expired transient rows across Engage models."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from engage.connectors.models import SyncJob
from engage.events.models import CheckInAttempt
from engage.identity.models import OAuthAttempt
from engage.lti.models import LaunchGrant, OIDCLoginAttempt, PendingLaunch

BATCH_SIZE: int = 500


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
        consumed_cutoff = now - timedelta(hours=1)

        pending_qs = PendingLaunch.objects.filter(
            Q(expires_at__lte=now) | Q(consumed_at__lte=consumed_cutoff)
        ).exclude(oauth_attempts__expires_at__gt=now, oauth_attempts__consumed_at__isnull=True)
        oidc_qs = OIDCLoginAttempt.objects.filter(
            Q(expires_at__lte=now) | Q(consumed_at__lte=consumed_cutoff)
        )
        oauth_qs = OAuthAttempt.objects.filter(
            Q(expires_at__lte=now) | Q(consumed_at__lte=consumed_cutoff)
        )
        checkin_qs = CheckInAttempt.objects.filter(
            Q(window_start__lte=checkin_cutoff) | Q(event__ends_at__lte=now)
        )
        launch_grant_qs = LaunchGrant.objects.filter(
            Q(expires_at__lte=now)
            | (Q(revoked_at__isnull=False) & Q(revoked_at__lte=consumed_cutoff))
        )
        sync_job_qs = SyncJob.objects.filter(
            finished_at__isnull=False,
            finished_at__lte=now - timedelta(days=30),
        )

        models_and_queries: list[tuple[str, Any, QuerySet[Any]]] = [
            ("PendingLaunch", PendingLaunch, pending_qs),
            ("OIDCLoginAttempt", OIDCLoginAttempt, oidc_qs),
            ("OAuthAttempt", OAuthAttempt, oauth_qs),
            ("CheckInAttempt", CheckInAttempt, checkin_qs),
            ("LaunchGrant", LaunchGrant, launch_grant_qs),
            ("SyncJob", SyncJob, sync_job_qs),
        ]

        total_count = 0
        prefix = "[DRY-RUN] " if dry_run else ""

        for name, model_cls, qs in models_and_queries:
            if dry_run:
                count = qs.count()
                total_count += count
                action = "would be purged"
                self.stdout.write(f"{prefix}{name}: {count} row(s) {action}.")
            else:
                model_count = 0
                while True:
                    pks = list(qs.values_list("pk", flat=True)[:BATCH_SIZE])
                    if not pks:
                        break
                    with transaction.atomic():
                        model_cls.objects.filter(pk__in=pks).delete()
                    model_count += len(pks)
                total_count += model_count
                self.stdout.write(f"{name}: {model_count} row(s) purged.")

        summary = "would be purged" if dry_run else "purged"
        self.stdout.write(f"{prefix}Total: {total_count} row(s) {summary}.")

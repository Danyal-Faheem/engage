"""Management command to purge expired transient rows across Engage models."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from engage.accounts.privacy import purge_joined_accounts
from engage.audit.models import AuditEvent
from engage.connectors.models import Course, Enrollment, ExternalUser, SyncJob
from engage.events.models import CheckInAttempt, RegistrationAnswer
from engage.identity.models import OAuthAttempt, SAMLAttempt, SAMLReplay
from engage.imports.purge import purge_import_data, purge_unclaimed_accounts
from engage.jobs.models import Job
from engage.lti.models import (
    AgsScoreJob,
    ConnectAssertion,
    DeepLinkSession,
    LaunchGrant,
    OIDCLoginAttempt,
    PendingLaunch,
)
from engage.media.services import purge_unreferenced_media
from engage.notifications.models import Notification, OutboundEmail
from engage.notifications.services import NOTIFICATION_RETENTION_DAYS
from engage.organizations.models import RecordShare

BATCH_SIZE: int = 500
# Days a record link stays after it is revoked or expires, before it is purged.
RECORD_SHARE_RETENTION_DAYS: int = 30


class Command(BaseCommand):
    """Purge expired or consumed transient records from database."""

    help = (
        "Purge expired or consumed transient records (sessions, OAuth, LTI, CheckIn, Connectors, "
        "import files and rows, unreferenced media). Erase imported accounts that nobody signed in "
        "to, and accounts that were joined to one that is erased."
    )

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
        retention_days: int = int(getattr(settings, "ENGAGE_SYNC_RETENTION_DAYS", 30))
        retention_cutoff = now - timedelta(days=retention_days)
        audit_retention_days: int = int(getattr(settings, "ENGAGE_AUDIT_RETENTION_DAYS", 730))
        audit_cutoff = now - timedelta(days=audit_retention_days)
        answer_retention_days: int = int(
            getattr(settings, "ENGAGE_EVENT_ANSWER_RETENTION_DAYS", 90)
        )
        answer_cutoff = now - timedelta(days=answer_retention_days)
        deeplink_cutoff = now - timedelta(days=1)

        pending_qs = (
            PendingLaunch.objects.filter(
                Q(expires_at__lte=now) | Q(consumed_at__lte=consumed_cutoff)
            )
            .exclude(oauth_attempts__expires_at__gt=now, oauth_attempts__consumed_at__isnull=True)
            .exclude(saml_attempts__expires_at__gt=now, saml_attempts__consumed_at__isnull=True)
            .exclude(
                saml_attempts__completion_expires_at__gt=now,
                saml_attempts__completed_at__isnull=True,
            )
        )
        oidc_qs = OIDCLoginAttempt.objects.filter(
            Q(expires_at__lte=now) | Q(consumed_at__lte=consumed_cutoff)
        )
        oauth_qs = OAuthAttempt.objects.filter(
            Q(expires_at__lte=now) | Q(consumed_at__lte=consumed_cutoff)
        )
        saml_attempt_qs = SAMLAttempt.objects.filter(expires_at__lte=now).filter(
            Q(completion_expires_at__isnull=True) | Q(completion_expires_at__lte=now)
        )
        saml_replay_qs = SAMLReplay.objects.filter(expires_at__lte=now)
        checkin_qs = CheckInAttempt.objects.filter(
            Q(window_start__lte=checkin_cutoff) | Q(event__ends_at__lte=now)
        )
        launch_grant_qs = LaunchGrant.objects.filter(
            Q(expires_at__lte=now)
            | (Q(revoked_at__isnull=False) & Q(revoked_at__lte=consumed_cutoff))
        )
        deeplink_qs = DeepLinkSession.objects.filter(expires_at__lte=deeplink_cutoff)
        connect_qs = ConnectAssertion.objects.filter(expires_at__lte=now)
        sync_job_qs = SyncJob.objects.filter(
            finished_at__isnull=False,
            finished_at__lte=retention_cutoff,
        )
        ags_job_qs = AgsScoreJob.objects.filter(
            status__in=[
                AgsScoreJob.Status.SUCCEEDED,
                AgsScoreJob.Status.FAILED,
                AgsScoreJob.Status.SKIPPED,
            ],
            finished_at__isnull=False,
            finished_at__lte=retention_cutoff,
        )
        job_qs = Job.objects.filter(
            status__in=[Job.Status.SUCCEEDED, Job.Status.FAILED],
            finished_at__isnull=False,
            finished_at__lte=retention_cutoff,
        )
        outbound_email_qs = OutboundEmail.objects.filter(
            status__in=[OutboundEmail.Status.SENT, OutboundEmail.Status.FAILED],
            updated_at__lte=retention_cutoff,
        )
        notification_qs = Notification.objects.filter(
            created_at__lte=now - timedelta(days=NOTIFICATION_RETENTION_DAYS),
        )
        ext_user_delete_qs = ExternalUser.objects.filter(
            user__isnull=True,
            enrollments__isnull=True,
            site_group_memberships__isnull=True,
            last_seen_at__lte=retention_cutoff,
        )
        ext_user_clear_qs = ExternalUser.objects.filter(
            user__isnull=False,
            enrollments__isnull=True,
            site_group_memberships__isnull=True,
            last_seen_at__lte=retention_cutoff,
        ).exclude(username="")
        enrollment_qs = Enrollment.objects.filter(
            is_active=False,
            ended_at__lte=retention_cutoff,
        )
        course_qs = Course.objects.filter(
            status=Course.Status.ARCHIVED,
            updated_at__lte=retention_cutoff,
        )
        record_share_cutoff = now - timedelta(days=RECORD_SHARE_RETENTION_DAYS)
        record_share_qs = RecordShare.objects.filter(
            Q(revoked_at__lte=record_share_cutoff) | Q(expires_at__lte=record_share_cutoff),
        )
        audit_qs = AuditEvent.objects.filter(at__lte=audit_cutoff)
        session_qs = Session.objects.filter(expire_date__lt=now)
        answer_qs = RegistrationAnswer.objects.filter(
            registration__event__ends_at__lte=answer_cutoff,
        )

        models_and_queries: list[tuple[str, Any, QuerySet[Any]]] = [
            ("Session", Session, session_qs),
            ("PendingLaunch", PendingLaunch, pending_qs),
            ("OIDCLoginAttempt", OIDCLoginAttempt, oidc_qs),
            ("OAuthAttempt", OAuthAttempt, oauth_qs),
            ("SAMLAttempt", SAMLAttempt, saml_attempt_qs),
            ("SAMLReplay", SAMLReplay, saml_replay_qs),
            ("CheckInAttempt", CheckInAttempt, checkin_qs),
            ("RegistrationAnswer", RegistrationAnswer, answer_qs),
            ("LaunchGrant", LaunchGrant, launch_grant_qs),
            ("DeepLinkSession", DeepLinkSession, deeplink_qs),
            ("ConnectAssertion", ConnectAssertion, connect_qs),
            ("SyncJob", SyncJob, sync_job_qs),
            ("AgsScoreJob", AgsScoreJob, ags_job_qs),
            ("Job", Job, job_qs),
            ("OutboundEmail", OutboundEmail, outbound_email_qs),
            ("Notification", Notification, notification_qs),
            ("Enrollment", Enrollment, enrollment_qs),
            ("ExternalUser", ExternalUser, ext_user_delete_qs),
            ("Course", Course, course_qs),
            ("RecordShare", RecordShare, record_share_qs),
            ("AuditEvent", AuditEvent, audit_qs),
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
                    pks = list(qs.order_by("pk").values_list("pk", flat=True)[:BATCH_SIZE])
                    if not pks:
                        break
                    with transaction.atomic():
                        model_cls.objects.filter(pk__in=pks).delete()
                    model_count += len(pks)
                total_count += model_count
                self.stdout.write(f"{name}: {model_count} row(s) purged.")

        imports = purge_import_data(now=now, dry_run=dry_run)
        imports |= purge_unclaimed_accounts(now=now, dry_run=dry_run)
        imports["User (joined to an erased one)"] = purge_joined_accounts(dry_run=dry_run)
        for name, count in imports.items():
            total_count += count
            self.stdout.write(
                f"{prefix}{name}: {count} row(s) {'would be purged' if dry_run else 'purged'}."
            )

        media_count = purge_unreferenced_media(now=now, dry_run=dry_run)
        total_count += media_count
        self.stdout.write(
            f"{prefix}MediaAsset: {media_count} row(s) "
            f"{'would be purged' if dry_run else 'purged'}."
        )

        if dry_run:
            clear_count = ext_user_clear_qs.count()
            self.stdout.write(
                f"{prefix}ExternalUser (clear username): {clear_count} row(s) would be cleared."
            )
        else:
            clear_count = 0
            while True:
                pks = list(
                    ext_user_clear_qs.order_by("pk").values_list("pk", flat=True)[:BATCH_SIZE]
                )
                if not pks:
                    break
                with transaction.atomic():
                    ExternalUser.objects.filter(pk__in=pks).update(username="")
                clear_count += len(pks)
            self.stdout.write(f"ExternalUser (clear username): {clear_count} row(s) cleared.")

        summary = "would be purged" if dry_run else "purged"
        clear_summary = "would be cleared" if dry_run else "cleared"
        self.stdout.write(
            f"{prefix}Total: {total_count} row(s) {summary}"
            + (f", {clear_count} row(s) {clear_summary}." if clear_count else ".")
        )

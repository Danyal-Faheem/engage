"""Management command to erase and anonymize an Engage user account."""

from __future__ import annotations

import uuid
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from engage.accounts.models import User
from engage.accounts.privacy import accounts_still_joined, erase_user


class Command(BaseCommand):
    """Anonymize a user into a tombstone and delete linked auth/transient PII."""

    help = "Erase and anonymize an Engage user account into a tombstone."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options for selecting and confirming the target user.

        Args:
            parser: Command line argument parser.
        """
        parser.add_argument(
            "--email",
            type=str,
            default="",
            help="Email address of the user to erase.",
        )
        parser.add_argument(
            "--user-id",
            type=str,
            default="",
            help="UUID primary key of the user to erase.",
        )
        parser.add_argument(
            "--reason",
            type=str,
            default="cli_erasure",
            help="Reason recorded on the ErasureRequest and AuditEvent.",
        )
        parser.add_argument(
            "--yes",
            action="store_true",
            default=False,
            help="Confirm irreversible erasure of personal data.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Validate arguments and execute tombstone erasure for the target user.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.

        Raises:
            CommandError: If confirmation is missing, arguments are invalid, or user is not found.
        """
        email = str(options.get("email") or "").strip()
        user_id_raw = str(options.get("user_id") or "").strip()
        reason = str(options.get("reason") or "cli_erasure").strip()
        confirmed = bool(options.get("yes", False))

        if bool(email) == bool(user_id_raw):
            raise CommandError("Specify exactly one of --email or --user-id.")
        if not confirmed:
            raise CommandError("Refusing to erase without --yes confirmation.")

        if user_id_raw:
            try:
                user_uuid = uuid.UUID(user_id_raw)
            except ValueError as err:
                raise CommandError(f"Invalid user UUID '{user_id_raw}'.") from err
            user = User.objects.filter(pk=user_uuid).first()
        else:
            user = User.objects.filter(email__iexact=email).first()

        if user is None:
            raise CommandError("Target user not found.")

        erasure_req = erase_user(user, requested_by=None, reason=reason)
        self.stdout.write(
            f"User {user.pk} erased (status={erasure_req.status}, request_id={erasure_req.pk})."
        )
        for other in accounts_still_joined([user.pk]):
            self.stdout.write(
                self.style.WARNING(
                    f"This account belonged to the same person as account {other}, which is not "
                    "erased. If the person asked to be erased, erase that one too."
                )
            )

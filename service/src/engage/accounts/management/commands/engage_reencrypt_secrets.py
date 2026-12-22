"""Management command to re-encrypt stored secrets under the first secrets key."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from engage.connectors.models import Connector
from engage.events.models import CalendarFeedToken, Event
from engage.identity.models import LoginProvider, SAMLProviderConfig
from engage.integrations.models import WebhookEndpoint
from engage.lti.models import ToolKey
from engage.secret_store import SecretStoreError, key_problem, reencrypt


class Command(BaseCommand):
    """Re-encrypt everything stored under ENGAGE_SECRETS_KEY with its first key."""

    help = (
        "Re-encrypt everything stored under ENGAGE_SECRETS_KEY with its first key: the LTI "
        "signing key, connector and login-provider secrets, SAML private keys, webhook signing "
        "secrets, check-in PINs, room-code secrets and calendar feed links. Put the new key first "
        "and keep the old one in the list while this runs, then drop the old key."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options.

        Args:
            parser: Command line argument parser.
        """
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Check that every stored secret can be decrypted, without changing anything.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Re-encrypt all stored secrets in one transaction.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.

        Raises:
            CommandError: If the keys are unusable or any stored secret cannot be decrypted;
                nothing is changed in that case.
        """
        problem = key_problem()
        if problem is not None:
            raise CommandError(problem.detail)
        dry_run = bool(options.get("dry_run", False))
        count = 0
        try:
            with transaction.atomic():
                for model in (Connector, LoginProvider):
                    rows = model.objects.exclude(client_secret_encrypted="").select_for_update()
                    for row in rows:
                        row.client_secret_encrypted = reencrypt(row.client_secret_encrypted)
                        if not dry_run:
                            row.save(update_fields=["client_secret_encrypted", "updated_at"])
                        count += 1
                saml_rows = SAMLProviderConfig.objects.exclude(
                    sp_private_key_encrypted=""
                ).select_for_update()
                for saml_row in saml_rows:
                    saml_row.sp_private_key_encrypted = reencrypt(saml_row.sp_private_key_encrypted)
                    if not dry_run:
                        saml_row.save(update_fields=["sp_private_key_encrypted", "updated_at"])
                    count += 1
                for tool_key in ToolKey.objects.exclude(
                    private_key_encrypted=""
                ).select_for_update():
                    tool_key.private_key_encrypted = reencrypt(tool_key.private_key_encrypted)
                    if not dry_run:
                        tool_key.save(update_fields=["private_key_encrypted"])
                    count += 1
                for endpoint in WebhookEndpoint.objects.exclude(
                    secret_encrypted=""
                ).select_for_update():
                    try:
                        endpoint.secret_encrypted = reencrypt(endpoint.secret_encrypted)
                    except SecretStoreError as err:
                        # Older releases skipped these, so a past rotation may have left one behind.
                        raise CommandError(
                            f'Webhook endpoint "{endpoint.name}": {err.detail} Nothing was '
                            "changed. Add the key that encrypted it to the list, or delete the "
                            "endpoint in Django admin and create it again."
                        ) from None
                    if not dry_run:
                        endpoint.save(update_fields=["secret_encrypted"])
                    count += 1
                event_rows = Event.objects.exclude(checkin_pin="", checkin_secret="")
                for event in event_rows.select_for_update():
                    for field in ("checkin_pin", "checkin_secret"):
                        token = getattr(event, field)
                        if token:
                            setattr(event, field, reencrypt(token))
                            count += 1
                    if not dry_run:
                        event.save(update_fields=["checkin_pin", "checkin_secret"])
                for feed_token in CalendarFeedToken.objects.exclude(
                    token_encrypted=""
                ).select_for_update():
                    try:
                        feed_token.token_encrypted = reencrypt(feed_token.token_encrypted)
                    except SecretStoreError:
                        # A kept copy of a calendar link is only a convenience. Clear one that
                        # cannot be opened rather than block the rotation; the link still works.
                        feed_token.token_encrypted = ""
                    else:
                        count += 1
                    if not dry_run:
                        feed_token.save(update_fields=["token_encrypted"])
        except SecretStoreError as err:
            raise CommandError(f"{err.detail} Nothing was changed.") from None
        verb = "would re-encrypt" if dry_run else "re-encrypted"
        self.stdout.write(f"{verb} {count} stored secret(s).")

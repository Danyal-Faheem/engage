"""Management command to generate or rotate LTI 1.3 tool signing keys."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import IntegrityError

from engage.lti.tool_keys import rotate_tool_key
from engage.secret_store import SecretStoreError


class Command(BaseCommand):
    """Generate or rotate the active LTI 1.3 tool RSA key."""

    help = "Generate or rotate LTI 1.3 tool private RSA key used for deep linking responses."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options for tool key rotation.

        Args:
            parser: Command line argument parser.
        """
        parser.add_argument(
            "--if-missing",
            action="store_true",
            default=False,
            help="Generate a new key only if no active tool key currently exists.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute key rotation or check existing active key.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.

        Raises:
            CommandError: If ENGAGE_SECRETS_KEY is missing or invalid, so a new key cannot be
                stored encrypted, or if another rotation finished first. This run changes nothing.
        """
        if_missing: bool = bool(options.get("if_missing", False))
        try:
            key = rotate_tool_key(if_missing=if_missing)
        except SecretStoreError as err:
            raise CommandError(f"{err.detail} The LTI tool key was not changed.") from None
        except IntegrityError:
            raise CommandError(
                "Another rotation finished first and its new LTI tool key is active. This run "
                "changed nothing."
            ) from None
        if key is None:
            self.stdout.write("Active LTI tool key already exists; skipping rotation.")
        else:
            self.stdout.write(f"Activated new LTI tool key: kid={key.kid}")

"""Management command that prints a new VAPID key pair for Web Push."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from engage.notifications.push import generate_vapid_keys


class Command(BaseCommand):
    """Print a P-256 VAPID key pair in the environment-variable format Engage reads."""

    help = "Print a new VAPID key pair for Web Push. Keep the private key secret."

    def handle(self, *args: Any, **options: Any) -> None:
        """Generate the key pair and print the three environment lines to set.

        Args:
            *args: Unused positional arguments.
            **options: Unused options.
        """
        public_key, private_key = generate_vapid_keys()
        self.stdout.write("# Set these in the Engage environment. Keep the private key secret.")
        self.stdout.write(f"ENGAGE_VAPID_PUBLIC_KEY={public_key}")
        self.stdout.write(f"ENGAGE_VAPID_PRIVATE_KEY={private_key}")
        self.stdout.write("ENGAGE_VAPID_SUBJECT=mailto:<an address the operator reads>")
        self.stdout.write(
            "# Changing the key pair makes every device allow push again on its next visit."
        )

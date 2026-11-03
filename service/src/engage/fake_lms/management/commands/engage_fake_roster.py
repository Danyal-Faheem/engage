"""Management command that edits the fake Open edX roster for the end-to-end suite."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from engage.fake_lms.openedx import remove_member, removed_usernames, reset_roster, restore_member


class Command(BaseCommand):
    """Remove, restore or reset members of the fake Open edX roster.

    Test only. The fake_lms app is installed only with ENGAGE_TEST_FAKE_LMS=1 and DJANGO_DEBUG=1,
    so this command exists only in the end-to-end suite and in a dev environment with that flag.
    The fake LMS reads the change on its next request, so the next sync sees it.
    """

    help = "Remove, restore or reset members of the fake Open edX roster (test only)."

    def add_arguments(self, parser: CommandParser) -> None:
        """Define the mutually exclusive roster actions.

        Args:
            parser: The argument parser for this command.
        """
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument(
            "--remove",
            metavar="USERNAME",
            help="Remove a member from the course roster, cohort and roles.",
        )
        group.add_argument(
            "--restore",
            metavar="USERNAME",
            help="Put a removed member back on the course roster.",
        )
        group.add_argument(
            "--reset",
            action="store_true",
            help="Forget every removal, so the roster is back to its fixture state.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Apply the requested roster change and print the removed members afterwards.

        Args:
            *args: Positional command arguments, unused.
            **options: Parsed options; exactly one of remove, restore and reset is set.

        Raises:
            CommandError: If the username is not a fake Open edX account.
        """
        remove: str | None = options["remove"]
        restore: str | None = options["restore"]
        try:
            if remove is not None:
                remove_member(remove)
                action = f"Removed {remove} from the fake Open edX roster."
            elif restore is not None:
                restore_member(restore)
                action = f"Restored {restore} to the fake Open edX roster."
            else:
                reset_roster()
                action = "Reset the fake Open edX roster."
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        removed = ", ".join(sorted(removed_usernames())) or "none"
        self.stdout.write(f"{action} Removed members: {removed}.")

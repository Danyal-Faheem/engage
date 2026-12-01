"""Management command that enrols or unenrols a fake Canvas user for the end-to-end suite."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from engage.fake_canvas.views import ENROLLMENT_ROLE_TYPES, enrol_user, unenrol_user


class Command(BaseCommand):
    """Enrol a fake Canvas user in a course, or remove the user's enrolment there.

    Test only. The fake_canvas app is installed only with ENGAGE_TEST_FAKE_CANVAS=1 and
    DJANGO_DEBUG=1, so this command exists only in the end-to-end suite and in a dev environment
    with that flag. The next enrolments request reads the change, so the next sync sees it.
    """

    help = "Enrol or unenrol a user in a fake Canvas course (test only)."

    def add_arguments(self, parser: CommandParser) -> None:
        """Define the course, user and role arguments.

        Args:
            parser: The argument parser for this command.
        """
        parser.add_argument(
            "--course", required=True, type=str, help="Fake Canvas course ID, for example 101."
        )
        parser.add_argument(
            "--user", required=True, type=int, help="Fake Canvas user ID, for example 2001."
        )
        parser.add_argument(
            "--role",
            choices=sorted(ENROLLMENT_ROLE_TYPES),
            default="student",
            help="Enrolment role (default: student). Ignored with --remove.",
        )
        parser.add_argument(
            "--section",
            type=int,
            default=None,
            help="Section ID to enrol into (default: the course's first section).",
        )
        parser.add_argument(
            "--remove",
            action="store_true",
            help="Remove the user's enrolment in the course instead of adding one.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Apply the enrolment change and say what changed.

        Args:
            *args: Positional command arguments, unused.
            **options: Parsed options: course, user, role, section and remove.

        Raises:
            CommandError: If the course, user, role or section is not a fake Canvas fixture value.
        """
        course: str = options["course"]
        user: int = options["user"]
        try:
            if options["remove"]:
                unenrol_user(course, user)
                action = f"Removed user {user} from course {course}."
            else:
                enrol_user(course, user, role=options["role"], section_id=options["section"])
                action = f"Enrolled user {user} in course {course} as {options['role']}."
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(action)

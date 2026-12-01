"""Management command to purge mirror data and archive spaces for a decommissioned connector."""

from __future__ import annotations

import uuid
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    Program,
    SiteGroup,
    SyncJob,
)
from engage.connectors.services import reconcile_program_space
from engage.organizations.models import Organization


class Command(BaseCommand):
    """Purge connector mirror rows and archive associated spaces."""

    help = "Purge mirror data and archive spaces for a specified connector UUID."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options.

        Args:
            parser: Command line argument parser.
        """
        parser.add_argument(
            "connector_id",
            type=str,
            help="UUID of the connector to purge.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Report count of affected spaces and mirror rows without executing deletion.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute purge queries and log counts.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.

        Raises:
            CommandError: If connector_id is not a valid UUID or connector does not exist.
        """
        connector_id_str: str = str(options["connector_id"])
        dry_run: bool = bool(options.get("dry_run", False))

        try:
            connector_uuid = uuid.UUID(connector_id_str)
        except ValueError as err:
            raise CommandError(f"Invalid connector UUID '{connector_id_str}'.") from err

        connector = Connector.objects.filter(id=connector_uuid).first()
        if connector is None:
            raise CommandError(f"Connector '{connector_id_str}' not found.")

        if SyncJob.objects.filter(connector=connector, status=SyncJob.Status.RUNNING).exists():
            raise CommandError(
                f"Connector '{connector.name}' has active running sync jobs. "
                "Stop the sync worker or wait for active jobs to finish before purging."
            )

        course_spaces = Organization.objects.filter(course__connector=connector)
        group_spaces = Organization.objects.filter(course_group__course__connector=connector)
        site_group_spaces = Organization.objects.filter(site_group__connector=connector)
        all_spaces = (course_spaces | group_spaces | site_group_spaces).distinct()
        # A program can span several connectors, so its space is handled after the purge.
        affected_programs = list(Program.objects.filter(courses__connector=connector).distinct())

        course_groups = CourseGroup.objects.filter(course__connector=connector)
        courses = Course.objects.filter(connector=connector)
        group_memberships = CourseGroupMembership.objects.filter(group__course__connector=connector)
        enrollments = Enrollment.objects.filter(course__connector=connector)
        external_users = ExternalUser.objects.filter(connector=connector)
        sync_jobs = SyncJob.objects.filter(connector=connector)
        site_groups = SiteGroup.objects.filter(connector=connector)

        spaces_count = all_spaces.count()
        courses_count = courses.count()
        groups_count = course_groups.count()
        enrollments_count = enrollments.count()
        group_memberships_count = group_memberships.count()
        external_users_count = external_users.count()
        sync_jobs_count = sync_jobs.count()
        site_groups_count = site_groups.count()

        prefix = "[DRY-RUN] " if dry_run else ""

        if dry_run:
            self.stdout.write(f"{prefix}Connector '{connector.name}' ({connector.id}):")
            self.stdout.write(f"{prefix}Spaces: {spaces_count} would be archived.")
            self.stdout.write(f"{prefix}Courses: {courses_count} would be purged.")
            self.stdout.write(f"{prefix}CourseGroups: {groups_count} would be purged.")
            self.stdout.write(f"{prefix}Enrollments: {enrollments_count} would be purged.")
            self.stdout.write(
                f"{prefix}CourseGroupMemberships: {group_memberships_count} would be purged."
            )
            self.stdout.write(f"{prefix}ExternalUsers: {external_users_count} would be purged.")
            self.stdout.write(f"{prefix}SiteGroups: {site_groups_count} would be purged.")
            self.stdout.write(f"{prefix}SyncJobs: {sync_jobs_count} would be purged.")
            return

        with transaction.atomic():
            connector.enabled = False
            connector.disabled_by_platform_at = None
            connector.save(update_fields=["enabled", "disabled_by_platform_at", "updated_at"])
            all_spaces.update(status=Organization.Status.ARCHIVED, updated_at=timezone.now())
            group_memberships.delete()
            course_groups.delete()
            enrollments.delete()
            courses.delete()
            site_groups.delete()  # cascades their memberships; spaces were archived above
            external_users.delete()
            sync_jobs.delete()
            now = timezone.now()
            for program in affected_programs:
                if program.courses.exists():
                    reconcile_program_space(program)  # drops this connector's members only
                elif program.space_id is not None:
                    Organization.objects.filter(pk=program.space_id).update(
                        status=Organization.Status.ARCHIVED, updated_at=now
                    )

        self.stdout.write(
            f"Connector '{connector.name}' ({connector.id}) purged successfully:\n"
            f"- {spaces_count} space(s) archived.\n"
            f"- {courses_count} course(s) purged.\n"
            f"- {groups_count} course group(s) purged.\n"
            f"- {enrollments_count} enrollment(s) purged.\n"
            f"- {group_memberships_count} group membership(s) purged.\n"
            f"- {external_users_count} external user(s) purged.\n"
            f"- {site_groups_count} site group(s) purged.\n"
            f"- {sync_jobs_count} sync job(s) purged."
        )

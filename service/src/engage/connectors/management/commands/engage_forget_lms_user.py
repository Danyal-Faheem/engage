"""Management command to forget an LMS user across connector mirror rows and sync memberships."""

from __future__ import annotations

import uuid
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from engage.connectors.models import (
    Connector,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    SiteGroupMembership,
)
from engage.organizations.models import Membership, Organization


class Command(BaseCommand):
    """Forget an LMS user, deleting mirror records and removing sync memberships."""

    help = "Delete external user mirror records and remove associated sync memberships."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options.

        Args:
            parser: Command line argument parser.
        """
        parser.add_argument(
            "connector_id",
            type=str,
            help="UUID of the connector.",
        )
        parser.add_argument(
            "external_user_id",
            type=str,
            help="Upstream LMS external user ID.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Report count of affected records without executing deletion.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute forget queries and log counts.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.

        Raises:
            CommandError: If connector_id is invalid, connector not found, or user not found.
        """
        connector_id_str: str = str(options["connector_id"])
        external_user_id: str = str(options["external_user_id"])
        dry_run: bool = bool(options.get("dry_run", False))

        try:
            connector_uuid = uuid.UUID(connector_id_str)
        except ValueError as err:
            raise CommandError(f"Invalid connector UUID '{connector_id_str}'.") from err

        connector = Connector.objects.filter(id=connector_uuid).first()
        if connector is None:
            raise CommandError(f"Connector '{connector_id_str}' not found.")

        external_user = ExternalUser.objects.filter(
            connector=connector,
            external_user_id=external_user_id,
        ).first()
        if external_user is None:
            raise CommandError(
                f"ExternalUser '{external_user_id}' not found for connector '{connector.name}'."
            )

        course_spaces = Organization.objects.filter(course__connector=connector)
        group_spaces = Organization.objects.filter(course_group__course__connector=connector)
        program_spaces = Organization.objects.filter(program__courses__connector=connector)
        site_group_spaces = Organization.objects.filter(site_group__connector=connector)
        connector_spaces = (
            course_spaces | group_spaces | program_spaces | site_group_spaces
        ).distinct()

        enrollments = Enrollment.objects.filter(external_user=external_user)
        group_memberships = CourseGroupMembership.objects.filter(
            enrollment__external_user=external_user
        )

        if external_user.user:
            sync_memberships = Membership.objects.filter(
                user=external_user.user,
                organization__in=connector_spaces,
                origin=Membership.Origin.SYNC,
            ).exclude(state=Membership.State.REMOVED)
        else:
            sync_memberships = Membership.objects.none()

        site_memberships = SiteGroupMembership.objects.filter(external_user=external_user)
        site_memberships_count = site_memberships.count()
        enrollments_count = enrollments.count()
        group_memberships_count = group_memberships.count()
        sync_memberships_count = sync_memberships.count()

        prefix = "[DRY-RUN] " if dry_run else ""

        if dry_run:
            self.stdout.write(
                f"{prefix}Forget ExternalUser '{external_user_id}' ({connector.name}):"
            )
            self.stdout.write(f"{prefix}ExternalUser: 1 record would be deleted.")
            self.stdout.write(f"{prefix}Enrollments: {enrollments_count} would be deleted.")
            self.stdout.write(
                f"{prefix}CourseGroupMemberships: {group_memberships_count} would be deleted."
            )
            self.stdout.write(
                f"{prefix}SiteGroupMemberships: {site_memberships_count} would be deleted."
            )
            self.stdout.write(
                f"{prefix}Sync memberships: {sync_memberships_count} would be removed."
            )
            return

        with transaction.atomic():
            if sync_memberships_count > 0:
                now = timezone.now()
                sync_memberships.update(
                    state=Membership.State.REMOVED,
                    role=Membership.Role.MEMBER,
                    removed_at=now,
                    updated_at=now,
                )
            group_memberships.delete()
            site_memberships.delete()
            enrollments.delete()
            external_user.delete()

        self.stdout.write(
            f"ExternalUser '{external_user_id}' forgotten successfully:\n"
            f"- 1 external user record deleted.\n"
            f"- {enrollments_count} enrollment(s) deleted.\n"
            f"- {group_memberships_count} course group membership(s) deleted.\n"
            f"- {site_memberships_count} site group membership(s) deleted.\n"
            f"- {sync_memberships_count} sync membership(s) removed."
        )

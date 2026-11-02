"""Management command to seed test users, organizations, events, and fake OAuth provider."""

from __future__ import annotations

import os
import uuid
from argparse import ArgumentParser
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import Attendance, CalendarFeedToken, Event, Registration
from engage.events.services import rotate_calendar_feed_token
from engage.identity.models import LoginProvider, ProviderAccount
from engage.organizations.models import Membership, Organization


class Command(BaseCommand):
    """Seed sample campus organizations, events, users, and fake OAuth provider."""

    help = "Seeds database with demo users, fake OAuth provider, organizations, and events."

    def add_arguments(self, parser: ArgumentParser) -> None:
        """Define command arguments."""
        parser.add_argument(
            "--base-url",
            type=str,
            default="http://localhost:5173",
            help="Base URL for public provider endpoints (default: http://localhost:5173)",
        )
        parser.add_argument(
            "--backend-url",
            type=str,
            default="http://127.0.0.1:8000",
            help="Backend URL for internal provider endpoints (default: http://127.0.0.1:8000)",
        )
        parser.add_argument(
            "--flush",
            action="store_true",
            help="Flush existing demo data before seeding",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute the seeding process.

        Raises:
            CommandError: If DJANGO_DEBUG is off; demo data must never be seeded or flushed
                in a production database.
        """
        if not settings.DEBUG:
            raise CommandError("engage_seed_demo only runs when DJANGO_DEBUG is enabled")

        base_url: str = options["base_url"].rstrip("/")
        backend_url: str = options["backend_url"].rstrip("/")
        flush: bool = options["flush"]

        with transaction.atomic():
            if flush:
                self.stdout.write("Flushing existing demo records...")
                Attendance.objects.all().delete()
                Registration.objects.all().delete()
                Event.objects.filter(
                    organization__slug__in=["robotics-society", "culinary-guild"]
                ).delete()
                Membership.objects.filter(
                    organization__slug__in=["robotics-society", "culinary-guild"]
                ).delete()
                Organization.objects.filter(
                    slug__in=["robotics-society", "culinary-guild"]
                ).delete()
                CalendarFeedToken.objects.all().delete()
                ProviderAccount.objects.filter(
                    username__in=["learner", "officer", "admin"]
                ).delete()
                LoginProvider.objects.filter(
                    id=uuid.UUID("00000000-0000-4000-a000-000000000001")
                ).delete()
                User.objects.filter(
                    email__in=[
                        "learner@campus.edu",
                        "officer@campus.edu",
                        "admin@campus.edu",
                    ]
                ).delete()

            self.stdout.write("1. Seeding Users...")
            learner, _ = User.objects.update_or_create(
                email="learner@campus.edu",
                defaults={
                    "display_name": "Jane Student",
                    "is_staff": False,
                    "is_active": True,
                },
            )

            officer, _ = User.objects.update_or_create(
                email="officer@campus.edu",
                defaults={
                    "display_name": "Alex Officer",
                    "is_staff": False,
                    "is_active": True,
                },
            )

            admin, _ = User.objects.update_or_create(
                email="admin@campus.edu",
                defaults={
                    "display_name": "Dean Smith",
                    "is_staff": True,
                    "is_superuser": True,
                    "is_active": True,
                },
            )

            self.stdout.write("2. Seeding Fake OAuth LoginProvider & ProviderAccounts...")
            os.environ["FAKE_OAUTH_CLIENT_SECRET"] = "fake-client-secret"
            provider, _ = LoginProvider.objects.update_or_create(
                id=uuid.UUID("00000000-0000-4000-a000-000000000001"),
                defaults={
                    "name": "Campus edX",
                    "kind": "openedx",
                    "client_id": "fake-client-id",
                    "client_secret_env": "FAKE_OAUTH_CLIENT_SECRET",
                    "base_url": f"{base_url}/fake_oauth",
                    "internal_base_url": f"{backend_url}/fake_oauth",
                    "enabled": True,
                },
            )

            ProviderAccount.objects.update_or_create(
                provider=provider,
                user=learner,
                defaults={"external_user_id": "1", "username": "learner"},
            )
            ProviderAccount.objects.update_or_create(
                provider=provider,
                user=officer,
                defaults={"external_user_id": "2", "username": "officer"},
            )
            ProviderAccount.objects.update_or_create(
                provider=provider,
                user=admin,
                defaults={"external_user_id": "3", "username": "admin"},
            )

            self.stdout.write("3. Seeding Campus Clubs...")
            robotics, _ = Organization.objects.update_or_create(
                slug="robotics-society",
                defaults={
                    "name": "Robotics & Autonomous Systems Society",
                    "category": Organization.Category.ENGINEERING_TECH,
                    "visibility": Organization.Visibility.LISTED,
                    "status": Organization.Status.ACTIVE,
                    "membership_policy": Organization.MembershipPolicy.OPEN,
                    "tagline": "Building autonomous ground rovers and aerial systems",
                    "description": (
                        "Student engineering club dedicated to autonomous rovers, drones, "
                        "and sensor fusion."
                    ),
                    "logo_url": (
                        "https://images.unsplash.com/photo-1485827404703-89b55fcc595e"
                        "?auto=format&fit=crop&w=256&q=80"
                    ),
                    "cover_image_url": (
                        "https://images.unsplash.com/photo-1581092160607-ee22621dd758"
                        "?auto=format&fit=crop&w=1200&q=80"
                    ),
                    "contact_email": "robotics@campus.edu",
                    "created_by": officer,
                },
            )
            Membership.objects.update_or_create(
                organization=robotics,
                user=officer,
                defaults={
                    "role": Membership.Role.OFFICER,
                    "state": Membership.State.ACTIVE,
                    "officer_title": "President",
                },
            )

            culinary, _ = Organization.objects.update_or_create(
                slug="culinary-guild",
                defaults={
                    "name": "Campus Culinary & Fermentation Guild",
                    "category": Organization.Category.ARTS_MEDIA,
                    "visibility": Organization.Visibility.LISTED,
                    "status": Organization.Status.ACTIVE,
                    "membership_policy": Organization.MembershipPolicy.APPROVAL,
                    "tagline": "Gastronomy, fermentation science, and artisan sourdough",
                    "description": (
                        "A student collective exploring fermentation science, food history, "
                        "and culinary crafts."
                    ),
                    "logo_url": (
                        "https://images.unsplash.com/photo-1556910103-1c02745aae4d"
                        "?auto=format&fit=crop&w=256&q=80"
                    ),
                    "cover_image_url": (
                        "https://images.unsplash.com/photo-1507048331197-7d4ac70811cf"
                        "?auto=format&fit=crop&w=1200&q=80"
                    ),
                    "contact_email": "culinary@campus.edu",
                    "created_by": officer,
                },
            )
            Membership.objects.update_or_create(
                organization=culinary,
                user=officer,
                defaults={
                    "role": Membership.Role.OFFICER,
                    "state": Membership.State.ACTIVE,
                    "officer_title": "Head Chef",
                },
            )

            self.stdout.write("4. Seeding Events...")
            now = timezone.now()

            # Event 1: Check-in active now
            event1, _ = Event.objects.update_or_create(
                organization=robotics,
                title="Autonomous Rover Showcase",
                defaults={
                    "category": Event.Category.WORKSHOP,
                    "status": Event.Status.PUBLISHED,
                    "starts_at": now - timedelta(minutes=10),
                    "ends_at": now + timedelta(hours=2),
                    "timezone": "UTC",
                    "location": "Engineering Quad Lab 101",
                    "capacity": 50,
                    "checkin_pin": "482913",
                    "creator": officer,
                    "description": "Live demonstration of student-built autonomous rovers.",
                },
            )
            Registration.objects.update_or_create(
                event=event1,
                user=learner,
                defaults={"status": Registration.Status.REGISTERED},
            )

            # Event 2: Upcoming
            event2, _ = Event.objects.update_or_create(
                organization=robotics,
                title="Future of AI in Space Robotics",
                defaults={
                    "category": Event.Category.SPEAKER,
                    "status": Event.Status.PUBLISHED,
                    "starts_at": now + timedelta(days=2),
                    "ends_at": now + timedelta(days=2, hours=2),
                    "timezone": "UTC",
                    "location": "Auditorium B",
                    "capacity": 100,
                    "checkin_pin": "123456",
                    "creator": officer,
                    "description": (
                        "Guest speaker talk exploring deep learning algorithms "
                        "for planetary rovers."
                    ),
                },
            )

            # Event 3: Past event
            event3, _ = Event.objects.update_or_create(
                organization=robotics,
                title="ROS2 Navigation Workshop",
                defaults={
                    "category": Event.Category.WORKSHOP,
                    "status": Event.Status.PUBLISHED,
                    "starts_at": now - timedelta(days=5),
                    "ends_at": now - timedelta(days=5) + timedelta(hours=2),
                    "timezone": "UTC",
                    "location": "Room 204",
                    "creator": officer,
                    "description": "Hands-on session configuring Nav2 for mobile robots.",
                },
            )
            reg3, _ = Registration.objects.update_or_create(
                event=event3,
                user=learner,
                defaults={"status": Registration.Status.REGISTERED},
            )
            Attendance.objects.update_or_create(
                registration=reg3,
                defaults={
                    "checked_in_at": event3.starts_at + timedelta(minutes=10),
                    "checked_in_by": officer,
                },
            )

            # Event 4: Cancelled event
            Event.objects.update_or_create(
                organization=robotics,
                title="Cancelled Quad Social",
                defaults={
                    "status": Event.Status.CANCELLED,
                    "starts_at": now + timedelta(days=7),
                    "ends_at": now + timedelta(days=7, hours=2),
                    "timezone": "UTC",
                    "location": "Campus Quad Lawn",
                    "creator": officer,
                    "cancelled_by": officer,
                    "cancelled_at": now,
                    "description": "Cancelled due to scheduled quad lawn maintenance.",
                },
            )

            # Event 5: Draft, visible only to the hosting club's officers and staff
            Event.objects.update_or_create(
                organization=robotics,
                title="Robotics Hackathon Planning",
                defaults={
                    "category": Event.Category.COMPETITION,
                    "status": Event.Status.DRAFT,
                    "starts_at": now + timedelta(days=14),
                    "ends_at": now + timedelta(days=14, hours=4),
                    "timezone": "UTC",
                    "location": "Engineering Quad Lab 101",
                    "checkin_pin": "735091",
                    "creator": officer,
                    "description": "Planning session for the spring hackathon. Not yet published.",
                },
            )

            # Event 6: Open walk-in event kept apart so wrong-PIN e2e tests never touch the
            # failure cap of the Rover check-in flow.
            Event.objects.update_or_create(
                organization=robotics,
                title="PIN Retry Drill",
                defaults={
                    "category": Event.Category.WORKSHOP,
                    "status": Event.Status.PUBLISHED,
                    "starts_at": now - timedelta(minutes=10),
                    "ends_at": now + timedelta(hours=2),
                    "timezone": "UTC",
                    "location": "Engineering Quad Lab 101",
                    "checkin_pin": "246810",
                    "creator": officer,
                    "description": "Seeded for check-in error handling tests.",
                },
            )

            self.stdout.write("5. Seeding Calendar Token...")
            rotate_calendar_feed_token(learner)

        self.stdout.write(self.style.SUCCESS("Engage demo seed completed successfully."))

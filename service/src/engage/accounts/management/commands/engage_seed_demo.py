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
from django.db.models import Q
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
)
from engage.connectors.services import link_external_users_for, reconcile_spaces
from engage.events.models import Attendance, CalendarFeedToken, ContextEvent, Event, Registration
from engage.events.services import create_event, publish_event, rotate_calendar_feed_token
from engage.identity.models import LoginProvider, ProviderAccount
from engage.lti.models import (
    DeepLinkSession,
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
)
from engage.lti.tool_keys import rotate_tool_key
from engage.organizations.models import ContextOrganization, Membership, Organization

# The demo LMS host is reserved (.invalid) and never answers. The long sync interval stops
# scheduled syncs only: a learner's first sign-in after the course goes stale still queues a
# launch sync, and that attempt fails harmlessly against the reserved host.
DEMO_LMS_URL = "https://lms.demo.invalid"
# With ENGAGE_TEST_FAKE_LMS the demo platform is the test LTI platform under the browser origin,
# because launches and deep-link returns must reach it from the browser (see engage.fake_lms).
FAKE_LMS_PATH = "/fake_lms"
DEMO_COURSE_KEY = "course-v1:Engage+ROBO101+2026_T1"
# Fixed id, so the picker can be opened directly and the e2e suite can name it.
DEMO_DEEP_LINK_SESSION_ID = uuid.UUID("e3a1c5d7-2b4f-4c6e-8a9b-0d1e2f3a4b5c")
# (display name, email, LMS user id, username) of the classmates who joined the robotics club.
DEMO_PEERS = (
    ("Priya Shah", "peer1@campus.edu", "11", "peer-1"),
    ("Mateo Ruiz", "peer2@campus.edu", "12", "peer-2"),
    ("Leila Haddad", "peer3@campus.edu", "13", "peer-3"),
    ("Kenji Mori", "peer4@campus.edu", "14", "peer-4"),
)
DEMO_USERNAMES = ["instructor", *(username for _, _, _, username in DEMO_PEERS)]
DEMO_EMAILS = ["instructor@campus.edu", *(email for _, email, _, _ in DEMO_PEERS)]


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
                # Before the clubs: a picker selection links the demo context to them (PROTECT).
                # Both issuers are flushed, so a run in the other mode cannot leave a registration.
                self._flush_course_data({DEMO_LMS_URL, f"{base_url}{FAKE_LMS_PATH}"})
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
                    username__in=["learner", "officer", "admin", *DEMO_USERNAMES]
                ).delete()
                LoginProvider.objects.filter(
                    id=uuid.UUID("00000000-0000-4000-a000-000000000001")
                ).delete()
                User.objects.filter(
                    email__in=[
                        "learner@campus.edu",
                        "officer@campus.edu",
                        "admin@campus.edu",
                        *DEMO_EMAILS,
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

            self.stdout.write("5. Seeding Open edX course data...")
            self._seed_course_data(provider, learner, robotics, base_url, backend_url)

            self.stdout.write("6. Seeding Calendar Token...")
            rotate_calendar_feed_token(learner)

        self.stdout.write(self.style.SUCCESS("Engage demo seed completed successfully."))

    def _flush_course_data(self, issuers: set[str]) -> None:
        """Delete the demo connector, its course mirror, its spaces and its LTI records.

        Runs in dependency order: a space goes only after the course that owns it, and the LTI
        registration only after the connector that points at it.

        Args:
            issuers: Demo platform issuers to flush; the fake platform and the real demo URL.
        """
        registrations = LTIRegistration.objects.filter(issuer__in=issuers)
        contexts = LTIContext.objects.filter(deployment__registration__in=registrations)
        connectors = Connector.objects.filter(base_url=DEMO_LMS_URL)
        space_pks = list(
            Organization.objects.filter(
                Q(course__connector__in=connectors)
                | Q(course_group__course__connector__in=connectors)
            ).values_list("pk", flat=True)
        )
        DeepLinkSession.objects.filter(registration__in=registrations).delete()
        # Launch records reference the registration, a user and a context with PROTECT, so they
        # go before the registration and before the demo users. Real launches create them.
        LaunchGrant.objects.filter(registration__in=registrations).delete()
        LTIIdentity.objects.filter(registration__in=registrations).delete()
        OIDCLoginAttempt.objects.filter(registration__in=registrations).delete()
        ContextOrganization.objects.filter(context__in=contexts).delete()
        ContextEvent.objects.filter(context__in=contexts).delete()
        Event.objects.filter(organization__pk__in=space_pks).delete()
        Membership.objects.filter(organization__pk__in=space_pks).delete()
        Course.objects.filter(connector__in=connectors).delete()
        Organization.objects.filter(pk__in=space_pks).delete()
        ExternalUser.objects.filter(connector__in=connectors).delete()
        connectors.delete()
        contexts.delete()
        LTIDeployment.objects.filter(registration__in=registrations).delete()
        registrations.delete()

    def _seed_course_data(
        self,
        provider: LoginProvider,
        learner: User,
        robotics: Organization,
        base_url: str,
        backend_url: str,
    ) -> None:
        """Seed the Open edX demo course: connector, mirror rows, spaces, LTI context and picker.

        The mirror rows are written directly, because a sync needs the live LMS. Account linking,
        space reconciliation, the course event and the tool key go through the real services.
        Every row is updated in place, so running the command again is safe.

        With ENGAGE_TEST_FAKE_LMS the LTI registration points at the test platform under
        ``base_url``, and its keys are fetched from ``backend_url``.

        Args:
            provider: Fake Campus edX login provider that the connector authenticates against.
            learner: Learner persona, enrolled as a learner in the demo course.
            robotics: Robotics club that the classmates join.
            base_url: Browser-facing origin, without a trailing slash.
            backend_url: Origin that the Engage server uses to reach itself, without a slash.
        """
        now = timezone.now()
        if settings.ENABLE_FAKE_LMS:
            issuer = f"{base_url}{FAKE_LMS_PATH}"
            auth_login_url = f"{issuer}/auth/login/"
            platform_jwks_url = f"{issuer}/jwks/"
            internal_jwks_url = f"{backend_url}{FAKE_LMS_PATH}/jwks/"
            deep_link_return_url = f"{issuer}/deep-link/return/"
        else:
            issuer = DEMO_LMS_URL
            auth_login_url = f"{DEMO_LMS_URL}/auth/login/"
            platform_jwks_url = f"{DEMO_LMS_URL}/api/lti_consumer/v1/public_keysets/"
            internal_jwks_url = ""
            deep_link_return_url = f"{DEMO_LMS_URL}/lti_consumer/v1/deep_linking/return/"
        registration, _ = LTIRegistration.objects.update_or_create(
            issuer=issuer,
            client_id="engage-demo-lti",
            defaults={
                "auth_login_url": auth_login_url,
                "auth_token_url": f"{DEMO_LMS_URL}/login/oauth2/token/",
                "platform_jwks_url": platform_jwks_url,
                "trusted_internal_jwks_url": internal_jwks_url,
                "login_provider": provider,
                "enabled": True,
            },
        )
        deployment, _ = LTIDeployment.objects.get_or_create(
            registration=registration, deployment_id="demo-deployment"
        )
        lti_context, _ = LTIContext.objects.update_or_create(
            deployment=deployment,
            context_id=DEMO_COURSE_KEY,
            defaults={"title": "Intro to Robotics", "label": DEMO_COURSE_KEY},
        )
        connector, _ = Connector.objects.update_or_create(
            kind=Connector.Kind.OPENEDX,
            base_url=DEMO_LMS_URL,
            defaults={
                "name": "Demo Open edX",
                "login_provider": provider,
                "registration": registration,
                "client_id": "engage-demo-connector",
                "client_secret_env": "ENGAGE_DEMO_CONNECTOR_SECRET",
                "enabled": True,
                "sync_interval": timedelta(days=3650),
            },
        )
        course, _ = Course.objects.update_or_create(
            connector=connector,
            external_id=DEMO_COURSE_KEY,
            defaults={
                "title": "Intro to Robotics",
                "short_code": "ROBO101",
                "starts_at": now - timedelta(days=30),
                "ends_at": now + timedelta(days=120),
                "tracked": True,
                "status": Course.Status.ACTIVE,
                "missing_since": None,
                # Set before linking, so link_external_users_for queues no launch sync.
                "synced_at": now,
            },
        )

        instructor, _ = User.objects.update_or_create(
            email="instructor@campus.edu",
            defaults={"display_name": "Riley Instructor", "is_staff": False, "is_active": True},
        )
        ProviderAccount.objects.update_or_create(
            provider=provider,
            user=instructor,
            defaults={"external_user_id": "4", "username": "instructor"},
        )
        peers: list[User] = []
        for name, email, lms_id, username in DEMO_PEERS:
            peer, _ = User.objects.update_or_create(
                email=email,
                defaults={"display_name": name, "is_staff": False, "is_active": True},
            )
            ProviderAccount.objects.update_or_create(
                provider=provider,
                user=peer,
                defaults={"external_user_id": lms_id, "username": username},
            )
            peers.append(peer)

        cohort, _ = CourseGroup.objects.update_or_create(
            course=course,
            kind=CourseGroup.Kind.COHORT,
            external_id="cohort-a",
            defaults={"name": "Cohort A", "synced_at": now},
        )
        members = [
            (learner, Enrollment.Role.LEARNER),
            (instructor, Enrollment.Role.TEACHING_STAFF),
            *((peer, Enrollment.Role.LEARNER) for peer in peers),
        ]
        for user, role in members:
            account = ProviderAccount.objects.get(provider=provider, user=user)
            external_user, _ = ExternalUser.objects.update_or_create(
                connector=connector,
                external_user_id=account.external_user_id,
                defaults={"username": account.username, "last_seen_at": now},
            )
            link_external_users_for(account)
            enrollment, _ = Enrollment.objects.update_or_create(
                course=course,
                external_user=external_user,
                defaults={"role": role, "is_active": True, "ended_at": None, "last_seen_at": now},
            )
            if role == Enrollment.Role.LEARNER:
                CourseGroupMembership.objects.get_or_create(group=cohort, enrollment=enrollment)

        reconcile_spaces(course)
        course.refresh_from_db()

        for peer in peers:
            Membership.objects.update_or_create(
                organization=robotics,
                user=peer,
                defaults={"role": Membership.Role.MEMBER, "state": Membership.State.ACTIVE},
            )

        if (
            course.space is not None
            and not Event.objects.filter(organization=course.space).exists()
        ):
            lab = create_event(
                instructor,
                course.space,
                title="Robotics Lab 1: Sensors and State",
                starts_at=now + timedelta(days=3),
                ends_at=now + timedelta(days=3, hours=2),
                category=Event.Category.WORKSHOP,
                location="Robotics Lab, Engineering Hall 2",
                description="First hands-on lab: wiring range sensors to a mobile base.",
            )
            publish_event(instructor, lab)

        # Expiry is 30 days from each run, and re-seeding renews it. The picker needs only the
        # owner and an unexpired session. Its response is signed with the active tool key.
        DeepLinkSession.objects.update_or_create(
            id=DEMO_DEEP_LINK_SESSION_ID,
            defaults={
                "user": instructor,
                "registration": registration,
                "deployment": deployment,
                "context": lti_context,
                "return_url": deep_link_return_url,
                "data": "",
                "signed_jwt": "",
                "accept_multiple": False,
                "expires_at": now + timedelta(days=30),
                "consumed_at": None,
            },
        )
        rotate_tool_key(if_missing=True)

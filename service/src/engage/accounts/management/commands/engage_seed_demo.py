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
from django.db.models import ProtectedError, Q, RestrictedError
from django.utils import timezone

from engage.accounts.models import User
from engage.badges.models import BadgeClass
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    Program,
)
from engage.connectors.services import link_external_users_for, reconcile_spaces
from engage.events.models import Attendance, CalendarFeedToken, ContextEvent, Event, Registration
from engage.events.services import (
    create_event,
    new_checkin_secret_token,
    publish_event,
    rotate_calendar_feed_token,
    seal_checkin_value,
)
from engage.fake_lms.openedx import CONNECTOR_CLIENT_ID, reset_roster
from engage.identity.models import LoginProvider, ProviderAccount
from engage.jobs.services import run_pending_jobs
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
from engage.media.models import MediaAsset
from engage.organizations.models import (
    Announcement,
    ContextOrganization,
    Membership,
    OfficerPosition,
    Organization,
)

# The demo LMS host is reserved (.invalid) and never answers. The long sync interval stops
# scheduled syncs only: a learner's first sign-in after the course goes stale still queues a
# launch sync, and that attempt fails harmlessly against the reserved host.
DEMO_LMS_URL = "https://lms.demo.invalid"
# With ENGAGE_TEST_FAKE_LMS the demo platform is the test LTI platform under the browser origin,
# because launches and deep-link returns must reach it from the browser (see engage.fake_lms).
FAKE_LMS_PATH = "/fake_lms"
# With ENGAGE_TEST_FAKE_LMS the demo connector syncs from the fake Open edX REST surface, mounted
# under the same origins as the fake LTI platform (see engage.fake_lms.openedx).
FAKE_OPENEDX_PATH = f"{FAKE_LMS_PATH}/openedx"
# Password of the demo admin in fake mode, so the end-to-end suite can sign in to the admin site.
FAKE_ADMIN_PASSWORD = "admin"
FAKE_LEARNER_PASSWORD = "student"
DEMO_COURSE_KEY = "course-v1:Engage+ROBO101+2026_T1"
DEMO_SECOND_COURSE_KEY = "course-v1:Engage+DATA101+2026_T1"
# Fixed id, so the picker can be opened directly and the e2e suite can name it.
DEMO_DEEP_LINK_SESSION_ID = uuid.UUID("e3a1c5d7-2b4f-4c6e-8a9b-0d1e2f3a4b5c")
# (display name, email, LMS user id, username) of the classmates who joined the robotics club.
DEMO_PEERS = (
    ("Priya Shah", "peer1@campus.edu", "11", "peer-1"),
    ("Mateo Ruiz", "peer2@campus.edu", "12", "peer-2"),
    ("Leila Haddad", "peer3@campus.edu", "13", "peer-3"),
    ("Kenji Mori", "peer4@campus.edu", "14", "peer-4"),
)
DEMO_EMAILS = ["instructor@campus.edu", *(email for _, email, _, _ in DEMO_PEERS)]
# Every seeded account. A flush deletes only these users, never other accounts.
DEMO_USER_EMAILS = ["learner@campus.edu", "officer@campus.edu", "admin@campus.edu", *DEMO_EMAILS]
# The campus badge that --with-badge seeds. The end-to-end spec looks it up by this name.
DEMO_BADGE_NAME = "Checked in at a club event"
# The seed owns these club slugs and rewrites them on every run, so a flush removes them too.
DEMO_CLUB_SLUGS = ("robotics-society", "culinary-guild")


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
        parser.add_argument(
            "--untracked-course",
            action="store_true",
            help=(
                "Seed the demo course as discovered but untracked: no roster, cohort, spaces or "
                "lab event. Combine with --flush, because old mirror rows are not removed."
            ),
        )
        parser.add_argument(
            "--multi-context-course",
            action="store_true",
            help="Also seed a second mirrored course for multi-context E2E coverage.",
        )
        parser.add_argument(
            "--with-badge",
            action="store_true",
            help=(
                "Also seed a campus-wide badge class that a club check-in earns. The learner "
                "gets it when the badge evaluator runs (engage_evaluate_badges)."
            ),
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
        untracked: bool = options["untracked_course"]
        multi_context_course: bool = options["multi_context_course"]
        with_badge: bool = options["with_badge"]
        if multi_context_course and untracked:
            raise CommandError("--multi-context-course cannot be combined with --untracked-course")

        with transaction.atomic():
            if flush:
                self.stdout.write("Flushing existing demo records...")
                try:
                    self._flush_demo_records(
                        {DEMO_LMS_URL, f"{base_url}{FAKE_LMS_PATH}"},
                        {DEMO_LMS_URL, f"{base_url}{FAKE_OPENEDX_PATH}"},
                    )
                except (ProtectedError, RestrictedError) as exc:
                    # Raised inside the atomic block, so nothing above is committed.
                    rows = (
                        exc.protected_objects
                        if isinstance(exc, ProtectedError)
                        else exc.restricted_objects
                    )
                    names = ", ".join(sorted({type(row).__name__ for row in rows}))
                    raise CommandError(
                        "Flush refused: records outside the demo data still reference demo "
                        f"records ({names}). Nothing was deleted; remove or re-own those "
                        "records, then run --flush again."
                    ) from exc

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
            if settings.ENABLE_FAKE_LMS:
                # The end-to-end suite signs in to the admin site. Other modes leave the
                # password alone.
                admin.set_password(FAKE_ADMIN_PASSWORD)
                admin.save(update_fields=["password"])
                learner.set_password(FAKE_LEARNER_PASSWORD)
                learner.save(update_fields=["password"])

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
                    "disabled_by_platform_at": None,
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
            president, _ = OfficerPosition.objects.update_or_create(
                organization=robotics,
                title="President",
                defaults={
                    "sort": 1,
                    "is_primary_contact": True,
                    "handover_notes": "Book the rover field day with facilities two weeks ahead.",
                },
            )
            Membership.objects.update_or_create(
                organization=robotics,
                user=officer,
                defaults={
                    "role": Membership.Role.OFFICER,
                    "state": Membership.State.ACTIVE,
                    "officer_title": "President",
                    "position": president,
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
                    "checkin_pin": seal_checkin_value("482913"),
                    "checkin_secret": new_checkin_secret_token(),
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
                    "checkin_pin": seal_checkin_value("123456"),
                    "checkin_secret": new_checkin_secret_token(),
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
                    "checkin_pin": seal_checkin_value("735091"),
                    "checkin_secret": new_checkin_secret_token(),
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
                    "checkin_pin": seal_checkin_value("246810"),
                    "checkin_secret": new_checkin_secret_token(),
                    "creator": officer,
                    "description": "Seeded for check-in error handling tests.",
                },
            )

            self.stdout.write("5. Seeding Open edX course data...")
            self._seed_course_data(
                provider,
                learner,
                robotics,
                base_url,
                backend_url,
                untracked=untracked,
                multi_context_course=multi_context_course,
            )

            self.stdout.write("6. Seeding Calendar Token...")
            rotate_calendar_feed_token(learner)

            if with_badge:
                self.stdout.write("7. Seeding a campus badge class...")
                BadgeClass.objects.update_or_create(
                    name=DEMO_BADGE_NAME,
                    defaults={
                        "description": "Checked in to a club event.",
                        "rule_type": BadgeClass.RuleType.ATTENDED_EVENTS,
                        "rule_count": 1,
                        "issuer": None,
                        "active": True,
                        "created_by": admin,
                    },
                )

        if settings.ENABLE_FAKE_LMS:
            # A fresh run must not inherit members removed by an earlier end-to-end run.
            # Reset after the transaction, so a failed seed leaves the roster file alone.
            reset_roster()
        # The seed publishes events through the service, which queues the new-event notices.
        # Deliver them here, so a seeded database has the same inboxes as before.
        run_pending_jobs("engage-seed")
        self.stdout.write(self.style.SUCCESS("Engage demo seed completed successfully."))

    def _flush_demo_records(self, issuers: set[str], connector_urls: set[str]) -> None:
        """Delete demo-owned records in dependency order and leave every real record alone.

        Demo-owned records are those a demo user created or holds, the demo clubs and programs
        with their spaces, and the demo LMS connector with its course mirror, spaces and LTI
        records. Course spaces go whole, with their memberships, events, registrations and
        attendance, because the demo connector mirrors their roster. Real records are never
        selected. A real record that still points at a demo-owned one raises ProtectedError,
        which the caller turns into a refusal, and the transaction rolls back.

        Args:
            issuers: Demo platform issuers to flush; the fake platform and the real demo URL.
            connector_urls: Demo connector base URLs to flush; the fake Open edX origin and the
                real demo URL.
        """
        user_pks = list(
            User.objects.filter(email__in=DEMO_USER_EMAILS).values_list("pk", flat=True)
        )
        registrations = list(
            LTIRegistration.objects.filter(issuer__in=issuers).values_list("pk", flat=True)
        )
        contexts = list(
            LTIContext.objects.filter(deployment__registration__in=registrations).values_list(
                "pk", flat=True
            )
        )
        connectors = list(
            Connector.objects.filter(base_url__in=connector_urls).values_list("pk", flat=True)
        )
        course_space_pks = list(
            Organization.objects.filter(
                Q(course__connector__in=connectors)
                | Q(course_group__course__connector__in=connectors)
            ).values_list("pk", flat=True)
        )
        program_pks = list(
            Program.objects.filter(created_by__in=user_pks).values_list("pk", flat=True)
        )
        program_space_pks = list(
            Program.objects.filter(pk__in=program_pks, space__isnull=False).values_list(
                "space", flat=True
            )
        )
        club_pks = list(
            Organization.objects.filter(
                Q(slug__in=DEMO_CLUB_SLUGS) | Q(created_by__in=user_pks)
            ).values_list("pk", flat=True)
        )

        # LTI rows that protect the registration, a user, or a context go before those.
        DeepLinkSession.objects.filter(registration__in=registrations).delete()
        LaunchGrant.objects.filter(
            Q(user__in=user_pks) | Q(registration__in=registrations) | Q(context__in=contexts)
        ).delete()
        LTIIdentity.objects.filter(
            Q(user__in=user_pks) | Q(registration__in=registrations)
        ).delete()
        OIDCLoginAttempt.objects.filter(registration__in=registrations).delete()
        ContextOrganization.objects.filter(
            Q(context__in=contexts) | Q(created_by__in=user_pks)
        ).delete()
        ContextEvent.objects.filter(Q(context__in=contexts) | Q(created_by__in=user_pks)).delete()
        # Attendance protects its registration, and a registration protects its event and user.
        Attendance.objects.filter(
            Q(registration__user__in=user_pks)
            | Q(registration__event__organization__in=course_space_pks)
        ).delete()
        Registration.objects.filter(
            Q(user__in=user_pks) | Q(event__organization__in=course_space_pks)
        ).delete()
        Event.objects.filter(
            Q(creator__in=user_pks) | Q(organization__in=course_space_pks)
        ).delete()
        Membership.objects.filter(
            Q(user__in=user_pks) | Q(organization__in=course_space_pks)
        ).delete()
        Program.objects.filter(pk__in=program_pks).delete()
        # A course and its groups protect their space, so the course goes before the spaces.
        Course.objects.filter(connector__in=connectors).delete()
        demo_org_pks = [*course_space_pks, *club_pks, *program_space_pks]
        # Updates and images protect their club, so they go first. A club's logo or cover is only
        # a pointer that the club's delete clears.
        Announcement.objects.filter(organization__in=demo_org_pks).delete()
        MediaAsset.objects.filter(organization__in=demo_org_pks).delete()
        OfficerPosition.objects.filter(organization__in=demo_org_pks).delete()
        # Clubs and program spaces go after everything they protect. A real member, event,
        # registration or association still attached to one raises ProtectedError here.
        Organization.objects.filter(pk__in=demo_org_pks).delete()
        CalendarFeedToken.objects.filter(user__in=user_pks).delete()
        ProviderAccount.objects.filter(user__in=user_pks).delete()
        ExternalUser.objects.filter(connector__in=connectors).delete()
        Connector.objects.filter(pk__in=connectors).delete()
        LTIContext.objects.filter(pk__in=contexts).delete()
        LTIDeployment.objects.filter(registration__in=registrations).delete()
        LTIRegistration.objects.filter(pk__in=registrations).delete()
        LoginProvider.objects.filter(id=uuid.UUID("00000000-0000-4000-a000-000000000001")).delete()
        User.objects.filter(pk__in=user_pks).delete()

    def _seed_course_data(
        self,
        provider: LoginProvider,
        learner: User,
        robotics: Organization,
        base_url: str,
        backend_url: str,
        *,
        untracked: bool,
        multi_context_course: bool,
    ) -> None:
        """Seed the Open edX demo course: connector, mirror rows, spaces, LTI context and picker.

        The mirror rows are written directly, because a sync needs the live LMS. Account linking,
        space reconciliation, the course event and the tool key go through the real services.
        Every row is updated in place, so running the command again is safe.

        With ENGAGE_TEST_FAKE_LMS the LTI registration points at the test platform under
        ``base_url``, its keys are fetched from ``backend_url``, and the connector syncs from the
        fake Open edX REST surface under the same two origins.

        With ``untracked`` the course row is seeded as discovered but not tracked. Its roster,
        cohort, spaces and lab event are not written, so the first sync can really build them.

        Args:
            provider: Fake Campus edX login provider that the connector authenticates against.
            learner: Learner persona, enrolled as a learner in the demo course.
            robotics: Robotics club that the classmates join.
            base_url: Browser-facing origin, without a trailing slash.
            backend_url: Origin that the Engage server uses to reach itself, without a slash.
            untracked: Seed the course without its roster, spaces or lab event.
            multi_context_course: Also seed a second mirrored course for multi-context E2E tests.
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
        if settings.ENABLE_FAKE_LMS:
            connector_base_url = f"{base_url}{FAKE_OPENEDX_PATH}"
            connector_internal_url = f"{backend_url}{FAKE_OPENEDX_PATH}"
        else:
            connector_base_url = DEMO_LMS_URL
            connector_internal_url = ""
        connector, _ = Connector.objects.update_or_create(
            kind=Connector.Kind.OPENEDX,
            base_url=connector_base_url,
            defaults={
                "name": "Demo Open edX",
                "login_provider": provider,
                "registration": registration,
                "internal_base_url": connector_internal_url,
                "client_id": CONNECTOR_CLIENT_ID,
                "client_secret_env": "ENGAGE_DEMO_CONNECTOR_SECRET",
                "enabled": True,
                "disabled_by_platform_at": None,
                "sync_interval": timedelta(days=3650),
                # A learner launch on an existing course tracks it and queues a sync (see
                # note_launch). An untracked course must stay untracked until someone tracks it.
                "auto_track_launched_courses": not untracked,
            },
        )
        course_defaults: dict[str, Any] = {
            "title": "Intro to Robotics",
            "short_code": "ROBO101",
            "starts_at": now - timedelta(days=30),
            "ends_at": now + timedelta(days=120),
            "status": Course.Status.ACTIVE,
            "missing_since": None,
        }
        if untracked:
            # Discovered but never synced: the first sync must build the roster itself.
            course_defaults.update({"tracked": False, "synced_at": None})
        else:
            # Set before linking, so link_external_users_for queues no launch sync.
            course_defaults.update({"tracked": True, "synced_at": now})
        course, _ = Course.objects.update_or_create(
            connector=connector,
            external_id=DEMO_COURSE_KEY,
            defaults=course_defaults,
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

        if not untracked:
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
                # Linked on creation, so link_external_users_for sees no first link and queues
                # no launch sync for the seeded course.
                external_user, _ = ExternalUser.objects.update_or_create(
                    connector=connector,
                    external_user_id=account.external_user_id,
                    defaults={"username": account.username, "last_seen_at": now, "user": user},
                )
                link_external_users_for(account)
                enrollment, _ = Enrollment.objects.update_or_create(
                    course=course,
                    external_user=external_user,
                    defaults={
                        "role": role,
                        "is_active": True,
                        "ended_at": None,
                        "last_seen_at": now,
                    },
                )
                if role == Enrollment.Role.LEARNER:
                    CourseGroupMembership.objects.get_or_create(group=cohort, enrollment=enrollment)

            reconcile_spaces(course)
            course.refresh_from_db()

            if multi_context_course:
                second_context, _ = LTIContext.objects.update_or_create(
                    deployment=deployment,
                    context_id=DEMO_SECOND_COURSE_KEY,
                    defaults={"title": "Introduction to Data Science", "label": "DATA101"},
                )
                second_course, _ = Course.objects.update_or_create(
                    connector=connector,
                    external_id=DEMO_SECOND_COURSE_KEY,
                    defaults={
                        "title": "Introduction to Data Science",
                        "short_code": "DATA101",
                        "starts_at": now - timedelta(days=30),
                        "ends_at": now + timedelta(days=120),
                        "status": Course.Status.ACTIVE,
                        "missing_since": None,
                        "tracked": True,
                        "synced_at": now,
                        "lti_context": second_context,
                    },
                )
                learner_external_user = ExternalUser.objects.get(
                    connector=connector, external_user_id="1"
                )
                Enrollment.objects.update_or_create(
                    course=second_course,
                    external_user=learner_external_user,
                    defaults={
                        "role": Enrollment.Role.LEARNER,
                        "is_active": True,
                        "ended_at": None,
                        "last_seen_at": now,
                    },
                )
                reconcile_spaces(second_course)

        # The classmates' club membership is a club fact, so it is seeded in both modes.
        for peer in peers:
            Membership.objects.update_or_create(
                organization=robotics,
                user=peer,
                defaults={"role": Membership.Role.MEMBER, "state": Membership.State.ACTIVE},
            )

        if (
            not untracked
            and course.space is not None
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

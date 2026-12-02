"""Seed the one-command demo with fictional people, clubs, events, announcements and history.

Demo mode only. The seed runs once: when the demo staff account already exists it does nothing, so
a restart keeps the data. Reset with ``docker compose -f compose.demo.yml down -v``.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib import resources
from pathlib import PurePath
from typing import Any

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from engage.accounts.models import User
from engage.badges.models import BadgeClass
from engage.badges.services import evaluate_badges
from engage.demo.personas import OFFICER, PERSONAS, STAFF, STUDENT
from engage.events.models import Attendance, Event, Registration
from engage.events.services import (
    create_event,
    create_event_series,
    new_checkin_secret_token,
    publish_event,
    publish_event_series,
    rotate_calendar_feed_token,
    seal_checkin_value,
)
from engage.feedback.services import save_feedback
from engage.jobs.services import run_pending_jobs
from engage.media.models import MediaAsset
from engage.media.services import upload_media
from engage.organizations.models import (
    Announcement,
    Membership,
    OfficerPosition,
    Organization,
    Term,
)
from engage.organizations.services import post_announcement

BADGE_NAME = "Checked in at a club event"
# (display name, email). Fictional people with example.edu addresses; they join the clubs and the
# events, so the reports have enough people to show counts above the small-count threshold.
PEERS: tuple[tuple[str, str], ...] = (
    ("Priya Shah", "priya.shah@example.edu"),
    ("Mateo Ruiz", "mateo.ruiz@example.edu"),
    ("Leila Haddad", "leila.haddad@example.edu"),
    ("Kenji Mori", "kenji.mori@example.edu"),
    ("Grace Okafor", "grace.okafor@example.edu"),
    ("Lucas Meyer", "lucas.meyer@example.edu"),
    ("Nadia Petrova", "nadia.petrova@example.edu"),
    ("Ethan Brooks", "ethan.brooks@example.edu"),
    ("Mei Lin", "mei.lin@example.edu"),
    ("Samuel Adeyemi", "samuel.adeyemi@example.edu"),
    ("Chloe Dubois", "chloe.dubois@example.edu"),
    ("Hana Sato", "hana.sato@example.edu"),
    ("Diego Alvarez", "diego.alvarez@example.edu"),
    ("Amara Nwosu", "amara.nwosu@example.edu"),
    ("Felix Hart", "felix.hart@example.edu"),
    ("Isla Campbell", "isla.campbell@example.edu"),
)
# Priya is the culinary club's head chef; the other peers are robotics members.
CULINARY_OFFICER_INDEX = 0
CULINARY_MEMBER_COUNT = 12
ROVER_PIN = "482913"
# Every account and club the showcase creates. The seed refuses a database that holds any other.
SHOWCASE_EMAILS: frozenset[str] = frozenset(
    [persona.email for persona in PERSONAS] + [email for _, email in PEERS]
)
SHOWCASE_SLUGS: frozenset[str] = frozenset({"robotics-society", "culinary-guild"})


@dataclass
class Cast:
    """The people the seed writes records for, created once and passed to every step.

    Attributes:
        staff: Campus staff account for reports and club review.
        officer: President of the robotics society.
        student: The learner persona.
        peers: Fictional members, in the order of ``PEERS``.
        culinary_officer: Head chef of the culinary guild, one of the peers.
    """

    staff: User
    officer: User
    student: User
    peers: list[User]
    culinary_officer: User


@dataclass
class Clubs:
    """The two demo clubs.

    Attributes:
        robotics: Robotics society, open to join.
        culinary: Culinary guild, membership by approval.
    """

    robotics: Organization
    culinary: Organization


_CONTENT_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _asset(name: str) -> SimpleUploadedFile:
    """Read a bundled demo image as an upload, so it goes through the same checks as a real one.

    Args:
        name: File name inside ``engage/demo/assets``.

    Returns:
        The image as an uploaded file.
    """
    content_type = _CONTENT_TYPES.get(PurePath(name).suffix, "application/octet-stream")
    data = (resources.files("engage.demo") / "assets" / name).read_bytes()
    return SimpleUploadedFile(name, data, content_type=content_type)


def _event_cover(actor: User, club: Organization, name: str) -> MediaAsset:
    """Upload a bundled picture as a club's event cover, with the checks an officer gets.

    Args:
        actor: An officer or staff member of the club, who may upload its event covers.
        club: The club that hosts the event.
        name: File name inside ``engage/demo/assets``.

    Returns:
        The stored asset, ready to attach to an event.
    """
    return upload_media(actor, club, kind=MediaAsset.Kind.EVENT_COVER, upload=_asset(name))


def _person(email: str, name: str, *, staff: bool = False) -> User:
    """Create or update a fictional account. Demo accounts have no usable password.

    Args:
        email: The account's email address.
        name: Display name.
        staff: Whether the account is campus staff.

    Returns:
        The account.
    """
    user, created = User.objects.update_or_create(
        email=email,
        defaults={"display_name": name, "is_staff": staff, "is_active": True},
    )
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    return user


def _membership(
    organization: Organization,
    user: User,
    *,
    role: str,
    joined_days_ago: int,
    **extra: Any,
) -> Membership:
    """Create or update an active membership and back-date when it started.

    Args:
        organization: The club.
        user: The member.
        role: ``Membership.Role`` value.
        joined_days_ago: How long ago the membership was approved.
        **extra: Other ``Membership`` fields, such as the officer title and position.

    Returns:
        The membership.
    """
    membership, _ = Membership.objects.update_or_create(
        organization=organization,
        user=user,
        defaults={"role": role, "state": Membership.State.ACTIVE, **extra},
    )
    joined = timezone.now() - timedelta(days=joined_days_ago)
    Membership.objects.filter(pk=membership.pk).update(created_at=joined, decision_at=joined)
    return membership


def _set_image(club: Organization, actor: User, kind: str, name: str, alt_text: str) -> None:
    """Upload a bundled image for a club and make it the logo or the cover.

    Args:
        club: The club to decorate.
        actor: An officer of the club, who may change its images.
        kind: ``MediaAsset.Kind.ORG_LOGO`` or ``MediaAsset.Kind.ORG_COVER``.
        name: File name inside ``engage/demo/assets``.
        alt_text: Description for screen readers.
    """
    asset: MediaAsset = upload_media(actor, club, kind=kind, upload=_asset(name), alt_text=alt_text)
    if kind == MediaAsset.Kind.ORG_LOGO:
        club.logo = asset
    else:
        club.cover = asset
    club.save(update_fields=["logo" if kind == MediaAsset.Kind.ORG_LOGO else "cover"])


def _clubs(cast: Cast) -> Clubs:
    """Create the two clubs, their officers and their local images.

    Args:
        cast: The demo people.

    Returns:
        The clubs.
    """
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
            "logo_url": "",
            "cover_image_url": "",
            "contact_email": "robotics@example.edu",
            "created_by": cast.officer,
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
            "logo_url": "",
            "cover_image_url": "",
            "contact_email": "culinary@example.edu",
            "created_by": cast.culinary_officer,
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
    _membership(
        robotics,
        cast.officer,
        role=Membership.Role.OFFICER,
        joined_days_ago=120,
        officer_title="President",
        position=president,
    )
    _membership(robotics, cast.student, role=Membership.Role.MEMBER, joined_days_ago=90)
    for peer in cast.peers:
        _membership(robotics, peer, role=Membership.Role.MEMBER, joined_days_ago=75)

    _membership(
        culinary,
        cast.culinary_officer,
        role=Membership.Role.OFFICER,
        joined_days_ago=120,
        officer_title="Head Chef",
    )
    _membership(culinary, cast.student, role=Membership.Role.MEMBER, joined_days_ago=60)
    for peer in cast.peers[1:CULINARY_MEMBER_COUNT]:
        _membership(culinary, peer, role=Membership.Role.MEMBER, joined_days_ago=50)

    _set_image(
        robotics,
        cast.officer,
        MediaAsset.Kind.ORG_LOGO,
        "robotics-logo.webp",
        "Robotics society logo: a rover on a yellow disc",
    )
    _set_image(
        robotics,
        cast.officer,
        MediaAsset.Kind.ORG_COVER,
        "robotics-cover.webp",
        "A rover crossing a sunlit field under a dotted sky",
    )
    _set_image(
        culinary,
        cast.culinary_officer,
        MediaAsset.Kind.ORG_LOGO,
        "culinary-logo.webp",
        "Culinary guild logo: a bowl with rising dough",
    )
    _set_image(
        culinary,
        cast.culinary_officer,
        MediaAsset.Kind.ORG_COVER,
        "culinary-cover.webp",
        "A row of jars on a counter, with a loaf of bread",
    )
    return Clubs(robotics=robotics, culinary=culinary)


def _seed_club_details(clubs: Clubs) -> None:
    """Give the demo clubs a meeting time, links and a group chat link.

    Robotics has all three, so the demo shows the members-only chat link. Culinary has only a
    meeting time, so the demo also shows a club without a chat link.

    Args:
        clubs: The two demo clubs.
    """
    robotics = clubs.robotics
    robotics.meeting_info = "Tuesdays and Thursdays, 6–8 pm, Engineering Lab 101"
    robotics.links = [{"label": "Build log", "url": "https://robotics.example.org/build-log"}]
    robotics.member_chat_url = "https://chat.example.org/robotics-society"
    robotics.save(update_fields=["meeting_info", "links", "member_chat_url"])

    clubs.culinary.meeting_info = "Every other Sunday, 2–5 pm, Teaching Kitchen"
    clubs.culinary.save(update_fields=["meeting_info"])


def _pin() -> str:
    """Return a random six-digit check-in PIN.

    Returns:
        The PIN as text, with leading zeros.
    """
    return f"{secrets.randbelow(10**6):06d}"


def _upcoming(
    organization: Organization,
    creator: User,
    *,
    title: str,
    starts_at: datetime,
    hours: float,
    category: str,
    location: str,
    description: str,
    capacity: int | None = None,
    waitlist: bool = False,
    pin: str | None = None,
    cover: MediaAsset | None = None,
) -> Event:
    """Create a published event through the same services an officer uses.

    Args:
        organization: The hosting club.
        creator: The officer who creates the event.
        title: Event title.
        starts_at: Start time, timezone aware.
        hours: Length of the event.
        category: ``Event.Category`` value.
        location: Where it happens.
        description: Plain-text description.
        capacity: Seats, or None for no limit.
        waitlist: Whether a full event takes a waitlist.
        pin: The check-in PIN to show on the Present screen; random when None.
        cover: The event's picture, uploaded for the club, or None for no picture.

    Returns:
        The published event.
    """
    event = create_event(
        creator,
        organization,
        title=title,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=hours),
        description=description,
        category=category,
        location=location,
        capacity=capacity,
        waitlist_enabled=waitlist,
        waitlist_mode=Event.WaitlistMode.AUTO,
        cover_id=cover.pk if cover else None,
    )
    Event.objects.filter(pk=event.pk).update(
        checkin_pin=seal_checkin_value(pin or _pin()),
        checkin_secret=new_checkin_secret_token(),
    )
    event.refresh_from_db()
    return publish_event(creator, event)


def _past(
    organization: Organization,
    creator: User,
    *,
    title: str,
    starts_at: datetime,
    hours: float,
    category: str,
    location: str,
    description: str,
    attendees: list[User],
    no_shows: int = 0,
    cover: MediaAsset | None = None,
) -> Event:
    """Create a past published event with registrations and check-ins, for the reports.

    Args:
        organization: The hosting club.
        creator: The officer who ran the event.
        title: Event title.
        starts_at: Start time, timezone aware and in the past.
        hours: Length of the event.
        category: ``Event.Category`` value.
        location: Where it happened.
        description: Plain-text description.
        attendees: People who registered. The first ``len - no_shows`` checked in.
        no_shows: How many of the last registrants did not come.
        cover: The event's picture, uploaded for the club, or None for no picture.

    Returns:
        The event.
    """
    event, _ = Event.objects.update_or_create(
        organization=organization,
        title=title,
        defaults={
            "cover": cover,
            "category": category,
            "status": Event.Status.PUBLISHED,
            "starts_at": starts_at,
            "ends_at": starts_at + timedelta(hours=hours),
            "timezone": "UTC",
            "location": location,
            "description": description,
            "creator": creator,
            "checkin_pin": seal_checkin_value(_pin()),
            "checkin_secret": new_checkin_secret_token(),
        },
    )
    attending = attendees[: len(attendees) - no_shows]
    for index, person in enumerate(attendees):
        registration, _ = Registration.objects.update_or_create(
            event=event,
            user=person,
            defaults={"status": Registration.Status.REGISTERED},
        )
        if person in attending:
            Attendance.objects.update_or_create(
                registration=registration,
                defaults={
                    "checked_in_at": starts_at + timedelta(minutes=5 + index),
                    "checked_in_by": creator,
                },
            )
    return event


def _evening(now: datetime, days: int) -> datetime:
    """Return 18:00 UTC on the day ``days`` from now, so the demo's upcoming dates read as evenings.

    Args:
        now: The current time, timezone aware.
        days: Whole days from today.

    Returns:
        The evening start, timezone aware.
    """
    return (now + timedelta(days=days)).replace(hour=18, minute=0, second=0, microsecond=0)


def _events(cast: Cast, clubs: Clubs) -> None:
    """Create the upcoming, live, cancelled and past events for both clubs.

    Args:
        cast: The demo people.
        clubs: The demo clubs.
    """
    now = timezone.now()
    officer, student, peers = cast.officer, cast.student, cast.peers
    robotics, culinary = clubs.robotics, clubs.culinary

    # Live now, with check-in open on the Present screen (PIN shown in the demo docs).
    rover = _upcoming(
        robotics,
        officer,
        title="Autonomous Rover Showcase",
        starts_at=now - timedelta(minutes=10),
        hours=2,
        category=Event.Category.WORKSHOP,
        location="Engineering Quad Lab 101",
        description="Live demonstration of student-built autonomous rovers. Ask the build team "
        "anything.",
        capacity=50,
        pin=ROVER_PIN,
        cover=_event_cover(officer, robotics, "event-rover-showcase.webp"),
    )
    for person in [student, *peers[:14]]:
        Registration.objects.update_or_create(
            event=rover, user=person, defaults={"status": Registration.Status.REGISTERED}
        )

    # Full, with a waitlist: twelve seats are taken, and the student is second on the list.
    build_night = _upcoming(
        robotics,
        officer,
        title="Intro to ROS 2 Build Night",
        starts_at=_evening(now, 3),
        hours=2,
        category=Event.Category.WORKSHOP,
        location="Room 204",
        description="Hands-on: build and launch your first ROS 2 node on a simulated rover.",
        capacity=12,
        waitlist=True,
        cover=_event_cover(officer, robotics, "event-build-night.webp"),
    )
    for person in peers[:12]:
        Registration.objects.update_or_create(
            event=build_night,
            user=person,
            defaults={"status": Registration.Status.REGISTERED},
        )
    waitlist_start = now - timedelta(hours=6)
    for offset, person in enumerate([peers[12], student]):
        Registration.objects.update_or_create(
            event=build_night,
            user=person,
            defaults={
                "status": Registration.Status.WAITLISTED,
                "waitlisted_at": waitlist_start + timedelta(hours=offset),
            },
        )

    _upcoming(
        robotics,
        officer,
        title="Future of AI in Space Robotics",
        starts_at=_evening(now, 6),
        hours=2,
        category=Event.Category.SPEAKER,
        location="Auditorium B",
        description="A guest talk on learning-based navigation for planetary rovers.",
        capacity=100,
        cover=_event_cover(officer, robotics, "event-space-talk.webp"),
    )

    # A weekly series on Fridays. Every date is an ordinary event, and members hear about it once.
    friday = 4
    days_ahead = (friday - now.weekday()) % 7 or 7
    first = (now + timedelta(days=days_ahead)).replace(hour=17, minute=0, second=0, microsecond=0)
    series = create_event_series(
        officer,
        robotics,
        rrule="FREQ=WEEKLY;BYDAY=FR;COUNT=6",
        starts_at=first,
        ends_at=first + timedelta(hours=1, minutes=30),
        title="Friday Rover Lab",
        event_timezone="UTC",
        description="Open lab night: bring a project, get help, and test on the lab rovers.",
        category=Event.Category.WORKSHOP,
        location="Engineering Quad Lab 101",
        capacity=20,
        cover_id=_event_cover(officer, robotics, "event-rover-lab.webp").pk,
    )
    publish_event_series(officer, series)

    clinic = _upcoming(
        culinary,
        cast.culinary_officer,
        title="Sourdough Starter Clinic",
        starts_at=_evening(now, 4),
        hours=2,
        category=Event.Category.WORKSHOP,
        location="Kitchen 2, Student Union",
        description="Bring a jar and leave with a starter you can feed at home.",
        capacity=16,
        cover=_event_cover(cast.culinary_officer, culinary, "event-sourdough.webp"),
    )
    for person in [student, *peers[6:12]]:
        Registration.objects.update_or_create(
            event=clinic, user=person, defaults={"status": Registration.Status.REGISTERED}
        )

    Event.objects.update_or_create(
        organization=robotics,
        title="Cancelled Quad Social",
        defaults={
            "category": Event.Category.SOCIAL,
            "status": Event.Status.CANCELLED,
            "starts_at": _evening(now, 7),
            "ends_at": _evening(now, 7) + timedelta(hours=2),
            "timezone": "UTC",
            "location": "Campus Quad Lawn",
            "description": "Cancelled because the quad lawn is being resurfaced.",
            "cover": _event_cover(officer, robotics, "event-cancelled-social.webp"),
            "creator": officer,
            "cancelled_by": officer,
            "cancelled_at": now - timedelta(days=1),
        },
    )

    # History for the reports and the involvement record. Starts are back-dated, so each day
    # has enough check-ins to clear the report's small-count threshold.
    day = now.replace(hour=18, minute=0, second=0, microsecond=0)
    _past(
        robotics,
        officer,
        title="ROS2 Navigation Workshop",
        starts_at=day - timedelta(days=5),
        hours=2,
        category=Event.Category.WORKSHOP,
        location="Room 204",
        description="Hands-on session configuring Nav2 for mobile robots.",
        attendees=[student, *peers[:10]],
        no_shows=1,
        cover=_event_cover(officer, robotics, "event-ros2-nav.webp"),
    )
    _past(
        robotics,
        officer,
        title="Sensor Fusion Lunch Talk",
        starts_at=(day - timedelta(days=19)).replace(hour=12),
        hours=1,
        category=Event.Category.SPEAKER,
        location="Auditorium B",
        description="How rovers combine wheel odometry with cameras and an IMU.",
        attendees=[student, *peers[:12]],
        no_shows=2,
        cover=_event_cover(officer, robotics, "event-sensor-fusion.webp"),
    )
    _past(
        robotics,
        officer,
        title="Drone Safety Briefing",
        starts_at=day - timedelta(days=26),
        hours=1,
        category=Event.Category.MEETING,
        location="Engineering Quad Lab 101",
        description="Pre-flight checks, geofencing and the club's flying rules.",
        attendees=peers[2:14],
        no_shows=3,
        cover=_event_cover(officer, robotics, "event-drone-safety.webp"),
    )
    _past(
        robotics,
        officer,
        title="Rover Field Day",
        starts_at=(day - timedelta(days=33)).replace(hour=10),
        hours=5,
        category=Event.Category.COMPETITION,
        location="Athletic Field",
        description="Timed rover course with the whole club.",
        attendees=[student, *peers[:15]],
        no_shows=2,
        cover=_event_cover(officer, robotics, "event-field-day.webp"),
    )
    _past(
        culinary,
        cast.culinary_officer,
        title="Fermentation Science Talk",
        starts_at=(day - timedelta(days=14)).replace(hour=17),
        hours=1.5,
        category=Event.Category.SPEAKER,
        location="Lecture Hall 1",
        description="Why lactic acid bacteria make bread and kimchi taste the way they do.",
        attendees=peers[:10],
        no_shows=1,
        cover=_event_cover(cast.culinary_officer, culinary, "event-fermentation.webp"),
    )
    _seed_event_details(cast, clubs)


def _seed_event_details(cast: Cast, clubs: Clubs) -> None:
    """Give the showcase events the details the event page shows.

    The space talk has a join link and access notes, and the student is registered for it, so the
    demo shows the link after an RSVP. The build night and a culinary clinic provide food. These are
    queryset updates, so the seed sends no notices.

    Args:
        cast: The demo people.
        clubs: The demo clubs.
    """
    talk = Event.objects.get(organization=clubs.robotics, title="Future of AI in Space Robotics")
    Event.objects.filter(pk=talk.pk).update(
        online_url="https://meet.example.org/space-robotics",
        accessibility_notes=(
            "Step-free entrance from the east doors. Live captions on the main screen. "
            "Ask robotics@example.edu about other adjustments."
        ),
    )
    Registration.objects.update_or_create(
        event=talk, user=cast.student, defaults={"status": Registration.Status.REGISTERED}
    )
    build_night = Event.objects.get(organization=clubs.robotics, title="Intro to ROS 2 Build Night")
    description = build_night.description
    if "Pizza after the build." not in description:
        description = f"{description} Pizza after the build."
    Event.objects.filter(pk=build_night.pk).update(free_food=True, description=description)
    Event.objects.filter(organization=clubs.culinary, title="Sourdough Starter Clinic").update(
        free_food=True
    )


def _seed_spots_left(cast: Cast, clubs: Clubs) -> None:
    """Add an upcoming capped event with three seats left, so the label shows in the demo.

    The other capped events are full or have plenty of room, so none of them would show it.

    Args:
        cast: The demo people.
        clubs: The demo clubs.
    """
    event = _upcoming(
        clubs.robotics,
        cast.officer,
        title="Rover Parts Swap",
        starts_at=_evening(timezone.now(), 2),
        hours=1.5,
        category=Event.Category.SOCIAL,
        location="Engineering Quad Lab 101",
        description="Bring spare motors, sensors and batteries to swap with other builders.",
        capacity=8,
        cover=_event_cover(cast.officer, clubs.robotics, "event-rover-lab.webp"),
    )
    for person in cast.peers[:5]:
        Registration.objects.update_or_create(
            event=event,
            user=person,
            defaults={"status": Registration.Status.REGISTERED},
        )


# The workshop that checked-in peers rate, so the officer's summary has results in the demo.
FEEDBACK_EVENT_TITLE = "ROS2 Navigation Workshop"
FEEDBACK_RATINGS: tuple[int, ...] = (5, 4, 4, 3, 5, 4, 3)
FEEDBACK_COMMENTS: tuple[str, ...] = (
    "Hands-on labs, and I learned a lot.",
    "Clear steps. I would come back.",
    "Great pace for beginners.",
)


def _seed_feedback(cast: Cast, clubs: Clubs) -> None:
    """Have checked-in peers rate the robotics workshop, so the officer summary has results.

    The workshop ended five days ago, inside the 14-day window, so each rating goes through
    ``save_feedback``, the path a student uses. The student persona is left free to rate it.

    Args:
        cast: The demo people.
        clubs: The demo clubs.
    """
    event = Event.objects.get(organization=clubs.robotics, title=FEEDBACK_EVENT_TITLE)
    checked_in = (
        Attendance.objects.filter(
            registration__event=event,
            registration__user__in=cast.peers,
            checked_in_at__isnull=False,
            voided_at__isnull=True,
        )
        .select_related("registration__user")
        .order_by("checked_in_at", "pk")
    )
    for index, attendance in enumerate(checked_in[: len(FEEDBACK_RATINGS)]):
        comment = FEEDBACK_COMMENTS[index] if index < len(FEEDBACK_COMMENTS) else ""
        save_feedback(
            attendance.registration.user,
            event,
            rating=FEEDBACK_RATINGS[index],
            comment=comment,
        )


def _announcements(cast: Cast, clubs: Clubs) -> None:
    """Post a few updates, back-dated so the feed reads as an active club.

    Args:
        cast: The demo people.
        clubs: The demo clubs.
    """
    now = timezone.now()
    updates: tuple[tuple[Organization, User, str, str, str, int], ...] = (
        (
            clubs.robotics,
            cast.officer,
            "Welcome to the new term",
            "Welcome back. Club nights run every Friday in the Quad Lab, and the lab series "
            "is on the events list.",
            Announcement.Audience.ALL_MEMBERS,
            4,
        ),
        (
            clubs.robotics,
            cast.officer,
            "Rover field day moved to Thursday",
            "Field day now starts Thursday at 10:00 on the athletic field. Bring a charged "
            "battery pack.",
            Announcement.Audience.ALL_MEMBERS,
            1,
        ),
        (
            clubs.robotics,
            cast.officer,
            "Officer nominations are open",
            "Nominations for next term's officer seats close on Friday. Reply to the club "
            "contact address.",
            Announcement.Audience.OFFICERS,
            0,
        ),
        (
            clubs.culinary,
            cast.culinary_officer,
            "Starter feeding schedule",
            "Feed the shared starter on Monday, Wednesday and Friday before 09:00, and log each "
            "feed on the shared sheet.",
            Announcement.Audience.ALL_MEMBERS,
            2,
        ),
    )
    for organization, author, title, body, audience, days_ago in updates:
        announcement = post_announcement(
            author, organization, title=title, body=body, audience=audience
        )
        Announcement.objects.filter(pk=announcement.pk).update(
            published_at=now - timedelta(days=days_ago, hours=1)
        )


def _other_records() -> tuple[int, int]:
    """Count the accounts and clubs that the showcase did not create.

    Returns:
        The number of other accounts, including ones without an email, and the number of other
        organizations.
    """
    other_users = User.objects.exclude(email__in=SHOWCASE_EMAILS).count()
    other_organizations = Organization.objects.exclude(slug__in=SHOWCASE_SLUGS).count()
    return other_users, other_organizations


class Command(BaseCommand):
    """Seed the demo with fictional people, two clubs, events, updates, a badge and reports."""

    help = "Seeds the one-command demo with fictional people, clubs, events and reports."

    def add_arguments(self, parser: CommandParser) -> None:
        """Add the ``--force`` option.

        Args:
            parser: The argument parser for this command.
        """
        parser.add_argument(
            "--force",
            action="store_true",
            help="Seed even when the database already holds accounts or clubs the demo did not "
            "create. The seed acts on the whole database, so use this only on a database you own.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Seed the demo once. A second run finds the staff account and does nothing.

        The check for other accounts and clubs runs only when the seed would write, so a restart
        of a demo that has real sign-ins stays a no-op.

        Args:
            *args: Unused positional arguments.
            **options: The parsed options. ``force`` seeds even when other records exist.

        Raises:
            CommandError: If demo mode or DEBUG is off, or if the database already holds accounts
                or clubs the demo did not create and ``--force`` is not given.
        """
        if not (settings.DEBUG and getattr(settings, "ENGAGE_DEMO_MODE", False)):
            raise CommandError(
                "engage_seed_showcase only runs with ENGAGE_DEMO_MODE=1 and DJANGO_DEBUG=1"
            )
        if User.objects.filter(email=STAFF.email).exists():
            self.stdout.write("Demo data is already seeded. Nothing to do.")
            return
        other_users, other_organizations = _other_records()
        if (other_users or other_organizations) and not options.get("force", False):
            raise CommandError(
                f"The database already has {other_users} other account(s) and "
                f"{other_organizations} other organization(s). The showcase seed acts on the "
                "whole database, so it refuses to run here. Use an empty database, or pass "
                "--force to seed anyway."
            )

        with transaction.atomic():
            self.stdout.write("1. Seeding fictional people...")
            staff = _person(STAFF.email, STAFF.name, staff=True)
            officer = _person(OFFICER.email, OFFICER.name)
            student = _person(STUDENT.email, STUDENT.name)
            peers = [_person(email, name) for name, email in PEERS]
            cast = Cast(
                staff=staff,
                officer=officer,
                student=student,
                peers=peers,
                culinary_officer=peers[CULINARY_OFFICER_INDEX],
            )

            self.stdout.write("2. Seeding clubs with local images...")
            clubs = _clubs(cast)
            _seed_club_details(clubs)

            self.stdout.write("3. Seeding events, a series and a waitlist...")
            _events(cast, clubs)
            _seed_spots_left(cast, clubs)
            _seed_feedback(cast, clubs)

            self.stdout.write("4. Seeding updates and the campus term...")
            _announcements(cast, clubs)
            Term.objects.update_or_create(
                name="Demo term",
                defaults={
                    "starts_on": timezone.localdate() - timedelta(days=120),
                    "ends_on": timezone.localdate() + timedelta(days=240),
                },
            )

            self.stdout.write("5. Seeding a badge and awarding it...")
            BadgeClass.objects.update_or_create(
                name=BADGE_NAME,
                defaults={
                    "description": "Checked in to a club event.",
                    "rule_type": BadgeClass.RuleType.ATTENDED_EVENTS,
                    "rule_count": 1,
                    "issuer": None,
                    "active": True,
                    "created_by": staff,
                },
            )
            evaluate_badges()
            rotate_calendar_feed_token(student)

            self.stdout.write("6. Building 35 days of report rollups...")
            today = timezone.localdate()
            call_command(
                "engage_rollup_stats",
                f"--from={(today - timedelta(days=35)).isoformat()}",
                f"--to={(today - timedelta(days=1)).isoformat()}",
                stdout=self.stdout,
            )

        # Deliver the notices that publishing queued, so inboxes are full on the first visit.
        run_pending_jobs("engage-demo-seed")
        self.stdout.write(self.style.SUCCESS("Demo data is ready."))

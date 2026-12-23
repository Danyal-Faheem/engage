"""Services for managing campus organizations, memberships, and context links."""

from __future__ import annotations

import hashlib
import logging
import secrets
import unicodedata
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, TypedDict

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import URLValidator
from django.db import IntegrityError, transaction
from django.db.models import (
    Case,
    Count,
    Exists,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Value,
    When,
)
from django.utils import timezone
from django.utils.text import slugify

from engage.accounts.models import User
from engage.accounts.services import lock_user_for_write
from engage.audit.models import AuditEvent
from engage.audit.services import record
from engage.badges.services import BadgeRecordItem, badge_record_items
from engage.connectors.models import Course, CourseGroup, Enrollment, Program, SiteGroup
from engage.events.models import Attendance, Event, RecordSource
from engage.imports.models import ImportedRecord, ImportedSeat
from engage.integrations.models import WebhookEventType
from engage.integrations.services import emit_webhook_event
from engage.jobs.services import enqueue
from engage.lti.models import LaunchGrant, LTIContext
from engage.lti.services import has_elevated_role, launch_grant_is_valid_for_context
from engage.media.models import MediaAsset
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.notifications.services import (
    discard_unsent_pushes,
    notify,
    notify_many,
    notify_queryset,
    single_line,
)

from .models import (
    ANNOUNCEMENT_BODY_MAX_LENGTH,
    ANNOUNCEMENT_TITLE_MAX_LENGTH,
    CLUB_APPLICATION_ADVISOR_MAX_LENGTH,
    CLUB_APPLICATION_PURPOSE_MAX_LENGTH,
    CLUB_LINK_LABEL_MAX_LENGTH,
    CLUB_LINK_LIMIT,
    CLUB_LINK_URL_MAX_LENGTH,
    CLUB_REVIEW_COMMENT_MAX_LENGTH,
    STILL_IMPORTED,
    Announcement,
    ApplicationFounder,
    ContextOrganization,
    Follow,
    Membership,
    OfficerPosition,
    OfficerTermRecord,
    Organization,
    OrganizationApplication,
    OrganizationRenewal,
    RecordShare,
    Term,
)

# Shorter roster searches match nearly everyone, so they return the whole roster.
ROSTER_SEARCH_MIN_LENGTH = 2

# Refusal for a membership write that would give a closed account a club seat or role. An account
# is closed once it is erased or deactivated, and the write reads that from the locked user row.
logger = logging.getLogger(__name__)

_CLOSED_ACCOUNT_REFUSAL = (
    "This account is closed. Erased or inactive users cannot join, be restored, "
    "or take a club role."
)


def current_term(*, today: date | None = None) -> Term | None:
    """Return the academic term whose inclusive dates contain a day.

    Args:
        today: The day to test. Defaults to today in the campus time zone.

    Returns:
        The term containing the day, or None. If terms overlap, the one that started latest wins.
    """
    day = today or timezone.localdate()
    return (
        Term.objects.filter(starts_on__lte=day, ends_on__gte=day)
        .order_by("-starts_on", "name", "id")
        .first()
    )


def _is_staff(user: User | AnonymousUser | object) -> bool:
    """Check whether a user instance has staff privileges.

    Args:
        user: User instance to check.

    Returns:
        True if user is staff, False otherwise.
    """
    return bool(getattr(user, "is_staff", False))


def _live_active_officers(organization: Organization) -> QuerySet[Membership]:
    """Return an organization's active officer memberships held by live accounts.

    An erased or deactivated account can keep an ACTIVE officer row until the membership is
    ended, so every officer quorum check must exclude it. An imported officer who has never
    signed in runs nothing yet, so a club with only such officers counts as one without officers.

    Args:
        organization: Organization whose officers are counted.

    Returns:
        QuerySet of active officer memberships whose user is active, not erased and has signed in.
    """
    return Membership.objects.filter(
        organization=organization,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        user__is_active=True,
        user__deleted_at__isnull=True,
        user__unclaimed_since__isnull=True,
    )


def _name_clubs(names: Iterable[str]) -> str:
    """List club names in a notice, cut off after 20.

    Args:
        names: The club names, in any order.

    Returns:
        The sorted names, such as ``"Art, Chess and 4 more"``.
    """
    ordered = sorted(names)
    listed = ", ".join(ordered[:20])
    if len(ordered) > 20:
        listed = f"{listed} and {len(ordered) - 20} more"
    return listed


def _active_officer(user: User | AnonymousUser | object, organization: Organization) -> bool:
    """Check whether a user is an active officer of an organization.

    Args:
        user: User instance to check.
        organization: Target organization.

    Returns:
        True if user is an active officer, False otherwise.
    """
    if not getattr(user, "is_authenticated", False) or not isinstance(user, User):
        return False
    return _live_active_officers(organization).filter(user=user).exists()


def officer_organization_ids(user: User) -> QuerySet[Any]:
    """List the organizations where a user holds a live, active officer seat, as a subquery.

    Erased and deactivated accounts are left out, as they are for every officer check.

    Args:
        user: The user whose officer seats are listed.

    Returns:
        A values queryset of organization ids, for use inside other filters.
    """
    return Membership.objects.filter(
        user=user,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        user__is_active=True,
        user__deleted_at__isnull=True,
    ).values("organization_id")


def can_manage_organization(
    user: User | AnonymousUser | object, organization: Organization
) -> bool:
    """Determine whether a user has authority to manage an organization.

    Args:
        user: Candidate User instance.
        organization: Target Organization instance.

    Returns:
        True if user is staff or an active officer, False otherwise.
    """
    return _is_staff(user) or _active_officer(user, organization)


def _primary_contact_seats(organization: Organization) -> QuerySet[Membership]:
    """Return the live officer memberships that hold a club's primary contact seat today.

    A seat past its last day does not count, even when the daily job has not ended it yet.

    Args:
        organization: The club.

    Returns:
        QuerySet of officer memberships seated in the primary contact position.
    """
    today = timezone.localdate()
    return _live_active_officers(organization).filter(
        Q(ends_on__gte=today)
        | Q(ends_on__isnull=True, term__isnull=True)
        | Q(ends_on__isnull=True, term__ends_on__gte=today),
        position__is_primary_contact=True,
    )


def _primary_contact_appoints(organization: Organization) -> bool:
    """Check whether the campus setting lets this club's primary contact appoint officers.

    Args:
        organization: The organization.

    Returns:
        True for a club that is not archived, while the setting is ``primary_contact``.
    """
    return (
        settings.ENGAGE_OFFICER_APPOINTMENTS == "primary_contact"
        and organization.kind == Organization.Kind.CLUB
        and organization.status != Organization.Status.ARCHIVED
    )


def can_appoint_officers(user: User | AnonymousUser | object, organization: Organization) -> bool:
    """Decide whether a user may appoint the organization's officers and end their seats.

    Campus staff always may. With ``ENGAGE_OFFICER_APPOINTMENTS=primary_contact``, the officer who
    holds the club's primary contact seat today may too, except for their own seat and the primary
    contact seat. The services check those two limits on the locked rows.

    Args:
        user: Candidate user.
        organization: Target organization.

    Returns:
        True if the user may appoint officers there, False otherwise.
    """
    if _is_staff(user):
        return True
    if not isinstance(user, User) or not _primary_contact_appoints(organization):
        return False
    return _primary_contact_seats(organization).filter(user=user).exists()


def needs_primary_contact(organization: Organization) -> bool:
    """Check whether only staff can appoint because nobody holds the primary contact seat.

    Args:
        organization: Target organization.

    Returns:
        True when the setting lets the primary contact appoint officers and that seat is vacant.
    """
    return (
        _primary_contact_appoints(organization)
        and not _primary_contact_seats(organization).exists()
    )


def roster_is_visible_to(user: User | AnonymousUser | object, organization: Organization) -> bool:
    """Decide whether a user may read an organization's member roster.

    A course, group or program space lists the names and user IDs of everyone enrolled, so its
    roster is for managers only. A club's roster is open to anyone who can see the club.

    Args:
        user: The requesting user.
        organization: Organization whose roster is requested.

    Returns:
        True if the roster may be read, False otherwise.
    """
    if organization.kind == Organization.Kind.COURSE_SPACE:
        return can_manage_organization(user, organization)
    return True


def search_roster(
    memberships: QuerySet[Membership], text: str, *, match_email: bool
) -> QuerySet[Membership]:
    """Keep the memberships whose member's name contains the text, ignoring case.

    Args:
        memberships: The memberships to search.
        text: What the viewer typed. Text shorter than ``ROSTER_SEARCH_MIN_LENGTH`` is ignored.
        match_email: Also match email addresses. Pass True only for a viewer who can manage the
            club. Anyone else could use it to test whether an address belongs to the club.

    Returns:
        The matching memberships, or all of them when the text is too short.

    Raises:
        ValidationError: If the text contains a NUL character, which PostgreSQL cannot take.
    """
    if "\x00" in text:
        raise ValidationError({"search": "Search text cannot contain a NUL character."})
    term = text.strip()
    if len(term) < ROSTER_SEARCH_MIN_LENGTH:
        return memberships
    matches = Q(user__display_name__icontains=term)
    if match_email:
        matches |= Q(user__email__icontains=term)
    return memberships.filter(matches)


def _inactive_clubs_managed_by(user: User | AnonymousUser | object) -> QuerySet[Organization]:
    """Return the inactive clubs a user may open to renew them.

    Staff may open every inactive club. An officer may open the inactive clubs they hold a seat
    in. Nobody else may open one.

    Args:
        user: The requesting user.

    Returns:
        QuerySet of inactive club Organizations.
    """
    inactive = Organization.objects.filter(
        kind=Organization.Kind.CLUB, status=Organization.Status.INACTIVE
    )
    if _is_staff(user):
        return inactive
    if not isinstance(user, User):
        return Organization.objects.none()
    return inactive.filter(
        pk__in=Membership.objects.filter(
            user=user, role=Membership.Role.OFFICER, state=Membership.State.ACTIVE
        ).values("organization")
    )


def is_active_officer(user: User | AnonymousUser | object, organization: Organization) -> bool:
    """Check whether a user holds an active officer seat in an organization.

    Args:
        user: The requesting user.
        organization: The club to check.

    Returns:
        True if the user is a live, active officer of the club.
    """
    return _active_officer(user, organization)


def visible_organizations_for(
    user: User | AnonymousUser | object,
    *,
    include_former_course_spaces: bool = False,
    include_managed_inactive: bool = False,
) -> QuerySet[Organization]:
    """Return active organizations visible to the given user.

    Unlisted organizations are visible only to their active members. Course associations
    are discovery hints and never widen visibility.

    Args:
        user: The requesting user.
        include_former_course_spaces: Also include course spaces the user left, so the leaver
            can open one and read membership_status "left". Used for a single-object read only,
            never for lists, so the space does not reappear in the leaver's directory.
        include_managed_inactive: Also include inactive clubs the user may renew (see
            ``_inactive_clubs_managed_by``). Used for a single-object read or renewal only, never
            for lists, so an inactive club stays out of the directory.

    Returns:
        QuerySet of visible Organization instances.
    """
    queryset = Organization.objects.filter(status=Organization.Status.ACTIVE)
    if include_managed_inactive:
        managed = _inactive_clubs_managed_by(user)
        queryset = Organization.objects.filter(
            Q(status=Organization.Status.ACTIVE) | Q(pk__in=managed.values("pk"))
        )
    if not getattr(user, "is_authenticated", False):
        return queryset.filter(visibility=Organization.Visibility.LISTED)
    if _is_staff(user):
        return queryset
    user_obj = user if isinstance(user, User) else None
    # Subqueries, not joins: joining memberships here would skew Count annotations on the result.
    member_of = Membership.objects.filter(user=user_obj, state=Membership.State.ACTIVE).values(
        "organization"
    )
    visible = Q(visibility=Organization.Visibility.LISTED) | Q(pk__in=member_of)
    if include_former_course_spaces:
        left_spaces = Membership.objects.filter(
            user=user_obj,
            state=Membership.State.LEFT,
            organization__kind=Organization.Kind.COURSE_SPACE,
        ).values("organization")
        visible |= Q(pk__in=left_spaces)
    return queryset.filter(visible)


def managed_organizations_for(user: User) -> QuerySet[Organization]:
    """Return the active organizations where the user holds an active officer role.

    Campus staff are not expanded to every organization here; the client checks is_staff.

    Args:
        user: The requesting user.

    Returns:
        QuerySet of ACTIVE organizations ordered by name.
    """
    return Organization.objects.filter(
        status=Organization.Status.ACTIVE,
        memberships__user=user,
        memberships__state=Membership.State.ACTIVE,
        memberships__role=Membership.Role.OFFICER,
    ).order_by("name")


def organization_is_visible_to(
    user: User | AnonymousUser | object, organization: Organization
) -> bool:
    """Check whether a specific organization is visible to a user.

    Args:
        user: The requesting user.
        organization: Target organization to inspect.

    Returns:
        True if visible, False otherwise.
    """
    if organization.status != Organization.Status.ACTIVE:
        return False
    if _is_staff(user):
        return True
    if organization.visibility == Organization.Visibility.LISTED:
        return True
    if not getattr(user, "is_authenticated", False) or not isinstance(user, User):
        return False
    return Membership.objects.filter(
        organization=organization,
        user=user,
        state=Membership.State.ACTIVE,
    ).exists()


@transaction.atomic
def create_organization(
    actor: User,
    *,
    slug: str,
    name: str,
    kind: str = Organization.Kind.CLUB,
    description: str = "",
    category: str = Organization.Category.ACADEMIC,
    tagline: str = "",
    logo_url: str = "",
    cover_image_url: str = "",
    contact_email: str = "",
    website_url: str = "",
    visibility: str = Organization.Visibility.LISTED,
    membership_policy: str = Organization.MembershipPolicy.OPEN,
) -> Organization:
    """Create a new campus organization.

    Args:
        actor: Authenticated staff User creating the organization.
        slug: Unique URL identifier slug.
        name: Name of the organization.
        kind: Organization classification kind (club or course_space).
        description: Detailed markdown or plain description.
        category: Category choice string.
        tagline: Short summary tagline.
        logo_url: URL to logo image.
        cover_image_url: URL to banner image.
        contact_email: Primary contact email.
        website_url: Official website URL.
        visibility: Visibility choice (listed/unlisted).
        membership_policy: Membership joining policy.

    Returns:
        Newly created Organization instance.

    Raises:
        PermissionDenied: If actor is not campus staff.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can create organizations.")
    organization = Organization(
        slug=slug,
        name=name,
        kind=kind,
        description=description,
        category=category,
        tagline=tagline,
        logo_url=logo_url,
        cover_image_url=cover_image_url,
        contact_email=contact_email,
        website_url=website_url,
        visibility=visibility,
        membership_policy=membership_policy,
        created_by=actor,
    )
    organization.full_clean()
    organization.save()
    return organization


def _set_organization_image(
    actor: User, organization: Organization, field: str, asset_id: uuid.UUID | None
) -> None:
    """Attach an uploaded image as the logo or cover, or detach the current one.

    The asset row is locked and must belong to this organization with the matching kind, so an
    image uploaded for one club cannot be attached to another. The replaced asset is marked
    orphaned; the purge command deletes it after the retention period.

    Args:
        actor: Acting user, recorded in the audit event.
        organization: The locked organization being changed.
        field: ``"logo"`` or ``"cover"``.
        asset_id: The asset to attach, or None to remove the current image.

    Raises:
        ValidationError: If the asset is not an image of this club with the matching kind.
    """
    kind = MediaAsset.Kind.ORG_LOGO if field == "logo" else MediaAsset.Kind.ORG_COVER
    old_id: uuid.UUID | None = getattr(organization, f"{field}_id")
    if asset_id == old_id:
        return
    now = timezone.now()
    new_asset: MediaAsset | None = None
    if asset_id is not None:
        new_asset = (
            MediaAsset.objects.select_for_update()
            .filter(pk=asset_id, organization=organization, kind=kind)
            .first()
        )
        if new_asset is None:
            raise ValidationError({f"{field}_id": "Choose an image uploaded for this club."})
        new_asset.orphaned_at = None
        new_asset.save(update_fields=["orphaned_at"])
    if old_id is not None:
        MediaAsset.objects.filter(pk=old_id).update(orphaned_at=now)
    setattr(organization, field, new_asset)
    record(
        "organization.image_changed",
        organization,
        actor=actor,
        changes={f"{field}_id": [old_id, asset_id]},
    )


# One plain sentence for every problem with a link, so the officer knows what to check.
CLUB_LINKS_MESSAGE = "Check this link. It must be a full https:// address with no spaces."
CHAT_LINK_MESSAGE = CLUB_LINKS_MESSAGE


def _is_https_url(value: str) -> bool:
    """Check whether a value is an absolute https URL.

    Args:
        value: Candidate URL text.

    Returns:
        True when Django's URL validator accepts the value for the https scheme only.
    """
    try:
        URLValidator(schemes=["https"])(value)
    except ValidationError:
        return False
    return True


def _is_visible_link_label(label: str) -> bool:
    """Check that a link name has visible text and no control or hidden format characters.

    Control characters (Cc, including line breaks) and format characters (Cf, including
    zero-width characters and bidi overrides) can hide or reorder the text a student reads.

    Args:
        label: The stripped link name.

    Returns:
        True when the name has at least one visible character and none of the hidden kinds.
    """
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in label):
        return False
    return any(not char.isspace() for char in label)


def _clean_club_links(value: object) -> list[dict[str, str]]:
    """Check and tidy the links shown on a club profile.

    Args:
        value: The submitted links. Each item must hold exactly a ``label`` and a ``url``.

    Returns:
        The links with stripped text, in the order they were submitted.

    Raises:
        ValidationError: If there are more than three links, an item has other keys, a label is
            not 1 to 40 characters or has hidden or no visible characters, or a URL is not https
            or is longer than 500 characters.
    """
    if not isinstance(value, list) or len(value) > CLUB_LINK_LIMIT:
        raise ValidationError({"links": CLUB_LINKS_MESSAGE})
    cleaned: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"label", "url"}:
            raise ValidationError({"links": CLUB_LINKS_MESSAGE})
        label, url = item["label"], item["url"]
        if not isinstance(label, str) or not isinstance(url, str):
            raise ValidationError({"links": CLUB_LINKS_MESSAGE})
        label, url = label.strip(), url.strip()
        if not 1 <= len(label) <= CLUB_LINK_LABEL_MAX_LENGTH or not _is_visible_link_label(label):
            raise ValidationError({"links": CLUB_LINKS_MESSAGE})
        if len(url) > CLUB_LINK_URL_MAX_LENGTH or not _is_https_url(url):
            raise ValidationError({"links": CLUB_LINKS_MESSAGE})
        cleaned.append({"label": label, "url": url})
    return cleaned


def _clean_chat_url(value: str) -> str:
    """Check the members-only group chat link. Blank clears it.

    Args:
        value: The submitted link text.

    Returns:
        The stripped link, or an empty string to clear it.

    Raises:
        ValidationError: If the link is not an https URL.
    """
    url = value.strip()
    if url and not _is_https_url(url):
        raise ValidationError({"member_chat_url": CHAT_LINK_MESSAGE})
    return url


@transaction.atomic
def update_organization(actor: User, organization: Organization, **changes: Any) -> Organization:
    """Update editable fields on an organization with role-based restrictions.

    Args:
        actor: Acting user (must be staff or active officer).
        organization: Target Organization to update.
        **changes: Field name to new value keyword arguments. ``logo_id`` and ``cover_id`` attach
            an uploaded image (None removes it).

    Returns:
        Updated Organization instance.

    Raises:
        PermissionDenied: If actor lacks permission to edit the organization or fields.
        ValidationError: If modifying sync-managed fields on a course space, or if an image is
            not an upload of this club.
    """
    image_ids = {key: changes.pop(key) for key in ("logo_id", "cover_id") if key in changes}
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    if locked.kind == Organization.Kind.COURSE_SPACE and (
        {"name", "slug", "visibility", "membership_policy", "kind"} & changes.keys()
    ):
        raise ValidationError(
            "Course space properties (name, slug, visibility, membership_policy, kind) "
            "are managed by sync and cannot be edited."
        )
    staff_only_fields = {"slug", "name", "kind", "category", "visibility", "status"}
    if not _is_staff(actor):
        if not _active_officer(actor, locked):
            raise PermissionDenied("You cannot edit this organization.")
        if any(field in changes for field in staff_only_fields):
            raise PermissionDenied(
                "Only campus staff can edit organization name, slug, kind, category, or status."
            )
    if "links" in changes:
        changes["links"] = _clean_club_links(changes["links"])
    if "member_chat_url" in changes:
        changes["member_chat_url"] = _clean_chat_url(changes["member_chat_url"])
    previous_chat_url = locked.member_chat_url
    for field, value in changes.items():
        if field in {
            "slug",
            "name",
            "kind",
            "description",
            "visibility",
            "membership_policy",
            "category",
            "tagline",
            "logo_url",
            "cover_image_url",
            "contact_email",
            "website_url",
            "meeting_info",
            "links",
            "member_chat_url",
        }:
            setattr(locked, field, value)
    for key, asset_id in image_ids.items():
        _set_organization_image(actor, locked, key.removesuffix("_id"), asset_id)
    locked.full_clean()
    locked.save()
    if "member_chat_url" in changes and locked.member_chat_url != previous_chat_url:
        # The group chat link is for members only, so a change to it is kept for the club's record.
        record(
            "organization.chat_link_changed",
            locked,
            actor=actor,
            changes={"member_chat_url": [previous_chat_url, locked.member_chat_url]},
        )
    return locked


def slug_for_club_name(name: str) -> str:
    """Make a web address from a club's name.

    Args:
        name: The club name.

    Returns:
        The slug, or an empty string for a name with no Latin letters or digits.
    """
    limit = Organization._meta.get_field("slug").max_length
    return slugify(name)[:limit].strip("-")


@transaction.atomic
def import_organization(
    actor: User, organization: Organization | None, fields: Mapping[str, str]
) -> Organization:
    """Create a club from another system, or write new values to one imported before.

    No one is told. The rules for names and web addresses are those of a club application.

    Args:
        actor: Campus staff member who runs the import.
        organization: The club to change, or None to create one.
        fields: The values to write. A new club needs ``name``, and gets the default for each
            field that is not here and a web address made from its name.

    Returns:
        The saved club.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If a value is refused, or the name or web address is taken.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can import clubs.")
    changes = dict(fields)
    status = changes.pop("status", None)
    if organization is None:
        slug = changes.pop("slug", "") or slug_for_club_name(changes["name"])
        if not slug:
            raise ValidationError({"slug": "Give this club a web address, such as chess-club."})
        _require_unique_name(changes["name"], slug, exclude_pk=None)
        club = create_organization(actor, slug=slug, **changes)
    else:
        if changes.keys() & {"name", "slug"}:
            _require_unique_name(
                changes.get("name", organization.name),
                changes.get("slug", organization.slug),
                exclude_pk=organization.pk,
            )
        club = update_organization(actor, organization, **changes)
    if status is not None and status != club.status:
        club.status = status
        club.save(update_fields=("status", "updated_at"))
    return club


@transaction.atomic
def archive_organization(actor: User, organization: Organization) -> Organization:
    """Archive an organization to deactivate all its public operations.

    Args:
        actor: Acting user (must be campus staff).
        organization: Target Organization to archive.

    Returns:
        Archived Organization instance.

    Raises:
        PermissionDenied: If actor is not campus staff.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can archive organizations.")
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    locked.status = Organization.Status.ARCHIVED
    locked.save(update_fields=("status", "updated_at"))
    return locked


@dataclass
class SpaceChanges:
    """Summary counters of membership modifications during space reconciliation."""

    added: int = 0
    restored: int = 0
    removed: int = 0
    role_changed: int = 0
    untouched: int = 0


# Organization.name max_length. Generated space names are cut to it.
SPACE_NAME_MAX_LENGTH = 255


@transaction.atomic
def ensure_space(owner: Course | CourseGroup | SiteGroup | Program) -> Organization:
    """Create or retrieve the organization space associated with an owner.

    Args:
        owner: Mirrored Course, CourseGroup, SiteGroup, or Program instance.

    Returns:
        The Organization space associated with the owner.

    Raises:
        RuntimeError: If a unique slug cannot be generated after multiple attempts.
    """
    if owner.space_id is not None:
        space = Organization.objects.get(pk=owner.space_id)
        owner.space = space
        return space

    # The caller's copy can be stale: another transaction may have created the space since it
    # was loaded. The row lock serialises concurrent creators, and the re-read adopts the winner.
    current_space_id = (
        type(owner).objects.select_for_update().values_list("space_id", flat=True).get(pk=owner.pk)
    )
    if current_space_id is not None:
        space = Organization.objects.get(pk=current_space_id)
        owner.space = space
        return space

    if isinstance(owner, Course):
        name = owner.title or owner.short_code or f"Course Space {owner.external_id}"
    elif isinstance(owner, CourseGroup):
        prefix = owner.course.short_code or owner.course.title or owner.course.external_id
        suffix = f" · {owner.name}"
        # The group name tells sibling groups apart, so the course prefix gives way first.
        name = f"{prefix[: max(SPACE_NAME_MAX_LENGTH - len(suffix), 0)]}{suffix}"
    elif isinstance(owner, SiteGroup):
        name = owner.name
    elif isinstance(owner, Program):
        name = owner.name
    else:
        name = getattr(owner, "name", f"Space {secrets.token_hex(4)}")
    # Course titles and group prefixes can be longer than an organization name allows.
    name = name[:SPACE_NAME_MAX_LENGTH]

    created_space: Organization | None = None
    for attempt in range(3):
        slug = f"space-{secrets.token_hex(4)}"
        if Organization.objects.filter(slug=slug).exists():
            continue
        try:
            with transaction.atomic():
                candidate = Organization(
                    slug=slug,
                    name=name,
                    kind=Organization.Kind.COURSE_SPACE,
                    visibility=Organization.Visibility.UNLISTED,
                    membership_policy=Organization.MembershipPolicy.CLOSED,
                    category=Organization.Category.ACADEMIC,
                    status=Organization.Status.ACTIVE,
                )
                candidate.full_clean()
                candidate.save()
                created_space = candidate
                break
        except IntegrityError:
            if attempt == 2:
                raise

    if created_space is None:
        raise RuntimeError("Failed to generate unique slug for space after 3 attempts.")

    owner.space = created_space
    if isinstance(owner, CourseGroup | SiteGroup):
        owner.save(update_fields=["space"])
    else:
        owner.save(update_fields=["space", "updated_at"])
    return created_space


@transaction.atomic
def reconcile_space_memberships(
    space: Organization, desired: Mapping[uuid.UUID, str]
) -> SpaceChanges:
    """Reconcile organization memberships for a course, group, or program space.

    The caller must already hold the space's row lock in the same transaction (the course and
    program reconciles in connectors/services.py do). Membership writers lock the Organization
    first, so a leave cannot interleave with this bulk read and write.

    Args:
        space: Target Organization space, locked by the caller.
        desired: Mapping of User UUID to desired Role ('member' or 'officer').

    Returns:
        SpaceChanges instance summarizing changes applied.
    """
    now = timezone.now()
    desired_normalized: dict[uuid.UUID, str] = {
        uuid.UUID(str(uid)): role for uid, role in desired.items()
    }

    existing_memberships: dict[uuid.UUID, Membership] = {
        m.user_id: m for m in Membership.objects.filter(organization=space)
    }

    changes = SpaceChanges()
    to_create: list[Membership] = []
    to_update: list[Membership] = []

    for uid, desired_role in desired_normalized.items():
        m = existing_memberships.get(uid)
        if m is None:
            to_create.append(
                Membership(
                    organization=space,
                    user_id=uid,
                    role=desired_role,
                    state=Membership.State.ACTIVE,
                    origin=Membership.Origin.SYNC,
                    decision_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            changes.added += 1
        else:
            if m.origin != Membership.Origin.SYNC:
                changes.untouched += 1
            else:
                if m.state == Membership.State.LEFT:
                    # shortcut: an enrolment that ends and restarts between two syncs looks
                    # unchanged, so the leaver stays out; upgrade if leavers report a lost restart.
                    changes.untouched += 1
                elif m.state == Membership.State.REMOVED:
                    m.state = Membership.State.ACTIVE
                    m.role = desired_role
                    m.restored_at = now
                    m.restored_by = None
                    m.updated_at = now
                    to_update.append(m)
                    changes.restored += 1
                elif m.state == Membership.State.ACTIVE:
                    if m.role != desired_role:
                        if desired_role == Membership.Role.MEMBER:
                            clear_officer_seat(m)
                        m.role = desired_role
                        m.role_changed_at = now
                        m.updated_at = now
                        to_update.append(m)
                        changes.role_changed += 1
                    else:
                        changes.untouched += 1
                else:
                    changes.untouched += 1

    for uid, m in existing_memberships.items():
        if uid not in desired_normalized:
            if m.origin == Membership.Origin.SYNC and (
                m.state == Membership.State.ACTIVE or m.state == Membership.State.LEFT
            ):
                clear_officer_seat(m)
                m.state = Membership.State.REMOVED
                m.role = Membership.Role.MEMBER
                m.removed_at = now
                m.removed_by = None
                m.updated_at = now
                to_update.append(m)
                changes.removed += 1
            else:
                changes.untouched += 1

    if to_create:
        Membership.objects.bulk_create(to_create)
    if to_update:
        Membership.objects.bulk_update(
            to_update,
            fields=[
                "state",
                "role",
                "officer_title",
                "position",
                "term",
                "starts_on",
                "ends_on",
                "restored_at",
                "restored_by",
                "removed_at",
                "removed_by",
                "role_changed_at",
                "updated_at",
            ],
        )

    return changes


class MembershipConflictError(Exception):
    """Raised when two accounts that are being joined have memberships that cannot be merged."""


@dataclass(frozen=True)
class _MergedMembership:
    """What becomes of two memberships in one organization when their accounts are joined."""

    # The row that decides: its state, origin and dates are kept.
    source: Membership
    state: str
    # The row whose officer seat is kept. None makes the person an ordinary member.
    seat: Membership | None


def _leaves(row: Membership) -> QuerySet[AuditEvent]:
    """Return the audit entries of the times a member left. A withdrawn request is not one.

    Args:
        row: The membership.

    Returns:
        The entries that are not deleted yet.
    """
    return AuditEvent.objects.filter(
        action="membership.left",
        object_type="organizations.membership",
        object_id=str(row.pk),
        changes__state=[Membership.State.ACTIVE, Membership.State.LEFT],
    )


def _was_member(row: Membership) -> bool:
    """Check whether the person of an inactive membership was ever in the club.

    Args:
        row: A membership that ended.

    Returns:
        False for a request that was withdrawn. The join date alone cannot say it: a new request
        clears the date, and early releases did not store one for an open club.
    """
    return row.decision_at is not None or _leaves(row).exists()


def _was_refused(row: Membership) -> bool:
    """Check whether the club turned this person down, also when they asked again since.

    Args:
        row: A club membership.

    Returns:
        True for a declined request, and for a later one that waits or was taken back.
    """
    if row.state == Membership.State.DECLINED:
        return True
    asked_only = row.state == Membership.State.PENDING or (
        row.state == Membership.State.LEFT and not _was_member(row)
    )
    return (
        asked_only
        and AuditEvent.objects.filter(
            action="membership.declined",
            object_type="organizations.membership",
            object_id=str(row.pk),
        ).exists()
    )


def _inactive_rank(row: Membership) -> int:
    """Rank an inactive club membership by how much would be lost without it, the most first.

    Args:
        row: A membership that is not active.

    Returns:
        A lower number for a row to keep.
    """
    if row.state == Membership.State.PENDING:
        # Officers would never see the request.
        return 0
    if row.state == Membership.State.DECLINED:
        return 3
    if not _was_member(row):
        return 4
    return 2 if row.is_imported_history else 1


def _merge_club_memberships(
    own: Membership, other: Membership, *, left_by_choice: set[uuid.UUID]
) -> _MergedMembership | None:
    """Decide what two memberships in one club become.

    Only an import explains why both accounts are in the club, so one of the rows must be
    imported. The origin alone cannot say which row is the real one, because someone who leaves or
    joins again keeps it. So what a person did wins, and a file never removes anybody.

    Args:
        own: The row of the account that stays.
        other: The row of the account that goes.
        left_by_choice: Primary keys of the rows whose person left at some time.

    Returns:
        The result, or None when the accounts must not be joined.
    """
    imported = Membership.Origin.IMPORTED
    if imported not in (own.origin, other.origin):
        return None
    for row in (own, other):
        if row.state == Membership.State.REMOVED:
            return _MergedMembership(row, row.state, None)
    for row, rival in ((own, other), (other, own)):
        # The file can say "left" too, and that says nothing about today. Neither does a request
        # that was withdrawn.
        left = (
            row.state == Membership.State.LEFT
            and (row.origin != imported or row.pk in left_by_choice)
            and _was_member(row)
        )
        # Somebody who joined again in Engage is a member, whatever happened to the other row.
        only_listed = rival.is_imported_history and rival.is_active and not rival.is_officer
        if only_listed and (left or _was_refused(row)):
            return _MergedMembership(row, row.state, None)
    active = [row for row in (own, other) if row.is_active]
    if active:
        # A real membership must not turn into history.
        source = next((row for row in active if not row.is_imported_history), active[0])
        seat = next((row for row in active if row.is_officer), None)
        return _MergedMembership(source, source.state, seat)
    # Of two past members, the one who left in Engage has the later and exact day.
    source = min(own, other, key=lambda row: (_inactive_rank(row), row.pk not in left_by_choice))
    return _MergedMembership(source, source.state, None)


def _merge_space_memberships(
    own: Membership, other: Membership, *, left_by_choice: set[uuid.UUID]
) -> _MergedMembership | None:
    """Decide what two memberships in one course space become. The first rule that fits wins.

    A roster sync moves the roster row from the launch-only account to the account that signs in,
    and leaves a removed row behind. A sync also turns a chosen leave into a removal. So the state
    alone does not say what a person decided.

    Args:
        own: The row of the account that stays.
        other: The row of the account that goes.
        left_by_choice: Primary keys of the rows whose person left and was not restored since.

    Returns:
        The result, or None when the accounts must not be joined.
    """
    rows = (own, other)
    state = Membership.State
    if any(row.state in (state.PENDING, state.DECLINED) for row in rows):
        return None
    for row in rows:
        by_a_person = row.origin == Membership.Origin.MANUAL or row.removed_by_id is not None
        if row.state == state.REMOVED and by_a_person:
            return _MergedMembership(row, state.REMOVED, None)
    for row in rows:
        if row.state == state.LEFT or row.pk in left_by_choice:
            return _MergedMembership(row, state.LEFT, None)
    for row in rows:
        if row.is_active and row.origin == Membership.Origin.MANUAL:
            return _MergedMembership(row, state.ACTIVE, row if row.is_officer else None)
    for row in rows:
        if row.is_active:
            # The roster says who teaches. The launch-only account's role is not taken over.
            return _MergedMembership(row, state.ACTIVE, own if own.is_officer else None)
    return _MergedMembership(own, state.REMOVED, None)


def _left_by_choice(rows: Iterable[Membership]) -> set[uuid.UUID]:
    """Return the memberships whose person left and has not been restored since.

    Args:
        rows: The memberships to check.

    Returns:
        Their primary keys, whatever state a sync has put the rows in afterwards.
    """
    left: set[uuid.UUID] = set()
    for row in rows:
        if row.state == Membership.State.LEFT and row.role_changed_by_id == row.user_id:
            # The row says it as well, also when the audit entry is deleted after its time.
            left.add(row.pk)
            continue
        leaves = _leaves(row)
        if row.restored_at is not None:
            leaves = leaves.filter(at__gt=row.restored_at)
        if leaves.exists():
            left.add(row.pk)
    return left


# Copied together, so that a row never says it was imported with the dates of another one.
_MEMBERSHIP_SOURCE_FIELDS = (
    "origin",
    "decision_by_id",
    "decision_at",
    "removed_by_id",
    "removed_at",
    "restored_by_id",
    "restored_at",
    "created_at",
)
_MEMBERSHIP_SEAT_FIELDS = (
    "role",
    "officer_title",
    "position_id",
    "term_id",
    "starts_on",
    "ends_on",
    "role_changed_by_id",
    "role_changed_at",
)


def _apply_membership_merge(own: Membership, other: Membership, result: _MergedMembership) -> None:
    """Write the result to the row that stays and delete the other one.

    Args:
        own: The locked row of the account that stays.
        other: The locked row of the account that goes.
        result: What the two rows become.
    """
    old_state = own.state
    # A seat that ends here goes on the record of the account that stays.
    if own.is_officer and result.seat is not own:
        clear_officer_seat(own)
    if other.is_officer and result.seat is not other:
        other.user = own.user
        clear_officer_seat(other)
    if result.source is other:
        for field in _MEMBERSHIP_SOURCE_FIELDS:
            setattr(own, field, getattr(other, field))
    if result.seat is None:
        own.role = Membership.Role.MEMBER
        # This also says whether the person left by choice.
        own.role_changed_by_id = result.source.role_changed_by_id
        own.role_changed_at = result.source.role_changed_at
    elif result.seat is other:
        for field in _MEMBERSHIP_SEAT_FIELDS:
            setattr(own, field, getattr(other, field))
    own.state = result.state

    # A seat from a file that waits for staff must not be lost with the row it belongs to.
    seats = {
        seat.membership_id: seat
        for seat in ImportedSeat.objects.select_for_update().filter(membership__in=(own, other))
    }
    mine, theirs = seats.get(own.pk), seats.get(other.pk)
    pending = ImportedSeat.Outcome.PENDING
    if theirs is not None:
        if mine is not None and mine.outcome != pending and theirs.outcome == pending:
            mine.delete()
            mine = None
        if mine is None:
            theirs.membership = own
            theirs.save(update_fields=["membership"])

    other_id = other.pk
    # The save below sets the one of ``own``, which can be the source.
    changed_at = result.source.updated_at
    other.delete()
    own.save()
    if own.state != Membership.State.ACTIVE:
        # Badges read the last change of such a row as the day the person left.
        Membership.objects.filter(pk=own.pk).update(updated_at=changed_at)
    record(
        "membership.merged",
        own,
        actor=own.user,
        organization=own.organization,
        changes={
            "user_id": own.user_id,
            "membership_id": own.pk,
            "merged_membership_id": other_id,
            "state": [old_state, own.state],
            "role": own.role,
        },
    )


def join_memberships(
    user: User, joined: User, *, roster_rows_differ: bool, share_an_event: bool
) -> list[uuid.UUID]:
    """Give every membership of a launch-only account to the account it is joined to.

    The caller holds both User rows, the connectors of the launch and the events that both accounts
    are registered for. Every organization of the joined account is locked, not only the shared
    ones, because a sync of another connector can add the other account to one of them without a
    User lock. Nothing is written before every pair has been checked.

    Args:
        user: The account that stays.
        joined: The account that goes.
        roster_rows_differ: Whether one connector lists the two accounts as two people. Then they
            share no organization by accident, and are never joined.
        share_an_event: Whether both accounts are registered for one event. In a course space that
            also means two people.

    Returns:
        Primary keys of the organizations in which two memberships became one.

    Raises:
        MembershipConflictError: If both accounts have a membership in one organization and the two
            cannot be merged.
    """
    # No key lock: a seat change that holds a registration names the club when it commits, and the
    # registrations are locked after this. Everyone who adds a member takes a lock that waits here.
    organizations = {
        organization.pk: organization
        for organization in Organization.objects.select_for_update(no_key=True)
        .filter(
            pk__in=list(
                Membership.objects.filter(user=joined).values_list("organization_id", flat=True)
            )
        )
        .order_by("pk")
    }
    rows: dict[uuid.UUID, dict[uuid.UUID, Membership]] = {user.pk: {}, joined.pk: {}}
    for row in (
        Membership.objects.select_for_update(of=("self",))
        .select_related("organization", "user", "term")
        .filter(user__in=(user, joined), organization__in=list(organizations))
        .order_by("pk")
    ):
        rows[row.user_id][row.organization_id] = row
    pairs = [
        (rows[user.pk][pk], rows[joined.pk][pk])
        for pk in organizations
        if pk in rows[user.pk] and pk in rows[joined.pk]
    ]
    if pairs and roster_rows_differ:
        raise MembershipConflictError
    results: list[_MergedMembership] = []
    for own, other in pairs:
        left_by_choice = _left_by_choice((own, other))
        if own.organization.kind == Organization.Kind.CLUB:
            result = _merge_club_memberships(own, other, left_by_choice=left_by_choice)
        elif share_an_event:
            result = None
        else:
            result = _merge_space_memberships(own, other, left_by_choice=left_by_choice)
        if result is None:
            raise MembershipConflictError
        results.append(result)

    for (own, other), result in zip(pairs, results, strict=True):
        _apply_membership_merge(own, other, result)
    moved = Membership.objects.filter(organization__in=list(organizations))
    moved.filter(user=joined).update(user=user)
    # Someone who left by choice did it, whichever account they used.
    moved.filter(user=user, role_changed_by=joined).update(role_changed_by=user)
    return [own.organization_id for own, _other in pairs]


def _membership_for_update(organization: Organization, user: User) -> Membership | None:
    """Select a membership row for update given an organization and user.

    Args:
        organization: Target Organization.
        user: Target User.

    Returns:
        Locked Membership instance or None.
    """
    return (
        Membership.objects.select_for_update().filter(organization=organization, user=user).first()
    )


def _lock_membership(membership: Membership) -> Membership:
    """Lock a membership row, taking its organization lock first.

    Every membership writer locks the organization before the membership, the order that
    request_membership uses, so a concurrent join and leave cannot deadlock.

    Args:
        membership: Membership identifying the row to lock.

    Returns:
        Locked Membership with its organization and user loaded.
    """
    Organization.objects.select_for_update().get(pk=membership.organization_id)
    # of=("self",): the joined rows are only read, and a plain lock would also take the User row
    # FOR UPDATE after the club, which inverts the User-first order erasure uses.
    return (
        Membership.objects.select_for_update(of=("self",))
        .select_related("organization", "user")
        .get(pk=membership.pk)
    )


def _announce_membership(membership: Membership) -> None:
    """Queue the webhook for a membership change, once the change commits.

    The payload carries ids, the state and the role. It never carries the member's name or email.
    Only a listed, active club is announced, the same clubs the public API lists.

    Args:
        membership: The saved membership.
    """
    listed_club = visible_organizations_for(AnonymousUser()).filter(
        pk=membership.organization_id, kind=Organization.Kind.CLUB
    )
    if not listed_club.exists():
        return
    emit_webhook_event(
        WebhookEventType.MEMBERSHIP_CHANGED,
        object_id=str(membership.pk),
        data={
            "id": str(membership.pk),
            "organization_id": str(membership.organization_id),
            "user_id": str(membership.user_id),
            "state": membership.state,
            "role": membership.role,
        },
    )


def _notify_membership(membership: Membership, state: str) -> None:
    """Queue an advisory email notification regarding a membership state change.

    Args:
        membership: Affected Membership record.
        state: New state description string.
    """
    organization = membership.organization
    text = f"Your membership in {organization.name} is now {state}."
    notify(
        membership.user,
        NotificationKind.MEMBERSHIP_UPDATE,
        title=f"{organization.name} membership update",
        body=text,
        url=f"/clubs/{organization.slug}",
        organization=organization,
        email_subject=f"{organization.name} membership update",
        email_body=text,
    )


@transaction.atomic
def request_membership(organization: Organization, user: User) -> Membership:
    """Create or resume a membership request for a user.

    Args:
        organization: Target Organization to join.
        user: Active User requesting membership.

    Returns:
        Active or pending Membership instance.

    Raises:
        PermissionDenied: If user is inactive or erased, removed, or organization is closed.
        ValidationError: If organization is archived.
    """
    if not getattr(user, "is_active", True):
        raise PermissionDenied("Inactive users cannot join organizations.")
    # The user row comes before the organization row, the documented order. An erasure of this
    # user cannot commit between the check and the membership write.
    lock_user_for_write(user, "Inactive users cannot join organizations.")
    locked_org = Organization.objects.select_for_update().get(pk=organization.pk)
    if locked_org.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations do not accept membership requests.")

    membership = _membership_for_update(locked_org, user)
    if membership and membership.state == Membership.State.REMOVED:
        raise PermissionDenied("A removed member must be restored by an officer or staff.")
    if membership and membership.state == Membership.State.ACTIVE:
        return membership
    if membership and membership.state == Membership.State.PENDING:
        return membership

    if locked_org.membership_policy == Organization.MembershipPolicy.CLOSED:
        raise PermissionDenied("This organization is closed to new members.")
    state = (
        Membership.State.ACTIVE
        if locked_org.membership_policy == Organization.MembershipPolicy.OPEN
        else Membership.State.PENDING
    )
    if membership is None:
        membership = Membership(organization=locked_org, user=user)
    clear_officer_seat(membership)
    membership.role = Membership.Role.MEMBER
    membership.state = state
    # An open join is the join itself, so it is dated now. A request waiting for approval is not.
    membership.decision_by = None
    membership.decision_at = timezone.now() if state == Membership.State.ACTIVE else None
    membership.removed_by = None
    membership.removed_at = None
    membership.restored_by = None
    membership.restored_at = None
    membership.role_changed_by = None
    membership.role_changed_at = None
    membership.save()
    _notify_membership(membership, state)
    _announce_membership(membership)
    return membership


def _officer_seat_started_on(membership: Membership, today: date) -> date:
    """Return the day an officer seat started, for the past-role record.

    The seat's own start is used when it has one. Otherwise the day the officer role was set
    stands in for it, then the day the membership was approved or created. The result is never
    after ``today``.

    Args:
        membership: The membership whose seat is ending.
        today: The campus day the seat ends.

    Returns:
        The day the seat started.
    """
    if membership.starts_on is not None:
        return min(membership.starts_on, today)
    began = membership.role_changed_at or membership.decision_at or membership.created_at
    return min(timezone.localdate(began), today) if began is not None else today


def _record_past_seat(membership: Membership, *, today: date) -> None:
    """Write the seat a membership holds now to ``OfficerTermRecord``, ending by ``today``.

    Callers hold the membership lock and read the seat fields before they change them, because the
    start day falls back on the role and decision dates. A seat whose term has not begun was never
    held, so nothing is written for it. The seat ends on its own last day when that comes first,
    so a term-end check that runs late still dates the seat to the day it really ended.

    Args:
        membership: The membership whose current seat is ending.
        today: The campus day the seat is checked against. Defaults to the campus day of the call.
    """
    if membership.user_id is None or membership.organization_id is None:
        return
    term = membership.term
    if term is not None and term.starts_on > today:
        return
    seat_end = membership.term_ends_on
    OfficerTermRecord.objects.create(
        user_id=membership.user_id,
        organization_id=membership.organization_id,
        term=term,
        title=membership.officer_title,
        started_on=_officer_seat_started_on(membership, today),
        ended_on=today if seat_end is None else min(today, seat_end),
    )


def clear_officer_seat(membership: Membership, *, today: date | None = None) -> None:
    """Empty the officer fields of a membership that is no longer an officer.

    The caller saves the row. Every path that takes a membership out of the officer role calls
    this, so a stale title, position or end date never survives on a member row. Before the fields
    are cleared, a seat that was held is written to ``OfficerTermRecord``, so the involvement
    record can still show the past role. A seat is recognised by the officer role or by the fields
    it leaves behind, so every caller clears the seat before it changes the role to member.

    Args:
        membership: Membership whose officer fields are cleared in place.
        today: The campus day the seat ends, for a worker that checks a day other than today.
            Defaults to today.
    """
    today = today or timezone.localdate()
    seat_fields_set = any(
        (
            membership.position_id,
            membership.term_id,
            membership.officer_title,
            membership.starts_on,
            membership.ends_on,
        )
    )
    if membership.role == Membership.Role.OFFICER or seat_fields_set:
        _record_past_seat(membership, today=today)
    membership.officer_title = ""
    membership.position = None
    membership.term = None
    membership.starts_on = None
    membership.ends_on = None


def _pin_manual_for_staff(membership: Membership, actor: User | None) -> None:
    """Pin a synced row to manual, but only when campus staff made the change.

    Staff decisions override the upstream roster, so sync stops owning the row. An officer's
    change does not, and the row stays under sync, so the next reconcile still applies the
    roster. Callers must hold the row lock.

    Args:
        membership: Locked membership being changed in place.
        actor: User who made the change.
    """
    if membership.origin == Membership.Origin.SYNC and _is_staff(actor):
        membership.origin = Membership.Origin.MANUAL


def _require_membership_manager(actor: User, membership: Membership) -> None:
    """Ensure acting user can manage memberships of the organization.

    Args:
        actor: Acting user.
        membership: Target Membership.

    Raises:
        PermissionDenied: If actor lacks management rights.
    """
    if not can_manage_organization(actor, membership.organization):
        raise PermissionDenied("You cannot manage this organization's membership.")


@transaction.atomic
def approve_membership(actor: User, membership: Membership) -> Membership:
    """Approve a pending membership request.

    Args:
        actor: Managing user approving the request.
        membership: The pending Membership to approve.

    Returns:
        Active Membership instance.

    Raises:
        PermissionDenied: If the member account is inactive or erased.
        ValidationError: If membership is not pending or organization is archived.
    """
    # The User row comes before the club rows, the documented order, so an erasure cannot commit
    # between this check and the approval.
    lock_user_for_write(membership.user, _CLOSED_ACCOUNT_REFUSAL)
    locked = _lock_membership(membership)
    _require_membership_manager(actor, locked)
    if locked.state != Membership.State.PENDING:
        raise ValidationError("Only pending memberships can be approved.")
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot approve memberships.")
    locked.state = Membership.State.ACTIVE
    locked.role = Membership.Role.MEMBER
    locked.decision_by = actor
    locked.decision_at = timezone.now()
    locked.save()
    record(
        "membership.approved",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={
            "user_id": locked.user_id,
            "display_name": locked.user.display_name,
            "state": [Membership.State.PENDING, Membership.State.ACTIVE],
        },
    )
    _notify_membership(locked, locked.State.ACTIVE)
    _announce_membership(locked)
    return locked


@transaction.atomic
def decline_membership(actor: User, membership: Membership) -> Membership:
    """Decline a pending membership request.

    Args:
        actor: Managing user declining the request.
        membership: The pending Membership to decline.

    Returns:
        Declined Membership instance.

    Raises:
        ValidationError: If membership is not pending.
    """
    locked = _lock_membership(membership)
    _require_membership_manager(actor, locked)
    if locked.state != Membership.State.PENDING:
        raise ValidationError("Only pending memberships can be declined.")
    locked.state = Membership.State.DECLINED
    locked.role = Membership.Role.MEMBER
    locked.decision_by = actor
    locked.decision_at = timezone.now()
    locked.save()
    record(
        "membership.declined",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={
            "user_id": locked.user_id,
            "display_name": locked.user.display_name,
            "state": [Membership.State.PENDING, Membership.State.DECLINED],
        },
    )
    _notify_membership(locked, locked.State.DECLINED)
    _announce_membership(locked)
    return locked


@transaction.atomic
def ensure_can_erase_account(user: User) -> None:
    """Refuse self-service erasure while the user is the only live officer of an active club.

    The user row is locked without key, then every club where the user holds an open membership,
    in pk order. The caller must already hold the Event locks of
    ``accounts.privacy._lock_erasure_scope``, because Events always come before clubs. The club
    locks here are then re-taken as no-ops by the erasure. A concurrent leave by another officer
    waits for this check, so it cannot pass the same officer count.

    Args:
        user: The signed-in User erasing their own account.

    Raises:
        ValidationError: If the user is the only live active officer of any club that is not
            archived, whether it is active or inactive.
    """
    User.objects.select_for_update(no_key=True).get(pk=user.pk)
    open_org_ids = list(
        Membership.objects.filter(
            user=user,
            state__in=[Membership.State.ACTIVE, Membership.State.PENDING],
        )
        .order_by()
        .values_list("organization_id", flat=True)
    )
    if not open_org_ids:
        return
    locked_orgs = list(
        Organization.objects.select_for_update().filter(pk__in=open_org_ids).order_by("pk")
    )
    sole_clubs: list[str] = []
    for organization in locked_orgs:
        if organization.status == Organization.Status.ARCHIVED:
            continue
        leads = Membership.objects.filter(
            organization=organization,
            user=user,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
        ).exists()
        if leads and not _live_active_officers(organization).exclude(user=user).exists():
            sole_clubs.append(organization.name)
    if sole_clubs:
        sole_clubs.sort()
        names = ", ".join(sole_clubs)
        raise ValidationError(
            f"You are the only officer of {names}. Appoint another officer or ask campus staff "
            "before deleting your account."
        )


@transaction.atomic
def leave_membership(user: User, membership: Membership) -> Membership:
    """Voluntarily relinquish an active or pending membership.

    Args:
        user: The member user leaving the organization.
        membership: Target Membership instance.

    Returns:
        Updated Membership instance in LEFT state.

    Raises:
        PermissionDenied: If user is not the membership owner.
        ValidationError: If membership cannot be left or user is the last active officer.
    """
    locked = _lock_membership(membership)
    if locked.user_id != getattr(user, "pk", None):
        raise PermissionDenied("You can only leave your own memberships.")
    if locked.state not in {Membership.State.ACTIVE, Membership.State.PENDING}:
        raise ValidationError("This membership cannot be left.")
    if locked.is_officer:
        active_officers = _live_active_officers(locked.organization).count()
        if active_officers <= 1 and not _is_staff(user):
            raise ValidationError("Cannot leave as the last active officer.")
    old_state = locked.state
    old_role = locked.role
    # The seat is cleared while the role still says officer, so the past role is kept.
    clear_officer_seat(locked)
    locked.state = Membership.State.LEFT
    locked.role = Membership.Role.MEMBER
    locked.role_changed_by = user
    locked.role_changed_at = timezone.now()
    locked.save()
    record(
        "membership.left",
        locked,
        actor=user,
        organization=locked.organization,
        changes={
            "user_id": locked.user_id,
            "display_name": locked.user.display_name,
            "state": [old_state, Membership.State.LEFT],
            "role": [old_role, Membership.Role.MEMBER],
        },
    )
    _notify_membership(locked, locked.State.LEFT)
    _announce_membership(locked)
    return locked


@transaction.atomic
def remove_member(actor: User, membership: Membership) -> Membership:
    """Involuntarily remove a member from an organization.

    Args:
        actor: Managing user removing the member.
        membership: Target Membership instance to remove.

    Returns:
        Updated Membership instance in REMOVED state.

    Raises:
        PermissionDenied: If member is not active or is an officer and actor is not staff.
    """
    locked = _lock_membership(membership)
    _require_membership_manager(actor, locked)
    if locked.state != Membership.State.ACTIVE or (
        locked.role == Membership.Role.OFFICER and not _is_staff(actor)
    ):
        raise PermissionDenied("Only active ordinary members can be removed.")
    old_role = locked.role
    clear_officer_seat(locked)
    locked.state = Membership.State.REMOVED
    locked.role = Membership.Role.MEMBER
    locked.removed_by = actor
    locked.removed_at = timezone.now()
    if old_role != locked.role:
        locked.role_changed_by = actor
        locked.role_changed_at = timezone.now()
    _pin_manual_for_staff(locked, actor)
    locked.save()
    record(
        "membership.removed",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={
            "user_id": locked.user_id,
            "display_name": locked.user.display_name,
            "state": [Membership.State.ACTIVE, Membership.State.REMOVED],
            "role": [old_role, locked.role],
        },
    )
    _notify_membership(locked, locked.State.REMOVED)
    _announce_membership(locked)
    return locked


@transaction.atomic
def restore_membership(actor: User, membership: Membership) -> Membership:
    """Restore a previously removed membership back to active status.

    Args:
        actor: Managing user restoring the membership.
        membership: Target Membership in REMOVED state.

    Returns:
        Restored active Membership instance.

    Raises:
        PermissionDenied: If the member account is inactive or erased.
        ValidationError: If membership was not removed or organization is archived.
    """
    # Taken before the club rows, the documented order. A removed erased account must stay out.
    lock_user_for_write(membership.user, _CLOSED_ACCOUNT_REFUSAL)
    locked = _lock_membership(membership)
    _require_membership_manager(actor, locked)
    if locked.state != Membership.State.REMOVED:
        raise ValidationError("Only removed memberships can be restored.")
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot restore members.")
    locked.state = Membership.State.ACTIVE
    locked.role = Membership.Role.MEMBER
    clear_officer_seat(locked)
    locked.restored_by = actor
    locked.restored_at = timezone.now()
    _pin_manual_for_staff(locked, actor)
    locked.save()
    record(
        "membership.restored",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={
            "user_id": locked.user_id,
            "display_name": locked.user.display_name,
            "state": [Membership.State.REMOVED, Membership.State.ACTIVE],
        },
    )
    _notify_membership(locked, locked.State.ACTIVE)
    _announce_membership(locked)
    return locked


@transaction.atomic
def _seat_position(
    locked: Membership, position: OfficerPosition | None, title: str
) -> OfficerPosition | None:
    """Re-read a chosen position under the club lock and check that it belongs to this club.

    Args:
        locked: Locked membership. Its club lock is held, so the position cannot be deleted now.
        position: The position chosen for the seat, or None for a free-text title.
        title: The free-text title. It must be blank when a position is chosen.

    Returns:
        The position as it is now, or None when the seat uses a free-text title.

    Raises:
        ValidationError: If both a position and a title are given, or the position belongs to
            another club or no longer exists.
    """
    if position is None:
        return None
    if title.strip():
        raise ValidationError("Give an officer a position or a free-text title, not both.")
    current = OfficerPosition.objects.filter(
        pk=position.pk, organization_id=locked.organization_id
    ).first()
    if current is None:
        raise ValidationError("That position does not belong to this club.")
    return current


_PRIMARY_SEAT_REFUSAL = "Only campus staff can change who holds the primary contact seat."


def _require_seat_control(actor: User, locked: Membership, action: str) -> None:
    """Refuse an officer change that the actor may not make for this member.

    The caller holds the club and membership locks. The services that appoint officers, end seats
    and edit positions take the club lock first, so the actor's own seat, the member's seat and the
    primary contact flag read here cannot change before the caller commits.

    Args:
        actor: The user making the change.
        locked: The locked membership whose seat is changing.
        action: What the actor is trying to do, for the refusal message.

    Raises:
        PermissionDenied: If the actor may not appoint officers here, or is a primary contact
            changing their own seat or a seat in the primary contact position.
    """
    if _is_staff(actor):
        return
    if not can_appoint_officers(actor, locked.organization):
        who = (
            "campus staff and the club's primary contact"
            if _primary_contact_appoints(locked.organization)
            else "campus staff"
        )
        raise PermissionDenied(f"Only {who} can {action}.")
    if locked.user_id == actor.pk:
        raise PermissionDenied("You cannot change your own seat. Ask campus staff.")
    if locked.position is not None and locked.position.is_primary_contact:
        raise PermissionDenied(_PRIMARY_SEAT_REFUSAL)


@transaction.atomic
def appoint_officer(
    actor: User,
    membership: Membership,
    *,
    title: str = "",
    position: OfficerPosition | None = None,
    term: Term | None = None,
    ends_on: date | None = None,
    notify_member: bool = True,
) -> Membership:
    """Make an active member an officer, seated in a position, a term and an end date.

    The seat's title is the position's title when a position is given, so the two never disagree.
    The seat ends on ``ends_on`` when it is given, otherwise on the term's last day, otherwise it
    has no end. The seat's start is today.

    Args:
        actor: User appointing the officer. See ``can_appoint_officers``.
        membership: Target active Membership.
        title: Free-text officer title, used when no position is given.
        position: The club's position to seat the officer in.
        term: The academic term the seat belongs to.
        ends_on: The last day of the seat. Overrides the term's last day.
        notify_member: False to tell neither the officer nor other systems, for a seat from an
            import.

    Returns:
        Updated Membership instance with officer role.

    Raises:
        PermissionDenied: If actor may not appoint officers here, the member account is inactive or
            erased, or a primary contact appoints themselves, moves someone out of the primary
            contact seat or appoints someone to it.
        ValidationError: If member is not active, the organization is archived, the position is
            not this club's, a position and a title are both given, the seat has already ended,
            a primary contact gives a term that has ended, or a course space is given a term, an
            end date or a position. An inactive club may take officers.
    """
    lock_user_for_write(membership.user, _CLOSED_ACCOUNT_REFUSAL)
    locked = _lock_membership(membership)
    _require_seat_control(actor, locked, "appoint officers")
    if locked.state != Membership.State.ACTIVE:
        raise ValidationError("Only active members can become officers.")
    if locked.organization.status == Organization.Status.ARCHIVED:
        raise ValidationError("Archived organizations cannot appoint officers.")
    if locked.organization.kind != Organization.Kind.CLUB and (
        term is not None or ends_on is not None or position is not None
    ):
        raise ValidationError(
            "Course spaces take an officer title only, not a term, end date or position."
        )
    seated = _seat_position(locked, position, title)
    if seated is not None and seated.is_primary_contact and not _is_staff(actor):
        raise PermissionDenied(_PRIMARY_SEAT_REFUSAL)
    today = timezone.localdate()
    seat_ends = ends_on if ends_on is not None else (term.ends_on if term is not None else None)
    if seat_ends is not None and seat_ends < today:
        raise ValidationError("The end of an officer's seat cannot be in the past.")
    # A past term would add to the member's officer history, which badges count by term.
    if term is not None and term.ends_on < today and not _is_staff(actor):
        raise ValidationError("That term has ended. Choose a current or later term.")
    old_role = locked.role
    old_title = locked.officer_title
    old_term_ends = locked.term_ends_on
    new_title = seated.title if seated is not None else title
    seat_moves = (
        new_title != old_title
        or (seated.pk if seated is not None else None) != locked.position_id
        or (term.pk if term is not None else None) != locked.term_id
    )
    if old_role == Membership.Role.OFFICER and seat_moves:
        # A sitting officer moved to another seat. The seat they leave is kept on the record first.
        _record_past_seat(locked, today=today)
    locked.role = Membership.Role.OFFICER
    locked.officer_title = new_title
    locked.position = seated
    locked.term = term
    locked.starts_on = today
    locked.ends_on = ends_on
    locked.role_changed_by = actor
    locked.role_changed_at = timezone.now()
    _pin_manual_for_staff(locked, actor)
    locked.save()
    record(
        "membership.role_changed",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={
            "user_id": locked.user_id,
            "display_name": locked.user.display_name,
            "role": [old_role, locked.role],
            "officer_title": [old_title, locked.officer_title],
            "term_ends_on": [old_term_ends, seat_ends],
        },
    )
    if not notify_member:
        return locked
    organization = locked.organization
    role_text = f" ({locked.officer_title})" if locked.officer_title else ""
    text = f"You are now an officer of {organization.name}{role_text}."
    notify(
        locked.user,
        NotificationKind.OFFICER_APPOINTED,
        title=f"You are now an officer of {organization.name}",
        body=text,
        url=f"/clubs/{organization.slug}",
        organization=organization,
        email_subject=f"{organization.name}: you are now an officer",
        email_body=text,
    )
    _announce_membership(locked)
    return locked


@transaction.atomic
def remove_officer_role(actor: User, membership: Membership) -> Membership:
    """Demote an officer back to standard member status.

    Args:
        actor: User ending the seat. See ``can_appoint_officers``.
        membership: Target officer Membership.

    Returns:
        Updated Membership instance with member role.

    Raises:
        PermissionDenied: If actor may not appoint officers here, or is a primary contact ending
            their own seat or a seat in the primary contact position.
    """
    locked = _lock_membership(membership)
    _require_seat_control(actor, locked, "change officer roles")
    if locked.role != Membership.Role.OFFICER:
        return locked
    return _demote_locked(locked, actor)


def _demote_locked(
    locked: Membership, actor: User | None, *, reason: str = "", today: date | None = None
) -> Membership:
    """Make a locked officer a standard member, clear the seat and record the change.

    The caller holds the organization and membership locks and has checked that the row is an
    officer. ``actor`` is None when the worker ends a term, and the audit row then records a
    system change. A system demotion also pins a sync-owned row to manual, so the next roster sync
    cannot re-appoint an officer whose term has ended.

    Args:
        locked: Locked officer Membership with its organization and user loaded.
        actor: User making the change, or None for the system.
        reason: Why the seat ended, such as ``term_ended``. Empty for a manual change.
        today: The campus day the seat ends. Defaults to today.

    Returns:
        The saved Membership, now a standard member.
    """
    old_title = locked.officer_title
    clear_officer_seat(locked, today=today)
    locked.role = Membership.Role.MEMBER
    locked.role_changed_by = actor
    locked.role_changed_at = timezone.now()
    _pin_manual_for_staff(locked, actor)
    if actor is None and locked.origin == Membership.Origin.SYNC:
        locked.origin = Membership.Origin.MANUAL
    locked.save()
    changes: dict[str, Any] = {
        "user_id": locked.user_id,
        "display_name": locked.user.display_name,
        "role": [Membership.Role.OFFICER, Membership.Role.MEMBER],
        "officer_title": [old_title, ""],
    }
    if reason:
        changes["reason"] = reason
    record(
        "membership.role_changed",
        locked,
        actor=actor,
        organization=locked.organization,
        changes=changes,
    )
    _announce_membership(locked)
    return locked


POSITION_HELD_REFUSAL = "Officers hold this position. End their terms before deleting it."
_POSITION_ARCHIVED_REFUSAL = "Archived clubs cannot change officer positions."
_POSITION_STAFF_FIELDS = frozenset({"title", "sort", "is_primary_contact"})


def list_officer_positions(
    organization: Organization, *, viewer: User
) -> QuerySet[OfficerPosition]:
    """Return a club's officer positions in display order, with who holds each one.

    Args:
        organization: The club.
        viewer: The user reading the list. ``held_by_me`` is true for a position the viewer
            currently holds as an active officer. ``can_appoint`` is true for a position the viewer
            may appoint someone to and whose seats they may end.

    Returns:
        QuerySet of positions ordered by sort order, then title, each annotated with
        ``held_by_me`` and ``can_appoint``. ``holders`` lists the active officer memberships seated
        in the position. More than one officer can hold a position, and a seat past its last day
        stays listed until it is ended, so nobody with officer access is hidden.
    """
    held = Membership.objects.filter(
        position=OuterRef("pk"),
        user=viewer,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )
    # Only staff change the primary contact seat, whoever may appoint to the others.
    can_appoint = Case(
        When(is_primary_contact=True, then=Value(_is_staff(viewer))),
        default=Value(can_appoint_officers(viewer, organization)),
    )
    holders = Prefetch(
        "officer_memberships",
        queryset=Membership.objects.filter(
            role=Membership.Role.OFFICER, state=Membership.State.ACTIVE
        )
        .select_related("user", "term")
        .order_by("user__display_name", "id"),
        to_attr="holders",
    )
    return (
        OfficerPosition.objects.filter(organization=organization)
        .annotate(held_by_me=Exists(held), can_appoint=can_appoint)
        .prefetch_related(holders)
        .order_by("sort", "title", "id")
    )


def _require_club_positions(organization: Organization) -> None:
    """Refuse position writes for course spaces and archived clubs.

    Args:
        organization: The locked organization.

    Raises:
        ValidationError: If the organization is a course space or is archived.
    """
    if organization.kind != Organization.Kind.CLUB:
        raise ValidationError("Officer positions are for clubs. Course spaces are not changed.")
    if organization.status != Organization.Status.ACTIVE:
        raise ValidationError(_POSITION_ARCHIVED_REFUSAL)


def _clean_position_title(
    organization: Organization, title: str, *, exclude_pk: uuid.UUID | None
) -> str:
    """Strip a position title, refusing a blank one or one another position in the club uses.

    Args:
        organization: The club the title must be unique within.
        title: The title as entered.
        exclude_pk: The position being renamed, which may keep its own title.

    Returns:
        The stripped title.

    Raises:
        ValidationError: If the title is blank, or another position in the club has it.
    """
    cleaned = title.strip()
    if not cleaned:
        raise ValidationError("Enter a title for the position.")
    clashes = OfficerPosition.objects.filter(organization=organization, title__iexact=cleaned)
    if exclude_pk is not None:
        clashes = clashes.exclude(pk=exclude_pk)
    if clashes.exists():
        raise ValidationError("Another position in this club already has this title.")
    return cleaned


def _make_only_primary(organization: Organization, position: OfficerPosition) -> None:
    """Clear the primary-contact flag on the club's other positions before one is set.

    The caller holds the organization lock, and the partial unique constraint backs this up.

    Args:
        organization: The locked club.
        position: The position about to become the primary contact.
    """
    OfficerPosition.objects.filter(organization=organization, is_primary_contact=True).exclude(
        pk=position.pk
    ).update(is_primary_contact=False, updated_at=timezone.now())


@transaction.atomic
def create_officer_position(
    actor: User,
    organization: Organization,
    *,
    title: str,
    sort: int = 0,
    is_primary_contact: bool = False,
    handover_notes: str = "",
) -> OfficerPosition:
    """Add an officer position to a club. Only campus staff may add one.

    Args:
        actor: Campus staff user adding the position.
        organization: The club that gets the position.
        title: The position title, such as President. Unique within the club, ignoring case.
        sort: Display order. Lower numbers come first.
        is_primary_contact: Whether this is the club's primary contact position.
        handover_notes: Notes for whoever takes the seat next.

    Returns:
        The saved OfficerPosition.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the club is a course space or archived, or the title is not valid.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can add officer positions.")
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    _require_club_positions(locked)
    cleaned = _clean_position_title(locked, title, exclude_pk=None)
    position = OfficerPosition(
        organization=locked,
        title=cleaned,
        sort=sort,
        is_primary_contact=is_primary_contact,
        handover_notes=handover_notes,
    )
    if is_primary_contact:
        _make_only_primary(locked, position)
    position.full_clean()
    position.save()
    record(
        "officer_position.created",
        position,
        actor=actor,
        organization=locked,
        changes={"title": cleaned, "sort": sort, "is_primary_contact": is_primary_contact},
    )
    return position


@transaction.atomic
def update_officer_position(
    actor: User, position: OfficerPosition, **changes: Any
) -> OfficerPosition:
    """Change a position's title, order, primary flag or handover notes.

    Campus staff may change any of them. An officer of the club may change only the handover
    notes. Renaming a position also retitles the officers who hold it, in the same transaction.

    Args:
        actor: Campus staff user, or an officer of the club, making the change.
        position: The position to change.
        **changes: New values for ``title``, ``sort``, ``is_primary_contact`` or
            ``handover_notes``. A field that is not given keeps its value.

    Returns:
        The saved OfficerPosition.

    Raises:
        PermissionDenied: If the actor may not make these changes.
        ValidationError: If a value is not valid, the club is archived, or the position is gone.
    """
    unknown = set(changes) - (_POSITION_STAFF_FIELDS | {"handover_notes"})
    if unknown:
        raise ValidationError(f"Unknown position fields: {', '.join(sorted(unknown))}.")
    if not _is_staff(actor):
        if not can_manage_organization(actor, position.organization):
            raise PermissionDenied("Only officers and campus staff can change officer positions.")
        if set(changes) - {"handover_notes"}:
            raise PermissionDenied(
                "Only campus staff can rename a position or change its order or primary contact."
            )
    locked_org = Organization.objects.select_for_update().get(pk=position.organization_id)
    if locked_org.status != Organization.Status.ACTIVE:
        raise ValidationError(_POSITION_ARCHIVED_REFUSAL)
    locked = OfficerPosition.objects.select_for_update().filter(pk=position.pk).first()
    if locked is None:
        raise ValidationError("This position no longer exists.")

    before: dict[str, Any] = {
        "title": locked.title,
        "sort": locked.sort,
        "is_primary_contact": locked.is_primary_contact,
        "handover_notes": locked.handover_notes,
    }
    if "title" in changes:
        locked.title = _clean_position_title(locked_org, changes["title"], exclude_pk=locked.pk)
    if "sort" in changes:
        locked.sort = int(changes["sort"])
    if "handover_notes" in changes:
        locked.handover_notes = str(changes["handover_notes"])
    if "is_primary_contact" in changes:
        locked.is_primary_contact = bool(changes["is_primary_contact"])
        if locked.is_primary_contact:
            _make_only_primary(locked_org, locked)

    diff: dict[str, Any] = {
        key: [before[key], value]
        for key, value in (
            ("title", locked.title),
            ("sort", locked.sort),
            ("is_primary_contact", locked.is_primary_contact),
        )
        if before[key] != value
    }
    if before["handover_notes"] != locked.handover_notes:
        # The note text stays on the position. The audit row records only how long it changed.
        diff["handover_notes"] = [len(before["handover_notes"]), len(locked.handover_notes)]
    if not diff:
        return locked

    locked.full_clean()
    locked.save()
    if "title" in diff:
        Membership.objects.filter(position=locked).update(
            officer_title=locked.title, updated_at=timezone.now()
        )
    action = (
        "officer_position.handover_updated"
        if set(diff) == {"handover_notes"}
        else "officer_position.updated"
    )
    record(action, locked, actor=actor, organization=locked_org, changes=diff)
    return locked


@transaction.atomic
def delete_officer_position(actor: User, position: OfficerPosition) -> None:
    """Delete an officer position that no officer holds. Only campus staff may delete one.

    Args:
        actor: Campus staff user deleting the position.
        position: The position to delete.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If an officer holds the position, the club is archived, or the
            position no longer exists.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can delete officer positions.")
    locked_org = Organization.objects.select_for_update().get(pk=position.organization_id)
    if locked_org.status != Organization.Status.ACTIVE:
        raise ValidationError(_POSITION_ARCHIVED_REFUSAL)
    locked = OfficerPosition.objects.select_for_update().filter(pk=position.pk).first()
    if locked is None:
        raise ValidationError("This position no longer exists.")
    if Membership.objects.filter(position=locked).exists():
        raise ValidationError(POSITION_HELD_REFUSAL)
    record(
        "officer_position.deleted",
        locked,
        actor=actor,
        organization=locked_org,
        changes={"title": locked.title},
    )
    locked.delete()


OFFICER_TERM_BATCH_SIZE = 50


def _seat_has_ended(membership: Membership, day: date) -> bool:
    """Check whether an officer's seat ended before a day.

    A seat ends at the close of its last day, so it has ended only on the day after.

    Args:
        membership: The officer's membership.
        day: The campus-local day to check against.

    Returns:
        True when the seat has an end date and that date is before ``day``.
    """
    ends = membership.term_ends_on
    return ends is not None and ends < day


@transaction.atomic
def _end_officer_term(membership_pk: uuid.UUID, day: date) -> Organization | None:
    """Demote one officer whose seat has ended, and tell that officer.

    The club and membership locks are taken and the seat is checked again under them, so two
    workers that pick the same row demote it once and notify once.

    Args:
        membership_pk: Primary key of the officer's membership.
        day: The campus-local day the seat is checked against.

    Returns:
        The club when the officer was demoted here, otherwise None.
    """
    current = Membership.objects.filter(pk=membership_pk).first()
    if current is None:
        return None
    locked = _lock_membership(current)
    if locked.role != Membership.Role.OFFICER or locked.state != Membership.State.ACTIVE:
        return None
    if not _seat_has_ended(locked, day):
        return None
    organization = locked.organization
    _demote_locked(locked, None, reason="term_ended", today=day)
    text = f"Your officer term with {organization.name} has ended, so you are a member again."
    notify(
        locked.user,
        NotificationKind.OFFICER_TERM_ENDED,
        title=f"Your officer term with {organization.name} has ended",
        body=text,
        url=f"/clubs/{organization.slug}",
        organization=organization,
        email_subject=f"{organization.name}: your officer term has ended",
        email_body=text,
    )
    return organization


@transaction.atomic
def _tell_staff_about_clubs_without_officers(clubs: list[Organization]) -> None:
    """Send campus staff one notice listing the clubs that a term end left without officers.

    Archived clubs are left out, because they cannot take officers.

    Args:
        clubs: Clubs whose officers had their seats ended in this pass.
    """
    empty = [
        club.name
        for club in clubs
        if club.status != Organization.Status.ARCHIVED and not _live_active_officers(club).exists()
    ]
    if not empty:
        return
    recipients = list(User.objects.filter(is_staff=True, is_active=True, deleted_at__isnull=True))
    if not recipients:
        return
    text = (
        f"These clubs have no officers now that their terms have ended: {_name_clubs(empty)}. "
        "Appoint new officers for them."
    )
    notify_many(
        recipients,
        NotificationKind.OFFICER_TERM_ENDED,
        title="Clubs with no officers",
        body=text,
        url="/clubs",
        email_subject="Clubs with no officers after a term ended",
        email_body=text,
    )


def end_expired_officer_terms(*, today: date | None = None) -> int:
    """Demote officers whose seat has ended, then tell campus staff about clubs left empty.

    A seat ends on its own end date, or on its term's last day when it has no end date of its
    own. The officer keeps the seat through that last day. Only clubs have terms: a course space's
    seats belong to the LMS sync and are never ended here. Each officer is handled in its own
    transaction, so one failure is logged and the others still end. A club left with no officers
    is still demoted, and campus staff get one notice that lists those clubs.

    Args:
        today: The campus-local day to check against. Defaults to today.

    Returns:
        The number of officers demoted in this call.
    """
    day = today or timezone.localdate()
    candidates = list(
        Membership.objects.filter(
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
            organization__kind=Organization.Kind.CLUB,
        )
        .filter(Q(ends_on__lt=day) | Q(ends_on__isnull=True, term__ends_on__lt=day))
        .order_by("pk")
        .values_list("pk", flat=True)[:OFFICER_TERM_BATCH_SIZE]
    )
    demoted = 0
    clubs: dict[uuid.UUID, Organization] = {}
    for pk in candidates:
        try:
            organization = _end_officer_term(pk, day)
        except Exception:
            logger.exception("Could not end the officer term of membership %s", pk)
            continue
        if organization is not None:
            demoted += 1
            clubs.setdefault(organization.pk, organization)
    if clubs:
        try:
            _tell_staff_about_clubs_without_officers(list(clubs.values()))
        except Exception:
            logger.exception("Could not tell campus staff about clubs left without officers")
    return demoted


@transaction.atomic
def create_membership_for_staff(
    actor: User,
    organization: Organization,
    user: User,
    *,
    role: str = Membership.Role.MEMBER,
    state: str = Membership.State.ACTIVE,
    officer_title: str = "",
) -> Membership:
    """Create a membership directly on behalf of campus staff.

    Args:
        actor: Campus staff user.
        organization: Target Organization.
        user: Target User receiving membership.
        role: Initial role (member/officer).
        state: Initial state (active/pending).
        officer_title: Officer title if role is officer.

    Returns:
        Created Membership instance.

    Raises:
        PermissionDenied: If actor is not staff, or the user is inactive or erased.
        ValidationError: If parameters violate organization or membership constraints.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can create memberships directly.")
    lock_user_for_write(user, _CLOSED_ACCOUNT_REFUSAL)
    organization = Organization.objects.select_for_update().get(pk=organization.pk)
    if organization.status == Organization.Status.ARCHIVED:
        raise ValidationError("Archived organizations cannot accept members.")
    if state not in {Membership.State.ACTIVE, Membership.State.PENDING}:
        raise ValidationError("Staff-created memberships must be active or pending.")
    if role == Membership.Role.OFFICER and state != Membership.State.ACTIVE:
        raise ValidationError("Officer memberships must be active.")
    now = timezone.now()
    membership = Membership(
        organization=organization,
        user=user,
        role=role,
        state=state,
        officer_title=officer_title if role == Membership.Role.OFFICER else "",
        starts_on=timezone.localdate(now) if role == Membership.Role.OFFICER else None,
        decision_by=actor if state == Membership.State.ACTIVE else None,
        decision_at=now if state == Membership.State.ACTIVE else None,
        role_changed_by=actor if role == Membership.Role.OFFICER else None,
        role_changed_at=now if role == Membership.Role.OFFICER else None,
    )
    membership.full_clean()
    membership.save()
    record(
        "membership.created",
        membership,
        actor=actor,
        organization=organization,
        changes={
            "user_id": user.pk,
            "display_name": user.display_name,
            "role": membership.role,
            "state": membership.state,
            "officer_title": membership.officer_title,
        },
    )
    _announce_membership(membership)
    return membership


@transaction.atomic
def import_membership(
    actor: User,
    organization: Organization,
    user: User,
    *,
    batch_id: uuid.UUID,
    joined_on: date | None = None,
    has_left: bool = False,
) -> tuple[Membership, bool]:
    """Record a club membership that another system kept. No one is told.

    A person who already has a membership in the club, in any state, keeps it as it is. So a file
    never brings back a member who left or was removed.

    Args:
        actor: Campus staff member who runs the import.
        organization: The club.
        user: The member.
        batch_id: The import, for the audit log.
        joined_on: The day they joined. Today when it is not known.
        has_left: True for a person who is no longer a member.

    Returns:
        The membership, and whether it was created.

    Raises:
        PermissionDenied: If the actor is not campus staff, or the member's account is closed.
        ValidationError: If the club is archived, or is not a club but a course space.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can import memberships.")
    lock_user_for_write(user, _CLOSED_ACCOUNT_REFUSAL)
    organization = Organization.objects.select_for_update().get(pk=organization.pk)
    if organization.kind != Organization.Kind.CLUB:
        raise ValidationError("The members of a course space come from the course.")
    existing = _membership_for_update(organization, user)
    if existing is not None:
        return existing, False
    if organization.status == Organization.Status.ARCHIVED:
        raise ValidationError("Archived organizations cannot accept members.")
    joined_at = timezone.now()
    if joined_on is not None:
        # Noon stays on the same day when the campus time zone is corrected later by less than 12
        # hours. A time in the future would say that the person joined in Engage after the import.
        noon = timezone.make_aware(datetime.combine(joined_on, time(12)))
        joined_at = min(noon, joined_at)
    membership = Membership.objects.create(
        organization=organization,
        user=user,
        state=Membership.State.LEFT if has_left else Membership.State.ACTIVE,
        origin=Membership.Origin.IMPORTED,
        decision_at=joined_at,
    )
    record(
        "membership.created",
        membership,
        actor=actor,
        organization=organization,
        changes={
            "user_id": user.pk,
            "role": membership.role,
            "state": membership.state,
            "source": "import",
            "batch_id": str(batch_id),
        },
    )
    return membership, True


@transaction.atomic
def admin_update_membership(
    actor: User,
    membership: Membership,
    *,
    role: str,
    state: str,
    officer_title: str = "",
) -> Membership:
    """Apply only transitions that have an explicit audited service path.

    Args:
        actor: Campus staff administrator.
        membership: Target Membership to update.
        role: Desired membership role.
        state: Desired membership state.
        officer_title: Optional officer title string.

    Returns:
        Updated Membership instance.

    Raises:
        PermissionDenied: If actor is not campus staff.
        ValidationError: If target state/role transition is invalid or unsupported.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can edit memberships.")
    # The member's User row comes before the club rows, the documented order. This takes it without
    # refusing: the grant paths below refuse a closed account from the locked row, and removals
    # still go through, so staff can take an inactive member out of a club.
    User.objects.select_for_update(no_key=True).get(pk=membership.user_id)
    locked = _lock_membership(membership)
    if role not in Membership.Role.values or state not in Membership.State.values:
        raise ValidationError("Unknown membership role or state.")
    if role == Membership.Role.OFFICER and state != Membership.State.ACTIVE:
        raise ValidationError("Officer memberships must be active.")

    if state == locked.state and role == locked.role:
        title = officer_title if role == Membership.Role.OFFICER else ""
        if title != locked.officer_title:
            if locked.position_id is not None:
                raise ValidationError(
                    "This officer holds a position, so the position sets the title. "
                    "Change the position instead."
                )
            old_title = locked.officer_title
            locked.officer_title = title
            locked.full_clean()
            locked.save(update_fields=("officer_title", "updated_at"))
            record(
                "membership.role_changed",
                locked,
                actor=actor,
                organization=locked.organization,
                changes={
                    "user_id": locked.user_id,
                    "display_name": locked.user.display_name,
                    "role": [locked.role, locked.role],
                    "officer_title": [old_title, title],
                },
            )
        return locked

    if locked.state == Membership.State.PENDING:
        if state == Membership.State.ACTIVE:
            locked = approve_membership(actor, locked)
        elif state == Membership.State.DECLINED and role == Membership.Role.MEMBER:
            return decline_membership(actor, locked)
        else:
            raise ValidationError("Pending memberships must be approved or declined.")
    elif locked.state == Membership.State.ACTIVE:
        if state == Membership.State.REMOVED and role in Membership.Role.values:
            return remove_member(actor, locked)
        if state != Membership.State.ACTIVE:
            raise ValidationError("Active memberships can only be removed.")
        if role == Membership.Role.OFFICER:
            locked = appoint_officer(actor, locked, title=officer_title)
        elif role == Membership.Role.MEMBER:
            locked = remove_officer_role(actor, locked)
        return locked
    elif locked.state == Membership.State.REMOVED:
        if state != Membership.State.ACTIVE:
            raise ValidationError("Removed memberships can only be restored.")
        locked = restore_membership(actor, locked)
        if role == Membership.Role.OFFICER:
            locked = appoint_officer(actor, locked, title=officer_title)
        return locked
    else:
        raise ValidationError("This membership state has no direct admin transition.")

    if role == Membership.Role.OFFICER:
        locked = appoint_officer(actor, locked, title=officer_title)
    return locked


def _grant_has_instructor_role(grant: LaunchGrant | object) -> bool:
    """Check whether a launch grant possesses instructor or elevated permissions.

    Args:
        grant: Launch grant to inspect.

    Returns:
        True if grant has elevated role, False otherwise.
    """
    return has_elevated_role(grant)


def _grant_is_valid(
    grant: LaunchGrant | object,
    actor: User | object,
    context: LTIContext | object,
    *,
    current_session_key: str | None,
) -> bool:
    """Verify validity of a launch grant for context mutation.

    Args:
        grant: Launch grant.
        actor: Acting user.
        context: Target context.
        current_session_key: Active session key.

    Returns:
        True if grant is valid and active, False otherwise.
    """
    return launch_grant_is_valid_for_context(
        grant,
        actor,
        context,
        current_session_key=current_session_key,
    )


def _require_association_authority(
    actor: User | object,
    context: LTIContext | object,
    grant: LaunchGrant | object | None,
    *,
    current_session_key: str | None,
) -> None:
    """Enforce instructor authorization for context association.

    Args:
        actor: Acting user.
        context: Target LTI context.
        grant: Launch grant or None.
        current_session_key: Active session key.

    Raises:
        PermissionDenied: If launch grant is missing, invalid, or lacks instructor role.
    """
    if (
        grant is None
        or not _grant_is_valid(
            grant,
            actor,
            context,
            current_session_key=current_session_key,
        )
        or not _grant_has_instructor_role(grant)
    ):
        raise PermissionDenied("A valid instructor launch grant is required.")


@transaction.atomic
def associate_organization(
    actor: User,
    context: LTIContext,
    organization: Organization,
    *,
    launch_grant: LaunchGrant | object | None = None,
    current_session_key: str | None = None,
    deep_link_session: object | None = None,
) -> ContextOrganization:
    """Associate an organization with an LTI course context for discovery.

    Args:
        actor: Acting user.
        context: Target LTIContext.
        organization: Target Organization to associate.
        launch_grant: Active launch grant.
        current_session_key: Current session key.
        deep_link_session: Active DeepLinkSession if associating via deep linking.

    Returns:
        ContextOrganization association record.

    Raises:
        PermissionDenied: If organization is not visible or actor lacks authority.
    """
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    if not organization_is_visible_to(actor, locked):
        raise PermissionDenied("Only currently visible organizations can be associated.")
    if deep_link_session is not None:
        if (
            getattr(deep_link_session, "user_id", None) != getattr(actor, "pk", None)
            or getattr(deep_link_session, "context_id", None) != getattr(context, "pk", None)
            or getattr(deep_link_session, "is_expired", True)
            or getattr(deep_link_session, "is_consumed", False)
        ):
            raise PermissionDenied("A valid unexpired deep linking session is required.")
    else:
        _require_association_authority(
            actor,
            context,
            launch_grant,
            current_session_key=current_session_key,
        )
    association, _ = ContextOrganization.objects.get_or_create(
        context=context,
        organization=locked,
        defaults={"created_by": actor if getattr(actor, "pk", None) else None},
    )
    return association


def recommended_organizations_for(user: User, *, limit: int = 6) -> list[dict[str, Any]]:
    """Return recommended campus organizations based on peers in shared courses and programs.

    Args:
        user: The requesting viewer user.
        limit: Maximum number of organizations to return (default 6).

    Returns:
        List of dictionaries with keys "organization", "peer_bucket", and "reason".
    """
    if limit <= 0:
        return []
    if not getattr(user, "is_authenticated", False) or not isinstance(user, User) or not user.pk:
        return []

    min_peers = getattr(settings, "ENGAGE_RECOMMENDATION_MIN_PEERS", 3)

    # Tracked courses viewer is actively enrolled in
    viewer_course_ids = Course.objects.filter(
        tracked=True,
        enrollments__external_user__user=user,
        enrollments__is_active=True,
    ).values("id")

    # Programs viewer is actively enrolled in (any tracked course in program)
    viewer_program_ids = Program.objects.filter(
        courses__tracked=True,
        courses__enrollments__external_user__user=user,
        courses__enrollments__is_active=True,
    ).values("id")

    # All tracked courses belonging to those shared programs
    program_course_ids = Course.objects.filter(
        tracked=True,
        programs__in=viewer_program_ids,
    ).values("id")

    # Active peer enrollments who share course signals
    course_peers = (
        Enrollment.objects.filter(
            course__in=viewer_course_ids,
            course__tracked=True,
            is_active=True,
            external_user__user__isnull=False,
            external_user__user__share_course_signals=True,
        )
        .exclude(external_user__user=user)
        .values("external_user__user")
    )

    all_peers = (
        Enrollment.objects.filter(
            Q(course__in=viewer_course_ids) | Q(course__in=program_course_ids),
            course__tracked=True,
            is_active=True,
            external_user__user__isnull=False,
            external_user__user__share_course_signals=True,
        )
        .exclude(external_user__user=user)
        .values("external_user__user")
    )

    # Active memberships of the viewer (excluded from candidates)
    viewer_active_org_ids = Membership.objects.filter(
        user=user,
        state=Membership.State.ACTIVE,
    ).values("organization_id")

    # Candidate organizations: active, listed clubs, non-closed, viewer not active member
    matching_memberships = (
        Membership.objects.filter(
            state=Membership.State.ACTIVE,
            user__in=all_peers,
            organization__status=Organization.Status.ACTIVE,
            organization__visibility=Organization.Visibility.LISTED,
            organization__kind=Organization.Kind.CLUB,
        )
        .exclude(organization__membership_policy=Organization.MembershipPolicy.CLOSED)
        .exclude(organization_id__in=viewer_active_org_ids)
    )

    org_scores = list(
        matching_memberships.values("organization_id", "organization__name")
        .annotate(peer_score=Count("user_id", distinct=True))
        .filter(peer_score__gte=min_peers)
        .order_by("-peer_score", "organization__name")[:limit]
    )

    if not org_scores:
        return []

    top_org_ids = [s["organization_id"] for s in org_scores]

    course_scores = dict(
        matching_memberships.filter(
            organization_id__in=top_org_ids,
            user__in=course_peers,
        )
        .values("organization_id")
        .annotate(course_peer_score=Count("user_id", distinct=True))
        .values_list("organization_id", "course_peer_score")
    )

    orgs_by_id = {org.id: org for org in Organization.objects.filter(id__in=top_org_ids)}

    results: list[dict[str, Any]] = []
    for score_info in org_scores:
        org_id = score_info["organization_id"]
        org = orgs_by_id.get(org_id)
        if not org:
            continue
        peer_score = score_info["peer_score"]
        course_score = course_scores.get(org_id, 0)
        if peer_score >= 10:
            peer_bucket = "10+"
        elif peer_score >= 5:
            peer_bucket = "5+"
        else:
            peer_bucket = "3+"
        reason = "course" if course_score >= min_peers else "program"
        results.append(
            {
                "organization": org,
                "peer_bucket": peer_bucket,
                "reason": reason,
            }
        )
    return results


# Follows ---------------------------------------------------------------------------------------

_FOLLOW_CLOSED_REFUSAL = "This account is closed. Erased or inactive users cannot follow clubs."


@transaction.atomic
def follow_organization(user: User, organization: Organization) -> Follow:
    """Follow a visible club without joining it, so the student gets its new-event notices.

    The User row is locked first, so an erasure cannot commit between the check and the insert.
    The unique constraint plus ``get_or_create`` make a repeat call a no-op.

    Args:
        user: The signed-in student.
        organization: The club to follow. Its visibility is checked again under the lock.

    Returns:
        The Follow row, new or existing.

    Raises:
        PermissionDenied: If the account is closed or the club is not visible to the student.
        ValidationError: If the organization is a course space, which has no follow.
    """
    lock_user_for_write(user, _FOLLOW_CLOSED_REFUSAL)
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    if not organization_is_visible_to(user, locked):
        raise PermissionDenied("You cannot follow this organization.")
    if locked.kind != Organization.Kind.CLUB:
        raise ValidationError("Only clubs can be followed.")
    follow, _ = Follow.objects.get_or_create(user=user, organization=locked)
    return follow


@transaction.atomic
def unfollow_organization(user: User, organization: Organization) -> None:
    """Stop following a club. Deleting a row that is not there is a no-op.

    Visibility is not checked, so a student can still stop following a club that has since
    become unlisted or archived.

    Args:
        user: The signed-in student.
        organization: The club to stop following.
    """
    Follow.objects.filter(user=user, organization=organization).delete()


# Announcements ---------------------------------------------------------------------------------

# Background job that delivers one announcement to its audience. Registered in apps.py.
ANNOUNCEMENT_FANOUT_JOB = "announcement.fanout"
# Posts a club or course space may make in any rolling 24 hours. Removed posts still count.
ANNOUNCEMENT_DAILY_LIMIT = 5
ANNOUNCEMENT_WINDOW = timedelta(hours=24)
ANNOUNCEMENT_EDIT_WINDOW = timedelta(hours=24)
# Newest announcements returned by one read. The compose sheet never shows more than this.
ANNOUNCEMENT_FEED_LIMIT = 50
_ANNOUNCEMENT_CLOSED_REFUSAL = (
    "This account is closed. Erased or inactive users cannot post or change updates."
)


def _announcement_inbox_title(organization: Organization, title: str) -> str:
    """Return the inbox and email heading for an announcement.

    Args:
        organization: The club or course space that posted it.
        title: The announcement title.

    Returns:
        Heading text, truncated to the inbox title length.
    """
    return f"New update from {organization.name}: {title}"[:255]


def _announcement_email_prefix(announcement: Announcement) -> str:
    """Return the dedupe-key prefix shared by an announcement's fan-out emails.

    Each recipient's key is this prefix followed by their primary key.

    Args:
        announcement: The announcement whose emails are meant.

    Returns:
        ``announcement:<pk>:``, with the trailing separator.
    """
    return f"announcement:{announcement.pk}:"


def _announcement_email_subject(organization: Organization, title: str) -> str:
    """Return the email subject of an announcement. The fan-out and edits both use it.

    Args:
        organization: The club or course space that posted it.
        title: The announcement title.

    Returns:
        ``<club name>: <title>`` with line breaks collapsed, within the subject length limit.
    """
    return single_line(f"{organization.name}: {title}")[:255]


def _discard_unsent_emails(announcement: Announcement) -> None:
    """Delete the announcement's emails that are queued or held, so a removed update is not sent.

    The rows are locked before they are deleted, so the worker cannot claim one in between. An
    email already running or sent cannot be recalled.

    Args:
        announcement: The removed announcement.
    """
    pending = list(
        OutboundEmail.objects.select_for_update()
        .filter(
            dedupe_key__startswith=_announcement_email_prefix(announcement),
            status__in=[OutboundEmail.Status.QUEUED, OutboundEmail.Status.HELD],
        )
        .values_list("pk", flat=True)
    )
    OutboundEmail.objects.filter(pk__in=pending).delete()


def _hold_unsent_emails(announcement: Announcement) -> None:
    """Hold the announcement's queued emails while it is hidden, so the worker does not send them.

    The rows are locked first, as in ``_discard_unsent_emails``. A held email is released when the
    update is restored, or deleted if it is removed.

    Args:
        announcement: The hidden announcement.
    """
    queued = list(
        OutboundEmail.objects.select_for_update()
        .filter(
            dedupe_key__startswith=_announcement_email_prefix(announcement),
            status=OutboundEmail.Status.QUEUED,
        )
        .values_list("pk", flat=True)
    )
    OutboundEmail.objects.filter(pk__in=queued).update(status=OutboundEmail.Status.HELD)


def _clean_announcement_text(title: str, body: str) -> tuple[str, str]:
    """Strip and check announcement text against the stored limits.

    Args:
        title: Proposed title.
        body: Proposed plain-text body.

    Returns:
        The stripped ``(title, body)`` pair.

    Raises:
        ValidationError: If the title or body is empty or too long.
    """
    # A line break in a title would end the email header that carries it.
    clean_title = single_line(title)
    clean_body = body.strip()
    if not clean_title:
        raise ValidationError("Add a title for the update.")
    if len(clean_title) > ANNOUNCEMENT_TITLE_MAX_LENGTH:
        raise ValidationError(
            f"Keep the title to {ANNOUNCEMENT_TITLE_MAX_LENGTH} characters or fewer."
        )
    if not clean_body:
        raise ValidationError("Write the text of the update.")
    if len(clean_body) > ANNOUNCEMENT_BODY_MAX_LENGTH:
        raise ValidationError(
            f"Keep the update to {ANNOUNCEMENT_BODY_MAX_LENGTH} characters or fewer."
        )
    return clean_title, clean_body


def _is_author(user: User | AnonymousUser | object, announcement: Announcement) -> bool:
    """Check whether a user wrote an announcement.

    Args:
        user: The requesting user.
        announcement: The announcement to check.

    Returns:
        True if the user is the author. An erased author is nobody.
    """
    return (
        getattr(user, "is_authenticated", False)
        and announcement.author_id is not None
        and getattr(user, "pk", None) == announcement.author_id
    )


def announcement_can_edit(
    user: User | AnonymousUser | object,
    announcement: Announcement,
    *,
    manages: bool | None = None,
) -> bool:
    """Decide whether a user may edit an announcement right now.

    Only the author may edit, within the edit window, while still able to manage the club.

    Args:
        user: The requesting user.
        announcement: The announcement, with its organization loaded.
        manages: Whether the user manages the organization, when already known. Passing it
            avoids one query per row when a feed is serialized.

    Returns:
        True if the edit is allowed.
    """
    if announcement.removed_at is not None or not _is_author(user, announcement):
        return False
    if announcement.hidden_pending_review_at is not None:
        return False
    if announcement.organization.status != Organization.Status.ACTIVE:
        return False
    if timezone.now() - announcement.published_at > ANNOUNCEMENT_EDIT_WINDOW:
        return False
    if manages is not None:
        return manages
    return can_manage_organization(user, announcement.organization)


def _may_moderate(
    user: User | AnonymousUser | object,
    announcement: Announcement,
    *,
    manages: bool | None = None,
) -> bool:
    """Check whether a user may remove an announcement, ignoring whether it is already removed.

    Args:
        user: The requesting user.
        announcement: The announcement, with its organization loaded.
        manages: Whether the user manages the organization, when already known.

    Returns:
        True for campus staff, the club's officers and the author.
    """
    if _is_author(user, announcement):
        return True
    if manages is not None:
        return manages
    return can_manage_organization(user, announcement.organization)


def announcement_can_remove(
    user: User | AnonymousUser | object,
    announcement: Announcement,
    *,
    manages: bool | None = None,
) -> bool:
    """Decide whether a user may remove an announcement that is still live.

    Args:
        user: The requesting user.
        announcement: The announcement, with its organization loaded.
        manages: Whether the user manages the organization, when already known.

    Returns:
        True if the announcement is live and the user may remove it.
    """
    return announcement.removed_at is None and _may_moderate(user, announcement, manages=manages)


def visible_announcements_for(
    user: User | AnonymousUser | object, organization: Organization
) -> QuerySet[Announcement]:
    """Return the announcements a user may read in one organization, newest first.

    Staff and officers see every live announcement, including ones hidden for review. An active
    member sees the all-members ones that are not hidden. Anyone else sees none. Removed
    announcements are never returned.

    Args:
        user: The requesting user.
        organization: The club or course space.

    Returns:
        Queryset, unsliced, with the author loaded.
    """
    live = Announcement.objects.filter(
        organization=organization, removed_at__isnull=True
    ).select_related("author", "organization")
    if can_manage_organization(user, organization):
        return live
    if not getattr(user, "is_authenticated", False) or not isinstance(user, User):
        return live.none()
    is_member = Membership.objects.filter(
        organization=organization, user=user, state=Membership.State.ACTIVE
    ).exists()
    if not is_member:
        return live.none()
    return live.filter(
        audience=Announcement.Audience.ALL_MEMBERS,
        hidden_pending_review_at__isnull=True,
    )


@transaction.atomic
def post_announcement(
    actor: User,
    organization: Organization,
    *,
    title: str,
    body: str,
    audience: str = Announcement.Audience.ALL_MEMBERS,
) -> Announcement:
    """Post an announcement and queue its delivery in the same transaction.

    The User row is locked first, then the Organization row. The rate limit count runs under that
    organization lock, so concurrent posts cannot exceed it. The job row commits with the post, so
    the worker never sees a delivery for an announcement that did not save.

    Args:
        actor: The officer, course staff member or campus staff posting the update.
        organization: The club or course space the update is for.
        title: Plain-text title.
        body: Plain-text body, at most ``ANNOUNCEMENT_BODY_MAX_LENGTH`` characters.
        audience: ``Announcement.Audience`` value.

    Returns:
        The saved Announcement.

    Raises:
        PermissionDenied: If the actor cannot manage the organization.
        ValidationError: If the text or audience is invalid, the organization is archived, or the
            organization already posted ``ANNOUNCEMENT_DAILY_LIMIT`` updates in the window.
    """
    lock_user_for_write(actor, _ANNOUNCEMENT_CLOSED_REFUSAL)
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    if not can_manage_organization(actor, locked):
        raise PermissionDenied("Only officers and campus staff can post updates.")
    if locked.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived clubs cannot post updates.")
    if audience not in Announcement.Audience.values:
        raise ValidationError("Choose who the update is for.")
    clean_title, clean_body = _clean_announcement_text(title, body)
    now = timezone.now()
    recent = Announcement.objects.filter(
        organization=locked, published_at__gt=now - ANNOUNCEMENT_WINDOW
    ).count()
    if recent >= ANNOUNCEMENT_DAILY_LIMIT:
        raise ValidationError(
            f"This club has posted {ANNOUNCEMENT_DAILY_LIMIT} updates in the last 24 hours. "
            "Try again tomorrow."
        )
    announcement = Announcement.objects.create(
        organization=locked,
        author=actor,
        title=clean_title,
        body=clean_body,
        audience=audience,
        published_at=now,
    )
    record(
        "announcement.posted",
        announcement,
        actor=actor,
        changes={"title": clean_title, "audience": audience},
    )
    enqueue(
        ANNOUNCEMENT_FANOUT_JOB,
        {"announcement_id": str(announcement.pk)},
        dedupe_key=f"announcement:{announcement.pk}",
    )
    return announcement


@transaction.atomic
def edit_announcement(
    actor: User,
    announcement: Announcement,
    *,
    title: str | None = None,
    body: str | None = None,
) -> Announcement:
    """Change an announcement's title or body, within 24 hours of posting, by its author.

    Inbox copies follow the edit. Emails already sent cannot be changed.

    Args:
        actor: The user editing. Must be the author and still able to manage the organization.
        announcement: The announcement to change.
        title: New title, or None to keep the current one.
        body: New body, or None to keep the current one.

    Returns:
        The updated Announcement.

    Raises:
        PermissionDenied: If the actor is not the author, or can no longer manage the club.
        ValidationError: If the announcement was removed, the window has closed, the club is
            archived, or the new text is invalid.
    """
    lock_user_for_write(actor, _ANNOUNCEMENT_CLOSED_REFUSAL)
    locked = (
        Announcement.objects.select_for_update(of=("self",))
        .select_related("organization")
        .get(pk=announcement.pk)
    )
    if not _is_author(actor, locked):
        raise PermissionDenied("Only the author can edit this update.")
    if not can_manage_organization(actor, locked.organization):
        raise PermissionDenied("Only officers and campus staff can edit updates.")
    if locked.removed_at is not None:
        raise ValidationError("This update was removed and cannot be edited.")
    if locked.hidden_pending_review_at is not None:
        raise ValidationError(
            "This update is hidden while staff review reports, so it cannot change."
        )
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived clubs cannot change updates.")
    if timezone.now() - locked.published_at > ANNOUNCEMENT_EDIT_WINDOW:
        raise ValidationError("Updates can only be edited within 24 hours of posting.")
    new_title, new_body = _clean_announcement_text(
        locked.title if title is None else title,
        locked.body if body is None else body,
    )
    locked.title = new_title
    locked.body = new_body
    locked.edited_at = timezone.now()
    locked.save(update_fields=["title", "body", "edited_at"])
    Notification.objects.filter(announcement=locked).update(
        title=_announcement_inbox_title(locked.organization, new_title),
        body=new_body,
    )
    # Emails not yet sent take the new text. An email already sent cannot be changed.
    OutboundEmail.objects.filter(
        dedupe_key__startswith=_announcement_email_prefix(locked),
        status=OutboundEmail.Status.QUEUED,
    ).update(
        subject=_announcement_email_subject(locked.organization, new_title),
        text=new_body,
    )
    record("announcement.edited", locked, actor=actor, changes={"title": new_title})
    return locked


@transaction.atomic
def remove_announcement(actor: User, announcement: Announcement) -> Announcement:
    """Hide an announcement from everyone and delete the inbox rows it produced.

    Removal is audited. Removing an announcement that is already removed returns it unchanged.

    Args:
        actor: Campus staff, an officer of the organization, or the author.
        announcement: The announcement to remove.

    Returns:
        The removed Announcement.

    Raises:
        PermissionDenied: If the actor may not remove it.
    """
    lock_user_for_write(actor, _ANNOUNCEMENT_CLOSED_REFUSAL)
    locked = (
        Announcement.objects.select_for_update(of=("self",))
        .select_related("organization")
        .get(pk=announcement.pk)
    )
    if not _may_moderate(actor, locked):
        raise PermissionDenied("You cannot remove this update.")
    if locked.removed_at is not None:
        return locked
    locked.removed_at = timezone.now()
    locked.removed_by = actor
    locked.save(update_fields=["removed_at", "removed_by"])
    Notification.objects.filter(announcement=locked).delete()
    _discard_unsent_emails(locked)
    discard_unsent_pushes(locked)
    record("announcement.removed", locked, actor=actor, changes={"title": locked.title})
    return locked


def _lock_announcement(announcement: Announcement) -> Announcement:
    """Lock an announcement row with its organization, and reload it.

    Args:
        announcement: The announcement to lock.

    Returns:
        The locked, freshly loaded announcement.
    """
    return (
        Announcement.objects.select_for_update(of=("self",))
        .select_related("organization")
        .get(pk=announcement.pk)
    )


@transaction.atomic
def hide_announcement_pending_review(
    announcement: Announcement, *, open_reports: int
) -> Announcement:
    """Hide an update from members and their inboxes until staff review its reports.

    The inbox rows it produced are kept but not listed, so a restore shows them again with their
    read state. Queued emails are held until the update is restored or removed. Emails already
    sent cannot be recalled. Campus staff and the club's officers still see the update, marked as
    hidden. Hiding an update that is already hidden or removed changes nothing.

    Args:
        announcement: The reported update.
        open_reports: Open reports that caused the hide, for the audit trail.

    Returns:
        The announcement, locked and current.
    """
    locked = _lock_announcement(announcement)
    if locked.removed_at is not None or locked.hidden_pending_review_at is not None:
        return locked
    locked.hidden_pending_review_at = timezone.now()
    locked.save(update_fields=["hidden_pending_review_at"])
    _hold_unsent_emails(locked)
    # The hide is the system's action. The reporter whose report triggered it is not the actor, so
    # the event takes no request id or client address from the request that filed the report.
    record(
        "announcement.hidden_pending_review",
        locked,
        changes={"open_reports": open_reports},
        request_id="",
        ip_address="",
    )
    return locked


@transaction.atomic
def restore_hidden_announcement(actor: User, announcement: Announcement) -> Announcement:
    """Show a hidden update again after staff dismiss its reports.

    Members keep the inbox rows and emails the update produced before the hide, so a restore does
    not deliver it again. Emails held at the hide are released. An update hidden before its first
    delivery ran has neither yet, so its delivery is queued once here.

    Args:
        actor: The campus staff member who dismissed the reports.
        announcement: The hidden update.

    Returns:
        The announcement, locked and current.
    """
    locked = _lock_announcement(announcement)
    if locked.removed_at is not None or locked.hidden_pending_review_at is None:
        return locked
    locked.hidden_pending_review_at = None
    locked.save(update_fields=["hidden_pending_review_at"])
    record("announcement.restored", locked, actor=actor, changes={"title": locked.title})
    prefix = _announcement_email_prefix(locked)
    OutboundEmail.objects.filter(
        dedupe_key__startswith=prefix, status=OutboundEmail.Status.HELD
    ).update(status=OutboundEmail.Status.QUEUED)
    delivered = (
        Notification.objects.filter(announcement=locked).exists()
        or OutboundEmail.objects.filter(dedupe_key__startswith=prefix).exists()
    )
    if not delivered:
        enqueue(
            ANNOUNCEMENT_FANOUT_JOB,
            {"announcement_id": str(locked.pk)},
            dedupe_key=f"announcement:{locked.pk}:restore:{uuid.uuid4().hex}",
        )
    return locked


def _announcement_recipients(announcement: Announcement) -> QuerySet[User]:
    """Return the users who should hear about an announcement right now.

    Active members of the organization, or only its officers for the officers audience. Erased or
    inactive accounts and the author are left out.

    Args:
        announcement: The announcement, with its organization id set.

    Returns:
        Queryset of recipients, read at the time it is evaluated.
    """
    memberships = Membership.objects.filter(
        organization_id=announcement.organization_id,
        state=Membership.State.ACTIVE,
    )
    if announcement.audience == Announcement.Audience.OFFICERS:
        memberships = memberships.filter(role=Membership.Role.OFFICER)
    recipients = User.objects.filter(
        is_active=True,
        deleted_at__isnull=True,
        pk__in=memberships.values("user_id"),
    )
    if announcement.author_id is not None:
        recipients = recipients.exclude(pk=announcement.author_id)
    return recipients


def deliver_announcement_fanout(payload: dict[str, Any]) -> None:
    """Background handler: write inbox rows and emails for one announcement.

    The Announcement row is locked for the whole delivery. A removal waits for the lock, then
    deletes the rows this job committed, so a removed announcement never keeps an inbox item. A
    delivery that starts after removal finds nothing to send.

    Args:
        payload: ``announcement_id`` string written by ``post_announcement``.
    """
    raw_id = payload.get("announcement_id")
    if not isinstance(raw_id, str):
        return
    with transaction.atomic():
        announcement = (
            Announcement.objects.select_for_update(of=("self",))
            .select_related("organization")
            .filter(pk=raw_id)
            .first()
        )
        if announcement is None or announcement.removed_at is not None:
            return
        # A hidden update waits. Restoring it queues a new delivery.
        if announcement.hidden_pending_review_at is not None:
            return
        organization = announcement.organization
        if organization.status != Organization.Status.ACTIVE:
            return
        # A re-run after a hung job skips members who already have the inbox row. Emails are
        # deduplicated per recipient by the key below.
        recipients = _announcement_recipients(announcement).exclude(
            pk__in=Notification.objects.filter(announcement=announcement).values("user_id")
        )
        notify_queryset(
            recipients,
            NotificationKind.ANNOUNCEMENT,
            title=_announcement_inbox_title(organization, announcement.title),
            body=announcement.body,
            url=f"/clubs/{organization.slug}",
            organization=organization,
            announcement=announcement,
            email_subject=_announcement_email_subject(organization, announcement.title),
            email_body=announcement.body,
            email_dedupe_prefix=_announcement_email_prefix(announcement),
        )


# Club registration: applications, founder confirmation and staff review.

_APPLICATION_CLOSED_REFUSAL = "Only campus staff can start a club application right now."
_APPLICATION_EDIT_REFUSAL = "This application can no longer be edited. Ask staff what to change."
_APPLICATION_ACCESS_REFUSAL = "Only campus staff can start a club application here."
_REVIEW_DECISIONS = frozenset({"approve", "request_changes", "decline"})
# Statuses in which the submitter may still change the draft and founders may still confirm.
_EDITABLE_APPLICATION_STATUSES = frozenset(
    {OrganizationApplication.Status.DRAFT, OrganizationApplication.Status.CHANGES_REQUESTED}
)
_RENEWAL_LIVE_STATUSES = (OrganizationRenewal.Status.SUBMITTED, OrganizationRenewal.Status.APPROVED)


def _lock_live_users(users: Iterable[User]) -> list[User]:
    """Lock the rows of some accounts in primary-key order and return the ones still open.

    Club registration writes lock User rows before any application or organization row, the
    documented order. Taking them sorted by key means two requests that lock the same people
    cannot deadlock. A closed account is left out instead of failing the whole write.

    Args:
        users: The accounts to lock.

    Returns:
        The locked accounts that are still active and not erased.
    """
    live: list[User] = []
    for pk in sorted({user.pk for user in users}):
        locked = User.objects.select_for_update(no_key=True).get(pk=pk)
        if locked.is_active and locked.deleted_at is None:
            live.append(locked)
    return live


def can_start_club_application(user: User | AnonymousUser | object) -> bool:
    """Report whether a user may start a club application under the campus setting.

    Args:
        user: The user to check.

    Returns:
        True when applications are open to everyone, or the user is campus staff.
    """
    return settings.ENGAGE_CLUB_APPLICATIONS == "open" or _is_staff(user)


def _application_is_open_to_apply(actor: User) -> None:
    """Refuse an application write when the campus only lets staff apply.

    Args:
        actor: The user writing the application.

    Raises:
        PermissionDenied: If the setting is staff_only and the actor is not campus staff.
    """
    if settings.ENGAGE_CLUB_APPLICATIONS == "staff_only" and not _is_staff(actor):
        raise PermissionDenied(_APPLICATION_ACCESS_REFUSAL)


def _lock_application(application: OrganizationApplication) -> OrganizationApplication:
    """Select an application row for update, after the user locks.

    Args:
        application: The application to lock.

    Returns:
        The locked application as it is now.
    """
    return OrganizationApplication.objects.select_for_update().get(pk=application.pk)


def _require_submitter(actor: User, application: OrganizationApplication) -> None:
    """Allow only the person who submitted a draft to change it.

    Args:
        actor: The user making the change.
        application: The locked application.

    Raises:
        PermissionDenied: If the actor is not the submitter.
    """
    if application.submitted_by_id != actor.pk:
        raise PermissionDenied("Only the person who started this application can change it.")


def _confirmed_live_founder_count(application: OrganizationApplication) -> int:
    """Count the confirmed founders whose accounts are still open.

    Args:
        application: The application whose founders are counted.

    Returns:
        The number of confirmed founders on live accounts, the submitter included.
    """
    return ApplicationFounder.objects.filter(
        application=application,
        confirmed_at__isnull=False,
        user__is_active=True,
        user__deleted_at__isnull=True,
    ).count()


_DUPLICATE_NAME_REFUSAL = (
    "A club or application with this name or web address already exists. Choose another."
)


def _duplicate_name_message(name: str, slug: str, *, exclude_pk: uuid.UUID | None) -> str | None:
    """Explain why a name or web address is taken, or return None when both are free.

    The comparison ignores case. It checks every club, whatever its status, and every open
    application, so two clubs never share a name or a web address.

    Args:
        name: The proposed club name.
        slug: The proposed web address.
        exclude_pk: An application or club to ignore, the one being edited.

    Returns:
        A plain-language refusal, or None.
    """
    clubs = Organization.objects.all()
    open_applications = OrganizationApplication.objects.filter(
        status__in=OrganizationApplication.OPEN_STATUSES
    )
    if exclude_pk is not None:
        clubs = clubs.exclude(pk=exclude_pk)
        open_applications = open_applications.exclude(pk=exclude_pk)
    taken = (
        clubs.filter(Q(name__iexact=name) | Q(slug__iexact=slug)).exists()
        or open_applications.filter(
            Q(proposed_name__iexact=name) | Q(proposed_slug__iexact=slug)
        ).exists()
    )
    if taken:
        return _DUPLICATE_NAME_REFUSAL
    return None


def _require_unique_name(name: str, slug: str, *, exclude_pk: uuid.UUID | None) -> None:
    """Refuse a name or web address that another club or open application already uses.

    Args:
        name: The proposed club name.
        slug: The proposed web address.
        exclude_pk: An application or club to ignore, the one being edited.

    Raises:
        ValidationError: If the name or web address is taken.
    """
    message = _duplicate_name_message(name, slug, exclude_pk=exclude_pk)
    if message is not None:
        raise ValidationError(message)


def _save_application(application: OrganizationApplication) -> None:
    """Save an application, turning a clash with another open application into a refusal.

    The database constraint is the final check. Two requests that both pass the name check before
    either saves cannot both save the same name or web address; the second one is refused here.

    Args:
        application: The application to save.

    Raises:
        ValidationError: If another open application already uses the name or web address.
    """
    try:
        with transaction.atomic():
            application.save()
    except IntegrityError as exc:
        raise ValidationError(_DUPLICATE_NAME_REFUSAL) from exc


def _clean_application_text(value: str, limit: int) -> str:
    """Trim a text field and refuse it when it is longer than its limit.

    Args:
        value: The submitted text.
        limit: The longest allowed length in characters.

    Returns:
        The trimmed text.

    Raises:
        ValidationError: If the text is longer than the limit.
    """
    cleaned = value.strip()
    if len(cleaned) > limit:
        raise ValidationError(f"Keep this under {limit} characters.")
    return cleaned


def _apply_application_fields(
    application: OrganizationApplication,
    *,
    name: str | None,
    slug: str | None,
    purpose: str | None,
    category: str | None,
    advisor_name: str | None,
    advisor_email: str | None,
) -> None:
    """Copy the given fields onto an application, trimming text and checking each field.

    Args:
        application: The application to change in place. The caller saves it.
        name: New proposed name, or None to keep it.
        slug: New proposed web address, or None to keep it.
        purpose: New purpose, or None to keep it.
        category: New category, or None to keep it.
        advisor_name: New advisor name, or None to keep it.
        advisor_email: New advisor email, or None to keep it.

    Raises:
        ValidationError: If a required field is empty or a field is out of range.
    """
    if name is not None:
        cleaned_name = _clean_application_text(name, 255)
        if not cleaned_name:
            raise ValidationError({"proposed_name": "Give the club a name."})
        application.proposed_name = cleaned_name
    if slug is not None:
        application.proposed_slug = slug.strip().lower()
    if purpose is not None:
        application.purpose = _clean_application_text(purpose, CLUB_APPLICATION_PURPOSE_MAX_LENGTH)
    if category is not None:
        application.category = category
    if advisor_name is not None:
        application.advisor_name = _clean_application_text(
            advisor_name, CLUB_APPLICATION_ADVISOR_MAX_LENGTH
        )
    if advisor_email is not None:
        application.advisor_email = advisor_email.strip()
    # Constraints are checked by _require_unique_name and by the database, so the refusal keeps
    # its plain-language message rather than the generic constraint message.
    application.full_clean(
        exclude=["status", "submitted_by", "reviewer", "created_organization"],
        validate_constraints=False,
    )


def application_is_visible_to(
    user: User | AnonymousUser | object, application: OrganizationApplication
) -> bool:
    """Check whether a user may read an application.

    Staff read every application. Anyone else reads their own application and the ones they are
    a founder of. Other people cannot see a draft.

    Args:
        user: The requesting user.
        application: The application to check.

    Returns:
        True if the user may read the application.
    """
    if _is_staff(user):
        return True
    if not isinstance(user, User):
        return False
    if application.submitted_by_id == user.pk:
        return True
    return ApplicationFounder.objects.filter(application=application, user=user).exists()


def visible_applications_for(
    user: User | AnonymousUser | object,
) -> QuerySet[OrganizationApplication]:
    """Return the applications a user may read.

    Args:
        user: The requesting user.

    Returns:
        Every application for staff, otherwise the user's own and those they are a founder of.
    """
    if _is_staff(user) and isinstance(user, User):
        return OrganizationApplication.objects.all()
    if not isinstance(user, User):
        return OrganizationApplication.objects.none()
    founder_of = ApplicationFounder.objects.filter(user=user).values("application")
    return OrganizationApplication.objects.filter(Q(submitted_by=user) | Q(pk__in=founder_of))


@transaction.atomic
def create_club_application(
    actor: User,
    *,
    name: str,
    slug: str,
    purpose: str = "",
    category: str = Organization.Category.ACADEMIC,
    advisor_name: str = "",
    advisor_email: str = "",
) -> OrganizationApplication:
    """Start a club application as a draft, with the submitter as its first confirmed founder.

    Args:
        actor: The active user starting the application.
        name: The proposed club name.
        slug: The proposed web address.
        purpose: What the club is for. It may be blank until submission.
        category: The club's category.
        advisor_name: The staff or faculty advisor's name, if any.
        advisor_email: The advisor's email, if any.

    Returns:
        The new draft application.

    Raises:
        PermissionDenied: If the actor's account is closed, or only staff may apply and the
            actor is not staff.
        ValidationError: If a field is invalid or the name or web address is taken.
    """
    _application_is_open_to_apply(actor)
    lock_user_for_write(actor, _CLOSED_ACCOUNT_REFUSAL)
    application = OrganizationApplication(submitted_by=actor)
    _apply_application_fields(
        application,
        name=name,
        slug=slug,
        purpose=purpose,
        category=category,
        advisor_name=advisor_name,
        advisor_email=advisor_email,
    )
    _require_unique_name(application.proposed_name, application.proposed_slug, exclude_pk=None)
    _save_application(application)
    ApplicationFounder.objects.create(
        application=application, user=actor, confirmed_at=timezone.now()
    )
    record(
        "club_application.created",
        application,
        actor=actor,
        changes={"proposed_name": application.proposed_name},
    )
    return application


@transaction.atomic
def update_club_application(
    actor: User,
    application: OrganizationApplication,
    *,
    name: str | None = None,
    slug: str | None = None,
    purpose: str | None = None,
    category: str | None = None,
    advisor_name: str | None = None,
    advisor_email: str | None = None,
) -> OrganizationApplication:
    """Change a draft, or an application that staff sent back, as its submitter.

    Args:
        actor: The submitter.
        application: The application to change.
        name: New proposed name, or None to keep it.
        slug: New proposed web address, or None to keep it.
        purpose: New purpose, or None to keep it.
        category: New category, or None to keep it.
        advisor_name: New advisor name, or None to keep it.
        advisor_email: New advisor email, or None to keep it.

    Returns:
        The updated application.

    Raises:
        PermissionDenied: If the actor is not the submitter or the account is closed.
        ValidationError: If the application cannot be edited, a field is invalid, or the name
            or web address is taken.
    """
    _application_is_open_to_apply(actor)
    lock_user_for_write(actor, _CLOSED_ACCOUNT_REFUSAL)
    locked = _lock_application(application)
    _require_submitter(actor, locked)
    if locked.status not in _EDITABLE_APPLICATION_STATUSES:
        raise ValidationError(_APPLICATION_EDIT_REFUSAL)
    _apply_application_fields(
        locked,
        name=name,
        slug=slug,
        purpose=purpose,
        category=category,
        advisor_name=advisor_name,
        advisor_email=advisor_email,
    )
    _require_unique_name(locked.proposed_name, locked.proposed_slug, exclude_pk=locked.pk)
    _save_application(locked)
    record(
        "club_application.updated",
        locked,
        actor=actor,
        changes={"status": locked.status},
    )
    return locked


def _founder_notice_name(name: str) -> str:
    """Return the club name as it may appear in a founder notice's subject.

    The subject is the only place a user-written name reaches an email header, so it is made one
    line and cut to 80 characters.

    Args:
        name: The proposed club name.

    Returns:
        The name on one line, at most 80 characters long.
    """
    return single_line(name)[:80]


@transaction.atomic
def add_application_founder(
    actor: User, application: OrganizationApplication, *, email: str
) -> ApplicationFounder:
    """Add an existing account as a founder of a draft, and ask that person to confirm.

    Accounts are found by an exact email match, because the app has no people search. Adding a
    founder notifies them. They confirm on their own account.

    Args:
        actor: The submitter.
        application: The draft to add the founder to.
        email: The founder's email address, matched without regard to case.

    Returns:
        The new unconfirmed founder row.

    Raises:
        PermissionDenied: If the actor is not the submitter.
        ValidationError: If no open account uses the email, the person is already a founder, or
            the application is no longer open for founders.
    """
    _application_is_open_to_apply(actor)
    candidate = (
        User.objects.filter(email__iexact=email.strip())
        .filter(is_active=True, deleted_at__isnull=True)
        .first()
    )
    if candidate is None:
        raise ValidationError(
            "No account uses that email. Ask the person to sign in once, then add them again."
        )
    live = _lock_live_users([actor, candidate])
    if actor.pk not in {user.pk for user in live}:
        raise PermissionDenied(_CLOSED_ACCOUNT_REFUSAL)
    if candidate.pk == actor.pk:
        raise ValidationError("You are already a founder of this application.")
    locked = _lock_application(application)
    _require_submitter(actor, locked)
    if locked.status not in _EDITABLE_APPLICATION_STATUSES:
        raise ValidationError(
            "Founders can only be added to a draft or an application with requested changes."
        )
    if ApplicationFounder.objects.filter(application=locked, user=candidate).exists():
        raise ValidationError("That person is already a founder of this application.")
    founder = ApplicationFounder.objects.create(application=locked, user=candidate)
    record(
        "club_application.founder_added",
        locked,
        actor=actor,
        changes={"user_id": candidate.pk, "display_name": candidate.display_name},
    )
    # The text leaves out who added them. It is stored for someone else, so erasing the submitter
    # would not remove it, and the application page lists the founders by name as they are now.
    text = (
        f"You were named a founder of {locked.proposed_name}. "
        "Open the application in Engage to see its founders and confirm."
    )
    subject = f"Confirm you're a founder of {_founder_notice_name(locked.proposed_name)}"
    notify(
        candidate,
        NotificationKind.CLUB_APPLICATION,
        title=subject,
        body=text,
        url=f"/club-applications/{locked.pk}",
        email_subject=subject,
        email_body=text,
    )
    return founder


@transaction.atomic
def confirm_application_founder(
    actor: User, application: OrganizationApplication
) -> ApplicationFounder:
    """Confirm that the actor is a founder of an application before it is submitted.

    Confirming twice changes nothing.

    Args:
        actor: The founder confirming.
        application: The application they are a founder of.

    Returns:
        The founder row, now confirmed.

    Raises:
        PermissionDenied: If the actor is not a founder or the account is closed.
        ValidationError: If the application is no longer open for confirmation.
    """
    lock_user_for_write(actor, _CLOSED_ACCOUNT_REFUSAL)
    locked = _lock_application(application)
    founder = (
        ApplicationFounder.objects.select_for_update()
        .filter(application=locked, user=actor)
        .first()
    )
    if founder is None:
        raise PermissionDenied("Only a founder of this application can confirm it.")
    if founder.confirmed_at is not None:
        return founder
    if locked.status not in _EDITABLE_APPLICATION_STATUSES:
        raise ValidationError("This application is no longer open for founder confirmation.")
    founder.confirmed_at = timezone.now()
    founder.save(update_fields=["confirmed_at"])
    record(
        "club_application.founder_confirmed",
        locked,
        actor=actor,
        changes={"user_id": actor.pk, "display_name": actor.display_name},
    )
    return founder


def join_club_applications(user: User, joined: User) -> None:
    """Give the club applications of a launch-only account to the account it is joined to.

    A person who is a founder with both accounts counts once. The caller holds both User rows, as
    everyone does who writes a founder.

    Args:
        user: The account that stays.
        joined: The account that goes.
    """
    OrganizationApplication.objects.filter(submitted_by=joined).update(submitted_by=user)
    theirs = ApplicationFounder.objects.filter(user=joined)
    for twice in theirs.filter(application__founders__user=user):
        if twice.confirmed_at is not None:
            ApplicationFounder.objects.filter(
                application=twice.application_id, user=user, confirmed_at=None
            ).update(confirmed_at=twice.confirmed_at)
        twice.delete()
    theirs.update(user=user)


@transaction.atomic
def submit_club_application(
    actor: User, application: OrganizationApplication
) -> OrganizationApplication:
    """Send a draft, or an application with requested changes, to staff for review.

    Submission needs a purpose and at least the configured number of confirmed founders,
    including the submitter. The name and web address must still be free.

    Args:
        actor: The submitter.
        application: The application to submit.

    Returns:
        The submitted application.

    Raises:
        PermissionDenied: If the actor is not the submitter, the account is closed, or only staff
            may apply and the actor is not staff.
        ValidationError: If the application is not open for submission, has no purpose, has too
            few confirmed founders, or its name or web address is now taken.
    """
    _application_is_open_to_apply(actor)
    lock_user_for_write(actor, _CLOSED_ACCOUNT_REFUSAL)
    locked = _lock_application(application)
    _require_submitter(actor, locked)
    if locked.status not in _EDITABLE_APPLICATION_STATUSES:
        raise ValidationError("Only a draft or an application with requested changes can be sent.")
    if not locked.purpose.strip():
        raise ValidationError({"purpose": "Describe what the club does before you send it."})
    minimum = settings.ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS
    confirmed = _confirmed_live_founder_count(locked)
    if confirmed < minimum:
        raise ValidationError(
            f"A club needs at least {minimum} confirmed founders, including you. "
            f"{confirmed} confirmed so far."
        )
    _require_unique_name(locked.proposed_name, locked.proposed_slug, exclude_pk=locked.pk)
    previous = locked.status
    locked.status = OrganizationApplication.Status.SUBMITTED
    locked.submitted_at = timezone.now()
    locked.review_comment = ""
    locked.save()
    record(
        "club_application.submitted",
        locked,
        actor=actor,
        changes={"status": [previous, locked.status], "founders_confirmed": confirmed},
    )
    return locked


def _notify_application_decision(
    application: OrganizationApplication,
    *,
    title: str,
    text: str,
    url: str,
    founders: Iterable[User] = (),
    organization: Organization | None = None,
) -> None:
    """Tell the submitter, and any founders named, about a decision on an application.

    Args:
        application: The decided application.
        title: Inbox title.
        text: Inbox and email body.
        url: In-app path to open.
        founders: Other people to tell, such as the founders of an approved club.
        organization: The new club, for an approval.
    """
    recipients: list[User] = list(founders)
    if application.submitted_by is not None:
        recipients.insert(0, application.submitted_by)
    notify_many(
        recipients,
        NotificationKind.CLUB_APPLICATION,
        title=title,
        body=text,
        url=url,
        organization=organization,
        email_subject=title,
        email_body=text,
    )


def _approve_application(actor: User, locked: OrganizationApplication) -> OrganizationApplication:
    """Create the club for a locked, submitted application and seat its people.

    The caller holds the user locks of the submitter and the confirmed founders, then the
    application lock. The submitter becomes an officer for the current term. Each other confirmed
    founder becomes a member.

    Args:
        actor: The staff reviewer.
        locked: The application, locked and submitted.

    Returns:
        The approved application, linked to the new club.

    Raises:
        ValidationError: If the submitter has closed their account, fewer confirmed founders remain
            than the minimum, or the name or web address is now taken by a club.
    """
    submitter = locked.submitted_by
    if submitter is None or not (submitter.is_active and submitter.deleted_at is None):
        raise ValidationError(
            "The person who sent this application has closed their account. Decline it instead."
        )
    # A founder may have erased their account since submission. Their confirmation no longer
    # counts, and the user locks taken by the caller make this count final.
    minimum = settings.ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS
    confirmed = _confirmed_live_founder_count(locked)
    if confirmed < minimum:
        raise ValidationError(
            f"Only {confirmed} confirmed founders are left, and a club needs at least {minimum}. "
            "Request changes so the applicant can add founders, or decline it."
        )
    if Organization.objects.filter(
        Q(name__iexact=locked.proposed_name) | Q(slug__iexact=locked.proposed_slug)
    ).exists():
        raise ValidationError(
            "A club with this name or web address already exists. "
            "Ask the applicant to request changes with a new name."
        )
    organization = create_organization(
        actor,
        slug=locked.proposed_slug,
        name=locked.proposed_name,
        description=locked.purpose,
        category=locked.category or Organization.Category.ACADEMIC,
    )
    officer_membership = create_membership_for_staff(
        actor, organization, submitter, state=Membership.State.ACTIVE
    )
    appoint_officer(actor, officer_membership, term=current_term())
    founders = _lock_live_users(
        founder.user
        for founder in locked.founders.select_related("user")
        if founder.confirmed_at is not None and founder.user_id != submitter.pk
    )
    for founder_user in founders:
        create_membership_for_staff(
            actor, organization, founder_user, state=Membership.State.ACTIVE
        )
    locked.status = OrganizationApplication.Status.APPROVED
    locked.created_organization = organization
    locked.reviewer = actor
    locked.reviewed_at = timezone.now()
    locked.review_comment = ""
    locked.save()
    record(
        "club_application.approved",
        locked,
        actor=actor,
        organization=organization,
        changes={
            "status": [OrganizationApplication.Status.SUBMITTED, locked.status],
            "slug": organization.slug,
        },
    )
    _notify_application_decision(
        locked,
        title=f"{organization.name} is approved",
        text=f"{organization.name} is now a club on Engage. You are its first officer.",
        url=f"/clubs/{organization.slug}",
        founders=founders,
        organization=organization,
    )
    return locked


@transaction.atomic
def review_club_application(
    actor: User,
    application: OrganizationApplication,
    *,
    decision: str,
    comment: str = "",
) -> OrganizationApplication:
    """Approve, send back for changes, or decline a submitted application. Staff only.

    Approval creates the club. Changes and declines need a comment that says what to fix or why.
    Lock order: the submitter and confirmed founders (sorted), then the application, then the
    club that approval creates.

    Args:
        actor: The reviewing staff user.
        application: The submitted application.
        decision: One of ``approve``, ``request_changes`` or ``decline``.
        comment: What the club must change, or why it was declined.

    Returns:
        The decided application.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the decision is unknown, a comment is missing, the application is not
            awaiting review, or approval would clash with an existing club.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can review club applications.")
    if decision not in _REVIEW_DECISIONS:
        raise ValidationError("Choose approve, request changes or decline.")
    note = _clean_application_text(comment, CLUB_REVIEW_COMMENT_MAX_LENGTH)
    if decision != "approve" and not note:
        raise ValidationError(
            {"comment": "Say what the club needs to change, or why it was declined."}
        )
    preview = OrganizationApplication.objects.filter(pk=application.pk).first()
    if preview is None:
        raise ValidationError("This application no longer exists.")
    people = ([preview.submitted_by] if preview.submitted_by is not None else []) + [
        founder.user
        for founder in preview.founders.select_related("user")
        if founder.confirmed_at is not None
    ]
    if decision == "approve":
        _lock_live_users(people)
    locked = _lock_application(application)
    if locked.status != OrganizationApplication.Status.SUBMITTED:
        raise ValidationError("Only a submitted application can be reviewed.")
    if decision == "approve":
        return _approve_application(actor, locked)
    previous = locked.status
    locked.status = (
        OrganizationApplication.Status.CHANGES_REQUESTED
        if decision == "request_changes"
        else OrganizationApplication.Status.DECLINED
    )
    locked.reviewer = actor
    locked.reviewed_at = timezone.now()
    locked.review_comment = note
    locked.save()
    record(
        "club_application.reviewed",
        locked,
        actor=actor,
        changes={"status": [previous, locked.status]},
    )
    if decision == "request_changes":
        title = f"Changes requested for {locked.proposed_name}"
        text = f"Staff asked for changes before {locked.proposed_name} can be approved. {note}"
    else:
        title = f"{locked.proposed_name} was not approved"
        text = f"Staff declined {locked.proposed_name}. {note}"
    _notify_application_decision(
        locked, title=title, text=text, url=f"/club-applications/{locked.pk}"
    )
    return locked


# Club registration: annual renewal, the renewal window and lapsed clubs.

_RENEWAL_REVIEW_DECISIONS = frozenset({"approve", "decline"})
_RENEWAL_ALREADY_FILED = "This club has already renewed for {term}. Staff will confirm it soon."


@dataclass(frozen=True)
class RenewalStatus:
    """A club's renewal position for the current term.

    Attributes:
        term: The current term, or None between terms.
        window_open: True once the renewal window for the term has opened.
        grace_ends_on: The last day a renewal keeps the club active, or None before the window.
        renewal: The club's renewal row for the term, if one exists.
    """

    term: Term | None
    window_open: bool
    grace_ends_on: date | None
    renewal: OrganizationRenewal | None


def _long_date(day: date) -> str:
    """Format a day for a notice, such as 30 January 2027.

    Args:
        day: The day to format.

    Returns:
        The day spelled out in plain English.
    """
    return f"{day.day} {day.strftime('%B %Y')}"


def renewal_grace_ends_on(term: Term) -> date | None:
    """Return the last day a club may renew for a term and stay active.

    The grace period runs from the later of the term's first day and the day the window opened,
    so a club is never judged before it was told. The last day counts. The club lapses the day
    after.

    Args:
        term: The term to measure.

    Returns:
        The last day of the grace period, or None while the window has not opened.
    """
    if term.renewal_opened_at is None:
        return None
    opened_on = timezone.localtime(term.renewal_opened_at).date()
    return max(term.starts_on, opened_on) + timedelta(days=settings.ENGAGE_CLUB_RENEWAL_GRACE_DAYS)


def _clubs_owing_renewal(term: Term) -> QuerySet[Organization]:
    """Return the clubs that owe a renewal for a term, whatever their status.

    A club created on or after the term's first day counts as registered for that term when it
    was created, so it is not asked to renew it. A later renewal supersedes the earlier terms: a
    club with a submitted or approved renewal for this term or any later one does not owe it.

    Args:
        term: The term being renewed.

    Returns:
        Clubs, not course spaces, that existed before the term and have no live renewal for it
        or a later term.
    """
    covered = OrganizationRenewal.objects.filter(
        status__in=_RENEWAL_LIVE_STATUSES, term__starts_on__gte=term.starts_on
    ).values("organization")
    return Organization.objects.filter(
        kind=Organization.Kind.CLUB,
        created_at__date__lt=term.starts_on,
    ).exclude(pk__in=covered)


def _clubs_due_for_renewal(term: Term) -> QuerySet[Organization]:
    """Return the active clubs that must renew for a term.

    Args:
        term: The term being renewed.

    Returns:
        Active clubs that owe a renewal for the term. See ``_clubs_owing_renewal``.
    """
    return _clubs_owing_renewal(term).filter(status=Organization.Status.ACTIVE)


def _newest_owed_lapsed_term(organization: Organization, *, day: date) -> Term | None:
    """Return the newest term whose grace period has ended on a day and that a club still owes.

    Args:
        organization: The club to check.
        day: The campus-local day the grace periods are measured against.

    Returns:
        The newest such term, or None when the club owes no lapsed term.
    """
    for term in Term.objects.filter(renewal_opened_at__isnull=False).order_by("-starts_on"):
        ends_on = renewal_grace_ends_on(term)
        if ends_on is None or day <= ends_on:
            continue
        if _clubs_owing_renewal(term).filter(pk=organization.pk).exists():
            return term
    return None


def open_renewal_window_if_due(*, today: date | None = None) -> Term | None:
    """Open the renewal window for the current term, once, and tell each club's officers.

    Campus staff get one notice that names the clubs with nobody to tell. Otherwise such a club
    would become inactive without anyone knowing.

    The term row is locked and its marker is set in the same transaction, so a repeated run, or a
    second worker, does nothing. A term that is already open is skipped.

    Args:
        today: The campus-local day to check. Defaults to today.

    Returns:
        The term whose window opened in this call, or None when there was nothing to open.
    """
    term = current_term(today=today)
    if term is None:
        return None
    with transaction.atomic():
        locked = (
            Term.objects.select_for_update(skip_locked=True)
            .filter(pk=term.pk, renewal_opened_at__isnull=True)
            .first()
        )
        if locked is None:
            return None
        locked.renewal_opened_at = timezone.now()
        locked.save(update_fields=["renewal_opened_at"])
        deadline = renewal_grace_ends_on(locked)
        deadline_text = _long_date(deadline) if deadline is not None else ""
        clubs = list(_clubs_due_for_renewal(locked))
        unreached: list[str] = []
        for club in clubs:
            officers = [
                membership.user for membership in _live_active_officers(club).select_related("user")
            ]
            if not officers:
                unreached.append(club.name)
                continue
            text = (
                f"Renewal for {club.name} is open for {locked.name}. Confirm that your officers "
                f"are up to date, then submit by {deadline_text}."
            )
            notify_many(
                officers,
                NotificationKind.CLUB_RENEWAL,
                title=f"Renew {club.name} for {locked.name}",
                body=text,
                url=f"/clubs/{club.slug}",
                organization=club,
                email_subject=f"Renew {club.name} for {locked.name}",
                email_body=text,
            )
        if unreached:
            text = (
                f"No officer of these clubs uses Engage, so nobody was asked to renew them for "
                f"{locked.name}: {_name_clubs(unreached)}. Appoint an officer, or ask the officers "
                f"to sign in, so that they can renew by {deadline_text}."
            )
            notify_many(
                User.objects.filter(is_staff=True, is_active=True, deleted_at__isnull=True),
                NotificationKind.CLUB_RENEWAL,
                title=f"Clubs with nobody to renew them for {locked.name}",
                body=text,
                url="/clubs",
                email_subject=f"Clubs with nobody to renew them for {locked.name}",
                email_body=text,
            )
        record(
            "term.renewal_window_opened",
            locked,
            changes={"term": locked.name, "clubs_notified": len(clubs) - len(unreached)},
        )
    return locked


@transaction.atomic
def _inactivate_lapsed_club(club_pk: uuid.UUID, term_pk: uuid.UUID) -> bool:
    """Make one club inactive because it did not renew for a term whose grace period ended.

    The club row is locked and the club is checked again under the lock, so a renewal approved a
    moment earlier keeps it active.

    Args:
        club_pk: The club to check.
        term_pk: The term whose grace period ended.

    Returns:
        True when the club was made inactive here, otherwise False.
    """
    club = Organization.objects.select_for_update().filter(pk=club_pk).first()
    term = Term.objects.filter(pk=term_pk).first()
    if club is None or term is None:
        return False
    if not _clubs_due_for_renewal(term).filter(pk=club.pk).exists():
        return False
    club.status = Organization.Status.INACTIVE
    club.save(update_fields=["status", "updated_at"])
    record(
        "organization.inactivated",
        club,
        organization=club,
        changes={
            "term": term.name,
            "reason": "renewal_lapsed",
            "status": [Organization.Status.ACTIVE, Organization.Status.INACTIVE],
        },
    )
    text = (
        f"{club.name} did not renew for {term.name}, so it is inactive and hidden from the "
        "directory. Its data is kept. Submit a renewal to make it active again."
    )
    notify_many(
        [membership.user for membership in _live_active_officers(club).select_related("user")],
        NotificationKind.CLUB_RENEWAL,
        title=f"{club.name} is inactive",
        body=text,
        url=f"/clubs/{club.slug}",
        organization=club,
        email_subject=f"{club.name} is inactive",
        email_body=text,
    )
    return True


@transaction.atomic
def reactivate_organization(actor: User, organization: Organization) -> Organization:
    """Make an inactive club active again, as campus staff.

    The approved renewal for the newest term whose window has opened is recorded too. Without it
    the next worker pass would find no renewal for that term and make the club inactive again.
    Each active officer is told.

    Lock order: the club, then the renewal row.

    Args:
        actor: The reactivating staff user.
        organization: The inactive club.

    Returns:
        The reactivated club.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the club is a course space, already active, or archived.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can reactivate clubs.")
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    if locked.kind != Organization.Kind.CLUB:
        raise ValidationError("Only clubs can be reactivated.")
    if locked.status == Organization.Status.ARCHIVED:
        raise ValidationError("Archived organizations cannot be reactivated.")
    if locked.status == Organization.Status.ACTIVE:
        raise ValidationError("This club is already active.")
    previous = locked.status
    now = timezone.now()
    term = Term.objects.filter(renewal_opened_at__isnull=False).order_by("-starts_on").first()
    if term is not None:
        renewal = (
            OrganizationRenewal.objects.select_for_update()
            .filter(organization=locked, term=term)
            .first()
        )
        if renewal is None:
            renewal = OrganizationRenewal(organization=locked, term=term)
        renewal.status = OrganizationRenewal.Status.APPROVED
        renewal.reviewer = actor
        renewal.reviewed_at = now
        renewal.comment = ""
        renewal.save()
        record(
            "club.renewal_reviewed",
            renewal,
            actor=actor,
            organization=locked,
            changes={"term": term.name, "decision": "approve", "reason": "staff_reactivated"},
        )
    locked.status = Organization.Status.ACTIVE
    locked.save(update_fields=["status", "updated_at"])
    record(
        "organization.reactivated",
        locked,
        actor=actor,
        organization=locked,
        changes={
            "status": [previous, locked.status],
            "reason": "staff_reactivated",
        },
    )
    text = f"{locked.name} is active again. Campus staff reactivated it."
    notify_many(
        [membership.user for membership in _live_active_officers(locked).select_related("user")],
        NotificationKind.CLUB_RENEWAL,
        title=f"{locked.name} is active again",
        body=text,
        url=f"/clubs/{locked.slug}",
        organization=locked,
        email_subject=f"{locked.name} is active again",
        email_body=text,
    )
    return locked


def lapse_clubs_without_renewal(*, today: date | None = None) -> int:
    """Make inactive each club that did not renew for a term whose grace period has ended.

    Every term whose window has opened is checked, so a club that a late decline leaves unrenewed
    is still caught. A club that is already inactive is not checked again, so a repeat run changes
    nothing. Course spaces are never touched.

    Args:
        today: The campus-local day to check. Defaults to today.

    Returns:
        The number of clubs made inactive in this call.
    """
    day = today or timezone.localdate()
    lapsed = 0
    for term in Term.objects.filter(renewal_opened_at__isnull=False).order_by("starts_on"):
        ends_on = renewal_grace_ends_on(term)
        if ends_on is None or day <= ends_on:
            continue
        candidates = list(_clubs_due_for_renewal(term).values_list("pk", flat=True))
        for club_pk in candidates:
            try:
                if _inactivate_lapsed_club(club_pk, term.pk):
                    lapsed += 1
            except Exception:
                logger.exception("Could not make club %s inactive for term %s", club_pk, term.pk)
    return lapsed


def renewal_status_for(organization: Organization) -> RenewalStatus:
    """Return a club's renewal position for the current term.

    Args:
        organization: The club.

    Returns:
        The current term, whether its window is open, the grace end and the club's renewal row.
    """
    term = current_term()
    if term is None:
        return RenewalStatus(term=None, window_open=False, grace_ends_on=None, renewal=None)
    renewal = OrganizationRenewal.objects.filter(organization=organization, term=term).first()
    return RenewalStatus(
        term=term,
        window_open=term.renewal_opened_at is not None,
        grace_ends_on=renewal_grace_ends_on(term),
        renewal=renewal,
    )


@transaction.atomic
def submit_club_renewal(
    actor: User, organization: Organization, *, officers_confirmed: bool
) -> OrganizationRenewal:
    """Submit a club's renewal for the current term, as one of its officers.

    The window must be open. Active and inactive clubs may renew. An inactive club's renewal is a
    late one, and staff approval makes the club active again. A declined renewal is submitted again
    on the same row.

    Lock order: the actor's user row, then the club, then the renewal row.

    Args:
        actor: An active officer of the club.
        organization: The club renewing.
        officers_confirmed: Must be True. The officer confirms the officers are up to date.

    Returns:
        The submitted renewal.

    Raises:
        PermissionDenied: If the actor is not an active officer or the account is closed.
        ValidationError: If the club cannot renew, the window is not open, the officers were not
            confirmed, or the club has already renewed for the term.
    """
    lock_user_for_write(actor, _CLOSED_ACCOUNT_REFUSAL)
    locked_org = Organization.objects.select_for_update().get(pk=organization.pk)
    if not _active_officer(actor, locked_org):
        raise PermissionDenied("Only the club's officers can renew it.")
    if locked_org.kind != Organization.Kind.CLUB:
        raise ValidationError("Course spaces do not renew.")
    if locked_org.status == Organization.Status.ARCHIVED:
        raise ValidationError("Archived clubs cannot renew.")
    term = current_term()
    if term is None or term.renewal_opened_at is None:
        raise ValidationError("Renewal is not open right now.")
    if not officers_confirmed:
        raise ValidationError({"officers_confirmed": "Confirm that the officers are up to date."})
    renewal = (
        OrganizationRenewal.objects.select_for_update()
        .filter(organization=locked_org, term=term)
        .first()
    )
    if renewal is not None and renewal.status in _RENEWAL_LIVE_STATUSES:
        raise ValidationError(_RENEWAL_ALREADY_FILED.format(term=term.name))
    now = timezone.now()
    if renewal is None:
        renewal = OrganizationRenewal(organization=locked_org, term=term)
    renewal.status = OrganizationRenewal.Status.SUBMITTED
    renewal.submitted_by = actor
    renewal.submitted_at = now
    renewal.reviewer = None
    renewal.reviewed_at = None
    renewal.comment = ""
    renewal.save()
    record(
        "club.renewal_submitted",
        renewal,
        actor=actor,
        organization=locked_org,
        changes={"term": term.name, "officers_confirmed": True},
    )
    return renewal


@transaction.atomic
def review_club_renewal(
    actor: User, renewal: OrganizationRenewal, *, decision: str, comment: str = ""
) -> OrganizationRenewal:
    """Approve or decline a submitted renewal. Staff only.

    Approving a renewal for an inactive club makes it active again, unless the club still owes a
    newer term whose grace period has ended. Each decision tells the club's officers. A decline
    needs a comment that says why.

    Lock order: the club, then the renewal row.

    Args:
        actor: The reviewing staff user.
        renewal: The submitted renewal.
        decision: ``approve`` or ``decline``.
        comment: Why the renewal was declined.

    Returns:
        The decided renewal.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the decision is unknown, a decline has no comment, the renewal is not
            awaiting review, or the club is archived.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can review club renewals.")
    if decision not in _RENEWAL_REVIEW_DECISIONS:
        raise ValidationError("Choose approve or decline.")
    note = _clean_application_text(comment, CLUB_REVIEW_COMMENT_MAX_LENGTH)
    if decision == "decline" and not note:
        raise ValidationError({"comment": "Say why the renewal was declined."})
    club_pk = renewal.organization_id
    locked_org = Organization.objects.select_for_update().get(pk=club_pk)
    locked = OrganizationRenewal.objects.select_for_update().get(pk=renewal.pk)
    if locked.status != OrganizationRenewal.Status.SUBMITTED:
        raise ValidationError("Only a submitted renewal can be reviewed.")
    previous_club_status = locked_org.status
    if decision == "approve":
        if locked_org.status == Organization.Status.ARCHIVED:
            raise ValidationError("Archived clubs cannot renew.")
        locked.status = OrganizationRenewal.Status.APPROVED
    else:
        locked.status = OrganizationRenewal.Status.DECLINED
        locked.comment = note
    locked.reviewer = actor
    locked.reviewed_at = timezone.now()
    locked.save()
    # An approval reactivates an inactive club unless the club still owes a newer lapsed term.
    # Without this check the next worker pass would make the club inactive again.
    owed_term: Term | None = None
    if decision == "approve" and previous_club_status == Organization.Status.INACTIVE:
        owed_term = _newest_owed_lapsed_term(locked_org, day=timezone.localdate())
        if owed_term is None:
            locked_org.status = Organization.Status.ACTIVE
            locked_org.save(update_fields=["status", "updated_at"])
            record(
                "organization.reactivated",
                locked_org,
                actor=actor,
                organization=locked_org,
                changes={
                    "status": [previous_club_status, locked_org.status],
                    "reason": "renewal_approved",
                },
            )
    record(
        "club.renewal_reviewed",
        locked,
        actor=actor,
        organization=locked_org,
        changes={"term": locked.term.name, "decision": decision},
    )
    if decision == "approve":
        if owed_term is not None:
            text = (
                f"{locked_org.name} is renewed for {locked.term.name}, but it stays inactive. "
                f"Renew for {owed_term.name} to make it active again."
            )
        elif previous_club_status == Organization.Status.INACTIVE:
            text = f"{locked_org.name} is renewed for {locked.term.name} and active again."
        else:
            text = f"{locked_org.name} is renewed for {locked.term.name}."
        title = f"{locked_org.name} is renewed"
    else:
        text = f"The renewal of {locked_org.name} for {locked.term.name} was not approved. {note}"
        title = f"{locked_org.name} renewal not approved"
    notify_many(
        [
            membership.user
            for membership in _live_active_officers(locked_org).select_related("user")
        ],
        NotificationKind.CLUB_RENEWAL,
        title=title,
        body=text,
        url=f"/clubs/{locked_org.slug}",
        organization=locked_org,
        email_subject=title,
        email_body=text,
    )
    return locked


# Involvement record (E2): a student's clubs and checked-in club events, grouped by academic term.

RECORD_SHARE_EXPIRY_DAYS: tuple[int, ...] = (30, 90, 365)
MAX_ACTIVE_RECORD_SHARES = 5
_RECORD_SHARE_REFUSAL = "This account is closed. Erased or inactive users cannot share a record."
_OTHER_TERM_NAME = "Other"


class InvolvementClub(TypedDict):
    """One club row on an involvement record."""

    organization_name: str
    organization_slug: str
    role: str
    position_title: str
    status: str
    joined_on: date


class InvolvementEvent(TypedDict):
    """One checked-in club event on an involvement record."""

    title: str
    club_name: str
    club_slug: str
    starts_on: date


class InvolvementOfficerRole(TypedDict):
    """One past officer seat on an involvement record, kept when the seat ended."""

    organization_name: str
    organization_slug: str
    position_title: str
    started_on: date
    ended_on: date


class InvolvementTerm(TypedDict):
    """One term group on an involvement record. ``id`` is None for items outside every term."""

    id: uuid.UUID | None
    name: str
    starts_on: date | None
    ends_on: date | None
    clubs: list[InvolvementClub]
    events: list[InvolvementEvent]
    officer_roles: list[InvolvementOfficerRole]


class InvolvementImport(TypedDict):
    """Clubs and events that campus staff imported from another system. Engage verified none."""

    source_label: str
    clubs: list[InvolvementClub]
    events: list[InvolvementEvent]


class InvolvementRecord(TypedDict):
    """A student's involvement record: badges, then the clubs and events grouped by term.

    Imported clubs and events stand apart, grouped by the system they came from.
    """

    display_name: str
    badges: list[BadgeRecordItem]
    terms: list[InvolvementTerm]
    imported: list[InvolvementImport]


def _record_share_digest(raw_token: str) -> str:
    """Return the SHA-256 hex digest under which a record share token is stored.

    Args:
        raw_token: The token as it appears in the link.

    Returns:
        The 64-character hex digest.
    """
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _term_for_day(terms: Sequence[Term], day: date) -> Term | None:
    """Return the term whose inclusive dates contain a day.

    Args:
        terms: Terms ordered latest start first, the order that ``current_term`` breaks ties in.
        day: The campus date to place.

    Returns:
        The first matching term, or None when no term contains the day.
    """
    for term in terms:
        if term.starts_on <= day <= term.ends_on:
            return term
    return None


def _shared_display_name(user: User) -> str:
    """Return the name a record shows. It is never the email address.

    Args:
        user: The record owner.

    Returns:
        The display name, or a neutral label when the name is blank.
    """
    return user.display_name.strip() or "A student"


def _import_source_labels(targets: Iterable[Organization | Event]) -> dict[str, str]:
    """Name the system that each imported club or event came from.

    Args:
        targets: The clubs and events to look up.

    Returns:
        Labels by primary key, as text. A target that no import wrote is left out.
    """
    return {
        target_pk: label or source_key
        for target_pk, label, source_key in ImportedRecord.objects.filter(
            target_model__in=(Organization._meta.label, Event._meta.label),
            target_pk__in={str(target.pk) for target in targets},
        )
        .order_by("updated_at", "pk")
        .values_list("target_pk", "last_batch__source_label", "source_key")
    }


def build_involvement_record(user: User, *, include_unlisted: bool = True) -> InvolvementRecord:
    """Build a student's involvement record, grouped by academic term.

    Clubs: active memberships, and memberships that were joined and later left. A join is dated by
    its approval, or by the day it happened for an open club. A withdrawn request never counts,
    because leaving a pending request also sets the state to left and that row has no join date.
    Removed memberships are left out, since a removal is a staff action and the record is shown to
    others. Course spaces are left out, since they are LMS enrolments
    and not co-curricular. Archived and inactive clubs stay in: that is history.

    Events: checked-in, non-voided attendance at published club events, so a voided check-in and
    an event that was cancelled never show.

    Each item goes under the term that holds its date. An active officer goes under the term of
    its seat when the seat has one, and a past seat under the term it was held for. Items outside
    every term go under "Other", which comes last.

    Imported memberships and attendance are listed apart from the terms, under the name of the
    system they came from. Engage did not see them happen, so they never look like a check-in.

    Badges: the student's awards that have not been revoked, oldest first. They sit outside the
    terms, so a badge never depends on which term it was earned in.

    A shared record can leave out what other people cannot look up: clubs that are unlisted now,
    with their officer seats and events, and members-only events of any club. A badge goes too
    unless the items that are left would earn it. A listed club stays when it is archived or
    inactive. An event counts as its owning club's, which is the only club the record names, so a
    co-host does not change the answer. Nothing in the result says that items were left out.

    Args:
        user: The student whose record is built.
        include_unlisted: Whether to keep unlisted clubs and members-only events. The student's own
            view keeps them.

    Returns:
        The record. Term groups run newest first, and empty groups are left out.
    """
    listed = Organization.Visibility.LISTED
    club_filter = Q(organization__kind=Organization.Kind.CLUB)
    event_filter = Q(registration__event__organization__kind=Organization.Kind.CLUB)
    if not include_unlisted:
        club_filter &= Q(organization__visibility=listed)
        event_filter &= Q(
            registration__event__organization__visibility=listed,
            registration__event__audience=Event.Audience.CAMPUS,
        )
    terms = list(Term.objects.order_by("-starts_on", "name", "id"))
    groups: dict[uuid.UUID | None, InvolvementTerm] = {}
    imported_clubs: list[tuple[Organization, InvolvementClub]] = []
    imported_events: list[tuple[Event, InvolvementEvent]] = []

    def group_for(term: Term | None) -> InvolvementTerm:
        """Return the group for a term, creating it on first use.

        Args:
            term: The term, or None for items outside every term.

        Returns:
            The term group, which is shared by every item placed under that term.
        """
        key = term.pk if term is not None else None
        if key not in groups:
            groups[key] = InvolvementTerm(
                id=key,
                name=term.name if term is not None else _OTHER_TERM_NAME,
                starts_on=term.starts_on if term is not None else None,
                ends_on=term.ends_on if term is not None else None,
                clubs=[],
                events=[],
                officer_roles=[],
            )
        return groups[key]

    memberships = (
        Membership.objects.filter(club_filter, user=user)
        .filter(
            Q(state=Membership.State.ACTIVE)
            | Q(state=Membership.State.LEFT, decision_at__isnull=False)
        )
        .select_related("organization", "term")
        .annotate(still_imported=STILL_IMPORTED)
    )
    for membership in memberships:
        is_officer = membership.is_officer
        joined_on = timezone.localdate(membership.decision_at or membership.created_at)
        club = InvolvementClub(
            organization_name=membership.organization.name,
            organization_slug=membership.organization.slug,
            role="officer" if is_officer else "member",
            position_title=membership.officer_title if is_officer else "",
            status="active" if membership.state == Membership.State.ACTIVE else "left",
            joined_on=joined_on,
        )
        if membership.still_imported:
            imported_clubs.append((membership.organization, club))
            continue
        seat_term = membership.term if is_officer else None
        term = seat_term if seat_term is not None else _term_for_day(terms, joined_on)
        group_for(term)["clubs"].append(club)

    attendances = (
        Attendance.objects.filter(
            event_filter,
            registration__user=user,
            checked_in_at__isnull=False,
            voided_at__isnull=True,
            registration__event__status=Event.Status.PUBLISHED,
        )
        .select_related("registration__event__organization")
        .order_by("registration__event__starts_at", "registration__event__title", "id")
    )
    for attendance in attendances:
        event = attendance.registration.event
        starts_on = timezone.localdate(event.starts_at)
        attended = InvolvementEvent(
            title=event.title,
            club_name=event.organization.name,
            club_slug=event.organization.slug,
            starts_on=starts_on,
        )
        if attendance.source == RecordSource.IMPORTED:
            imported_events.append((event, attended))
            continue
        group_for(_term_for_day(terms, starts_on))["events"].append(attended)

    past_seats = (
        OfficerTermRecord.objects.filter(club_filter, user=user)
        .select_related("organization", "term")
        .order_by("started_on", "created_at", "id")
    )
    for seat in past_seats:
        seat_term = seat.term if seat.term is not None else _term_for_day(terms, seat.started_on)
        group_for(seat_term)["officer_roles"].append(
            InvolvementOfficerRole(
                organization_name=seat.organization.name,
                organization_slug=seat.organization.slug,
                position_title=seat.title,
                started_on=seat.started_on,
                ended_on=seat.ended_on,
            )
        )

    ordered: list[InvolvementTerm] = [groups[term.pk] for term in terms if term.pk in groups]
    if None in groups:
        ordered.append(groups[None])
    for group in ordered:
        group["clubs"].sort(key=lambda club: (club["joined_on"], club["organization_name"]))

    imported: dict[str, InvolvementImport] = {}
    if imported_clubs or imported_events:
        labels = _import_source_labels(
            [club for club, _row in imported_clubs] + [event for event, _row in imported_events]
        )

        def import_for(target: Organization | Event) -> InvolvementImport:
            """Return the group of the system that a club or event came from.

            Args:
                target: The imported club or event.

            Returns:
                The group, created on first use.
            """
            label = labels.get(str(target.pk), "")
            return imported.setdefault(
                label, InvolvementImport(source_label=label, clubs=[], events=[])
            )

        for organization, club in sorted(
            imported_clubs, key=lambda item: (item[1]["joined_on"], item[1]["organization_name"])
        ):
            import_for(organization)["clubs"].append(club)
        for event, attended in imported_events:
            import_for(event)["events"].append(attended)
    return InvolvementRecord(
        display_name=_shared_display_name(user),
        badges=badge_record_items(user, include_unlisted=include_unlisted),
        terms=ordered,
        imported=[imported[label] for label in sorted(imported)],
    )


@transaction.atomic
def create_record_share(
    user: User, *, expires_in_days: int, include_unlisted: bool = False
) -> tuple[str, RecordShare]:
    """Create a read-only link to the student's record that expires after a fixed number of days.

    The user row is locked first, so two requests from one student cannot both pass the limit
    check. Expired and revoked links do not count toward the limit.

    Args:
        user: The student who shares the record.
        expires_in_days: How long the link works. Must be one of ``RECORD_SHARE_EXPIRY_DAYS``.
        include_unlisted: Whether the link shows unlisted clubs and members-only events.

    Returns:
        The raw token, which is shown once, and the stored RecordShare.

    Raises:
        ValidationError: If the length is not offered, or the student already has the maximum
            number of live links.
        PermissionDenied: If the account is erased or inactive.
    """
    if expires_in_days not in RECORD_SHARE_EXPIRY_DAYS:
        raise ValidationError("Choose a link that lasts 30, 90 or 365 days.")
    lock_user_for_write(user, _RECORD_SHARE_REFUSAL)
    now = timezone.now()
    live_count = RecordShare.objects.filter(
        user=user, revoked_at__isnull=True, expires_at__gt=now
    ).count()
    if live_count >= MAX_ACTIVE_RECORD_SHARES:
        raise ValidationError(
            f"You can have {MAX_ACTIVE_RECORD_SHARES} active links. "
            "Turn one off before you make another."
        )
    raw_token = secrets.token_urlsafe(32)
    share = RecordShare.objects.create(
        user=user,
        token_hash=_record_share_digest(raw_token),
        include_unlisted=include_unlisted,
        expires_at=now + timedelta(days=expires_in_days),
    )
    return raw_token, share


def list_live_record_shares(user: User) -> QuerySet[RecordShare]:
    """Return the student's links that are neither revoked nor expired.

    Args:
        user: The student whose links are listed.

    Returns:
        The live RecordShare rows, newest first. The rows do not carry the token.
    """
    return RecordShare.objects.filter(
        user=user, revoked_at__isnull=True, expires_at__gt=timezone.now()
    ).order_by("-created_at", "id")


def revoke_record_share(user: User, share_id: uuid.UUID) -> bool:
    """Turn off one of the student's links. Revoking twice is harmless.

    A single conditional UPDATE, so it needs no row lock.

    Args:
        user: The student who owns the link.
        share_id: The primary key of the link.

    Returns:
        True when the link belongs to the student (now revoked), False when it does not exist or
        belongs to someone else.
    """
    RecordShare.objects.filter(user=user, pk=share_id, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )
    return RecordShare.objects.filter(user=user, pk=share_id).exists()


def live_record_share_for_token(raw_token: str) -> RecordShare | None:
    """Return the live share that a raw token opens, or None.

    The lookup goes through the stored digest, and the digest is then compared in constant time.
    Unknown, revoked, expired, and closed-account links all return None, so a caller cannot tell
    them apart.

    Args:
        raw_token: The token from the public link.

    Returns:
        The RecordShare, with its user loaded, or None.
    """
    digest = _record_share_digest(raw_token)
    share = RecordShare.objects.select_related("user").filter(token_hash=digest).first()
    if share is None or not secrets.compare_digest(share.token_hash, digest):
        return None
    if not share.user.is_active or share.user.deleted_at is not None:
        return None
    if not share.is_live(timezone.now()):
        return None
    return share

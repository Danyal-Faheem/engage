"""Services for managing campus organizations, memberships, and context links."""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.services import lock_user_for_write
from engage.audit.services import record
from engage.connectors.models import Course, CourseGroup, Enrollment, Program, SiteGroup
from engage.jobs.services import enqueue
from engage.lti.models import LaunchGrant, LTIContext
from engage.lti.services import has_elevated_role, launch_grant_is_valid_for_context
from engage.media.models import MediaAsset
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.notifications.services import notify, notify_many, notify_queryset, single_line

from .models import (
    ANNOUNCEMENT_BODY_MAX_LENGTH,
    ANNOUNCEMENT_TITLE_MAX_LENGTH,
    Announcement,
    ContextOrganization,
    Follow,
    Membership,
    OfficerPosition,
    Organization,
    Term,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser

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
    ended, so every officer quorum check must exclude it.

    Args:
        organization: Organization whose officers are counted.

    Returns:
        QuerySet of active officer memberships whose user is active and not erased.
    """
    return Membership.objects.filter(
        organization=organization,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        user__is_active=True,
        user__deleted_at__isnull=True,
    )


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


def visible_organizations_for(
    user: User | AnonymousUser | object, *, include_former_course_spaces: bool = False
) -> QuerySet[Organization]:
    """Return active organizations visible to the given user.

    Unlisted organizations are visible only to their active members. Course associations
    are discovery hints and never widen visibility.

    Args:
        user: The requesting user.
        include_former_course_spaces: Also include course spaces the user left, so the leaver
            can open one and read membership_status "left". Used for a single-object read only,
            never for lists, so the space does not reappear in the leaver's directory.

    Returns:
        QuerySet of visible Organization instances.
    """
    queryset = Organization.objects.filter(status=Organization.Status.ACTIVE)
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
        }:
            setattr(locked, field, value)
    for key, asset_id in image_ids.items():
        _set_organization_image(actor, locked, key.removesuffix("_id"), asset_id)
    locked.full_clean()
    locked.save()
    return locked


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
                        m.role = desired_role
                        if desired_role == Membership.Role.MEMBER:
                            clear_officer_seat(m)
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
                m.state = Membership.State.REMOVED
                m.role = Membership.Role.MEMBER
                clear_officer_seat(m)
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
    membership.role = Membership.Role.MEMBER
    membership.state = state
    clear_officer_seat(membership)
    membership.decision_by = None
    membership.decision_at = None
    membership.removed_by = None
    membership.removed_at = None
    membership.restored_by = None
    membership.restored_at = None
    membership.role_changed_by = None
    membership.role_changed_at = None
    membership.save()
    _notify_membership(membership, state)
    return membership


def clear_officer_seat(membership: Membership) -> None:
    """Empty the officer fields of a membership that is no longer an officer.

    The caller saves the row. Every path that takes a membership out of the officer role calls
    this, so a stale title, position or end date never survives on a member row.

    Args:
        membership: Membership whose officer fields are cleared in place.
    """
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
        ValidationError: If the user is the only live active officer of any active organization.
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
        if organization.status != Organization.Status.ACTIVE:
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
    locked.state = Membership.State.LEFT
    locked.role = Membership.Role.MEMBER
    clear_officer_seat(locked)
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
    locked.state = Membership.State.REMOVED
    locked.role = Membership.Role.MEMBER
    clear_officer_seat(locked)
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


@transaction.atomic
def appoint_officer(
    actor: User,
    membership: Membership,
    *,
    title: str = "",
    position: OfficerPosition | None = None,
    term: Term | None = None,
    ends_on: date | None = None,
) -> Membership:
    """Make an active member an officer, seated in a position, a term and an end date.

    The seat's title is the position's title when a position is given, so the two never disagree.
    The seat ends on ``ends_on`` when it is given, otherwise on the term's last day, otherwise it
    has no end. The seat's start is today.

    Args:
        actor: Managing user appointing the officer. Must be campus staff.
        membership: Target active Membership.
        title: Free-text officer title, used when no position is given.
        position: The club's position to seat the officer in.
        term: The academic term the seat belongs to.
        ends_on: The last day of the seat. Overrides the term's last day.

    Returns:
        Updated Membership instance with officer role.

    Raises:
        PermissionDenied: If actor is not campus staff, or the member account is inactive or erased.
        ValidationError: If member is not active, the organization is archived, the position is
            not this club's, a position and a title are both given, or the seat has already ended.
    """
    lock_user_for_write(membership.user, _CLOSED_ACCOUNT_REFUSAL)
    locked = _lock_membership(membership)
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can appoint officers.")
    if locked.state != Membership.State.ACTIVE:
        raise ValidationError("Only active members can become officers.")
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot appoint officers.")
    seated = _seat_position(locked, position, title)
    today = timezone.localdate()
    seat_ends = ends_on if ends_on is not None else (term.ends_on if term is not None else None)
    if seat_ends is not None and seat_ends < today:
        raise ValidationError("The end of an officer's seat cannot be in the past.")
    old_role = locked.role
    old_title = locked.officer_title
    old_term_ends = locked.term_ends_on
    locked.role = Membership.Role.OFFICER
    locked.officer_title = seated.title if seated is not None else title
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
    return locked


@transaction.atomic
def remove_officer_role(actor: User, membership: Membership) -> Membership:
    """Demote an officer back to standard member status.

    Args:
        actor: Managing user demoting the officer.
        membership: Target officer Membership.

    Returns:
        Updated Membership instance with member role.

    Raises:
        PermissionDenied: If actor is not campus staff.
    """
    locked = _lock_membership(membership)
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can change officer roles.")
    if locked.role != Membership.Role.OFFICER:
        return locked
    return _demote_locked(locked, actor)


def _demote_locked(locked: Membership, actor: User | None, *, reason: str = "") -> Membership:
    """Make a locked officer a standard member, clear the seat and record the change.

    The caller holds the organization and membership locks and has checked that the row is an
    officer. ``actor`` is None when the worker ends a term, and the audit row then records a
    system change. A system demotion also pins a sync-owned row to manual, so the next roster sync
    cannot re-appoint an officer whose term has ended.

    Args:
        locked: Locked officer Membership with its organization and user loaded.
        actor: Staff user making the change, or None for the system.
        reason: Why the seat ended, such as ``term_ended``. Empty for a manual change.

    Returns:
        The saved Membership, now a standard member.
    """
    old_title = locked.officer_title
    locked.role = Membership.Role.MEMBER
    clear_officer_seat(locked)
    locked.role_changed_by = actor
    locked.role_changed_at = timezone.now()
    _pin_manual_for_staff(locked, actor)
    if actor is None:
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
    return locked


POSITION_HELD_REFUSAL = "Officers hold this position. End their terms before deleting it."
_POSITION_ARCHIVED_REFUSAL = "Archived clubs cannot change officer positions."
_POSITION_STAFF_FIELDS = frozenset({"title", "sort", "is_primary_contact"})


def list_officer_positions(
    organization: Organization, *, viewer: User
) -> QuerySet[OfficerPosition]:
    """Return a club's officer positions in display order, flagging the viewer's own seats.

    Args:
        organization: The club.
        viewer: The user reading the list. ``held_by_me`` is true for a position the viewer
            currently holds as an active officer.

    Returns:
        QuerySet of positions ordered by sort order, then title, each annotated with
        ``held_by_me``.
    """
    held = Membership.objects.filter(
        position=OuterRef("pk"),
        user=viewer,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )
    return (
        OfficerPosition.objects.filter(organization=organization)
        .annotate(held_by_me=Exists(held))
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
    _demote_locked(locked, None, reason="term_ended")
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

    Args:
        clubs: Clubs whose officers had their seats ended in this pass.
    """
    empty = sorted(club.name for club in clubs if not _live_active_officers(club).exists())
    if not empty:
        return
    recipients = list(User.objects.filter(is_staff=True, is_active=True, deleted_at__isnull=True))
    if not recipients:
        return
    listed = ", ".join(empty[:20])
    if len(empty) > 20:
        listed = f"{listed} and {len(empty) - 20} more"
    text = (
        f"These clubs have no officers now that their terms have ended: {listed}. "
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
    own. The officer keeps the seat through that last day. Each officer is handled in its own
    transaction, so one failure is logged and the others still end. A club left with no officers
    is still demoted, and campus staff get one notice that lists those clubs.

    Args:
        today: The campus-local day to check against. Defaults to today.

    Returns:
        The number of officers demoted in this call.
    """
    day = today or timezone.localdate()
    candidates = list(
        Membership.objects.filter(role=Membership.Role.OFFICER, state=Membership.State.ACTIVE)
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
    if organization.status != Organization.Status.ACTIVE:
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
    return membership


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
    """Delete the announcement's emails that are still queued, so a removed update is not sent.

    The rows are locked before they are deleted, so the worker cannot claim one in between. An
    email already running or sent cannot be recalled.

    Args:
        announcement: The removed announcement.
    """
    pending = list(
        OutboundEmail.objects.select_for_update()
        .filter(
            dedupe_key__startswith=_announcement_email_prefix(announcement),
            status=OutboundEmail.Status.QUEUED,
        )
        .values_list("pk", flat=True)
    )
    OutboundEmail.objects.filter(pk__in=pending).delete()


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

    Staff and officers see every live announcement. An active member sees the all-members ones.
    Anyone else sees none. Removed announcements are never returned.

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
    return live.filter(audience=Announcement.Audience.ALL_MEMBERS)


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
    record("announcement.removed", locked, actor=actor, changes={"title": locked.title})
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

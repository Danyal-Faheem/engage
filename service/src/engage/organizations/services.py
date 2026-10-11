"""Services for managing campus organizations, memberships, and context links."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from engage.accounts.models import User
from engage.lti.models import LaunchGrant, LTIContext
from engage.lti.services import has_elevated_role, launch_grant_is_valid_for_context
from engage.notifications import queue_email

from .models import ContextOrganization, Membership, Organization

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser


def _is_staff(user: User | AnonymousUser | object) -> bool:
    """Check whether a user instance has staff privileges.

    Args:
        user: User instance to check.

    Returns:
        True if user is staff, False otherwise.
    """
    return bool(getattr(user, "is_staff", False))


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
    return Membership.objects.filter(
        organization=organization,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    ).exists()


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


def visible_organizations_for(
    user: User | AnonymousUser | object, *, context: object | None = None
) -> QuerySet[Organization]:
    """Return active organizations visible to the given user in an optional context.

    Args:
        user: The requesting user.
        context: Optional course/learning context.

    Returns:
        QuerySet of visible Organization instances.
    """
    queryset = Organization.objects.filter(status=Organization.Status.ACTIVE)
    if not getattr(user, "is_authenticated", False):
        return queryset.filter(visibility=Organization.Visibility.LISTED)
    if _is_staff(user):
        return queryset
    user_obj = user if isinstance(user, User) else None
    visible = Q(visibility=Organization.Visibility.LISTED) | Q(
        memberships__user=user_obj, memberships__state=Membership.State.ACTIVE
    )
    if context is not None:
        visible |= Q(context_associations__context=context)
    return queryset.filter(visible).distinct()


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


@transaction.atomic
def update_organization(
    actor: User, organization: Organization, **changes: Any
) -> Organization:
    """Update editable fields on an organization with role-based restrictions.

    Args:
        actor: Acting user (must be staff or active officer).
        organization: Target Organization to update.
        **changes: Field name to new value keyword arguments.

    Returns:
        Updated Organization instance.

    Raises:
        PermissionDenied: If actor lacks permission to edit the organization or fields.
    """
    staff_only_fields = {"slug", "name", "category", "visibility", "status"}
    if not _is_staff(actor):
        if not _active_officer(actor, organization):
            raise PermissionDenied("You cannot edit this organization.")
        if any(field in changes for field in staff_only_fields):
            raise PermissionDenied(
                "Only campus staff can edit organization name, slug, category, or status."
            )
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    for field, value in changes.items():
        if field in {
            "slug",
            "name",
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


def _notify_membership(membership: Membership, state: str) -> None:
    """Queue an advisory email notification regarding a membership state change.

    Args:
        membership: Affected Membership record.
        state: New state description string.
    """
    queue_email(
        recipient=membership.user.email,
        subject=f"{membership.organization.name} membership update",
        body=f"Your membership in {membership.organization.name} is now {state}.",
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
        PermissionDenied: If user is inactive, removed, or organization is closed.
        ValidationError: If organization is archived.
    """
    if not getattr(user, "is_active", True):
        raise PermissionDenied("Inactive users cannot join organizations.")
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
    membership.officer_title = ""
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
        ValidationError: If membership is not pending or organization is archived.
    """
    locked = (
        Membership.objects.select_for_update()
        .select_related("organization", "user")
        .get(pk=membership.pk)
    )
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
    locked = (
        Membership.objects.select_for_update()
        .select_related("organization", "user")
        .get(pk=membership.pk)
    )
    _require_membership_manager(actor, locked)
    if locked.state != Membership.State.PENDING:
        raise ValidationError("Only pending memberships can be declined.")
    locked.state = Membership.State.DECLINED
    locked.role = Membership.Role.MEMBER
    locked.decision_by = actor
    locked.decision_at = timezone.now()
    locked.save()
    _notify_membership(locked, locked.State.DECLINED)
    return locked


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
    locked = (
        Membership.objects.select_for_update().select_related("organization").get(pk=membership.pk)
    )
    if locked.user_id != getattr(user, "pk", None):
        raise PermissionDenied("You can only leave your own memberships.")
    if locked.state not in {Membership.State.ACTIVE, Membership.State.PENDING}:
        raise ValidationError("This membership cannot be left.")
    if locked.is_officer:
        locked_org = Organization.objects.select_for_update().get(pk=locked.organization_id)
        active_officers = Membership.objects.filter(
            organization=locked_org,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
        ).count()
        if active_officers <= 1 and not _is_staff(user):
            raise ValidationError("Cannot leave as the last active officer.")
    locked.state = Membership.State.LEFT
    locked.role = Membership.Role.MEMBER
    locked.officer_title = ""
    locked.role_changed_by = user
    locked.role_changed_at = timezone.now()
    locked.save()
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
    locked = (
        Membership.objects.select_for_update()
        .select_related("organization", "user")
        .get(pk=membership.pk)
    )
    _require_membership_manager(actor, locked)
    if locked.state != Membership.State.ACTIVE or (
        locked.role == Membership.Role.OFFICER and not _is_staff(actor)
    ):
        raise PermissionDenied("Only active ordinary members can be removed.")
    old_role = locked.role
    locked.state = Membership.State.REMOVED
    locked.role = Membership.Role.MEMBER
    locked.officer_title = ""
    locked.removed_by = actor
    locked.removed_at = timezone.now()
    if old_role != locked.role:
        locked.role_changed_by = actor
        locked.role_changed_at = timezone.now()
    locked.save()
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
        ValidationError: If membership was not removed or organization is archived.
    """
    locked = (
        Membership.objects.select_for_update()
        .select_related("organization", "user")
        .get(pk=membership.pk)
    )
    _require_membership_manager(actor, locked)
    if locked.state != Membership.State.REMOVED:
        raise ValidationError("Only removed memberships can be restored.")
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot restore members.")
    locked.state = Membership.State.ACTIVE
    locked.role = Membership.Role.MEMBER
    locked.officer_title = ""
    locked.restored_by = actor
    locked.restored_at = timezone.now()
    locked.save()
    _notify_membership(locked, locked.State.ACTIVE)
    return locked


@transaction.atomic
def appoint_officer(actor: User, membership: Membership, *, title: str = "") -> Membership:
    """Promote an active member to an officer role.

    Args:
        actor: Managing user appointing the officer.
        membership: Target active Membership.
        title: Optional functional officer title (e.g. President).

    Returns:
        Updated Membership instance with officer role.

    Raises:
        PermissionDenied: If actor cannot manage the organization.
        ValidationError: If member is not active or organization is archived.
    """
    locked = (
        Membership.objects.select_for_update().select_related("organization").get(pk=membership.pk)
    )
    if not can_manage_organization(actor, locked.organization):
        raise PermissionDenied("You cannot appoint officers for this organization.")
    if locked.state != Membership.State.ACTIVE:
        raise ValidationError("Only active members can become officers.")
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot appoint officers.")
    locked.role = Membership.Role.OFFICER
    locked.officer_title = title
    locked.role_changed_by = actor
    locked.role_changed_at = timezone.now()
    locked.save()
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
        PermissionDenied: If actor cannot manage the organization.
        ValidationError: If attempting to demote the sole remaining active officer.
    """
    locked = (
        Membership.objects.select_for_update().select_related("organization").get(pk=membership.pk)
    )
    if not can_manage_organization(actor, locked.organization):
        raise PermissionDenied("You cannot manage officer roles for this organization.")
    if locked.role != Membership.Role.OFFICER:
        return locked
    if locked.is_officer:
        locked_org = Organization.objects.select_for_update().get(pk=locked.organization_id)
        active_officers = Membership.objects.filter(
            organization=locked_org,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
        ).count()
        if active_officers <= 1 and not _is_staff(actor):
            raise ValidationError("Cannot remove the last active officer.")
    locked.role = Membership.Role.MEMBER
    locked.officer_title = ""
    locked.role_changed_by = actor
    locked.role_changed_at = timezone.now()
    locked.save()
    return locked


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
        PermissionDenied: If actor is not staff.
        ValidationError: If parameters violate organization or membership constraints.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can create memberships directly.")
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
    locked = (
        Membership.objects.select_for_update().select_related("organization").get(pk=membership.pk)
    )
    if role not in Membership.Role.values or state not in Membership.State.values:
        raise ValidationError("Unknown membership role or state.")
    if role == Membership.Role.OFFICER and state != Membership.State.ACTIVE:
        raise ValidationError("Officer memberships must be active.")

    if state == locked.state and role == locked.role:
        title = officer_title if role == Membership.Role.OFFICER else ""
        if title != locked.officer_title:
            locked.officer_title = title
            locked.full_clean()
            locked.save(update_fields=("officer_title", "updated_at"))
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
) -> ContextOrganization:
    """Associate an organization with an LTI course context for discovery.

    Args:
        actor: Acting user.
        context: Target LTIContext.
        organization: Target Organization to associate.
        launch_grant: Active launch grant.
        current_session_key: Current session key.

    Returns:
        ContextOrganization association record.

    Raises:
        PermissionDenied: If organization is not visible or actor lacks authority.
    """
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    if not organization_is_visible_to(actor, locked):
        raise PermissionDenied("Only currently visible organizations can be associated.")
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

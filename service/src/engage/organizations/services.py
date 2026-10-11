from __future__ import annotations

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from engage.lti.services import has_elevated_role, launch_grant_is_valid_for_context
from engage.notifications import queue_email

from .models import ContextOrganization, Membership, Organization


def _is_staff(user: object) -> bool:
    return bool(getattr(user, "is_staff", False))


def _active_officer(user: object, organization: Organization) -> bool:
    return bool(
        getattr(user, "is_authenticated", False)
        and Membership.objects.filter(
            organization=organization,
            user=user,
            state=Membership.State.ACTIVE,
            role=Membership.Role.OFFICER,
        ).exists()
    )


def can_manage_organization(user: object, organization: Organization) -> bool:
    return _is_staff(user) or _active_officer(user, organization)


def visible_organizations_for(
    user: object, *, context: object | None = None
) -> QuerySet[Organization]:
    queryset = Organization.objects.filter(status=Organization.Status.ACTIVE)
    if not getattr(user, "is_authenticated", False):
        return queryset.filter(visibility=Organization.Visibility.LISTED)
    if _is_staff(user):
        return queryset
    visible = Q(visibility=Organization.Visibility.LISTED) | Q(
        memberships__user=user, memberships__state=Membership.State.ACTIVE
    )
    if context is not None:
        visible |= Q(context_associations__context=context)
    return queryset.filter(visible).distinct()


def organization_is_visible_to(user: object, organization: Organization) -> bool:
    if organization.status != Organization.Status.ACTIVE:
        return False
    if _is_staff(user):
        return True
    if organization.visibility == Organization.Visibility.LISTED:
        return True
    return bool(
        getattr(user, "is_authenticated", False)
        and Membership.objects.filter(
            organization=organization,
            user=user,
            state=Membership.State.ACTIVE,
        ).exists()
    )


@transaction.atomic
def create_organization(
    actor: object,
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
    actor: object, organization: Organization, **changes: object
) -> Organization:
    STAFF_ONLY_FIELDS = {"slug", "name", "category", "visibility", "status"}
    if not _is_staff(actor):
        if not _active_officer(actor, organization):
            raise PermissionDenied("You cannot edit this organization.")
        if any(field in changes for field in STAFF_ONLY_FIELDS):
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
def archive_organization(actor: object, organization: Organization) -> Organization:
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can archive organizations.")
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    locked.status = Organization.Status.ARCHIVED
    locked.save(update_fields=("status", "updated_at"))
    return locked


def _membership_for_update(organization: Organization, user: object) -> Membership | None:
    return (
        Membership.objects.select_for_update().filter(organization=organization, user=user).first()
    )


def _notify_membership(membership: Membership, state: str) -> None:
    queue_email(
        recipient=membership.user.email,
        subject=f"{membership.organization.name} membership update",
        body=f"Your membership in {membership.organization.name} is now {state}.",
    )


@transaction.atomic
def request_membership(organization: Organization, user: object) -> Membership:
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


def _require_membership_manager(actor: object, membership: Membership) -> None:
    if not can_manage_organization(actor, membership.organization):
        raise PermissionDenied("You cannot manage this organization's membership.")


@transaction.atomic
def approve_membership(actor: object, membership: Membership) -> Membership:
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
def decline_membership(actor: object, membership: Membership) -> Membership:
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
def leave_membership(user: object, membership: Membership) -> Membership:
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
def remove_member(actor: object, membership: Membership) -> Membership:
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
def restore_membership(actor: object, membership: Membership) -> Membership:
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
def appoint_officer(actor: object, membership: Membership, *, title: str = "") -> Membership:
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
def remove_officer_role(actor: object, membership: Membership) -> Membership:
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
    actor: object,
    organization: Organization,
    user: object,
    *,
    role: str = Membership.Role.MEMBER,
    state: str = Membership.State.ACTIVE,
    officer_title: str = "",
) -> Membership:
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
    actor: object,
    membership: Membership,
    *,
    role: str,
    state: str,
    officer_title: str = "",
) -> Membership:
    """Apply only transitions that have an explicit audited service path."""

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


def _grant_has_instructor_role(grant: object) -> bool:
    return has_elevated_role(grant)


def _grant_is_valid(
    grant: object,
    actor: object,
    context: object,
    *,
    current_session_key: str | None,
) -> bool:
    return launch_grant_is_valid_for_context(
        grant,
        actor,
        context,
        current_session_key=current_session_key,
    )


def _require_association_authority(
    actor: object,
    context: object,
    grant: object | None,
    *,
    current_session_key: str | None,
) -> None:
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
    actor: object,
    context: object,
    organization: Organization,
    *,
    launch_grant: object | None = None,
    current_session_key: str | None = None,
) -> ContextOrganization:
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

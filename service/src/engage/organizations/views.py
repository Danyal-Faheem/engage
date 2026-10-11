"""Views for displaying and managing campus organizations and memberships."""

from __future__ import annotations

import uuid
from typing import cast

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_POST

from engage.accounts.models import User
from engage.lti.models import LaunchGrant
from engage.lti.services import load_launch_grant

from .models import Membership, Organization
from .services import (
    approve_membership,
    associate_organization,
    can_manage_organization,
    decline_membership,
    leave_membership,
    organization_is_visible_to,
    remove_member,
    request_membership,
    restore_membership,
    visible_organizations_for,
)


def _optional_launch_grant(request: HttpRequest, *, require_elevated: bool) -> LaunchGrant | None:
    """Retrieve an active launch grant from the session if present and valid.

    Args:
        request: The incoming HTTP request.
        require_elevated: Whether elevated role privileges are required.

    Returns:
        The validated LaunchGrant instance, or None if missing or invalid.
    """
    try:
        return load_launch_grant(request, require_elevated=require_elevated)
    except PermissionDenied:
        return None


@login_required
@xframe_options_exempt
def organization_list(request: HttpRequest) -> HttpResponse:
    """Render the list of organizations visible to the current user.

    Args:
        request: The incoming HTTP request.

    Returns:
        Rendered HTML response displaying organization catalog.
    """
    grant = _optional_launch_grant(request, require_elevated=False)
    user = cast(User, request.user)
    return render(
        request,
        "organizations/list.html",
        {
            "organizations": visible_organizations_for(
                user, context=grant.context if grant else None
            ),
            "launch_context": grant.context if grant else None,
        },
    )


@login_required
@xframe_options_exempt
def organization_detail(request: HttpRequest, slug: str) -> HttpResponse:
    """Render organization profile and membership status.

    Args:
        request: The incoming HTTP request.
        slug: Organization unique slug identifier.

    Returns:
        Rendered HTML response for the organization details.
    """
    grant = _optional_launch_grant(request, require_elevated=False)
    association_grant = _optional_launch_grant(request, require_elevated=True)
    user = cast(User, request.user)
    organization = get_object_or_404(
        visible_organizations_for(user, context=grant.context if grant else None),
        slug=slug,
    )
    membership = organization.memberships.filter(user=user).first()
    return render(
        request,
        "organizations/detail.html",
        {
            "organization": organization,
            "membership": membership,
            "launch_context": grant.context if grant else None,
            "can_associate": association_grant is not None,
            "can_participate": organization_is_visible_to(user, organization),
        },
    )


@login_required
@require_POST
def organization_join(request: HttpRequest, slug: str) -> HttpResponse:
    """Handle request to join an organization.

    Args:
        request: The incoming HTTP POST request.
        slug: Organization unique slug identifier.

    Returns:
        Redirect to the organization detail view.
    """
    user = cast(User, request.user)
    organization = get_object_or_404(visible_organizations_for(user), slug=slug)
    request_membership(organization, user)
    return redirect("organization-detail", slug=slug)


@login_required
@require_POST
def organization_leave(request: HttpRequest, slug: str) -> HttpResponse:
    """Handle voluntary exit from an organization.

    Args:
        request: The incoming HTTP POST request.
        slug: Organization unique slug identifier.

    Returns:
        Redirect to the organization detail view.
    """
    user = cast(User, request.user)
    organization = get_object_or_404(visible_organizations_for(user), slug=slug)
    membership = get_object_or_404(organization.memberships, user=user)
    leave_membership(user, membership)
    return redirect("organization-detail", slug=slug)


@login_required
@xframe_options_exempt
def organization_members(request: HttpRequest, slug: str) -> HttpResponse:
    """Render member roster and management interface for officers and staff.

    Args:
        request: The incoming HTTP request.
        slug: Organization unique slug identifier.

    Returns:
        Rendered HTML response or 403 Forbidden.
    """
    user = cast(User, request.user)
    organization = get_object_or_404(Organization, slug=slug)
    if not can_manage_organization(user, organization):
        return render(request, "organizations/forbidden.html", status=403)
    memberships = organization.memberships.select_related("user").all()
    return render(
        request,
        "organizations/members.html",
        {"organization": organization, "memberships": memberships},
    )


@login_required
@require_POST
def organization_associate(request: HttpRequest, slug: str) -> HttpResponse:
    """Associate an organization with the current LTI course context.

    Args:
        request: The incoming HTTP POST request.
        slug: Organization unique slug identifier.

    Returns:
        Redirect to the organization detail view.
    """
    user = cast(User, request.user)
    grant = load_launch_grant(request)
    organization = get_object_or_404(visible_organizations_for(user), slug=slug)
    if grant.context is not None:
        associate_organization(
            user,
            grant.context,
            organization,
            launch_grant=grant,
            current_session_key=request.session.session_key,
        )
    return redirect("organization-detail", slug=slug)


@login_required
@require_POST
def organization_membership_action(
    request: HttpRequest, slug: str, membership_id: uuid.UUID | str, action: str
) -> HttpResponse:
    """Perform a management transition on an organization membership.

    Args:
        request: The incoming HTTP POST request.
        slug: Organization unique slug identifier.
        membership_id: UUID primary key of the membership.
        action: Transition action name (approve, decline, remove, restore).

    Returns:
        Redirect to the members management view or 400 Bad Request on unknown action.
    """
    user = cast(User, request.user)
    organization = get_object_or_404(Organization, slug=slug)
    membership = get_object_or_404(
        Membership,
        pk=membership_id,
        organization=organization,
    )
    actions = {
        "approve": approve_membership,
        "decline": decline_membership,
        "remove": remove_member,
        "restore": restore_membership,
    }
    try:
        actions[action](user, membership)
    except KeyError:
        return render(request, "organizations/forbidden.html", status=400)
    return redirect("organization-members", slug=slug)

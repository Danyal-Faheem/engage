from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_POST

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


def _optional_launch_grant(request, *, require_elevated: bool):
    try:
        return load_launch_grant(request, require_elevated=require_elevated)
    except PermissionDenied:
        return None


@login_required
@xframe_options_exempt
def organization_list(request):
    grant = _optional_launch_grant(request, require_elevated=False)
    return render(
        request,
        "organizations/list.html",
        {
            "organizations": visible_organizations_for(
                request.user, context=grant.context if grant else None
            ),
            "launch_context": grant.context if grant else None,
        },
    )


@login_required
@xframe_options_exempt
def organization_detail(request, slug):
    grant = _optional_launch_grant(request, require_elevated=False)
    association_grant = _optional_launch_grant(request, require_elevated=True)
    organization = get_object_or_404(
        visible_organizations_for(request.user, context=grant.context if grant else None),
        slug=slug,
    )
    membership = organization.memberships.filter(user=request.user).first()
    return render(
        request,
        "organizations/detail.html",
        {
            "organization": organization,
            "membership": membership,
            "launch_context": grant.context if grant else None,
            "can_associate": association_grant is not None,
            "can_participate": organization_is_visible_to(request.user, organization),
        },
    )


@login_required
@require_POST
def organization_join(request, slug):
    organization = get_object_or_404(visible_organizations_for(request.user), slug=slug)
    request_membership(organization, request.user)
    return redirect("organization-detail", slug=slug)


@login_required
@require_POST
def organization_leave(request, slug):
    organization = get_object_or_404(visible_organizations_for(request.user), slug=slug)
    membership = get_object_or_404(organization.memberships, user=request.user)
    leave_membership(request.user, membership)
    return redirect("organization-detail", slug=slug)


@login_required
@xframe_options_exempt
def organization_members(request, slug):
    organization = get_object_or_404(Organization, slug=slug)
    if not can_manage_organization(request.user, organization):
        return render(request, "organizations/forbidden.html", status=403)
    memberships = organization.memberships.select_related("user").all()
    return render(
        request,
        "organizations/members.html",
        {"organization": organization, "memberships": memberships},
    )


@login_required
@require_POST
def organization_associate(request, slug):
    grant = load_launch_grant(request)
    organization = get_object_or_404(visible_organizations_for(request.user), slug=slug)
    associate_organization(
        request.user,
        grant.context,
        organization,
        launch_grant=grant,
        current_session_key=request.session.session_key,
    )
    return redirect("organization-detail", slug=slug)


@login_required
@require_POST
def organization_membership_action(request, slug, membership_id, action):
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
        actions[action](request.user, membership)
    except KeyError:
        return render(request, "organizations/forbidden.html", status=400)
    return redirect("organization-members", slug=slug)

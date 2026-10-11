"""Views for campus events, attendee registrations, and iCalendar feeds."""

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

from .calendar import event_calendar
from .models import Event
from .services import (
    associate_event,
    can_manage_organization,
    can_view_event,
    cancel_registration,
    register_for_event,
    visible_events_for,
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
def event_list(request: HttpRequest) -> HttpResponse:
    """Render the list of events visible to the current user.

    Args:
        request: The incoming HTTP request.

    Returns:
        Rendered HTML response displaying event list.
    """
    grant = _optional_launch_grant(request, require_elevated=False)
    user = cast(User, request.user)
    return render(
        request,
        "events/list.html",
        {
            "events": visible_events_for(user, context=grant.context if grant else None),
            "launch_context": grant.context if grant else None,
        },
    )


@login_required
@xframe_options_exempt
def event_detail(request: HttpRequest, event_id: uuid.UUID | str) -> HttpResponse:
    """Render details and registration status for a specific event.

    Args:
        request: The incoming HTTP request.
        event_id: UUID or string primary key of the event.

    Returns:
        Rendered HTML response with event details.
    """
    grant = _optional_launch_grant(request, require_elevated=False)
    association_grant = _optional_launch_grant(request, require_elevated=True)
    user = cast(User, request.user)
    event = get_object_or_404(
        visible_events_for(user, context=grant.context if grant else None),
        pk=event_id,
    )
    registration = event.registrations.filter(user=user).first()
    return render(
        request,
        "events/detail.html",
        {
            "event": event,
            "registration": registration,
            "launch_context": grant.context if grant else None,
            "can_associate": association_grant is not None,
            "can_register": can_view_event(user, event),
        },
    )


@login_required
@require_POST
def event_associate(request: HttpRequest, event_id: uuid.UUID | str) -> HttpResponse:
    """Associate an event with the active LTI course context.

    Args:
        request: The incoming HTTP POST request.
        event_id: UUID or string primary key of the event.

    Returns:
        Redirect to the event detail view.
    """
    user = cast(User, request.user)
    grant = load_launch_grant(request)
    event = get_object_or_404(visible_events_for(user), pk=event_id)
    if grant.context is not None:
        associate_event(
            user,
            grant.context,
            event,
            launch_grant=grant,
            current_session_key=request.session.session_key,
        )
    return redirect("event-detail", event_id=event.pk)


@login_required
@require_POST
def event_register(request: HttpRequest, event_id: uuid.UUID | str) -> HttpResponse:
    """Register the current user for an event.

    Args:
        request: The incoming HTTP POST request.
        event_id: UUID or string primary key of the event.

    Returns:
        Redirect to the event detail view.
    """
    user = cast(User, request.user)
    event = get_object_or_404(Event, pk=event_id)
    register_for_event(event, user)
    return redirect("event-detail", event_id=event.pk)


@login_required
@require_POST
def event_unregister(request: HttpRequest, event_id: uuid.UUID | str) -> HttpResponse:
    """Cancel the current user's registration for an event.

    Args:
        request: The incoming HTTP POST request.
        event_id: UUID or string primary key of the event.

    Returns:
        Redirect to the event detail view.
    """
    user = cast(User, request.user)
    event = get_object_or_404(Event, pk=event_id)
    registration = get_object_or_404(event.registrations, user=user)
    cancel_registration(user, registration)
    return redirect("event-detail", event_id=event.pk)


@login_required
@xframe_options_exempt
def event_ical(request: HttpRequest, event_id: uuid.UUID | str) -> HttpResponse:
    """Generate and return an iCalendar .ics download for an event.

    Args:
        request: The incoming HTTP request.
        event_id: UUID or string primary key of the event.

    Returns:
        HTTP response with text/calendar payload and attachment disposition.

    Raises:
        PermissionDenied: If user cannot view this event's calendar.
    """
    user = cast(User, request.user)
    event = get_object_or_404(Event, pk=event_id)
    allowed = can_view_event(user, event)
    if event.status == Event.Status.CANCELLED:
        allowed = event.registrations.filter(user=user).exists() or can_manage_organization(
            user, event.organization
        )
    if not allowed:
        raise PermissionDenied("You cannot view this event calendar.")
    response = HttpResponse(event_calendar(event), content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="event-{event.pk}.ics"'
    return response

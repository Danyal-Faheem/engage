from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_POST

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


def _optional_launch_grant(request, *, require_elevated: bool):
    try:
        return load_launch_grant(request, require_elevated=require_elevated)
    except PermissionDenied:
        return None


@login_required
@xframe_options_exempt
def event_list(request):
    grant = _optional_launch_grant(request, require_elevated=False)
    return render(
        request,
        "events/list.html",
        {
            "events": visible_events_for(request.user, context=grant.context if grant else None),
            "launch_context": grant.context if grant else None,
        },
    )


@login_required
@xframe_options_exempt
def event_detail(request, event_id):
    grant = _optional_launch_grant(request, require_elevated=False)
    association_grant = _optional_launch_grant(request, require_elevated=True)
    event = get_object_or_404(
        visible_events_for(request.user, context=grant.context if grant else None),
        pk=event_id,
    )
    registration = event.registrations.filter(user=request.user).first()
    return render(
        request,
        "events/detail.html",
        {
            "event": event,
            "registration": registration,
            "launch_context": grant.context if grant else None,
            "can_associate": association_grant is not None,
            "can_register": can_view_event(request.user, event),
        },
    )


@login_required
@require_POST
def event_associate(request, event_id):
    grant = load_launch_grant(request)
    event = get_object_or_404(visible_events_for(request.user), pk=event_id)
    associate_event(
        request.user,
        grant.context,
        event,
        launch_grant=grant,
        current_session_key=request.session.session_key,
    )
    return redirect("event-detail", event_id=event.pk)


@login_required
@require_POST
def event_register(request, event_id):
    event = get_object_or_404(Event, pk=event_id)
    register_for_event(event, request.user)
    return redirect("event-detail", event_id=event.pk)


@login_required
@require_POST
def event_unregister(request, event_id):
    event = get_object_or_404(Event, pk=event_id)
    registration = get_object_or_404(event.registrations, user=request.user)
    cancel_registration(request.user, registration)
    return redirect("event-detail", event_id=event.pk)


@login_required
@xframe_options_exempt
def event_ical(request, event_id):
    event = get_object_or_404(Event, pk=event_id)
    allowed = can_view_event(request.user, event)
    if event.status == Event.Status.CANCELLED:
        allowed = event.registrations.filter(user=request.user).exists() or can_manage_organization(
            request.user, event.organization
        )
    if not allowed:
        raise PermissionDenied("You cannot view this event calendar.")
    response = HttpResponse(event_calendar(event), content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="event-{event.pk}.ics"'
    return response

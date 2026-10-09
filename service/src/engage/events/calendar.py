from __future__ import annotations

from datetime import UTC

from django.utils import timezone
from icalendar import Calendar
from icalendar import Event as ICalEvent

from .models import Event


def event_uid(event: Event) -> str:
    return f"event-{event.pk}@engage"


def event_calendar(event: Event) -> bytes:
    calendar = Calendar()
    calendar.add("prodid", "-//Engage Campus Platform//EN")
    calendar.add("version", "2.0")
    calendar.add("calscale", "GREGORIAN")

    item = ICalEvent()
    item.add("uid", event_uid(event))
    item.add("dtstamp", (event.updated_at or timezone.now()).astimezone(UTC))
    item.add("dtstart", event.starts_at.astimezone(UTC))
    item.add("dtend", event.ends_at.astimezone(UTC))
    item.add("summary", event.title)
    if event.description:
        item.add("description", event.description)
    if event.location:
        item.add("location", event.location)
    item.add("sequence", event.calendar_sequence)
    item.add(
        "status",
        "CANCELLED"
        if event.status == Event.Status.CANCELLED
        else "TENTATIVE"
        if event.status == Event.Status.DRAFT
        else "CONFIRMED",
    )
    calendar.add_component(item)
    return calendar.to_ical()

"""iCalendar (.ics) feed and event serialization utilities."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC

from django.utils import timezone
from icalendar import Calendar
from icalendar import Event as ICalEvent

from .models import Event


def event_uid(event: Event) -> str:
    """Generate a persistent globally unique iCalendar UID for an event.

    Args:
        event: The Event instance.

    Returns:
        String identifier for iCalendar UID.
    """
    return f"event-{event.pk}@engage"


def events_calendar(events: Iterable[Event], calendar_name: str = "Engage Events") -> bytes:
    """Serialize multiple events into standard iCalendar (RFC 5545) byte format.

    Args:
        events: Iterable of Event instances to serialize.
        calendar_name: Calendar name to assign to x-wr-calname.

    Returns:
        Bytes representing the generated .ics calendar feed.
    """
    calendar = Calendar()
    calendar.add("prodid", "-//Engage Campus Platform//EN")
    calendar.add("version", "2.0")
    calendar.add("calscale", "GREGORIAN")
    calendar.add("x-wr-calname", calendar_name)

    for event in events:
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
            if event.status in (Event.Status.DRAFT, Event.Status.PENDING_REVIEW)
            else "CONFIRMED",
        )
        calendar.add_component(item)
    return calendar.to_ical()


def event_calendar(event: Event) -> bytes:
    """Serialize an event into standard iCalendar (RFC 5545) byte format.

    Args:
        event: The Event instance to serialize.

    Returns:
        Bytes representing the generated .ics calendar component.
    """
    return events_calendar([event])

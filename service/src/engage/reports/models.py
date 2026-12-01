"""Daily rollups behind the analytics and reporting screens.

Each row holds the activity of one campus-local day. The rows hold counts only, never a user
reference, so they need no export or erasure handling. Course spaces are organizations, so
``OrgDailyStats`` covers them too.
"""

from __future__ import annotations

from django.db import models


class CampusDailyStats(models.Model):
    """Campus-wide activity for one campus-local day.

    ``unique_attendees`` and ``first_time_attendees`` are counts of distinct people for the day.
    ``new_members`` and ``active_members`` count club memberships, not people, because a person
    can belong to several clubs.
    """

    date = models.DateField(unique=True)
    events_held = models.PositiveIntegerField(default=0)
    rsvps = models.PositiveIntegerField(default=0)
    attendances = models.PositiveIntegerField(default=0)
    unique_attendees = models.PositiveIntegerField(default=0)
    first_time_attendees = models.PositiveIntegerField(default=0)
    new_members = models.PositiveIntegerField(default=0)
    active_members = models.PositiveIntegerField(default=0)
    no_shows = models.PositiveIntegerField(default=0)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-date",)

    def __str__(self) -> str:
        """Return the campus and the day."""
        return f"Campus stats for {self.date}"


class OrgDailyStats(models.Model):
    """Activity of one organization for one campus-local day.

    Events count for the organization that owns them. A co-host does not get the event or its
    attendance. ``new_members`` counts memberships that joined that day and ``active_members``
    counts the memberships that are active and joined on or before that day.
    """

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="daily_stats",
    )
    date = models.DateField()
    events_held = models.PositiveIntegerField(default=0)
    rsvps = models.PositiveIntegerField(default=0)
    attendances = models.PositiveIntegerField(default=0)
    unique_attendees = models.PositiveIntegerField(default=0)
    new_members = models.PositiveIntegerField(default=0)
    active_members = models.PositiveIntegerField(default=0)
    no_shows = models.PositiveIntegerField(default=0)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("organization_id", "-date")
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "date"),
                name="reports_orgdailystats_org_date_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=("date",), name="reports_orgdaily_date_idx"),
        ]

    def __str__(self) -> str:
        """Return the organization and the day."""
        return f"Stats for {self.organization_id} on {self.date}"

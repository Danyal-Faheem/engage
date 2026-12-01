"""Read-only admin views of the daily analytics rollups."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from .models import CampusDailyStats, OrgDailyStats


@admin.register(CampusDailyStats)
class CampusDailyStatsAdmin(admin.ModelAdmin):
    """Show campus rollups. Rows are written by the worker and the rollup command only."""

    list_display = ("date", "events_held", "rsvps", "attendances", "no_shows", "computed_at")
    ordering = ("-date",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse manual rows; the rollup writes them.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Refuse edits; a rollup is recomputed from the raw records.

        Args:
            request: The admin request.
            obj: The row, if any.

        Returns:
            Always False.
        """
        return False


@admin.register(OrgDailyStats)
class OrgDailyStatsAdmin(admin.ModelAdmin):
    """Show organization rollups. Rows are written by the worker and the rollup command only."""

    list_display = ("organization", "date", "events_held", "attendances", "active_members")
    list_select_related = ("organization",)
    ordering = ("-date",)
    search_fields = ("organization__name",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse manual rows; the rollup writes them.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Refuse edits; a rollup is recomputed from the raw records.

        Args:
            request: The admin request.
            obj: The row, if any.

        Returns:
            Always False.
        """
        return False

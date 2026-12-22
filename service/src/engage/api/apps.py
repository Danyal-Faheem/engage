"""AppConfig for the engage.api app."""

from __future__ import annotations

from datetime import UTC, datetime

from django.apps import AppConfig


class ApiConfig(AppConfig):
    """Configuration for the Engage REST API application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.api"
    verbose_name = "Engage API"

    def ready(self) -> None:
        """Keep every time that passes through a serializer in UTC, whatever ``TIME_ZONE`` is.

        REST framework converts times to the current time zone and has no setting to change that.
        Its per-field ``default_timezone`` would have to be repeated on every serializer, so the one
        method that every ``DateTimeField`` converts through is wrapped instead. An incoming time
        without an offset is still read in the current time zone. Incoming times become UTC too, so
        the services subtract instants and not wall-clock times, which differ across a DST change.
        """
        from rest_framework.fields import DateTimeField

        to_current_zone = DateTimeField.enforce_timezone

        def enforce_utc(self: DateTimeField, value: datetime) -> datetime:
            try:
                return to_current_zone(self, value).astimezone(UTC)
            except OverflowError:
                self.fail("overflow")

        DateTimeField.enforce_timezone = enforce_utc  # type: ignore[method-assign]

"""Admin mixin that keeps people's names out of the Django admin log."""

from __future__ import annotations

from typing import Any, cast

from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.db.models import Model, QuerySet
from django.http import HttpRequest


class _RecordId:
    """Stands in for a record when it is logged. The log reads only its id, its type and its text.

    The text is the type and id, so the log says which record changed without naming anyone.
    """

    def __init__(self, record: Model) -> None:
        """Remember the id and type of the record.

        Args:
            record: The record that staff added, changed or deleted.
        """
        self.pk = record.pk
        self._meta = record._meta

    def __str__(self) -> str:
        """Return the record's type and id, such as ``membership 5f0c...``."""
        return f"{self._meta.verbose_name} {self.pk}"


class NamelessLogAdminMixin(admin.ModelAdmin):
    """Log a record by its type and id, for models whose text names a person.

    The admin log copies the text of each record that staff add, change or delete, and keeps it
    for good. Erasing the person's account would not remove that copy. The log still links to the
    record, which shows the person as they are now. A test checks that every admin that needs this
    has it.
    """

    def log_addition(self, request: HttpRequest, obj: Any, message: Any) -> LogEntry:
        """Log that a record was added.

        Args:
            request: The admin request.
            obj: The new record.
            message: What changed, as the admin describes it.

        Returns:
            The log entry.
        """
        return super().log_addition(request, _RecordId(obj), message)

    def log_change(self, request: HttpRequest, obj: Any, message: Any) -> LogEntry:
        """Log that a record was changed.

        Args:
            request: The admin request.
            obj: The changed record.
            message: What changed, as the admin describes it.

        Returns:
            The log entry.
        """
        return super().log_change(request, _RecordId(obj), message)

    def log_deletions(
        self, request: HttpRequest, queryset: QuerySet[Any]
    ) -> list[LogEntry] | LogEntry:
        """Log that records are about to be deleted.

        Args:
            request: The admin request.
            queryset: The records, or a list of them.

        Returns:
            The log entries.
        """
        records = [_RecordId(record) for record in queryset]
        return super().log_deletions(request, cast("QuerySet[Any]", records))

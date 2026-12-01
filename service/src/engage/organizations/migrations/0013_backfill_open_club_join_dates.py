"""Date the open-club memberships that were left before their join was recorded.

Joining an open club used to leave ``decision_at`` empty, so the involvement record dropped the
club once the student left it. The join is now dated when it happens. This migration dates the
rows that were left before that fix. Each one is a left membership with no join date whose audit
row shows it was active when it was left. Its join date becomes the day the membership was
created. Withdrawn requests and rows with no audit row stay undated.

The migration uses only the historical models, so later changes to the service code cannot alter
it. It walks the audit rows in batches and updates each batch by primary key. The reverse is a
no-op, because a backfilled date cannot be told apart from one the fix set.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.db import migrations
from django.db.models import F

BATCH_SIZE: int = 500
LEFT_FROM_ACTIVE: list[str] = ["active", "left"]


def _date_batch(membership_model: Any, pks: list[uuid.UUID]) -> None:
    """Set the join date of the left memberships in one batch that still have none.

    Args:
        membership_model: The historical Membership model.
        pks: Primary keys of the memberships to date.
    """
    membership_model.objects.filter(
        pk__in=pks,
        state="left",
        decision_at__isnull=True,
    ).update(decision_at=F("created_at"))


def backfill_open_club_join_dates(apps: Any, schema_editor: Any) -> None:
    """Date the left open-club memberships whose audit row shows an active-to-left change.

    The audit rows are filtered in Python, because the audit object id is stored as text. Rows are
    read through a cursor and dated in batches of ``BATCH_SIZE``. Rerunning finds nothing to do.

    Args:
        apps: The migration state registry, with the historical models.
        schema_editor: Unused. Django passes the schema editor to every migration callable.
    """
    membership_model = apps.get_model("organizations", "Membership")
    audit_model = apps.get_model("audit", "AuditEvent")
    audit_rows = (
        audit_model.objects.filter(
            action="membership.left",
            object_type="organizations.membership",
        )
        .order_by()
        .values_list("object_id", "changes")
        .iterator(chunk_size=BATCH_SIZE)
    )
    pks: list[uuid.UUID] = []
    for object_id, changes in audit_rows:
        if not isinstance(changes, dict) or changes.get("state") != LEFT_FROM_ACTIVE:
            continue
        try:
            pks.append(uuid.UUID(str(object_id)))
        except ValueError:
            continue
        if len(pks) >= BATCH_SIZE:
            _date_batch(membership_model, pks)
            pks = []
    if pks:
        _date_batch(membership_model, pks)


class Migration(migrations.Migration):
    """Date the open-club leavers whose join date was never recorded."""

    dependencies = [
        ("organizations", "0012_officertermrecord"),
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(backfill_open_club_join_dates, migrations.RunPython.noop),
    ]

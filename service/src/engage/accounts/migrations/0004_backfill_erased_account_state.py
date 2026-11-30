"""Release the memberships and future seats of accounts erased before the erasure fix.

Erasure used to tombstone the account without ending its open club memberships or cancelling its
future registrations. The erasure service now does both, but accounts erased earlier kept their
officer roles and seats, and erasing them again was a no-op. This migration finishes that work.
It uses only the historical models, so later changes to the service code cannot alter it.
"""

from __future__ import annotations

from typing import Any

from django.db import migrations
from django.db.models import Exists, OuterRef
from django.utils import timezone

SUMMARY_OBJECT_ID = "accounts.0004_backfill_erased_account_state"


def backfill_erased_account_state(apps: Any, schema_editor: Any) -> None:
    """End open memberships and cancel future seats of erased accounts, once.

    Open memberships (active or pending) become ``left`` with role ``member`` and no officer title.
    Officer rows also get ``role_changed_at``, as the erasure service sets it. Registered seats for
    events that have not started are cancelled, unless the seat has live attendance. Rows that
    belong to live accounts, and rows that are already removed or left, are not touched.

    No email is queued. When anything changed, one summary audit row records the counts. A rerun
    finds nothing to change and writes no further audit row, so the migration is idempotent. The
    reverse is a no-op, because the released state cannot be told apart from the earlier state.

    Args:
        apps: The migration state registry, with the historical models.
        schema_editor: Unused. Django passes the schema editor to every migration callable.
    """
    membership_model = apps.get_model("organizations", "Membership")
    registration_model = apps.get_model("events", "Registration")
    attendance_model = apps.get_model("events", "Attendance")
    audit_model = apps.get_model("audit", "AuditEvent")
    now = timezone.now()

    open_memberships = membership_model.objects.filter(
        user__deleted_at__isnull=False,
        state__in=["active", "pending"],
    )
    officers_demoted = open_memberships.filter(role="officer").update(
        role_changed_by=None, role_changed_at=now
    )
    memberships_left = open_memberships.update(state="left", role="member", officer_title="")

    live_attendance = attendance_model.objects.filter(
        registration=OuterRef("pk"),
        checked_in_at__isnull=False,
        voided_at__isnull=True,
    )
    registrations_cancelled = (
        registration_model.objects.filter(
            user__deleted_at__isnull=False,
            status="registered",
            event__starts_at__gt=now,
        )
        .filter(~Exists(live_attendance))
        .update(status="cancelled", cancelled_by=None, cancelled_at=now)
    )

    if memberships_left or registrations_cancelled:
        audit_model.objects.create(
            at=now,
            actor=None,
            actor_kind="system",
            action="user.erasure_backfilled",
            object_type="migration",
            object_id=SUMMARY_OBJECT_ID,
            changes={
                "memberships_left": memberships_left,
                "officers_demoted": officers_demoted,
                "registrations_cancelled": registrations_cancelled,
                "reason": "erased_before_erasure_state_release",
            },
        )


class Migration(migrations.Migration):
    """Backfill the open memberships and future seats of erased accounts."""

    dependencies = [
        ("accounts", "0003_user_deleted_at_erasurerequest"),
        ("organizations", "0003_membership_origin_organization_kind"),
        ("events", "0007_alter_calendarfeedtoken_token_hash_and_more"),
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(backfill_erased_account_state, migrations.RunPython.noop),
    ]

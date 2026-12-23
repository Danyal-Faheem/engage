"""Give the ratings of accounts that were joined to another one to the account that stayed.

A join left them on the closed account. The person could then rate the event again, and both answers
counted.
"""

from __future__ import annotations

from typing import Any

from django.db import migrations


def move_ratings(apps: Any, schema_editor: Any) -> None:
    """Move each rating, or delete it when the person has rated the event with the open account too.

    When the person was erased, their other account and its ratings are left for the daily purge,
    which erases them. Rerunning changes nothing. The reverse is a no-op: the older release cannot use the rating of a
    closed account.

    Args:
        apps: The migration state registry, with the historical models.
        schema_editor: Unused. Django passes the schema editor to every migration callable.
    """
    ratings = apps.get_model("feedback", "EventFeedback").objects
    left_behind = ratings.filter(
        user__joined_into__isnull=False,
        user__joined_into__deleted_at__isnull=True,
        user__is_active=False,
        user__deleted_at__isnull=True,
    )
    for rating in left_behind.select_related("user").order_by("updated_at", "pk"):
        person_id = rating.user.joined_into_id
        if ratings.filter(event_id=rating.event_id, user_id=person_id).exists():
            rating.delete()
        else:
            rating.user_id = person_id
            rating.save(update_fields=["user"])


class Migration(migrations.Migration):
    """Move ratings along the link between joined accounts."""

    dependencies = [
        ("accounts", "0007_fill_joined_into"),
        ("feedback", "0001_initial"),
    ]

    operations = [migrations.RunPython(move_ratings, migrations.RunPython.noop)]

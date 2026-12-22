"""Take the submitter's name out of the founder notices that are already stored.

A founder notice used to say who added the reader, in the inbox item and in the email. Both belong
to the reader, so erasing the submitter's account left the name in them. New notices do not hold
the name. This migration replaces the text of the old ones, for every account, erased or not.

A notice is matched by its kind and the fixed words around the name, never by the name itself. The
new text is the same for every row, because the title already names the club. Queued emails go out
with the new text. The reverse is a no-op, because the name is not kept anywhere.
"""

from __future__ import annotations

from typing import Any

from django.db import migrations

KIND = "club_application"
TITLE_START = "Confirm you're a founder of "
OLD_WORDS = " named you a founder of "
OLD_END = ". Confirm it in Engage."
NEW_TEXT = (
    "You were named a founder of this club. "
    "Open the application in Engage to see its founders and confirm."
)


def remove_names_from_founder_notices(apps: Any, schema_editor: Any) -> None:
    """Replace the text of the stored founder notices and their emails. Rerunning changes nothing.

    Args:
        apps: The migration state registry, with the historical models.
        schema_editor: Unused. Django passes the schema editor to every migration callable.
    """
    apps.get_model("notifications", "Notification").objects.filter(
        kind=KIND,
        title__startswith=TITLE_START,
        body__contains=OLD_WORDS,
        body__endswith=OLD_END,
    ).update(body=NEW_TEXT)
    apps.get_model("notifications", "OutboundEmail").objects.filter(
        kind=KIND,
        subject__startswith=TITLE_START,
        text__contains=OLD_WORDS,
        text__endswith=OLD_END,
    ).update(text=NEW_TEXT)


class Migration(migrations.Migration):
    """Take the submitter's name out of stored founder notices."""

    dependencies = [
        ("notifications", "0014_event_updated_label"),
    ]

    operations = [
        migrations.RunPython(remove_names_from_founder_notices, migrations.RunPython.noop),
    ]

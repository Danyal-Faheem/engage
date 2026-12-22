"""Take people's names out of the Django admin log entries that are already stored.

The admin log copies the text of each record that staff add, change or delete. For some models that
text holds a person's name, email, LMS username or LMS subject, and erasing the account left it in
the log. For event feedback it held the rating. New entries name these records by type and id. This
migration gives the old entries the same text.

Every entry for these models is rewritten, for live people too, so a later erasure leaves nothing
behind. Only the type and id that each entry already has are used. That also covers records that
no longer exist, and nobody is matched by name. The reverse is a no-op, because the old text is not
kept anywhere.
"""

from __future__ import annotations

from typing import Any

from django.db import migrations
from django.db.models import CharField, F, Value
from django.db.models.functions import Concat

# App label, model name, and the words before the id.
MODELS = (
    ("accounts", "user", "user"),
    ("organizations", "membership", "membership"),
    ("organizations", "follow", "follow"),
    ("events", "registration", "registration"),
    ("events", "attendance", "attendance"),
    ("events", "eventinterest", "event interest"),
    ("events", "registrationanswer", "registration answer"),
    ("feedback", "eventfeedback", "event feedback"),
    ("identity", "provideraccount", "provider account"),
    ("lti", "pendinglaunch", "pending launch"),
)


def remove_names_from_admin_log(apps: Any, schema_editor: Any) -> None:
    """Replace the record text of the stored entries. Rerunning changes nothing.

    Args:
        apps: The migration state registry, with the historical models.
        schema_editor: Unused. Django passes the schema editor to every migration callable.
    """
    log_entry_model = apps.get_model("admin", "LogEntry")
    for app_label, model, words in MODELS:
        log_entry_model.objects.filter(
            content_type__app_label=app_label, content_type__model=model
        ).update(
            object_repr=Concat(Value(f"{words} "), F("object_id"), output_field=CharField()),
        )


class Migration(migrations.Migration):
    """Take people's names out of stored admin log entries."""

    dependencies = [
        ("audit", "0001_initial"),
        ("admin", "0003_logentry_add_action_flag_choices"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(remove_names_from_admin_log, migrations.RunPython.noop),
    ]

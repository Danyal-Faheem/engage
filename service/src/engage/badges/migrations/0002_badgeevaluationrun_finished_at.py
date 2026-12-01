"""Add the finished marker to the nightly evaluator's day rows.

Rows written before this change belong to days the old evaluator already claimed. Those days are
marked finished, so the new evaluator does not run them again.
"""

from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.models import F


def mark_existing_days_finished(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Mark each existing day row finished at the moment it was claimed.

    Args:
        apps: The historical app registry.
        schema_editor: The schema editor in use.
    """
    evaluation_run = apps.get_model("badges", "BadgeEvaluationRun")
    evaluation_run.objects.filter(finished_at__isnull=True).update(finished_at=F("created_at"))


class Migration(migrations.Migration):
    """Add ``finished_at`` and backfill it for the days already claimed."""

    dependencies = [
        ("badges", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="badgeevaluationrun",
            name="finished_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(mark_existing_days_finished, migrations.RunPython.noop),
    ]

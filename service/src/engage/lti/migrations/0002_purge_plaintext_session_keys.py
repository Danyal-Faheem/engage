from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def delete_grants_with_raw_session_keys(
    apps: Apps, schema_editor: BaseDatabaseSchemaEditor
) -> None:
    """Delete grants stored before session keys were hashed.

    Pre-1.0 installs are reset-only. Old rows hold raw session keys that can never match a
    digest, so they are dropped rather than left as plaintext.
    """
    apps.get_model("lti", "LaunchGrant").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("lti", "0001_initial")]

    operations = [
        migrations.RunPython(delete_grants_with_raw_session_keys, migrations.RunPython.noop),
    ]

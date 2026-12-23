"""Encrypt the LTI signing key at rest and drop the private half of retired keys.

The active key is encrypted under ENGAGE_SECRETS_KEY. The data step fails when there is a key to
encrypt and no usable ENGAGE_SECRETS_KEY, and the transaction then restores the column. Migrations
of other apps can have run by then, and the previous release cannot save every record with them. So
set the key and run ``migrate`` again, or restore the backup. Going back decrypts the active key. The
private halves of retired keys do not come back; only their public halves are ever used.
"""

from __future__ import annotations

from django.apps.registry import Apps
from django.db import migrations, models

from engage import secret_store


def encrypt_tool_keys(apps: Apps, schema_editor: object) -> None:
    """Encrypt the active private key and blank the retired ones.

    Args:
        apps: Historical model registry for this migration state.
        schema_editor: Unused; accepted for the RunPython signature.

    Raises:
        RuntimeError: If a key must be encrypted and ENGAGE_SECRETS_KEY is missing or invalid.
    """
    ToolKey = apps.get_model("lti", "ToolKey")
    active = list(ToolKey.objects.filter(is_active=True).exclude(private_key_encrypted=""))
    problem = secret_store.key_problem()
    if active and problem is not None:
        raise RuntimeError(
            f"Upgrade stopped: the LTI signing key must be encrypted, but {problem.detail} "
            "Set ENGAGE_SECRETS_KEY (see docs/configuration.md), then run migrate again."
        )
    for key in active:
        key.private_key_encrypted = secret_store.encrypt(key.private_key_encrypted)
        key.save(update_fields=["private_key_encrypted"])
    ToolKey.objects.filter(is_active=False).update(private_key_encrypted="")


def decrypt_tool_keys(apps: Apps, schema_editor: object) -> None:
    """Restore the active private key as PEM text so the previous release can sign.

    Args:
        apps: Historical model registry for this migration state.
        schema_editor: Unused; accepted for the RunPython signature.

    Raises:
        RuntimeError: If the key cannot be decrypted with ENGAGE_SECRETS_KEY.
    """
    ToolKey = apps.get_model("lti", "ToolKey")
    for key in ToolKey.objects.exclude(private_key_encrypted=""):
        try:
            key.private_key_encrypted = secret_store.decrypt(key.private_key_encrypted)
        except secret_store.SecretStoreError as err:
            raise RuntimeError(
                f"Rollback stopped: the LTI signing key cannot be decrypted. {err.detail} Restore "
                "the ENGAGE_SECRETS_KEY that encrypted it, or run engage_rotate_tool_key to "
                "replace it, then migrate back again."
            ) from None
        key.save(update_fields=["private_key_encrypted"])


class Migration(migrations.Migration):
    """Rename the private key column and encrypt its contents."""

    dependencies = [
        ("lti", "0017_eventlineitem_resource_link_uniqueness"),
    ]

    operations = [
        # Renaming first locks the table until the transaction ends, so a process that still runs
        # the previous release cannot add a plain key between the two steps.
        migrations.RenameField(
            model_name="toolkey",
            old_name="private_key_pem",
            new_name="private_key_encrypted",
        ),
        migrations.AlterField(
            model_name="toolkey",
            name="private_key_encrypted",
            field=models.TextField(blank=True, default="", editable=False),
        ),
        migrations.RunPython(encrypt_tool_keys, decrypt_tool_keys),
    ]

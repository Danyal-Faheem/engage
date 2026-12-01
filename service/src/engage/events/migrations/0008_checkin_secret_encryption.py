"""Encrypt event check-in PINs at rest and add the encrypted room-code secret.

Existing plaintext PINs (six digits) are encrypted under ENGAGE_SECRETS_KEY, and every event gets a
room-code secret. The data step fails before changing anything when a PIN needs encrypting and no
usable key is configured, so an upgrade never leaves a PIN the server cannot read.
"""

from __future__ import annotations

import base64
import secrets

from django.apps.registry import Apps
from django.db import migrations, models

from engage import secret_store


def _new_secret_token() -> str:
    """Create an encrypted room-code secret for one event.

    Returns:
        A Fernet token of 32 random bytes, base64-encoded.
    """
    raw = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    return secret_store.encrypt(raw)


def encrypt_checkin_values(apps: Apps, schema_editor: object) -> None:
    """Encrypt plaintext PINs and give every event a room-code secret.

    Args:
        apps: Historical model registry for this migration state.
        schema_editor: Unused; accepted for the RunPython signature.

    Raises:
        RuntimeError: If a PIN is stored in plaintext and ENGAGE_SECRETS_KEY is missing or invalid.
    """
    Event = apps.get_model("events", "Event")
    events = list(Event.objects.only("pk", "checkin_pin", "checkin_secret"))
    needs_encryption = [event for event in events if event.checkin_pin.isdigit()]
    problem = secret_store.key_problem()
    if needs_encryption and problem is not None:
        raise RuntimeError(
            f"Upgrade stopped: {len(needs_encryption)} event check-in PIN(s) must be encrypted, "
            f"but {problem.detail} Set ENGAGE_SECRETS_KEY (see docs/configuration.md), "
            "then run migrate again."
        )
    for event in events:
        changed: list[str] = []
        if event.checkin_pin.isdigit():
            event.checkin_pin = secret_store.encrypt(event.checkin_pin)
            changed.append("checkin_pin")
        if problem is None and not event.checkin_secret:
            event.checkin_secret = _new_secret_token()
            changed.append("checkin_secret")
        if changed:
            event.save(update_fields=changed)


def decrypt_checkin_values(apps: Apps, schema_editor: object) -> None:
    """Restore plaintext PINs so the previous release can read them.

    Args:
        apps: Historical model registry for this migration state.
        schema_editor: Unused; accepted for the RunPython signature.
    """
    Event = apps.get_model("events", "Event")
    for event in Event.objects.only("pk", "checkin_pin").exclude(checkin_pin=""):
        if event.checkin_pin.isdigit():
            continue
        event.checkin_pin = secret_store.decrypt(event.checkin_pin)
        event.save(update_fields=["checkin_pin"])


class Migration(migrations.Migration):
    """Widen the PIN column, add the room-code secret and encrypt existing values."""

    dependencies = [
        ("events", "0007_alter_calendarfeedtoken_token_hash_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="event",
            name="checkin_pin",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="event",
            name="checkin_secret",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.RunPython(encrypt_checkin_values, decrypt_checkin_values),
    ]

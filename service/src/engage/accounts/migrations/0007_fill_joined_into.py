"""Link the accounts that were joined to another account of the same person before this release.

A launch-only account that was joined to the account the person signs in with stayed as a closed
row, and only the audit log said which account that was. Its entries are deleted after some time,
so a join that has none any more is not found.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from django.db import migrations

ACCOUNTS_PER_UPDATE = 500


def fill_joined_into(apps: Any, schema_editor: Any) -> None:
    """Set the link from the audit entries of the joins. Rerunning changes nothing.

    An account that is open again or was erased is not linked. Neither is one with an address, staff
    rights or a sign-in: a join leaves none of these, so staff opened it again for someone. The
    reverse is a no-op, because reversing the migration before this one removes the column.

    Args:
        apps: The migration state registry, with the historical models.
        schema_editor: Unused. Django passes the schema editor to every migration callable.
    """
    users = apps.get_model("accounts", "User").objects
    entries = apps.get_model("audit", "AuditEvent").objects.filter(action="identity.linked")
    # A first launch writes the same entry, without another account in it.
    joined_into = {
        UUID(old): UUID(user)
        for old, user in entries.order_by("at").values_list(
            "changes__adopted_from_user_id", "changes__user_id"
        )
        if old and user
    }
    old_accounts = list(joined_into)
    for start in range(0, len(old_accounts), ACCOUNTS_PER_UPDATE):
        accounts = list(
            users.filter(
                pk__in=old_accounts[start : start + ACCOUNTS_PER_UPDATE],
                is_active=False,
                deleted_at__isnull=True,
                joined_into__isnull=True,
                email__isnull=True,
                is_staff=False,
                provider_accounts__isnull=True,
                lti_identities__isnull=True,
            )
        )
        wanted = {joined_into[account.pk] for account in accounts}
        known = set(users.filter(pk__in=wanted).values_list("pk", flat=True))
        linked = [account for account in accounts if joined_into[account.pk] in known]
        for account in linked:
            account.joined_into_id = joined_into[account.pk]
        users.bulk_update(linked, ["joined_into"])


class Migration(migrations.Migration):
    """Fill the link between joined accounts."""

    dependencies = [
        ("accounts", "0006_user_joined_into"),
        ("audit", "0001_initial"),
        ("identity", "0002_relations"),
        ("lti", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(fill_joined_into, migrations.RunPython.noop),
    ]

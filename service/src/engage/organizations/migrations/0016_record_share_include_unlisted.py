"""Add the choice to show unlisted clubs and members-only events on a shared record.

Links that already exist get the field's default, so they leave those items out from now on.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0015_club_details"),
    ]

    operations = [
        migrations.AddField(
            model_name="recordshare",
            name="include_unlisted",
            field=models.BooleanField(default=False),
        ),
    ]

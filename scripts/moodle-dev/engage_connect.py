"""Create the Moodle login provider and connector in Engage. Run through ``manage.py shell``.

Environment: ``MOODLE_BASE_URL``, ``ENGAGE_DEV_PROVIDER_ID`` (the UUID given to ``provision.php``)
and ``ENGAGE_DEV_OAUTH_CLIENT_ID``. Only the names of the secret environment variables are stored
(``ENGAGE_MOODLE_OAUTH_SECRET`` and ``ENGAGE_CONNECTOR_MOODLE_TOKEN``), never their values.
Idempotent.
"""

import datetime
import os

from engage.connectors.models import Connector
from engage.identity.models import LoginProvider
from engage.lti.models import LTIRegistration

base_url = os.environ["MOODLE_BASE_URL"]
registration = (
    LTIRegistration.objects.filter(
        source="dynamic", platform_family="moodle", issuer=base_url, enabled=True
    )
    .order_by("-created_at")
    .first()
)
assert registration is not None, "no approved Moodle registration"

provider, _ = LoginProvider.objects.update_or_create(
    id=os.environ["ENGAGE_DEV_PROVIDER_ID"],
    defaults={
        "kind": "moodle",
        "name": "Moodle (local dev)",
        "base_url": base_url,
        "client_id": os.environ["ENGAGE_DEV_OAUTH_CLIENT_ID"],
        "client_secret_env": "ENGAGE_MOODLE_OAUTH_SECRET",
        "enabled": True,
    },
)
connector, _ = Connector.objects.update_or_create(
    kind="moodle",
    base_url=base_url,
    defaults={
        "name": "Moodle (local dev)",
        "client_secret_env": "ENGAGE_CONNECTOR_MOODLE_TOKEN",
        "registration": registration,
        "login_provider": provider,
        # Short so a launching user is reconciled into the course space within a minute or two.
        "sync_interval": datetime.timedelta(minutes=1),
    },
)
print(f"connector {connector.id} provider {provider.id}")

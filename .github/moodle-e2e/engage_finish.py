"""Approve the Moodle registration and create the connector. Run through ``manage.py shell``.

Environment: ``MOODLE_BASE_URL`` is the Moodle wwwroot. Prints one JSON document with the ids the
later steps need. No secret is printed.
"""

import json
import os

from django.contrib.auth import get_user_model

from engage.connectors.models import Connector
from engage.lti.models import LTIRegistration
from engage.lti.services import approve_registration

staff = get_user_model().objects.get(email="e2e-staff@example.com")
registration = (
    LTIRegistration.objects.filter(source="dynamic", platform_family="moodle")
    .order_by("-created_at")
    .first()
)
assert registration is not None, "Moodle did not complete the dynamic registration"
assert registration.enabled is False, "a dynamic registration must start disabled"
approve_registration(registration, approved_by=staff)
registration.refresh_from_db()
assert registration.enabled is True

connector, _ = Connector.objects.get_or_create(
    name="Moodle e2e",
    defaults={
        "kind": "moodle",
        "base_url": os.environ["MOODLE_BASE_URL"],
        "client_secret_env": "ENGAGE_CONNECTOR_MOODLE_TOKEN",
        "registration": registration,
        "login_provider": None,
    },
)
print(json.dumps({"connector": str(connector.id), "registration": str(registration.id)}))

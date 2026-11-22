"""Approve the dynamically registered Moodle tool. Run through ``manage.py shell``.

Environment: ``ENGAGE_DEV_STAFF_EMAIL`` and ``MOODLE_BASE_URL`` (the issuer). Idempotent.
"""

import os

from django.contrib.auth import get_user_model

from engage.lti.models import LTIRegistration
from engage.lti.services import approve_registration

staff = get_user_model().objects.get(email=os.environ["ENGAGE_DEV_STAFF_EMAIL"])
registration = (
    LTIRegistration.objects.filter(
        source="dynamic", platform_family="moodle", issuer=os.environ["MOODLE_BASE_URL"]
    )
    .order_by("-created_at")
    .first()
)
assert registration is not None, "Moodle did not complete the dynamic registration"
if not registration.enabled:
    approve_registration(registration, approved_by=staff, supersede_same_issuer=True)
    registration.refresh_from_db()
assert registration.enabled is True
print("approved")

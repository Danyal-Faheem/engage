"""Create the Engage staff user and a registration invite; print one marker or the invite URL.

Run with ``manage.py shell < engage_prepare.py``. Environment: ``ENGAGE_DEV_STAFF_EMAIL``,
``ENGAGE_DEV_STAFF_PASSWORD`` and ``MOODLE_BASE_URL`` (the issuer). Prints ``REGISTERED`` when an
enabled Moodle registration for that issuer already exists, otherwise the invite URL, which is a
live secret: the caller keeps it in a mode-600 file and never logs it.
"""

import os

from django.contrib.auth import get_user_model

from engage.lti.models import LTIRegistration
from engage.lti.services import create_registration_invite, registration_invite_url

user_model = get_user_model()
staff, _ = user_model.objects.get_or_create(
    email=os.environ["ENGAGE_DEV_STAFF_EMAIL"],
    defaults={"is_staff": True, "is_superuser": True},
)
staff.is_staff = True
staff.is_superuser = True
staff.set_password(os.environ["ENGAGE_DEV_STAFF_PASSWORD"])
staff.save()

if LTIRegistration.objects.filter(
    platform_family="moodle", issuer=os.environ["MOODLE_BASE_URL"], enabled=True
).exists():
    print("REGISTERED")
else:
    _, token = create_registration_invite(staff, note="local moodle dev", login_provider=None)
    print(registration_invite_url(token))

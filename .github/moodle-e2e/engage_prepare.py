"""Create the Engage staff user and a registration invite; print only the invite URL.

Run with ``manage.py shell < engage_prepare.py``. The invite URL is a secret, so the caller must
keep stdout out of logs (the e2e driver writes it to a file and masks it).
"""

import os

from django.contrib.auth import get_user_model

from engage.lti.services import create_registration_invite, registration_invite_url

user_model = get_user_model()
staff, _ = user_model.objects.get_or_create(
    email="e2e-staff@example.com", defaults={"is_staff": True, "is_superuser": True}
)
staff.is_staff = True
staff.is_superuser = True
staff.set_password(os.environ["ENGAGE_E2E_STAFF_PASSWORD"])
staff.save()
_, token = create_registration_invite(staff, note="moodle e2e", login_provider=None)
print(registration_invite_url(token))

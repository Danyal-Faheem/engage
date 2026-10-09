import uuid

import pytest
from django.urls import reverse

from engage.accounts.models import User


def test_healthz(client):
    response = client.get(reverse("healthz"))

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_user_uses_a_uuid_and_unusable_default_password():
    user = User.objects.create_user(display_name="LTI learner")

    assert isinstance(user.pk, uuid.UUID)
    assert not user.has_usable_password()

"""Calendar feed links: showing the URL again, turning it off, and re-encrypting kept copies."""

from __future__ import annotations

import hashlib
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from engage import secret_store
from engage.accounts.models import User
from engage.events.models import CalendarFeedToken
from engage.events.services import revealed_calendar_feed_token, rotate_calendar_feed_token

LINK_PATH = "/api/v1/me/calendar-token/"
REVOKE_PATH = "/api/v1/me/calendar-token/revoke/"
FEED_PATH = "/api/v1/me/calendar.ics"
NO_STORE = "private, no-cache, no-store, must-revalidate"


@pytest.fixture
def learner(db: None) -> User:
    """Return an ordinary learner."""
    return User.objects.create_user(email="learner-cal@example.edu", display_name="Learner")


@pytest.fixture
def learner_api(learner: User) -> APIClient:
    """Return an API client signed in as the learner."""
    client = APIClient()
    client.force_authenticate(user=learner)
    return client


# Show the link again after reload.


@pytest.mark.django_db
def test_link_url_is_shown_again_after_reload(learner_api: APIClient, learner: User) -> None:
    """A created link stays visible after reload, and only its encrypted copy is stored."""
    created = learner_api.post(LINK_PATH).json()
    assert created["active"] is True
    raw_token = created["token"]
    assert created["feed_path"] == f"{FEED_PATH}?token={raw_token}"

    row = CalendarFeedToken.objects.get(user=learner, revoked_at__isnull=True)
    assert row.token_hash == hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    assert row.token_encrypted
    assert raw_token not in row.token_encrypted

    response = learner_api.get(LINK_PATH)
    assert response.status_code == 200
    assert response.json() == created
    assert response["Cache-Control"] == NO_STORE


@pytest.mark.django_db
def test_legacy_token_without_copy_returns_no_url(learner_api: APIClient, learner: User) -> None:
    """A token made before the encrypted copy existed is active but shows no URL.

    Its link still works, so the owner can keep using it until they create a new one.
    """
    raw_token, _ = rotate_calendar_feed_token(learner)
    CalendarFeedToken.objects.filter(user=learner).update(token_encrypted="")

    body = learner_api.get(LINK_PATH).json()
    assert body == {"active": True, "token": None, "feed_path": None}
    assert APIClient().get(f"{FEED_PATH}?token={raw_token}").status_code == 200


@pytest.mark.django_db
def test_missing_key_keeps_the_one_time_url(
    learner_api: APIClient, learner: User, settings: Any
) -> None:
    """Without ENGAGE_SECRETS_KEY the URL is returned once, as before, and the link still works."""
    settings.ENGAGE_SECRETS_KEYS = ()

    created = learner_api.post(LINK_PATH)
    assert created.status_code == 200
    raw_token = created.json()["token"]
    assert raw_token
    row = CalendarFeedToken.objects.get(user=learner, revoked_at__isnull=True)
    assert row.token_encrypted == ""

    assert learner_api.get(LINK_PATH).json() == {"active": True, "token": None, "feed_path": None}
    assert APIClient().get(f"{FEED_PATH}?token={raw_token}").status_code == 200


@pytest.mark.django_db
def test_copy_under_a_lost_key_shows_no_url_and_does_not_fail(
    learner_api: APIClient, learner: User, settings: Any
) -> None:
    """A copy the configured keys cannot open gives no URL, not a server error."""
    learner_api.post(LINK_PATH)
    settings.ENGAGE_SECRETS_KEYS = (secret_store.generate_key(),)

    response = learner_api.get(LINK_PATH)
    assert response.status_code == 200
    assert response.json()["token"] is None
    assert response.json()["active"] is True


@pytest.mark.django_db
def test_copy_that_does_not_match_the_stored_hash_is_not_shown(learner: User) -> None:
    """A copy that decrypts to a different token is never returned."""
    _, row = rotate_calendar_feed_token(learner)
    row.token_encrypted = secret_store.encrypt("a-different-token")
    row.save(update_fields=["token_encrypted"])

    assert revealed_calendar_feed_token(row) is None


# Revoke, rotate and access checks.


@pytest.mark.django_db
def test_revoke_turns_the_link_off_and_the_feed_returns_401(
    learner_api: APIClient, learner: User
) -> None:
    """Revoking deactivates the link without issuing a new one, and its URL then returns 401."""
    raw_token = learner_api.post(LINK_PATH).json()["token"]

    response = learner_api.post(REVOKE_PATH)
    assert response.status_code == 200
    assert response.json() == {"active": False, "token": None, "feed_path": None}
    assert learner_api.get(LINK_PATH).json()["active"] is False
    assert APIClient().get(f"{FEED_PATH}?token={raw_token}").status_code == 401

    row = CalendarFeedToken.objects.get(user=learner)
    assert row.revoked_at is not None
    assert row.token_encrypted == ""
    assert not CalendarFeedToken.objects.filter(user=learner, revoked_at__isnull=True).exists()


@pytest.mark.django_db
def test_revoke_without_an_active_link_is_a_no_op(learner_api: APIClient, learner: User) -> None:
    """Revoking twice, or with no link, succeeds and changes nothing."""
    assert learner_api.post(REVOKE_PATH).status_code == 200
    assert learner_api.post(REVOKE_PATH).json()["active"] is False
    assert not CalendarFeedToken.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_a_new_link_after_revoke_works(learner_api: APIClient, learner: User) -> None:
    """Creating a link after revoking gives a working link that can be shown again."""
    learner_api.post(LINK_PATH)
    learner_api.post(REVOKE_PATH)
    created = learner_api.post(LINK_PATH).json()

    assert learner_api.get(LINK_PATH).json() == created
    assert APIClient().get(f"{FEED_PATH}?token={created['token']}").status_code == 200


@pytest.mark.django_db
def test_rotate_replaces_the_link_and_the_old_url_stops(
    learner_api: APIClient, learner: User
) -> None:
    """Rotating issues a new URL, shows it after reload, and the old URL returns 401."""
    old = learner_api.post(LINK_PATH).json()["token"]
    new = learner_api.post(LINK_PATH).json()

    assert new["token"] != old
    assert learner_api.get(LINK_PATH).json()["token"] == new["token"]
    assert APIClient().get(f"{FEED_PATH}?token={old}").status_code == 401
    assert APIClient().get(f"{FEED_PATH}?token={new['token']}").status_code == 200


@pytest.mark.django_db
def test_link_endpoints_require_sign_in() -> None:
    """Anonymous callers cannot read, create or revoke a feed link."""
    anonymous = APIClient()
    assert anonymous.get(LINK_PATH).status_code in (401, 403)
    assert anonymous.post(LINK_PATH).status_code in (401, 403)
    assert anonymous.post(REVOKE_PATH).status_code in (401, 403)


# Re-encryption on key rotation.

KEY_A = secret_store.generate_key()
KEY_B = secret_store.generate_key()


@pytest.mark.django_db
def test_key_rotation_keeps_the_link_showable(learner: User, settings: Any) -> None:
    """Re-encrypting under a new key keeps the URL available once the old key is removed."""
    settings.ENGAGE_SECRETS_KEYS = (KEY_A,)
    raw_token, _ = rotate_calendar_feed_token(learner)

    settings.ENGAGE_SECRETS_KEYS = (KEY_B, KEY_A)
    call_command("engage_reencrypt_secrets", stdout=StringIO())

    settings.ENGAGE_SECRETS_KEYS = (KEY_B,)
    row = CalendarFeedToken.objects.get(user=learner, revoked_at__isnull=True)
    assert revealed_calendar_feed_token(row) == raw_token


@pytest.mark.django_db
def test_key_rotation_clears_a_copy_it_cannot_open_instead_of_failing(
    learner: User, settings: Any
) -> None:
    """A calendar copy that cannot be opened is cleared, and the rotation still completes."""
    settings.ENGAGE_SECRETS_KEYS = (KEY_A,)
    rotate_calendar_feed_token(learner)
    settings.ENGAGE_SECRETS_KEYS = (secret_store.generate_key(), KEY_B)
    out = StringIO()
    call_command("engage_reencrypt_secrets", stdout=out)

    row = CalendarFeedToken.objects.get(user=learner, revoked_at__isnull=True)
    assert row.token_encrypted == ""
    assert "re-encrypted 0 stored secret(s)." in out.getvalue()


# Rate limits for bad links.


@pytest.mark.django_db
def test_bad_links_share_one_budget_per_address(learner: User, settings: Any) -> None:
    """Made-up, revoked and missing tokens from one address are counted together.

    IPv6 addresses in one /64 count as one address. Another address has its own budget.
    """
    settings.ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS = "3/min"
    revoked, _ = rotate_calendar_feed_token(learner)
    rotate_calendar_feed_token(learner)
    client = APIClient(REMOTE_ADDR="2001:db8:0:1::a")
    assert client.get(f"{FEED_PATH}?token=made-up").status_code == 401
    assert client.get(f"{FEED_PATH}?token={revoked}").status_code == 401
    assert client.get(FEED_PATH).status_code == 401

    neighbour = APIClient(REMOTE_ADDR="2001:db8:0:1::b")
    refused = neighbour.get(f"{FEED_PATH}?token=another-made-up")

    assert refused.status_code == 429
    assert 1 <= int(refused["Retry-After"]) <= 60
    elsewhere = APIClient(REMOTE_ADDR="2001:db8:0:2::a")
    assert elsewhere.get(f"{FEED_PATH}?token=made-up").status_code == 401


@pytest.mark.django_db
def test_bad_links_never_stop_working_ones_from_the_same_address(
    learner: User, settings: Any
) -> None:
    """A campus behind one address keeps its calendars when someone there sends bad links.

    Working links use nothing from the address budget, and the public feeds keep their own.
    """
    settings.ENGAGE_PUBLIC_CALENDAR = True
    settings.ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS = "1/min"
    working, _ = rotate_calendar_feed_token(learner)
    client = APIClient()
    for _ in range(3):
        assert client.get(f"{FEED_PATH}?token={working}").status_code == 200
    assert client.get(f"{FEED_PATH}?token=made-up").status_code == 401
    assert client.get(f"{FEED_PATH}?token=made-up").status_code == 429

    assert client.get(f"{FEED_PATH}?token={working}").status_code == 200
    assert client.get("/api/v1/calendar/campus.ics").status_code == 200

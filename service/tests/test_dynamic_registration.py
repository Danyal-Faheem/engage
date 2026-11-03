"""LTI Advantage Dynamic Registration, tool side: invites, registration, the page, and approval."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from engage.accounts.models import User
from engage.lti.models import LTIRegistration, RegistrationInvite
from engage.lti.services import (
    INVITE_TTL,
    _digest,
    create_registration_invite,
    find_valid_invite,
)

# ---------------------------------------------------------------------------------------------
# Invites
# ---------------------------------------------------------------------------------------------


@pytest.fixture
def staff(db: None) -> User:
    """Return a staff user who mints invites."""
    return User.objects.create_user(email="staff@campus.edu", is_staff=True)


def test_invite_stores_only_the_token_digest(staff: User) -> None:
    """The plaintext token is returned once and only its SHA-256 digest is stored."""
    invite, token = create_registration_invite(staff, note="Moodle production")

    stored = RegistrationInvite.objects.get(pk=invite.pk)
    assert stored.token_hash == _digest(token)
    assert re.fullmatch(r"[0-9a-f]{64}", stored.token_hash)
    for field in stored._meta.fields:
        assert token not in str(getattr(stored, field.name)), field.name
    assert len(token) >= 43  # 256 bits, urlsafe-base64


def test_invite_tokens_are_unique_and_expire_in_24_hours(staff: User) -> None:
    """Each invite gets its own token and a 24 hour life."""
    now = timezone.now()
    first, first_token = create_registration_invite(staff, now=now)
    _, second_token = create_registration_invite(staff, now=now)

    assert first_token != second_token
    assert first.expires_at == now + timedelta(hours=24) == now + INVITE_TTL


def test_find_valid_invite_accepts_only_unconsumed_unexpired_invites(staff: User) -> None:
    """A lookup by token fails for an unknown, expired or consumed invite."""
    invite, token = create_registration_invite(staff)
    assert find_valid_invite(token) == invite
    assert find_valid_invite("not-a-token") is None
    assert find_valid_invite("") is None
    assert find_valid_invite("x" * 5000) is None

    invite.consumed_at = timezone.now()
    invite.save(update_fields=["consumed_at"])
    assert find_valid_invite(token) is None

    invite.consumed_at = None
    invite.expires_at = timezone.now() - timedelta(seconds=1)
    invite.save(update_fields=["consumed_at", "expires_at"])
    assert find_valid_invite(token) is None


def test_invite_string_never_includes_the_token(staff: User) -> None:
    """Logging or displaying an invite cannot leak its token or digest."""
    invite, token = create_registration_invite(staff, note="Canvas")

    assert token not in str(invite)
    assert invite.token_hash not in str(invite)


# ---------------------------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_migration_0006_keeps_existing_registrations_manual_and_enabled() -> None:
    """Upgrading keeps every registration as it was, marked manual and still enabled."""
    before = [("lti", "0005_remove_toolkey_lti_tool_key_single_active_and_more")]
    executor = MigrationExecutor(connection)
    executor.migrate(before)
    try:
        old_registration = executor.loader.project_state(before).apps.get_model(
            "lti", "LTIRegistration"
        )
        old_registration.objects.create(
            issuer="https://lms.example.edu",
            client_id="upgrade-client",
            auth_login_url="https://lms.example.edu/auth",
            auth_token_url="https://lms.example.edu/token",
            platform_jwks_url="https://lms.example.edu/jwks",
        )
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())

    upgraded = LTIRegistration.objects.get(client_id="upgrade-client")
    assert upgraded.enabled is True
    assert upgraded.source == LTIRegistration.Source.MANUAL
    assert upgraded.platform_family == ""
    assert upgraded.platform_version == ""
    assert upgraded.registration_client_uri == ""
    LTIRegistration.objects.all().delete()

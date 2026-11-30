"""Session handling during account erasure and the expired-session purge."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from engage.accounts.management.commands import engage_purge_expired
from engage.accounts.models import User
from engage.accounts.privacy import erase_user


@pytest.mark.django_db
def test_erased_user_sessions_stop_authenticating() -> None:
    """Every existing session of an erased account is rejected on the next request.

    Erasure sets is_active to False and an unusable password, which invalidates the session
    auth hash, so no per-session delete is needed.
    """
    staff = User.objects.create_user(
        email="staff-session@example.edu", display_name="Staff", is_staff=True
    )
    user = User.objects.create_user(
        email="session-user@example.edu", display_name="Session", password="test-password-123"
    )
    first = Client()
    first.force_login(user)
    second = Client()
    second.force_login(user)
    assert first.get("/api/v1/auth/me/").status_code == 200

    erase_user(user, requested_by=staff, reason="admin_action")

    assert first.get("/api/v1/auth/me/").status_code == 403
    assert second.get("/api/v1/auth/me/").status_code == 403


@pytest.mark.django_db
def test_erasure_does_not_scan_the_session_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """Erasure never enumerates sessions, so its cost does not grow with the session table."""
    user = User.objects.create_user(email="no-scan@example.edu", display_name="No scan")

    def forbidden_scan(*args: object, **kwargs: object) -> None:
        raise AssertionError("erase_user must not scan the session table")

    monkeypatch.setattr(Session.objects, "all", forbidden_scan)

    erase_user(user, reason="no_scan")

    user.refresh_from_db()
    assert user.deleted_at is not None


@pytest.mark.django_db
def test_purge_expired_removes_only_expired_sessions_and_respects_dry_run() -> None:
    """engage_purge_expired deletes sessions past their expiry, and only when not a dry run."""
    now = timezone.now()
    Session.objects.create(
        session_key="expired-session-a", session_data="x", expire_date=now - timedelta(hours=1)
    )
    Session.objects.create(
        session_key="expired-session-b", session_data="x", expire_date=now - timedelta(minutes=5)
    )
    Session.objects.create(
        session_key="live-session", session_data="x", expire_date=now + timedelta(hours=1)
    )

    dry_out = StringIO()
    call_command("engage_purge_expired", "--dry-run", stdout=dry_out)
    assert "[DRY-RUN] Session: 2 row(s) would be purged." in dry_out.getvalue()
    assert Session.objects.filter(session_key__startswith="expired-session").count() == 2

    out = StringIO()
    call_command("engage_purge_expired", stdout=out)
    assert "Session: 2 row(s) purged." in out.getvalue()
    assert not Session.objects.filter(session_key__startswith="expired-session").exists()
    assert Session.objects.filter(session_key="live-session").exists()


@pytest.mark.django_db
def test_purge_expired_deletes_sessions_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Expired sessions are removed in batches of BATCH_SIZE, so every batch is one transaction."""
    now = timezone.now()
    for index in range(3):
        Session.objects.create(
            session_key=f"batch-session-{index}",
            session_data="x",
            expire_date=now - timedelta(hours=index + 1),
        )
    monkeypatch.setattr(engage_purge_expired, "BATCH_SIZE", 1)

    out = StringIO()
    call_command("engage_purge_expired", stdout=out)

    assert "Session: 3 row(s) purged." in out.getvalue()
    assert not Session.objects.filter(session_key__startswith="batch-session").exists()


@pytest.mark.django_db
def test_session_stops_authenticating_when_only_the_password_hash_changes() -> None:
    """A session is refused by its auth hash alone, while the account stays active.

    The erasure test above changes is_active and the password together, so it cannot show which
    change refused the session. Here is_active stays True, so only the session auth hash check can
    reject it. A fresh login for the same active account still succeeds, which shows the account
    itself is still valid.
    """
    user = User.objects.create_user(
        email="hash-only@example.edu", display_name="Hash only", password="test-password-123"
    )
    existing = Client()
    existing.force_login(user)
    assert existing.get("/api/v1/auth/me/").status_code == 200

    user.set_unusable_password()
    user.save(update_fields=["password"])
    user.refresh_from_db()
    assert user.is_active is True

    assert existing.get("/api/v1/auth/me/").status_code == 403

    fresh = Client()
    fresh.force_login(user)
    assert fresh.get("/api/v1/auth/me/").status_code == 200

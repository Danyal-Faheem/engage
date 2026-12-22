"""The migration that takes the submitter's name out of founder notices stored before the fix."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from django.apps import apps as global_apps

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.notifications.models import Notification, OutboundEmail
from engage.notifications.services import notify, process_next_outbound_email

MIGRATION_MODULE = "engage.notifications.migrations.0015_remove_names_from_founder_notices"
NEW_TEXT = (
    "You were named a founder of this club. "
    "Open the application in Engage to see its founders and confirm."
)


def _run_migration() -> None:
    """Run the migration's callable against the current models."""
    module = importlib.import_module(MIGRATION_MODULE)
    module.remove_names_from_founder_notices(global_apps, None)


def _old_notice(reader: User, sender_name: str, club: str) -> tuple[Notification, OutboundEmail]:
    """Store a founder notice the way it was written while it still named the sender.

    Args:
        reader: The person who was named a founder.
        sender_name: The submitter's display name at that time.
        club: The proposed club name.

    Returns:
        The inbox row and the queued email.
    """
    subject = f"Confirm you're a founder of {club[:80]}"
    notify(
        reader,
        "club_application",
        title=subject,
        body=f"{sender_name} named you a founder of {club}. Confirm it in Engage.",
        url="/club-applications/1e0a5a0e-0000-4000-8000-000000000000",
        email_subject=subject,
    )
    return Notification.objects.latest("created_at"), OutboundEmail.objects.latest("created_at")


@pytest.fixture
def reader(db: None) -> User:
    """The person who was named a founder."""
    return User.objects.create_user(email="founder-reader@example.edu", display_name="Kim Reader")


@pytest.mark.django_db
def test_old_founder_notices_lose_the_name_of_live_and_erased_senders(reader: User) -> None:
    erased = User.objects.create_user(email="founder-gone@example.edu", display_name="Pat Gone")
    rows = [
        _old_notice(reader, "Pat Gone", "Chess"),
        _old_notice(reader, "Alex named you a founder of", "A club. " + "x" * 200),
        _old_notice(reader, "", "Confirm you're a founder of Go"),
    ]
    sent = rows[0][1]
    OutboundEmail.objects.filter(pk=sent.pk).update(status=OutboundEmail.Status.SENT)
    sent.refresh_from_db()
    erase_user(erased, reason="gdpr_test")

    _run_migration()
    _run_migration()

    for notice, email in rows:
        title, updated_at = notice.title, email.updated_at
        notice.refresh_from_db()
        email.refresh_from_db()
        assert notice.body == NEW_TEXT
        assert email.text == NEW_TEXT
        assert notice.title == email.subject == title
        # The purge counts from this date, so the change must not restart it.
        assert email.updated_at == updated_at


@pytest.mark.django_db
def test_other_notices_keep_their_text_even_when_they_hold_the_same_name(reader: User) -> None:
    kept: list[tuple[str, str, str]] = [
        (
            "club_application",
            "Pat Gone Club was not approved",
            "Staff declined Pat Gone Club. Pat Gone named you a founder of two clubs.",
        ),
        (
            "club_application",
            "Confirm you're a founder of Go was not approved",
            "Staff declined Confirm you're a founder of Go. Ask Pat Gone.",
        ),
        (
            "announcement",
            "Confirm you're a founder of Chess",
            "Pat Gone named you a founder of Chess. Confirm it in Engage.",
        ),
    ]
    for kind, title, body in kept:
        notify(reader, kind, title=title, body=body, url="/clubs")

    _run_migration()

    assert set(Notification.objects.values_list("kind", "title", "body")) == set(kept)
    assert set(OutboundEmail.objects.values_list("kind", "subject", "text")) == set(kept)


@pytest.mark.django_db
def test_an_email_being_sent_during_the_upgrade_does_not_bring_the_name_back(
    reader: User, monkeypatch: pytest.MonkeyPatch, mailoutbox: list[Any]
) -> None:
    """The worker read the old text before the change. A failed send is retried with the new one."""
    _, email = _old_notice(reader, "Pat Gone", "Chess")

    def fail_after_the_migration(self: Any, *args: Any, **kwargs: Any) -> int:
        _run_migration()
        raise OSError("mail server went away")

    with monkeypatch.context() as patched:
        patched.setattr("django.core.mail.EmailMultiAlternatives.send", fail_after_the_migration)
        process_next_outbound_email("worker-1")

    email.refresh_from_db()
    assert email.status == OutboundEmail.Status.QUEUED
    assert email.text == NEW_TEXT
    process_next_outbound_email("worker-1", now=email.not_before)
    assert [message.body for message in mailoutbox] == [NEW_TEXT]

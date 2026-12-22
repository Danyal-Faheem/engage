"""The first-run checklist: when each item is done, and who may say so."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.db import DatabaseError
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.audit.models import AuditEvent
from engage.connectors.models import Connector, SyncJob
from engage.health.checklist import (
    CHECKLIST,
    MANUAL_KEYS,
    ItemStatus,
    acknowledge_item,
    checklist_status,
    unacknowledge_item,
)
from engage.health.models import SetupAcknowledgement
from engage.health.services import all_checks
from engage.identity.models import LoginProvider
from engage.jobs.models import Job
from engage.lti.models import LTIDeployment, LTIRegistration
from engage.notifications.models import OutboundEmail
from engage.notifications.push import generate_vapid_keys
from engage.organizations.models import Organization, Term

pytestmark = pytest.mark.django_db

DOCS = Path(__file__).parents[2] / "docs"


def _status(key: str) -> ItemStatus:
    """Return one item of the checklist as it is now."""
    [status] = [status for status in checklist_status() if status.item.key == key]
    return status


def _registration(**fields: Any) -> LTIRegistration:
    """Create an LTI registration."""
    return LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        **fields,
    )


def _connector(**fields: Any) -> Connector:
    """Create an Open edX connector."""
    return Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Campus LMS",
        base_url="https://lms.example.edu",
        client_id="engage",
        client_secret_env="TEST_HEALTH_SECRET",
        **fields,
    )


def _provider(settings: Any) -> None:
    """Enable a login provider."""
    LoginProvider.objects.create(
        kind="openedx", name="LMS", base_url="https://lms.example.edu", client_id="engage"
    )


def _deployment(settings: Any) -> None:
    """Deploy the LTI tool in an LMS."""
    LTIDeployment.objects.create(registration=_registration(), deployment_id="1")


def _https_address(settings: Any) -> None:
    """Set the public address."""
    settings.ENGAGE_PUBLIC_BASE_URL = "https://engage.example.edu"


def _utc_on_purpose(settings: Any) -> None:
    """Choose UTC, which counts as a choice."""
    settings.ENGAGE_TIME_ZONE = "UTC"


def _sent_email(settings: Any) -> None:
    """Send an email."""
    OutboundEmail.objects.create(
        to="a@example.edu", subject="Hi", text="Hi", status="sent", sent_at=timezone.now()
    )


def _vapid_keys(settings: Any) -> None:
    """Turn on web push."""
    public, private = generate_vapid_keys()
    settings.ENGAGE_VAPID_PUBLIC_KEY = public
    settings.ENGAGE_VAPID_PRIVATE_KEY = private
    settings.ENGAGE_VAPID_SUBJECT = "mailto:it@example.edu"


def _colour(settings: Any) -> None:
    """Set the campus colour."""
    settings.ENGAGE_BRAND_PRIMARY_COLOR = "#112233"


def _term(settings: Any) -> None:
    """Add a term that covers today."""
    today = timezone.localdate()
    Term.objects.create(
        name="Autumn", starts_on=today - timedelta(days=1), ends_on=today + timedelta(days=1)
    )


def _club(settings: Any) -> None:
    """Add an active club."""
    Organization.objects.create(name="Chess Club", slug="chess")


@pytest.mark.parametrize(
    ("key", "do"),
    [
        ("sign_in", _provider),
        ("lms", _deployment),
        ("public_url", _https_address),
        ("timezone", _utc_on_purpose),
        ("email", _sent_email),
        ("push", _vapid_keys),
        ("branding", _colour),
        ("term", _term),
        ("clubs", _club),
    ],
)
def test_an_item_is_done_once_it_is_set_up(
    key: str, do: Callable[[Any], None], settings: Any
) -> None:
    """Each item starts as something to do and is done after the step it names."""
    settings.DEBUG = False
    settings.ENGAGE_PUBLIC_BASE_URL = "http://engage.example.edu"
    settings.ENGAGE_TIME_ZONE = ""
    settings.ENGAGE_VAPID_PUBLIC_KEY = settings.ENGAGE_VAPID_PRIVATE_KEY = ""
    settings.ENGAGE_BRAND_NAME = "Engage"
    settings.ENGAGE_BRAND_LOGO_URL = settings.ENGAGE_BRAND_PRIMARY_COLOR = ""
    assert _status(key).state == "todo"

    do(settings)

    assert _status(key).state == "done"


def test_items_that_are_switched_off_or_old_do_not_count() -> None:
    """A disabled LMS, an archived club, last month's email and a past term leave work to do."""
    now = timezone.now()
    LTIDeployment.objects.create(registration=_registration(enabled=False), deployment_id="1")
    _connector(enabled=False)
    Organization.objects.create(name="Old club", slug="old", status=Organization.Status.ARCHIVED)
    OutboundEmail.objects.create(
        to="a@example.edu", subject="Hi", text="Hi", status="sent", sent_at=now - timedelta(days=8)
    )
    today = timezone.localdate()
    Term.objects.create(
        name="Past", starts_on=today - timedelta(days=90), ends_on=today - timedelta(days=1)
    )

    for key in ("sign_in", "lms", "clubs", "email", "term"):
        assert _status(key).state == "todo", key


@pytest.mark.parametrize("status", ["failed", "queued"], ids=["gave up", "tries again"])
def test_the_newest_email_decides_whether_email_works(status: str) -> None:
    """An older email that arrived does not hide that the mail server now refuses them."""
    now = timezone.now()
    email = {"to": "a@example.edu", "subject": "Hi", "text": "Hi"}
    OutboundEmail.objects.create(**email, status="sent", sent_at=now - timedelta(days=1))
    OutboundEmail.objects.create(**email)  # waits for its first try, so it says nothing
    assert _status("email").state == "done"

    OutboundEmail.objects.create(**email, status=status, last_error_code="SMTPException")
    assert _status("email").state == "todo"

    OutboundEmail.objects.create(
        **email, status="sent", sent_at=timezone.now() + timedelta(seconds=1)
    )
    assert _status("email").state == "done"


def test_the_worker_is_late_only_when_due_work_waits() -> None:
    """Work that waits for its next try, or for a disabled connector, is not late."""
    now = timezone.now()
    connector = _connector(enabled=False)
    sync = SyncJob.objects.create(
        connector=connector, reason="schedule", not_before=now - timedelta(hours=1)
    )
    job = Job.objects.create(kind="test", not_before=now + timedelta(minutes=10))
    Job.objects.filter(pk=job.pk).update(created_at=now - timedelta(days=1))
    assert _status("worker").state == "done"

    Job.objects.filter(pk=job.pk).update(not_before=now - timedelta(minutes=6))
    assert _status("worker").state == "todo"

    job.delete()
    connector.enabled = True
    connector.save()
    assert _status("worker").state == "todo"
    sync.delete()
    assert _status("worker").state == "done"


def test_an_error_in_one_item_leaves_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page still loads when one of the queries behind the checklist fails."""
    _club(None)

    def broken() -> bool:
        raise DatabaseError("password=SECRET")

    term, clubs = (item for item in CHECKLIST if item.key in {"term", "clubs"})
    monkeypatch.setattr("engage.health.checklist.CHECKLIST", (replace(term, is_done=broken), clubs))

    assert [status.state for status in checklist_status()] == ["unknown", "done"]


def test_staff_mark_a_manual_item_and_take_it_back() -> None:
    """Both steps are in the audit log, and the note is in the export of who wrote it."""
    staff = User.objects.create(display_name="Staff", is_staff=True)
    assert MANUAL_KEYS == ("backups", "privacy_notice", "accessibility_statement")

    acknowledge_item(staff, "backups", "Nightly, to the campus store")
    acknowledge_item(staff, "backups", "Hourly")

    status = _status("backups")
    assert status.state == "done"
    assert status.acknowledgement is not None
    assert status.acknowledgement.note == "Hourly"
    exported = export_user_data(staff)["acted_references"]["setup_acknowledgements"]
    assert [(row["item"], row["note"]) for row in exported] == [("backups", "Hourly")]

    unacknowledge_item(staff, "backups")
    unacknowledge_item(staff, "backups")

    assert _status("backups").state == "todo"
    assert not SetupAcknowledgement.objects.exists()
    events = AuditEvent.objects.filter(action__startswith="setup.").order_by("at", "id")
    assert sorted(event.action for event in events) == [
        "setup.item_acknowledged",
        "setup.item_acknowledged",
        "setup.item_unacknowledged",
    ]
    assert all(event.changes == {"item": "backups"} for event in events)
    assert all(event.actor == staff for event in events)


def test_erasing_who_marked_an_item_clears_the_note_and_keeps_the_mark() -> None:
    """The note can name a person. That the item is done is about the install."""
    staff = User.objects.create(display_name="Sam", is_staff=True)
    colleague = User.objects.create(display_name="Kim", is_staff=True)
    acknowledge_item(staff, "backups", "Ask Sam, sam@example.edu")
    acknowledge_item(colleague, "privacy_notice", "On the campus site")

    erase_user(staff)

    status = _status("backups")
    assert status.state == "done"
    assert status.acknowledgement is not None
    assert status.acknowledgement.note == ""
    assert SetupAcknowledgement.objects.get(key="privacy_notice").note == "On the campus site"


def _anchors(page: str) -> set[str]:
    """Return the link targets that GitHub gives the headings of one docs page."""
    anchors = set()
    fenced = False
    for line in (DOCS / page).read_text().splitlines():
        fenced ^= line.startswith("```")
        if not fenced and re.match(r"#{1,6} ", line):
            title = line.lstrip("#").strip().lower()
            anchors.add(re.sub(r"[^\w\- ]", "", title).replace(" ", "-"))
    return anchors


@pytest.mark.parametrize(
    "doc",
    sorted({check.doc for check in all_checks(network=False)} | {item.doc for item in CHECKLIST}),
)
def test_every_how_to_fix_link_leads_to_a_section_of_the_docs(doc: str) -> None:
    """A renamed page or heading would leave staff without the fix."""
    page, _, anchor = doc.partition("#")
    assert anchor in _anchors(page)

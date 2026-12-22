"""The first-run checklist: what a campus sets up before students use Engage."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal, get_args

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Max
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.services import record
from engage.branding import DEFAULT_NAME
from engage.connectors.models import Connector, SyncJob
from engage.jobs.models import Job
from engage.lti.models import AgsScoreJob, LTIDeployment
from engage.notifications.models import OutboundEmail
from engage.notifications.push import push_enabled
from engage.organizations.models import Organization
from engage.organizations.services import current_term

from .install_checks import check_public_base_url
from .lms_checks import sign_in_is_configured
from .models import SetupAcknowledgement

logger = logging.getLogger(__name__)

# How long due work may wait before the background worker looks stopped.
WORKER_LAG = timedelta(minutes=5)
# How recent the last sent email must be to show that email works.
EMAIL_SENT_WITHIN = timedelta(days=7)

ItemState = Literal["done", "todo", "unknown"]
ITEM_STATES: tuple[str, ...] = get_args(ItemState)


@dataclass(frozen=True)
class ChecklistItem:
    """One thing to set up.

    Attributes:
        key: Stable name, which the API sends and ``SetupAcknowledgement`` stores.
        title: Short name for the page.
        todo: What to do, shown until the item is done.
        doc: Page and section of the docs that explain it.
        is_done: Says whether the item is done, or None when only a person can tell.
    """

    key: str
    title: str
    todo: str
    doc: str
    is_done: Callable[[], bool] | None = None


@dataclass(frozen=True)
class ItemStatus:
    """A checklist item with its state now.

    Attributes:
        item: The item.
        state: ``unknown`` when an error stopped Engage from finding out.
        acknowledgement: Who marked a manual item as done, if anyone did.
    """

    item: ChecklistItem
    state: ItemState
    acknowledgement: SetupAcknowledgement | None = None


def _is_branded() -> bool:
    """Say whether the name, the logo or the colour differs from Engage's own."""
    return bool(
        settings.ENGAGE_BRAND_NAME != DEFAULT_NAME
        or settings.ENGAGE_BRAND_LOGO_URL
        or settings.ENGAGE_BRAND_PRIMARY_COLOR
    )


def _lms_is_connected() -> bool:
    """Say whether an enabled connector or LTI deployment links Engage to an LMS."""
    return (
        Connector.objects.filter(enabled=True).exists()
        or LTIDeployment.objects.filter(registration__enabled=True).exists()
    )


def _email_works() -> bool:
    """Say whether the mail server accepted the newest email of the last days.

    A failed try counts at once, although Engage tries again for some minutes before it gives up.
    """
    tried = ("queued", "running", "failed")
    failed_at = (
        OutboundEmail.objects.filter(status__in=tried)
        .exclude(last_error_code="")
        .aggregate(newest=Max("updated_at"))["newest"]
    )
    since = timezone.now() - EMAIL_SENT_WITHIN
    return OutboundEmail.objects.filter(
        status=OutboundEmail.Status.SENT, sent_at__gt=max(since, failed_at or since)
    ).exists()


def _worker_keeps_up() -> bool:
    """Say whether no queue holds work that was due more than ``WORKER_LAG`` ago.

    A job counts from when it became due, so one that waits for its next try is not late.
    """
    late = {"status": "queued", "not_before__lte": timezone.now() - WORKER_LAG}
    return not (
        Job.objects.filter(**late).exists()
        or OutboundEmail.objects.filter(**late).exists()
        or AgsScoreJob.objects.filter(**late).exists()
        or SyncJob.objects.filter(connector__enabled=True, **late).exists()
    )


CHECKLIST: tuple[ChecklistItem, ...] = (
    ChecklistItem(
        "sign_in",
        "Sign-in",
        "Nobody can sign in yet. Add a login provider or an LTI tool.",
        "configuration.md#authentication--login-providers",
        sign_in_is_configured,
    ),
    ChecklistItem(
        "lms",
        "LMS connection",
        "Connect Engage to your LMS with a connector or an LTI tool.",
        "operations.md#connector-setup",
        _lms_is_connected,
    ),
    ChecklistItem(
        "public_url",
        "Public address",
        "Set ENGAGE_PUBLIC_BASE_URL to the https:// address that students open.",
        "configuration.md#course-data--recommendations",
        lambda: all(result.level == "ok" for result in check_public_base_url()),
    ),
    ChecklistItem(
        "timezone",
        "Campus time zone",
        "Set ENGAGE_TIME_ZONE to the time zone of your campus. Reports and terms use its days.",
        "operations.md#changing-the-campus-time-zone",
        lambda: bool(settings.ENGAGE_TIME_ZONE),
    ),
    ChecklistItem(
        "worker",
        "Background worker",
        "Work has waited for more than 5 minutes. Check that the background worker is running.",
        "operations.md#running-the-worker--sync",
        _worker_keeps_up,
    ),
    ChecklistItem(
        "email",
        "Email",
        "The newest email failed, or Engage sent none in the last 7 days. Send a test email to "
        "see whether it works.",
        "configuration.md#email--notifications",
        _email_works,
    ),
    ChecklistItem(
        "push",
        "Push notifications",
        "Browser notifications are off. Set the VAPID keys to turn them on.",
        "operations.md#web-push-and-hidden-updates",
        push_enabled,
    ),
    ChecklistItem(
        "branding",
        "Name, logo and colour",
        "Engage still shows its own name and colours. Set those of your campus.",
        "configuration.md#core--security",
        _is_branded,
    ),
    ChecklistItem(
        "term",
        "Current term",
        "No term covers today. Add one, because club renewals and officer seats follow the terms.",
        "operations.md#first-run-checklist",
        lambda: current_term() is not None,
    ),
    ChecklistItem(
        "clubs",
        "First club",
        "There is no active club yet. Create the first one from the Manage menu.",
        "operations.md#first-run-checklist",
        lambda: Organization.objects.filter(status=Organization.Status.ACTIVE).exists(),
    ),
    ChecklistItem(
        "backups",
        "Backups",
        "Set up backups of the database and the uploaded files, and try to restore one.",
        "operations.md#backup--disaster-recovery",
    ),
    ChecklistItem(
        "privacy_notice",
        "Privacy notice",
        "Tell students and staff what Engage stores about them, as your law requires.",
        "privacy.md#9-your-obligations-as-the-operator",
    ),
    ChecklistItem(
        "accessibility_statement",
        "Accessibility statement",
        "Publish your accessibility statement. The conformance report of Engage can help.",
        "accessibility-vpat.md#summary-table-wcag-22-level-a--aa",
    ),
)

MANUAL_KEYS: tuple[str, ...] = tuple(item.key for item in CHECKLIST if item.is_done is None)


def checklist_status() -> list[ItemStatus]:
    """Work out the state of every checklist item.

    Returns:
        The items in order. An error while looking at one item makes only that item unknown.
    """
    acknowledged: dict[str, SetupAcknowledgement] | None
    try:
        # The savepoint keeps a failed query from breaking the queries after it.
        with transaction.atomic():
            rows = SetupAcknowledgement.objects.select_related("acknowledged_by")
            acknowledged = {row.key: row for row in rows}
    except DatabaseError as exc:
        logger.warning("The checklist has no acknowledgements (%s)", type(exc).__name__)
        acknowledged = None
    statuses = []
    for item in CHECKLIST:
        state: ItemState
        if item.is_done is None:
            row = (acknowledged or {}).get(item.key)
            state = "unknown" if acknowledged is None else "done" if row else "todo"
            statuses.append(ItemStatus(item, state, row))
            continue
        try:
            with transaction.atomic():
                state = "done" if item.is_done() else "todo"
        except Exception as exc:
            logger.warning("Checklist item %s failed (%s)", item.key, type(exc).__name__)
            state = "unknown"
        statuses.append(ItemStatus(item, state))
    return statuses


@transaction.atomic
def acknowledge_item(user: User, key: str, note: str) -> SetupAcknowledgement:
    """Mark a manual item as done, or change who did and the note.

    Args:
        user: The staff member who says that it is done.
        key: One of ``MANUAL_KEYS``.
        note: Optional short text, such as when it was last checked.

    Returns:
        The stored acknowledgement.
    """
    row, _created = SetupAcknowledgement.objects.update_or_create(
        key=key,
        defaults={"acknowledged_by": user, "acknowledged_at": timezone.now(), "note": note},
    )
    record("setup.item_acknowledged", row, actor=user, changes={"item": key})
    return row


@transaction.atomic
def unacknowledge_item(user: User, key: str) -> None:
    """Mark a manual item as not done. Nothing happens when it is not marked.

    Args:
        user: The staff member who takes the mark back.
        key: One of ``MANUAL_KEYS``.
    """
    row = SetupAcknowledgement.objects.select_for_update().filter(key=key).first()
    if row is not None:
        record("setup.item_unacknowledged", row, actor=user, changes={"item": key})
        row.delete()

"""Content reports: filing, auto-hiding at a threshold, the staff queue and resolution.

Lock order is the same as the rest of the app. The reporter's or staff member's User row is locked
first, then the reported Announcement, Event or Organization row, then the report rows. Every entry
point here takes the User lock first, so a report and a resolution on the same item cannot deadlock.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime
from typing import NamedTuple, TypedDict

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.services import lock_user_for_write
from engage.audit.services import record
from engage.events.models import Event
from engage.events.services import can_view_event, cancel_event
from engage.notifications.models import NotificationKind
from engage.notifications.services import notify
from engage.organizations.models import Announcement, Membership, Organization
from engage.organizations.services import (
    hide_announcement_pending_review,
    organization_is_visible_to,
    remove_announcement,
    restore_hidden_announcement,
    visible_announcements_for,
)

from .models import REPORT_DETAILS_MAX_LENGTH, REPORT_NOTE_MAX_LENGTH, ContentReport

# Open reports on one update that hide it from members pending staff review.
AUTO_HIDE_REPORT_THRESHOLD = 3
# Most report groups the staff queue returns in one response.
REPORT_QUEUE_LIMIT = 100
DUPLICATE_REPORT_MESSAGE = "You already reported this. Staff will review it."
_REPORT_CLOSED_REFUSAL = "Your account can no longer report content."
_REVIEW_CLOSED_REFUSAL = "Your account can no longer review reports."

Target = Announcement | Event | Organization

_NOUNS: dict[str, str] = {
    ContentReport.TargetType.ANNOUNCEMENT: "update",
    ContentReport.TargetType.EVENT: "event",
    ContentReport.TargetType.ORGANIZATION: "club",
}


class ReportQueueItem(TypedDict):
    """One reported item on the staff queue, with its open reports summarized."""

    target_type: str
    target_id: uuid.UUID
    target_title: str
    target_path: str
    target_state: str
    open_count: int
    reason_counts: dict[str, int]
    latest_reason: str
    latest_details: str
    latest_reported_at: datetime
    latest_report_id: uuid.UUID


class _QueueRow(NamedTuple):
    """One open report, as the staff queue reads it."""

    report_id: uuid.UUID
    target_type: str
    target_id: uuid.UUID
    reason: str
    details: str
    created_at: datetime


def _is_staff(user: User | object) -> bool:
    """Check whether a user has campus staff rights.

    Args:
        user: The requesting user, or an anonymous placeholder.

    Returns:
        True for campus staff.
    """
    return bool(getattr(user, "is_staff", False))


def _load_visible_target(user: User, target_type: str, target_id: uuid.UUID) -> Target:
    """Lock a report target and return it, if the user can currently see it.

    A missing target and one the user cannot see raise the same 404, so a response never shows
    whether hidden content exists.

    Args:
        user: The reporter.
        target_type: A ``ContentReport.TargetType`` value.
        target_id: Primary key of the update, event or club.

    Returns:
        The locked target.

    Raises:
        Http404: If the target is missing or the reporter cannot see it.
    """
    if target_type == ContentReport.TargetType.ANNOUNCEMENT:
        announcement = (
            Announcement.objects.select_for_update(of=("self",))
            .select_related("organization")
            .filter(pk=target_id)
            .first()
        )
        if announcement is None or not organization_is_visible_to(user, announcement.organization):
            raise Http404
        if (
            not visible_announcements_for(user, announcement.organization)
            .filter(pk=announcement.pk)
            .exists()
        ):
            raise Http404
        return announcement
    if target_type == ContentReport.TargetType.EVENT:
        event = (
            Event.objects.select_for_update(of=("self",))
            .select_related("organization")
            .filter(pk=target_id)
            .first()
        )
        if event is None or not can_view_event(user, event):
            raise Http404
        return event
    organization = Organization.objects.select_for_update(of=("self",)).filter(pk=target_id).first()
    if organization is None or not organization_is_visible_to(user, organization):
        raise Http404
    return organization


def _auto_hide_report_count(announcement: Announcement) -> int:
    """Count the open reports on an update that may hide it.

    A report counts only when its reporter is an active member of the club now, and has no report
    on this update that staff already handled. Resolving closes every open report on the item, so
    any open report is newer than the last review. Erased reporters, members who have left, and
    members who were dismissed before therefore cannot hide the update again.

    Args:
        announcement: The reported update. The caller holds its lock.

    Returns:
        The number of countable open reports.
    """
    target = {
        "target_type": ContentReport.TargetType.ANNOUNCEMENT,
        "target_id": announcement.pk,
    }
    handled_reporters = (
        ContentReport.objects.filter(**target, reporter__isnull=False)
        .exclude(status=ContentReport.Status.OPEN)
        .values("reporter_id")
    )
    active_members = Membership.objects.filter(
        organization_id=announcement.organization_id, state=Membership.State.ACTIVE
    ).values("user_id")
    return (
        ContentReport.objects.filter(
            **target, status=ContentReport.Status.OPEN, reporter_id__in=active_members
        )
        .exclude(reporter_id__in=handled_reporters)
        .count()
    )


@transaction.atomic
def report_content(
    reporter: User,
    target_type: str,
    target_id: uuid.UUID,
    *,
    reason: str,
    details: str = "",
) -> ContentReport:
    """File a report on an update, event or club the reporter can see.

    A third countable report on an update hides it from members and their inboxes until staff
    review the reports. Only active members count, and not after staff dismissed their earlier
    report on the update; see ``_auto_hide_report_count``. Events and clubs are never hidden
    automatically.

    Args:
        reporter: The signed-in member filing the report.
        target_type: A ``ContentReport.TargetType`` value.
        target_id: Primary key of the reported item.
        reason: A ``ContentReport.Reason`` value.
        details: Optional text, at most ``REPORT_DETAILS_MAX_LENGTH`` characters.

    Returns:
        The new open ContentReport.

    Raises:
        Http404: If the item is missing or the reporter cannot see it.
        ValidationError: If the type, reason or details are invalid, or the reporter already has an
            open report on this item.
    """
    lock_user_for_write(reporter, _REPORT_CLOSED_REFUSAL)
    if target_type not in ContentReport.TargetType.values:
        raise ValidationError("Choose what you are reporting.")
    if reason not in ContentReport.Reason.values:
        raise ValidationError("Choose a reason for the report.")
    clean_details = details.strip()
    if len(clean_details) > REPORT_DETAILS_MAX_LENGTH:
        raise ValidationError(
            f"Keep the details to {REPORT_DETAILS_MAX_LENGTH} characters or fewer."
        )
    target = _load_visible_target(reporter, target_type, target_id)
    already_open = ContentReport.objects.filter(
        reporter=reporter,
        target_type=target_type,
        target_id=target_id,
        status=ContentReport.Status.OPEN,
    ).exists()
    if already_open:
        raise ValidationError(DUPLICATE_REPORT_MESSAGE)
    try:
        # A savepoint, so a concurrent duplicate that wins the partial unique index is caught here
        # instead of breaking the outer transaction.
        with transaction.atomic():
            report = ContentReport.objects.create(
                reporter=reporter,
                target_type=target_type,
                target_id=target_id,
                reason=reason,
                details=clean_details,
            )
    except IntegrityError as exc:
        raise ValidationError(DUPLICATE_REPORT_MESSAGE) from exc
    if isinstance(target, Announcement):
        countable = _auto_hide_report_count(target)
        if countable >= AUTO_HIDE_REPORT_THRESHOLD:
            hide_announcement_pending_review(target, open_reports=countable)
    return report


def _check_action_allowed(target_type: str, action: str, note: str) -> None:
    """Refuse a resolution that does not fit the kind of item it is for.

    Args:
        target_type: A ``ContentReport.TargetType`` value.
        action: A ``ContentReport.ResolveAction`` value.
        note: The staff note, already stripped.

    Raises:
        ValidationError: If the action does not apply to this kind of item, or a note is missing.
    """
    if action == ContentReport.ResolveAction.ACTIONED:
        if target_type != ContentReport.TargetType.ORGANIZATION:
            raise ValidationError("Dismiss the reports or remove the content instead.")
        if not note:
            raise ValidationError("Say what you did about this club.")
    if (
        action == ContentReport.ResolveAction.REMOVE_CONTENT
        and target_type == ContentReport.TargetType.ORGANIZATION
    ):
        raise ValidationError(
            "Clubs are not removed from here. Edit or archive the club in admin, then mark "
            "these reports as actioned with a note."
        )


def _lock_target_for_review(target_type: str, target_id: uuid.UUID) -> Target | None:
    """Lock a reported item for a resolution, without checking who may see it.

    Args:
        target_type: A ``ContentReport.TargetType`` value.
        target_id: Primary key of the reported item.

    Returns:
        The locked item, or None if it no longer exists.
    """
    if target_type == ContentReport.TargetType.ANNOUNCEMENT:
        return (
            Announcement.objects.select_for_update(of=("self",))
            .select_related("organization")
            .filter(pk=target_id)
            .first()
        )
    if target_type == ContentReport.TargetType.EVENT:
        return (
            Event.objects.select_for_update(of=("self",))
            .select_related("organization")
            .filter(pk=target_id)
            .first()
        )
    return Organization.objects.select_for_update(of=("self",)).filter(pk=target_id).first()


def _target_links(target: Target | None) -> tuple[Organization | None, Event | None, str]:
    """Return the club, event and in-app path a reporter's notice should link to.

    Args:
        target: The reported item, or None if it is gone.

    Returns:
        ``(organization, event, path)``.
    """
    if isinstance(target, Announcement):
        return target.organization, None, f"/clubs/{target.organization.slug}"
    if isinstance(target, Event):
        return target.organization, target, f"/events/{target.pk}"
    if isinstance(target, Organization):
        return target, None, f"/clubs/{target.slug}"
    return None, None, "/"


def _outcome_text(target_type: str, action: str, *, restored: bool, gone: bool) -> tuple[str, str]:
    """Return the plain-language outcome for a reporter. It never names the staff member.

    Args:
        target_type: A ``ContentReport.TargetType`` value.
        action: A ``ContentReport.ResolveAction`` value.
        restored: True when this resolution actually showed a hidden update again.
        gone: True when the item was removed before this resolution, so a dismissal changed
            nothing the reporter can see.

    Returns:
        ``(title, body)`` for the notification.
    """
    noun = _NOUNS.get(target_type, "item")
    title = "Update on your report"
    if action == ContentReport.ResolveAction.REMOVE_CONTENT:
        if target_type == ContentReport.TargetType.EVENT:
            return title, f"Campus staff reviewed the {noun} you reported and cancelled it."
        return title, f"Campus staff reviewed the {noun} you reported and removed it."
    if action == ContentReport.ResolveAction.ACTIONED:
        return title, f"Campus staff reviewed the {noun} you reported and took action."
    if restored:
        return title, f"Campus staff reviewed the {noun} you reported, and it is visible again."
    if gone:
        return title, "This content is no longer available."
    return title, f"Campus staff reviewed the {noun} you reported and took no action."


def _tell_reporters(
    reports: list[ContentReport],
    target: Target | None,
    target_type: str,
    action: str,
    *,
    restored: bool,
) -> None:
    """Send each reporter, once, the outcome of their report.

    Erased reporters have no link left, so they are skipped.

    Args:
        reports: The open reports that were resolved.
        target: The reported item, or None if it is gone.
        target_type: A ``ContentReport.TargetType`` value.
        action: A ``ContentReport.ResolveAction`` value.
        restored: True when this resolution showed a hidden update again.
    """
    reporter_ids = {report.reporter_id for report in reports if report.reporter_id is not None}
    if not reporter_ids:
        return
    gone = target is None or (isinstance(target, Announcement) and target.removed_at is not None)
    organization, event, path = _target_links(target)
    title, body = _outcome_text(target_type, action, restored=restored, gone=gone)
    for reporter in User.objects.filter(pk__in=reporter_ids).order_by("pk"):
        notify(
            reporter,
            NotificationKind.REPORT_OUTCOME,
            title=title,
            body=body,
            url=path,
            organization=organization,
            event=event,
        )


@transaction.atomic
def resolve_content_reports(
    actor: User,
    report: ContentReport,
    *,
    action: str,
    note: str = "",
) -> int:
    """Resolve every open report on the item of one report, and act on the item.

    Dismissing shows a hidden update again. Removing content removes an update, or cancels a
    published event. A club is never removed here; staff mark its reports actioned after they edit
    or archive it in admin. Every resolution is audited and each reporter is told the outcome.

    Args:
        actor: Campus staff member resolving the reports.
        report: The newest open report on the item, as the queue shows it. It picks the item.
        action: A ``ContentReport.ResolveAction`` value.
        note: Staff note, at most ``REPORT_NOTE_MAX_LENGTH`` characters. Required for actioned.

    Returns:
        The number of reports resolved.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the action or note is invalid for this item, the item was already
            handled, a newer report arrived after the queue was loaded, or the item can no longer
            be changed this way.
    """
    lock_user_for_write(actor, _REVIEW_CLOSED_REFUSAL)
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can review reports.")
    if action not in ContentReport.ResolveAction.values:
        raise ValidationError("Choose what to do with these reports.")
    clean_note = note.strip()
    if len(clean_note) > REPORT_NOTE_MAX_LENGTH:
        raise ValidationError(f"Keep the note to {REPORT_NOTE_MAX_LENGTH} characters or fewer.")
    target_type = report.target_type
    target_id = report.target_id
    _check_action_allowed(target_type, action, clean_note)

    target = _lock_target_for_review(target_type, target_id)
    open_reports = list(
        ContentReport.objects.select_for_update()
        .filter(
            target_type=target_type,
            target_id=target_id,
            status=ContentReport.Status.OPEN,
        )
        .order_by("created_at", "id")
    )
    if not open_reports:
        raise ValidationError("These reports were already handled.")
    # The queue shows the newest open report, so staff must resolve from that row. Otherwise a
    # report they never saw would be closed with the others.
    if open_reports[-1].pk != report.pk:
        raise ValidationError("New reports arrived. Reload the queue.")

    restored = False
    if action == ContentReport.ResolveAction.DISMISS:
        # A removed update stays removed. Only a hidden, live update comes back.
        if (
            isinstance(target, Announcement)
            and target.hidden_pending_review_at is not None
            and target.removed_at is None
        ):
            restore_hidden_announcement(actor, target)
            restored = True
    elif action == ContentReport.ResolveAction.REMOVE_CONTENT:
        if isinstance(target, Announcement):
            remove_announcement(actor, target)
        elif isinstance(target, Event):
            if target.status not in (Event.Status.PUBLISHED, Event.Status.CANCELLED):
                raise ValidationError(
                    "Only a published event can be cancelled from here. "
                    "Dismiss the reports instead."
                )
            cancel_event(actor, target)
        else:
            raise ValidationError("This content no longer exists. Dismiss the reports instead.")

    new_status = (
        ContentReport.Status.DISMISSED
        if action == ContentReport.ResolveAction.DISMISS
        else ContentReport.Status.ACTIONED
    )
    now = timezone.now()
    ContentReport.objects.filter(pk__in=[item.pk for item in open_reports]).update(
        status=new_status,
        handled_by=actor,
        handled_at=now,
        outcome_note=clean_note,
    )
    record(
        "content_report.resolved",
        target,
        actor=actor,
        changes={
            "action": action,
            "target_type": target_type,
            "target_id": str(target_id),
            "reports": len(open_reports),
        },
    )
    _tell_reporters(open_reports, target, target_type, action, restored=restored)
    return len(open_reports)


def _load_queue_targets(
    keys: list[tuple[str, uuid.UUID]],
) -> dict[tuple[str, uuid.UUID], Target]:
    """Load the reported items for the queue, one query per kind of item.

    Args:
        keys: ``(target_type, target_id)`` pairs to load.

    Returns:
        The items that still exist, by their pair.
    """
    ids_by_type: dict[str, list[uuid.UUID]] = {}
    for target_type, target_id in keys:
        ids_by_type.setdefault(target_type, []).append(target_id)
    loaded: dict[tuple[str, uuid.UUID], Target] = {}
    if ids_by_type.get(ContentReport.TargetType.ANNOUNCEMENT):
        for announcement in Announcement.objects.select_related("organization").filter(
            pk__in=ids_by_type[ContentReport.TargetType.ANNOUNCEMENT]
        ):
            loaded[(ContentReport.TargetType.ANNOUNCEMENT, announcement.pk)] = announcement
    if ids_by_type.get(ContentReport.TargetType.EVENT):
        for event in Event.objects.select_related("organization").filter(
            pk__in=ids_by_type[ContentReport.TargetType.EVENT]
        ):
            loaded[(ContentReport.TargetType.EVENT, event.pk)] = event
    if ids_by_type.get(ContentReport.TargetType.ORGANIZATION):
        for organization in Organization.objects.filter(
            pk__in=ids_by_type[ContentReport.TargetType.ORGANIZATION]
        ):
            loaded[(ContentReport.TargetType.ORGANIZATION, organization.pk)] = organization
    return loaded


def _describe_target(target_type: str, target: Target | None) -> tuple[str, str, str]:
    """Return the title, in-app path and state text the queue shows for one item.

    Args:
        target_type: A ``ContentReport.TargetType`` value.
        target: The item, or None if it no longer exists.

    Returns:
        ``(title, path, state)``, where state is live, hidden, removed, cancelled, archived or
        unavailable.
    """
    if isinstance(target, Announcement):
        path = f"/clubs/{target.organization.slug}"
        if target.removed_at is not None:
            state = "removed"
        elif target.hidden_pending_review_at is not None:
            state = "hidden"
        else:
            state = "live"
        return target.title, path, state
    if isinstance(target, Event):
        state = "cancelled" if target.status == Event.Status.CANCELLED else "live"
        return target.title, f"/events/{target.pk}", state
    if isinstance(target, Organization):
        state = "live" if target.status == Organization.Status.ACTIVE else "archived"
        return target.name, f"/clubs/{target.slug}", state
    return "Content no longer available", "", "unavailable"


def open_report_queue(actor: User) -> list[ReportQueueItem]:
    """Return the reported items that have open reports, newest report first.

    Args:
        actor: The requesting user. Must be campus staff.

    Returns:
        Up to ``REPORT_QUEUE_LIMIT`` items. Each carries its open report count, counts by reason,
        and the newest report's details. The reporters are not included.

    Raises:
        PermissionDenied: If the actor is not campus staff.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can review reports.")
    rows = [
        _QueueRow(*values)
        for values in ContentReport.objects.filter(status=ContentReport.Status.OPEN)
        .order_by("-created_at", "-id")
        .values_list("id", "target_type", "target_id", "reason", "details", "created_at")
    ]
    groups: dict[tuple[str, uuid.UUID], list[_QueueRow]] = {}
    for row in rows:
        groups.setdefault((row.target_type, row.target_id), []).append(row)
    # Hidden updates need a decision first, so they go ahead of newer reports before the limit.
    hidden_ids = Announcement.objects.filter(
        pk__in=[
            target_id
            for target_type, target_id in groups
            if target_type == ContentReport.TargetType.ANNOUNCEMENT
        ],
        hidden_pending_review_at__isnull=False,
    ).values_list("pk", flat=True)
    hidden_keys = {(ContentReport.TargetType.ANNOUNCEMENT, pk) for pk in hidden_ids}
    hidden_first = sorted(groups.items(), key=lambda item: item[0] not in hidden_keys)
    ordered = hidden_first[:REPORT_QUEUE_LIMIT]
    targets = _load_queue_targets([key for key, _ in ordered])
    items: list[ReportQueueItem] = []
    for (target_type, target_id), group in ordered:
        latest = group[0]
        title, path, state = _describe_target(target_type, targets.get((target_type, target_id)))
        counts = Counter(row.reason for row in group)
        items.append(
            ReportQueueItem(
                target_type=target_type,
                target_id=target_id,
                target_title=title,
                target_path=path,
                target_state=state,
                open_count=len(group),
                reason_counts=dict(counts),
                latest_reason=latest.reason,
                latest_details=latest.details,
                latest_reported_at=latest.created_at,
                latest_report_id=latest.report_id,
            )
        )
    return items

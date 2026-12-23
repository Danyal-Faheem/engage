"""Durable outbox queueing, hung recovery, and SMTP delivery services."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db import IntegrityError, connection, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from engage.events.models import Event, Registration
from engage.jobs.models import Job
from engage.jobs.services import enqueue
from engage.organizations.models import Announcement

from .models import (
    Notification,
    NotificationKind,
    NotificationPreference,
    OutboundEmail,
    PushSubscription,
    ReminderDispatch,
    ReminderOffset,
)
from .push import (
    PUSH_MAX_ATTEMPTS,
    PUSH_SEND_JOB,
    PushEndpointGone,
    push_enabled,
    send_web_push,
    validate_push_endpoint,
    validate_subscription_keys,
)

if TYPE_CHECKING:
    from engage.accounts.models import User
    from engage.organizations.models import Organization

logger = logging.getLogger("engage.notifications")

HUNG_EMAIL_TIMEOUT = timedelta(minutes=30)

# Kinds that are part of a transaction the learner made or was part of (a registration, a waitlist
# place, or an event they are registered for being cancelled). They always email and cannot be
# turned off.
TRANSACTIONAL_KINDS: frozenset[str] = frozenset(
    {
        NotificationKind.REGISTRATION_CONFIRMED,
        NotificationKind.REGISTRATION_CANCELLED,
        NotificationKind.EVENT_CANCELLED,
        NotificationKind.EVENT_REVIEW,
        NotificationKind.WAITLIST_PROMOTED,
        NotificationKind.WAITLIST_OFFER,
    }
)
NOTIFICATION_RETENTION_DAYS = 180
UNSUBSCRIBE_SALT = "engage.notifications.unsubscribe"
# Mounted at the project root in engage.project.urls. Built as a literal so that tests which swap
# ROOT_URLCONF, and email rendering, do not depend on URL reversing.
UNSUBSCRIBE_PATH = "/unsubscribe/"
REMINDER_BATCH_SIZE = 200
# Recipients written per ``notify_many`` call when fanning out to a large audience.
NOTIFY_BATCH_SIZE = 200
# Reminder windows as (earliest, latest) offsets from now. An event is due for a reminder when it
# starts in (now + earliest, now + latest]. The windows are not slots: any registration without
# the reminder yet is due for as long as its event is in the window, so a worker that was down or
# slow catches up on its next loop instead of skipping the reminder.
REMINDER_WINDOWS: dict[str, tuple[timedelta, timedelta]] = {
    ReminderOffset.H24: (timedelta(hours=1), timedelta(hours=24)),
    ReminderOffset.H1: (timedelta(0), timedelta(hours=1)),
}
_REMINDER_KIND: dict[str, str] = {
    ReminderOffset.H24: NotificationKind.REMINDER_24H,
    ReminderOffset.H1: NotificationKind.REMINDER_1H,
}


@dataclass(frozen=True)
class ChannelPreference:
    """Whether a kind is sent by email and shown in the in-app inbox for one user.

    Attributes:
        email: True when an email should be queued.
        in_app: True when an inbox row should be written.
        push: True when a web push should be sent to each subscribed device.
    """

    email: bool
    in_app: bool
    push: bool


DEFAULT_PREFERENCE = ChannelPreference(email=True, in_app=True, push=True)

_LINE_BREAKS = re.compile(r"\s*[\r\n]+\s*")


def single_line(text: str) -> str:
    """Collapse line breaks in a title or subject to one space, so it cannot start a header.

    Args:
        text: Text that may contain carriage returns or newlines.

    Returns:
        The text, stripped, with each run of line breaks and the spaces around it replaced by one
        space.
    """
    return _LINE_BREAKS.sub(" ", text).strip()


class InvalidUnsubscribeTokenError(Exception):
    """Raised when an unsubscribe token is forged, expired, or names no opt-out-able kind."""


def channel_preferences_for(user_ids: Iterable[UUID], kind: str) -> dict[UUID, ChannelPreference]:
    """Return the effective channel preference of one kind for many users in one query.

    Transactional kinds always report ``email=True``, whatever a stored row says.

    Args:
        user_ids: User primary keys to resolve.
        kind: A ``NotificationKind`` value.

    Returns:
        Mapping of user primary key to its effective ``ChannelPreference``.
    """
    ids = list(user_ids)
    stored: dict[UUID, ChannelPreference] = {
        row.user_id: ChannelPreference(email=row.email, in_app=row.in_app, push=row.push)
        for row in NotificationPreference.objects.filter(user_id__in=ids, kind=kind)
    }
    transactional = kind in TRANSACTIONAL_KINDS
    resolved: dict[UUID, ChannelPreference] = {}
    for user_id in ids:
        pref = stored.get(user_id, DEFAULT_PREFERENCE)
        resolved[user_id] = ChannelPreference(
            email=True if transactional else pref.email, in_app=pref.in_app, push=pref.push
        )
    return resolved


def _unsubscribe_url(user: User, kind: str) -> str | None:
    """Build the absolute one-click unsubscribe URL for a user and kind.

    Args:
        user: Recipient user.
        kind: A non-transactional ``NotificationKind`` value.

    Returns:
        The URL, or None when ``ENGAGE_PUBLIC_BASE_URL`` is not configured.
    """
    base = str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").rstrip("/")
    if not base:
        return None
    token = signing.dumps({"u": str(user.pk), "k": kind}, salt=UNSUBSCRIBE_SALT)
    return f"{base}{UNSUBSCRIBE_PATH}{token}/"


def _email_headers(user: User, kind: str) -> dict[str, str]:
    """Return RFC 8058 one-click unsubscribe headers, or none for transactional kinds.

    Args:
        user: Recipient user.
        kind: ``NotificationKind`` value of the email.

    Returns:
        Header mapping to store on the ``OutboundEmail``.
    """
    if kind in TRANSACTIONAL_KINDS:
        return {}
    url = _unsubscribe_url(user, kind)
    if url is None:
        return {}
    return {
        "List-Unsubscribe": f"<{url}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }


def _push_subscription_ids(user_ids: Iterable[UUID]) -> dict[UUID, list[UUID]]:
    """Return the push subscription ids of many users in one query, or nothing when push is off.

    Args:
        user_ids: Recipients who have the push channel on for the kind.

    Returns:
        Mapping of user primary key to the ids of that user's device subscriptions.
    """
    ids = list(user_ids)
    if not ids or not push_enabled():
        return {}
    grouped: dict[UUID, list[UUID]] = {}
    for user_id, subscription_id in PushSubscription.objects.filter(user_id__in=ids).values_list(
        "user_id", "pk"
    ):
        grouped.setdefault(user_id, []).append(subscription_id)
    return grouped


def notify_many(
    users: Iterable[User],
    kind: str,
    *,
    title: str,
    body: str,
    url: str,
    organization: Organization | None = None,
    event: Event | None = None,
    announcement: Announcement | None = None,
    email_subject: str | None = None,
    email_body: str | None = None,
    email_dedupe_prefix: str | None = None,
) -> None:
    """Write in-app rows and queue emails for many recipients, honouring their preferences.

    Runs inside the caller's transaction. Preferences are read in one query for all recipients.
    An imported account that nobody has signed in to yet gets nothing on any channel.

    Args:
        users: Recipients. The same title, body and URL go to each.
        kind: A ``NotificationKind`` value.
        title: Inbox title (plain text, truncated to 255 characters).
        body: Inbox body (plain text).
        url: In-app path, such as ``/events/<id>``.
        organization: Optional related Organization.
        event: Optional related Event.
        announcement: Optional related Announcement. Removing it deletes these inbox rows.
        email_subject: Email subject. Defaults to ``title``.
        email_body: Email text. Defaults to ``body``.
        email_dedupe_prefix: When set, each email gets the dedupe key ``prefix + user pk``, so
            a second run for the same recipient queues nothing. Include the trailing separator.

    Raises:
        ValueError: If ``kind`` is not a known ``NotificationKind``.
    """
    if kind not in NotificationKind.values:
        raise ValueError(f"Unknown notification kind: {kind}")
    recipients = [user for user in users if user.unclaimed_since is None]
    if not recipients:
        return
    prefs = channel_preferences_for([u.pk for u in recipients], kind)
    push_subscriptions = _push_subscription_ids(u.pk for u in recipients if prefs[u.pk].push)
    # A push about an update names it, so delivery can skip it once the update is hidden or removed.
    announcement_payload = {} if announcement is None else {"announcement_id": str(announcement.pk)}
    for user in recipients:
        pref = prefs[user.pk]
        if pref.push:
            # One job per device: a retry after a transient failure only re-sends to that device.
            for subscription_id in push_subscriptions.get(user.pk, []):
                enqueue(
                    PUSH_SEND_JOB,
                    {
                        "subscription_id": str(subscription_id),
                        "user_id": str(user.pk),
                        "title": title[:255],
                        "url": url[:255],
                        **announcement_payload,
                    },
                    # Only a fan-out has a key that a re-run repeats. Other notices can repeat
                    # legitimately, so they are never deduplicated.
                    dedupe_key=(
                        None
                        if email_dedupe_prefix is None
                        else f"push:{email_dedupe_prefix}{subscription_id}"
                    ),
                    max_attempts=PUSH_MAX_ATTEMPTS,
                )
        if pref.in_app:
            Notification.objects.create(
                user=user,
                kind=kind,
                title=title[:255],
                body=body,
                url=url[:255],
                organization=organization,
                event=event,
                announcement=announcement,
            )
        if pref.email:
            queue_email(
                recipient=user.email,
                subject=email_subject or title,
                body=email_body or body,
                kind=kind,
                user=user,
                dedupe_key=(
                    f"{email_dedupe_prefix}{user.pk}" if email_dedupe_prefix is not None else None
                ),
                headers=_email_headers(user, kind),
            )


def notify_queryset(
    users: QuerySet[User],
    kind: str,
    *,
    title: str,
    body: str,
    url: str,
    organization: Organization | None = None,
    event: Event | None = None,
    announcement: Announcement | None = None,
    email_subject: str | None = None,
    email_body: str | None = None,
    email_dedupe_prefix: str | None = None,
) -> int:
    """Notify every user in a queryset in primary-key batches, honouring their preferences.

    Each batch goes through ``notify_many``. The caller's transaction covers every batch, so a
    failure part-way through rolls back the rows written for the earlier batches too.

    Args:
        users: Recipients, read at call time. Ordering is replaced by primary key.
        kind: A ``NotificationKind`` value.
        title: Inbox title.
        body: Inbox body and default email text.
        url: In-app path.
        organization: Optional related Organization.
        event: Optional related Event.
        announcement: Optional related Announcement.
        email_subject: Email subject. Defaults to ``title``.
        email_body: Email text. Defaults to ``body``.
        email_dedupe_prefix: Per-recipient email dedupe prefix, passed to ``notify_many``.

    Returns:
        Number of recipients processed.
    """
    sent = 0
    last_pk: UUID | None = None
    while True:
        page = users.order_by("pk")
        if last_pk is not None:
            page = page.filter(pk__gt=last_pk)
        batch = list(page[:NOTIFY_BATCH_SIZE])
        if not batch:
            return sent
        notify_many(
            batch,
            kind,
            title=title,
            body=body,
            url=url,
            organization=organization,
            event=event,
            announcement=announcement,
            email_subject=email_subject,
            email_body=email_body,
            email_dedupe_prefix=email_dedupe_prefix,
        )
        sent += len(batch)
        last_pk = batch[-1].pk


def notify(
    user: User,
    kind: str,
    *,
    title: str,
    body: str,
    url: str,
    organization: Organization | None = None,
    event: Event | None = None,
    email_subject: str | None = None,
    email_body: str | None = None,
) -> None:
    """Notify one user through the channels they chose for ``kind``.

    Args:
        user: Recipient user.
        kind: A ``NotificationKind`` value.
        title: Inbox title.
        body: Inbox body and default email text.
        url: In-app path.
        organization: Optional related Organization.
        event: Optional related Event.
        email_subject: Email subject. Defaults to ``title``.
        email_body: Email text. Defaults to ``body``.
    """
    notify_many(
        [user],
        kind,
        title=title,
        body=body,
        url=url,
        organization=organization,
        event=event,
        email_subject=email_subject,
        email_body=email_body,
    )


def set_channel_preference(
    user: User,
    kind: str,
    *,
    email: bool | None = None,
    in_app: bool | None = None,
    push: bool | None = None,
) -> ChannelPreference:
    """Change one or more channels for a kind and store a row only when it differs from default.

    Args:
        user: The learner changing their own preference.
        kind: A ``NotificationKind`` value.
        email: New email setting, or None to keep the current one.
        in_app: New in-app setting, or None to keep the current one.
        push: New web push setting, or None to keep the current one.

    Returns:
        The effective preference after the change.

    Raises:
        ValidationError: If ``kind`` is unknown, or email is turned off for a transactional kind.
    """
    if kind not in NotificationKind.values:
        raise ValidationError({"kind": "Unknown notification kind."})
    if kind in TRANSACTIONAL_KINDS and email is False:
        raise ValidationError({"email": "This email is required and cannot be turned off."})
    with transaction.atomic():
        current = channel_preferences_for([user.pk], kind)[user.pk]
        new_email = current.email if email is None else email
        new_in_app = current.in_app if in_app is None else in_app
        new_push = current.push if push is None else push
        if kind in TRANSACTIONAL_KINDS:
            new_email = True
        if (new_email, new_in_app, new_push) == (
            DEFAULT_PREFERENCE.email,
            DEFAULT_PREFERENCE.in_app,
            DEFAULT_PREFERENCE.push,
        ):
            NotificationPreference.objects.filter(user=user, kind=kind).delete()
        else:
            NotificationPreference.objects.update_or_create(
                user=user,
                kind=kind,
                defaults={"email": new_email, "in_app": new_in_app, "push": new_push},
            )
    return ChannelPreference(email=new_email, in_app=new_in_app, push=new_push)


def join_channel_preferences(user: User, joined: User) -> None:
    """Give the choices of a launch-only account to the account it is joined to.

    A channel that is off in either account stays off, because an opt-out holds for the person. The
    caller holds both User rows.

    Args:
        user: The account that stays.
        joined: The account that goes.
    """
    for theirs in NotificationPreference.objects.filter(user=joined):
        own = NotificationPreference.objects.filter(user=user, kind=theirs.kind).first()
        if own is None:
            theirs.user = user
            theirs.save(update_fields=["user"])
            continue
        own.email = own.email and theirs.email
        own.in_app = own.in_app and theirs.in_app
        own.push = own.push and theirs.push
        own.save()
        theirs.delete()


def list_channel_preferences(user: User) -> list[dict[str, object]]:
    """Return every kind with its effective channels, for the settings table.

    Args:
        user: The learner whose preferences are listed.

    Returns:
        One dict per ``NotificationKind`` with ``kind``, ``title``, ``transactional``, ``email``,
        ``in_app`` and ``push`` keys, in enum order.
    """
    stored = {row.kind: row for row in NotificationPreference.objects.filter(user=user)}
    rows: list[dict[str, object]] = []
    for kind in NotificationKind:
        transactional = kind.value in TRANSACTIONAL_KINDS
        row = stored.get(kind.value)
        email = row.email if row is not None else DEFAULT_PREFERENCE.email
        in_app = row.in_app if row is not None else DEFAULT_PREFERENCE.in_app
        push = row.push if row is not None else DEFAULT_PREFERENCE.push
        rows.append(
            {
                "kind": kind.value,
                "title": kind.label,
                "transactional": transactional,
                "email": True if transactional else email,
                "in_app": in_app,
                "push": push,
            }
        )
    return rows


def unsubscribe_token(user: User, kind: str) -> str:
    """Sign a token that can only turn off email for this user and this kind.

    Args:
        user: Recipient user.
        kind: A non-transactional ``NotificationKind`` value.

    Returns:
        URL-safe signed token.
    """
    return signing.dumps({"u": str(user.pk), "k": kind}, salt=UNSUBSCRIBE_SALT)


def unsubscribe_kind_for_token(token: str) -> tuple[User, str]:
    """Verify an unsubscribe token and return the user and kind it names.

    Nothing is written. The GET confirmation page uses this, so a link scanner that fetches the
    page cannot unsubscribe anyone.

    Args:
        token: Token from the ``List-Unsubscribe`` header or the email link.

    Returns:
        ``(user, kind)`` for a live account and a non-transactional kind.

    Raises:
        InvalidUnsubscribeTokenError: If the signature is bad, the kind is transactional or unknown,
            or the account is erased or missing.
    """
    try:
        payload = signing.loads(token, salt=UNSUBSCRIBE_SALT)
    except signing.BadSignature as exc:
        raise InvalidUnsubscribeTokenError from exc
    if not isinstance(payload, dict):
        raise InvalidUnsubscribeTokenError
    user_pk, kind = payload.get("u"), payload.get("k")
    if not isinstance(user_pk, str) or not isinstance(kind, str):
        raise InvalidUnsubscribeTokenError
    if kind not in NotificationKind.values or kind in TRANSACTIONAL_KINDS:
        raise InvalidUnsubscribeTokenError
    user = get_user_model().objects.filter(pk=user_pk, deleted_at__isnull=True).first()
    if user is None:
        raise InvalidUnsubscribeTokenError
    return user, kind


def unsubscribe_with_token(token: str) -> str:
    """Turn off email for the one kind a signed token names. In-app is not changed.

    Args:
        token: Signed unsubscribe token.

    Returns:
        The ``NotificationKind`` value that was turned off.

    Raises:
        InvalidUnsubscribeTokenError: If the token is not valid for an opt-out-able kind.
    """
    user, kind = unsubscribe_kind_for_token(token)
    set_channel_preference(user, kind, email=False)
    return kind


# A learner's device list is bounded: the oldest device is dropped once a new one would exceed it.
MAX_PUSH_DEVICES_PER_USER = 10


def subscribe_device(
    user: User,
    *,
    endpoint: str,
    p256dh: str,
    auth: str,
    user_agent: str,
) -> PushSubscription:
    """Store or refresh one device's push subscription for the signed-in learner.

    The endpoint is unique, so subscribing again from the same device updates its row. A device
    that signs in as a different learner moves to that learner. A learner keeps at most
    ``MAX_PUSH_DEVICES_PER_USER`` devices; the oldest are removed.

    Args:
        user: The learner who allowed push on this device.
        endpoint: The push service URL from the browser.
        p256dh: The device's public key.
        auth: The device's authentication secret.
        user_agent: Request User-Agent, kept for support, truncated to 255 characters.

    Returns:
        The stored subscription.

    Raises:
        ValidationError: If the endpoint or the keys are not acceptable.
    """
    try:
        validate_push_endpoint(endpoint)
        validate_subscription_keys(p256dh, auth)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    def store() -> PushSubscription:
        with transaction.atomic():
            subscription, _created = PushSubscription.objects.update_or_create(
                endpoint=endpoint,
                defaults={
                    "user": user,
                    "p256dh": p256dh,
                    "auth": auth,
                    "user_agent": user_agent[:255],
                },
            )
            # The device just stored always stays. Its row can be old when it moved from another
            # learner, so it is kept by pk rather than ranked by created_at.
            newest_others = list(
                PushSubscription.objects.filter(user=user)
                .exclude(pk=subscription.pk)
                .order_by("-created_at", "-pk")
                .values_list("pk", flat=True)[: MAX_PUSH_DEVICES_PER_USER - 1]
            )
            PushSubscription.objects.filter(user=user).exclude(
                pk__in=[subscription.pk, *newest_others]
            ).delete()
            return subscription

    try:
        return store()
    except IntegrityError:
        # A concurrent request inserted the same endpoint first. The row exists now, so one more
        # attempt updates it; a second failure is real and propagates.
        return store()


def device_is_subscribed(user: User, *, endpoint: str) -> bool:
    """Say whether a push endpoint is one of the learner's own devices.

    Args:
        user: The learner asking.
        endpoint: The push service URL the browser reported.

    Returns:
        True only when the endpoint is stored for this learner.
    """
    return PushSubscription.objects.filter(user=user, endpoint=endpoint).exists()


def unsubscribe_device(user: User, *, endpoint: str) -> int:
    """Remove one of the learner's device subscriptions. Other users' rows are never touched.

    Args:
        user: The learner whose device it is.
        endpoint: The push service URL the browser reported.

    Returns:
        Number of rows deleted, 0 or 1.
    """
    deleted, _ = PushSubscription.objects.filter(user=user, endpoint=endpoint).delete()
    return deleted


def _announcement_is_shown(raw_id: str) -> bool:
    """Say whether an update is still shown to members, so a push about it may go out.

    Args:
        raw_id: The announcement's primary key, as the push job stored it.

    Returns:
        False when the update is removed, hidden pending review, or no longer exists.
    """
    try:
        pk = UUID(raw_id)
    except ValueError:
        return False
    return Announcement.objects.filter(
        pk=pk, removed_at__isnull=True, hidden_pending_review_at__isnull=True
    ).exists()


def discard_unsent_pushes(announcement: Announcement) -> None:
    """Delete the queued push jobs of a removed update, so the worker never claims them.

    A push already running or sent cannot be recalled. ``deliver_push`` also skips a removed
    update's push, so this only keeps the queue free of jobs that would do nothing.

    Args:
        announcement: The removed announcement.
    """
    Job.objects.filter(
        kind=PUSH_SEND_JOB,
        status=Job.Status.QUEUED,
        payload__announcement_id=str(announcement.pk),
    ).delete()


def deliver_push(payload: dict[str, Any]) -> None:
    """Job handler: send one push to one device, then record it or drop the dead subscription.

    A subscription that was removed after the job was queued is skipped, and so is one that now
    belongs to another learner or whose job names no owner. A push about an update that is now
    removed or hidden pending review is skipped too. A permanent refusal from the push service
    deletes the subscription. Any other failure is raised so the job queue retries it.

    Args:
        payload: ``subscription_id``, ``user_id``, ``title`` and ``url``, as ``notify_many`` queues,
            and ``announcement_id`` when the push is about an update.
    """
    if not push_enabled():
        return
    announcement_id = payload.get("announcement_id")
    if isinstance(announcement_id, str) and not _announcement_is_shown(announcement_id):
        return
    raw_id = payload.get("subscription_id")
    if not isinstance(raw_id, str):
        return
    try:
        subscription = PushSubscription.objects.filter(pk=UUID(raw_id)).first()
    except ValueError:
        return
    if subscription is None or str(subscription.user_id) != payload.get("user_id"):
        return
    try:
        validate_subscription_keys(subscription.p256dh, subscription.auth)
    except ValueError:
        # Stored before the curve check, or corrupted: no push can ever be encrypted for it.
        PushSubscription.objects.filter(pk=subscription.pk).delete()
        logger.info("Removed a push subscription whose keys are not valid")
        return
    try:
        send_web_push(
            subscription.endpoint,
            subscription.p256dh,
            subscription.auth,
            title=str(payload.get("title", ""))[:255],
            url=str(payload.get("url", ""))[:255],
        )
    except PushEndpointGone:
        PushSubscription.objects.filter(pk=subscription.pk).delete()
        logger.info("Removed a push subscription the push service no longer accepts")
        return
    PushSubscription.objects.filter(pk=subscription.pk).update(last_success_at=timezone.now())


def inbox_rows_for(user: User) -> QuerySet[Notification]:
    """Return the user's inbox rows, leaving out updates that are hidden pending staff review.

    A hidden update keeps its rows, so a restore shows them again with their read state. Until then
    they are not listed, counted or marked read.

    Args:
        user: Owner of the notifications.

    Returns:
        Queryset of the rows the inbox shows.
    """
    return Notification.objects.filter(user=user).filter(
        Q(announcement__isnull=True) | Q(announcement__hidden_pending_review_at__isnull=True)
    )


def mark_notifications_read(user: User, *, ids: list[UUID] | None) -> int:
    """Mark the user's unread notifications as read, optionally only the given ids.

    Args:
        user: Owner of the notifications. Other users' ids are ignored.
        ids: Notification ids to mark, or None to mark every unread notification.

    Returns:
        Number of rows updated.
    """
    qs = inbox_rows_for(user).filter(read_at__isnull=True)
    if ids is not None:
        qs = qs.filter(pk__in=ids)
    return qs.update(read_at=timezone.now())


def local_start(event: Event) -> str:
    """Format an event start in the event's own timezone, and name the zone.

    Args:
        event: Event whose ``starts_at`` and ``timezone`` are set.

    Returns:
        Text such as ``Tue 3 Mar 2026, 18:30 America/New_York``, or UTC if the zone is invalid.
    """
    try:
        zone = ZoneInfo(event.timezone)
    except (ValueError, KeyError, OSError):
        zone = ZoneInfo("UTC")
    local = event.starts_at.astimezone(zone)
    return f"{local:%a %d %b %Y, %H:%M} {zone.key}"


def _starts_in(starts_at: datetime, now: datetime) -> str:
    """Describe the time left before an event starts, using the real remaining time.

    Args:
        starts_at: Event start, timezone-aware.
        now: Reference time of the reminder.

    Returns:
        Text such as ``in 45 minutes``, ``in 1 hour`` or ``in 6 hours``.
    """
    seconds = (starts_at - now).total_seconds()
    minutes = math.ceil(seconds / 60)
    if minutes < 60:
        return f"in {minutes} minute{'' if minutes == 1 else 's'}"
    hours = round(seconds / 3600)
    return f"in {hours} hour{'' if hours == 1 else 's'}"


def _send_reminder(registration: Registration, offset: str, now: datetime) -> bool:
    """Record a reminder dispatch and notify the attendee, unless another worker already did.

    The ``ReminderDispatch`` insert is the claim. Its unique constraint makes a second worker's
    insert fail after the first commits, so only one of them writes the inbox row and email.

    Args:
        registration: Registration with ``user`` and ``event`` loaded.
        offset: A ``ReminderOffset`` value.
        now: Dispatch timestamp.

    Returns:
        True if this call sent the reminder, False if it was already sent.
    """
    event = registration.event
    lead = _starts_in(event.starts_at, now)
    title = f"{event.title} starts {lead}"
    body = f"{event.title} starts {lead}, on {local_start(event)}."
    with transaction.atomic():
        try:
            with transaction.atomic():
                ReminderDispatch.objects.create(
                    registration=registration, offset=offset, sent_at=now
                )
        except IntegrityError:
            return False
        notify(
            registration.user,
            _REMINDER_KIND[offset],
            title=title,
            body=body,
            url=f"/events/{event.pk}",
            organization=event.organization,
            event=event,
            email_subject=f"Reminder: {title}",
            email_body=body,
        )
    return True


def dispatch_due_reminders(*, now: datetime | None = None) -> int:
    """Send 24-hour and 1-hour reminders to registrations whose event start is in the window.

    Registrations are only picked if they are REGISTERED, the event is PUBLISHED, and the user is
    active. A registration that already has a dispatch for the offset is skipped, and a
    registration that already got the 1-hour reminder never gets the 24-hour one. Each offset is
    walked in primary-key batches until a batch comes back empty, so one call sends every due
    reminder however many there are.

    Args:
        now: Optional reference time (UTC-aware). Defaults to the current time.

    Returns:
        Number of reminders sent by this call.
    """
    current = now or timezone.now()
    sent = 0
    for offset, (earliest, latest) in REMINDER_WINDOWS.items():
        due = (
            Registration.objects.select_related("user", "event", "event__organization")
            .filter(
                status=Registration.Status.REGISTERED,
                event__status=Event.Status.PUBLISHED,
                event__starts_at__gt=current + earliest,
                event__starts_at__lte=current + latest,
                user__is_active=True,
            )
            .exclude(reminder_dispatches__offset=offset)
        )
        if offset == ReminderOffset.H24:
            due = due.exclude(reminder_dispatches__offset=ReminderOffset.H1)
        last_pk: UUID | None = None
        while True:
            page = due.order_by("pk")
            if last_pk is not None:
                page = page.filter(pk__gt=last_pk)
            batch = list(page[:REMINDER_BATCH_SIZE])
            if not batch:
                break
            last_pk = batch[-1].pk
            for registration in batch:
                if _send_reminder(registration, offset, current):
                    sent += 1
    return sent


def queue_email(
    *,
    recipient: str | None,
    subject: str,
    body: str,
    html: str = "",
    kind: str = "",
    user: User | None = None,
    dedupe_key: str | None = None,
    not_before: datetime | None = None,
    max_attempts: int = 5,
    headers: Mapping[str, str] | None = None,
) -> OutboundEmail | None:
    """Persist an outbound email inside the caller's database transaction.

    Uses an inner savepoint so a ``dedupe_key`` collision returns the existing row
    without poisoning any enclosing transaction.

    Args:
        recipient: Destination email address, or None/blank to skip queuing.
        subject: Subject line. Line breaks become spaces, and it is truncated to 255 characters.
        body: Plain text message content.
        html: Optional HTML alternative body.
        kind: Optional notification category label.
        user: Optional linked Engage user.
        dedupe_key: Optional global deduplication key.
        not_before: Earliest delivery timestamp (defaults to now).
        max_attempts: Maximum delivery attempts before terminal failure (>= 1).
        headers: Extra message headers, such as ``List-Unsubscribe``.

    Returns:
        The queued or deduplicated ``OutboundEmail``, or None when ``recipient`` is blank.

    Raises:
        ValueError: If ``max_attempts`` is less than 1.
    """
    if not recipient or not recipient.strip():
        return None
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")
    if dedupe_key is not None and (not dedupe_key or len(dedupe_key) > 255):
        raise ValueError("dedupe_key must be non-empty and at most 255 characters.")

    effective_not_before = not_before or timezone.now()
    try:
        with transaction.atomic():
            return OutboundEmail.objects.create(
                to=recipient.strip(),
                subject=single_line(subject)[:255],
                text=body,
                html=html,
                headers=dict(headers or {}),
                kind=kind[:64],
                user=user,
                not_before=effective_not_before,
                max_attempts=max_attempts,
                dedupe_key=dedupe_key,
            )
    except IntegrityError:
        if dedupe_key is None:
            raise
        existing = OutboundEmail.objects.filter(dedupe_key=dedupe_key).first()
        if existing is None:
            raise
        return existing


def recover_hung_outbound_emails(*, now: datetime | None = None) -> int:
    """Requeue or fail ``OutboundEmail`` rows stuck in ``RUNNING`` for at least 30 minutes.

    Args:
        now: Optional reference timestamp.

    Returns:
        Number of hung outbound emails recovered or transitioned to ``FAILED``.
    """
    current_now = now or timezone.now()
    hung_cutoff = current_now - HUNG_EMAIL_TIMEOUT
    count = 0
    with transaction.atomic():
        hung_emails = list(
            OutboundEmail.objects.select_for_update()
            .filter(
                status=OutboundEmail.Status.RUNNING,
                claimed_at__lte=hung_cutoff,
            )
            .order_by("claimed_at", "created_at", "pk")
        )
        for hung_email in hung_emails:
            hung_email.attempts += 1
            hung_email.claimed_at = None
            hung_email.claimed_by = ""
            if hung_email.attempts >= hung_email.max_attempts:
                hung_email.status = OutboundEmail.Status.FAILED
                hung_email.last_error_code = "hung_timeout"
                hung_email.save(
                    update_fields=[
                        "status",
                        "attempts",
                        "last_error_code",
                        "claimed_at",
                        "claimed_by",
                        "updated_at",
                    ]
                )
            else:
                hung_email.status = OutboundEmail.Status.QUEUED
                hung_email.not_before = current_now
                hung_email.save(
                    update_fields=[
                        "status",
                        "attempts",
                        "not_before",
                        "claimed_at",
                        "claimed_by",
                        "updated_at",
                    ]
                )
            count += 1
    return count


def claim_next_outbound_email(
    worker_id: str, *, now: datetime | None = None
) -> OutboundEmail | None:
    """Claim the next due ``OutboundEmail`` under lock using ``SKIP LOCKED`` when supported.

    Args:
        worker_id: Identifier of the claiming worker.
        now: Optional reference timestamp.

    Returns:
        Claimed ``OutboundEmail`` in ``RUNNING`` state, or None if none are due.
    """
    current_now = now or timezone.now()
    with transaction.atomic():
        qs = (
            OutboundEmail.objects.select_for_update(skip_locked=True)
            if connection.features.has_select_for_update_skip_locked
            else OutboundEmail.objects.select_for_update()
        )
        email = (
            qs.filter(
                status=OutboundEmail.Status.QUEUED,
                not_before__lte=current_now,
            )
            .order_by("not_before", "created_at", "pk")
            .first()
        )
        if email is None:
            return None
        email.status = OutboundEmail.Status.RUNNING
        email.claimed_at = current_now
        email.claimed_by = worker_id[:128]
        email.save(update_fields=["status", "claimed_at", "claimed_by", "updated_at"])
        return email


def process_next_outbound_email(
    worker_id: str, *, now: datetime | None = None
) -> OutboundEmail | None:
    """Claim and deliver the next due ``OutboundEmail`` outside row locks.

    Args:
        worker_id: Identifier of the processing worker.
        now: Optional reference timestamp.

    Returns:
        Updated ``OutboundEmail`` after delivery or retry/failure transition, or None if empty.
    """
    current_now = now or timezone.now()
    email = claim_next_outbound_email(worker_id, now=current_now)
    if email is None:
        return None

    try:
        timeout = getattr(settings, "EMAIL_TIMEOUT", 5) or 5
        mail_connection = get_connection(timeout=timeout)
        message = EmailMultiAlternatives(
            subject=email.subject,
            body=email.text,
            to=[email.to],
            connection=mail_connection,
            headers=dict(email.headers) or None,
        )
        if email.html:
            message.attach_alternative(email.html, "text/html")
        message.send()
    except Exception as exc:
        # Log the exception class only: SMTP errors and tracebacks can carry the address.
        logger.error("Engage email delivery failed (%s)", type(exc).__name__)
        finish_now = now or timezone.now()
        with transaction.atomic():
            locked = OutboundEmail.objects.select_for_update().filter(pk=email.pk).first()
            if locked is None:
                return None
            if (
                locked.status != OutboundEmail.Status.RUNNING
                or locked.claimed_at != email.claimed_at
                or locked.claimed_by != email.claimed_by
            ):
                return locked
            locked.attempts += 1
            locked.last_error_code = type(exc).__name__[:64]
            locked.claimed_at = None
            locked.claimed_by = ""
            if locked.attempts >= locked.max_attempts:
                locked.status = OutboundEmail.Status.FAILED
                locked.save(
                    update_fields=[
                        "status",
                        "attempts",
                        "last_error_code",
                        "claimed_at",
                        "claimed_by",
                        "updated_at",
                    ]
                )
            else:
                backoff = timedelta(seconds=min(30 * (2 ** (locked.attempts - 1)), 3600))
                locked.status = OutboundEmail.Status.QUEUED
                locked.not_before = finish_now + backoff
                locked.save(
                    update_fields=[
                        "status",
                        "attempts",
                        "last_error_code",
                        "not_before",
                        "claimed_at",
                        "claimed_by",
                        "updated_at",
                    ]
                )
            return locked

    finish_now = now or timezone.now()
    with transaction.atomic():
        locked = OutboundEmail.objects.select_for_update().filter(pk=email.pk).first()
        if locked is None:
            return None
        if (
            locked.status != OutboundEmail.Status.RUNNING
            or locked.claimed_at != email.claimed_at
            or locked.claimed_by != email.claimed_by
        ):
            return locked
        locked.status = OutboundEmail.Status.SENT
        locked.sent_at = finish_now
        locked.last_error_code = ""
        locked.claimed_at = None
        locked.claimed_by = ""
        locked.save(
            update_fields=[
                "status",
                "sent_at",
                "last_error_code",
                "claimed_at",
                "claimed_by",
                "updated_at",
            ]
        )
        return locked

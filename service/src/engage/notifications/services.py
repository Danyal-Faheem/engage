"""Durable outbox queueing, hung recovery, and SMTP delivery services."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from .models import OutboundEmail

if TYPE_CHECKING:
    from engage.accounts.models import User

logger = logging.getLogger("engage.notifications")

HUNG_EMAIL_TIMEOUT = timedelta(minutes=30)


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
) -> OutboundEmail | None:
    """Persist an outbound email inside the caller's database transaction.

    Uses an inner savepoint so a ``dedupe_key`` collision returns the existing row
    without poisoning any enclosing transaction.

    Args:
        recipient: Destination email address, or None/blank to skip queuing.
        subject: Subject line (truncated to 255 characters).
        body: Plain text message content.
        html: Optional HTML alternative body.
        kind: Optional notification category label.
        user: Optional linked Engage user.
        dedupe_key: Optional global deduplication key.
        not_before: Earliest delivery timestamp (defaults to now).
        max_attempts: Maximum delivery attempts before terminal failure (>= 1).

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
                subject=subject[:255],
                text=body,
                html=html,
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

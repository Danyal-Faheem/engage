"""Small, best-effort email helper used after authoritative state changes."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.db import transaction

logger = logging.getLogger(__name__)

_email_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="engage-email-")


def queue_email(*, recipient: str | None, subject: str, body: str) -> None:
    """Send an advisory email asynchronously after the transaction commits.

    Args:
        recipient: Destination email address, or None to skip sending.
        subject: Subject line of the email message.
        body: Plain text content of the email message.
    """
    if not recipient:
        return

    def deliver() -> None:
        """Deliver the email via the configured Django email backend."""
        try:
            timeout = getattr(settings, "EMAIL_TIMEOUT", 5) or 5
            connection = get_connection(timeout=timeout)
            EmailMessage(
                subject=subject,
                body=body,
                to=[recipient],
                connection=connection,
            ).send()
        except Exception as exc:  # Email is advisory; persisted state is authoritative.
            # Log the exception class only: SMTP errors and tracebacks can carry the address.
            logger.error("Engage email delivery failed (%s)", type(exc).__name__)

    transaction.on_commit(lambda: _email_executor.submit(deliver))

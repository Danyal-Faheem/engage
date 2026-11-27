"""Durable outbound email notifications for Engage."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

logger = logging.getLogger("engage.notifications")

if TYPE_CHECKING:
    from .services import (
        claim_next_outbound_email,
        process_next_outbound_email,
        queue_email,
        recover_hung_outbound_emails,
    )

_EXPORTED = {
    "claim_next_outbound_email",
    "process_next_outbound_email",
    "queue_email",
    "recover_hung_outbound_emails",
}


def __getattr__(name: str) -> Any:
    """Lazily expose notification services after Django apps are loaded."""
    if name in _EXPORTED:
        from . import services

        return getattr(services, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "claim_next_outbound_email",
    "logger",
    "process_next_outbound_email",
    "queue_email",
    "recover_hung_outbound_emails",
]

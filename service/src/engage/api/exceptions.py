"""Custom REST Framework exception handler for Django core exceptions."""

from __future__ import annotations

import math
from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import ProtectedError
from rest_framework import status
from rest_framework.exceptions import ErrorDetail, Throttled
from rest_framework.exceptions import PermissionDenied as DRFPermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler


def _throttled_message(wait: float | None) -> str:
    """Say when to try again, in words the web app can show as they are.

    Args:
        wait: Seconds until the budget allows another request, or None when it is not known.

    Returns:
        A plain sentence, with the wait rounded up to whole minutes.
    """
    if not wait:
        return "Too many attempts. Try again later."
    minutes = math.ceil(wait / 60)
    return f"Too many attempts. Try again in {minutes} minute{'' if minutes == 1 else 's'}."


def custom_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    """Translate Django core exceptions into proper DRF API responses.

    Args:
        exc: Unhandled exception raised during request processing.
        context: Context dictionary passed by Django REST Framework.

    Returns:
        Response instance if handled, or None to trigger standard Django handling.
    """
    if isinstance(exc, DjangoValidationError):
        if hasattr(exc, "message_dict"):
            exc = DRFValidationError(detail=exc.message_dict)
        elif hasattr(exc, "messages"):
            exc = DRFValidationError(detail=exc.messages)
        else:
            exc = DRFValidationError(detail=str(exc))
    elif isinstance(exc, DjangoPermissionDenied):
        exc = DRFPermissionDenied(detail=str(exc))
    elif isinstance(exc, Throttled):
        # DRF's own text reads "Request was throttled. Expected available in 3512 seconds."
        # The exact number of seconds is still in the Retry-After header.
        exc.detail = ErrorDetail(
            _throttled_message(getattr(exc, "wait", None)), code=exc.default_code
        )
    elif isinstance(exc, ProtectedError):
        # Raised when a delete hits PROTECT foreign keys; the message would leak schema names.
        return Response(
            {"detail": "This record is still referenced and cannot be deleted."},
            status=status.HTTP_409_CONFLICT,
        )

    return exception_handler(exc, context)

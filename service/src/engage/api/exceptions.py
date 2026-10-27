"""Custom REST Framework exception handler for Django core exceptions."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import ProtectedError
from rest_framework import status
from rest_framework.exceptions import PermissionDenied as DRFPermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler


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
    elif isinstance(exc, ProtectedError):
        # Raised when a delete hits PROTECT foreign keys; the message would leak schema names.
        return Response(
            {"detail": "This record is still referenced and cannot be deleted."},
            status=status.HTTP_409_CONFLICT,
        )

    return exception_handler(exc, context)

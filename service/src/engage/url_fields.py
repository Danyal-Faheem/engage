"""Model field for the internal URL of an LMS, shared by connectors and login providers."""

from __future__ import annotations

from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.db import models

from engage.http_guard import GuardError, normalize_site_url, parse_target


def validate_internal_url(value: str) -> None:
    """Accept the internal URLs that the request guard accepts, and no others.

    Args:
        value: The URL to check.

    Raises:
        ValidationError: If no connector request could use the URL.
    """
    try:
        normalize_site_url(value)
        parse_target(value, allow_http=True)
    except (GuardError, ValueError):
        raise ValidationError(
            "Enter an http:// or https:// URL, without a user name, a query or a dot at the end "
            "of the host name."
        ) from None


class InternalURLFormField(forms.URLField):
    """Form field for ``InternalURLField``."""

    default_validators = [validate_internal_url]


class InternalURLField(models.URLField):
    """URL of a server on Engage's own network, such as ``http://lms:8000``.

    Django's own URL check refuses a host without a dot, which is what container networks use.
    Migrations see a plain ``URLField``, because the column is the same.
    """

    default_validators = [validate_internal_url]

    def formfield(self, *args: Any, **kwargs: Any) -> Any:
        """Build the form field with the same check.

        Args:
            *args: Positional options for the form field.
            **kwargs: Options for the form field.

        Returns:
            The form field.
        """
        return super().formfield(*args, **{"form_class": InternalURLFormField, **kwargs})

    def deconstruct(self) -> Any:
        """Describe the field to migrations as a plain ``URLField``.

        Returns:
            The name, import path, positional and keyword arguments.
        """
        name, _path, args, kwargs = super().deconstruct()
        return name, "django.db.models.URLField", args, kwargs

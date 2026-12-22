"""Institution branding: validated settings and the resolved theme.

The operator configures a preset, a primary colour, a logo and a name through environment
variables. Invalid values are ignored with a logged warning so a typo can never stop the service.
The resolved theme is served by ``GET /api/v1/theme/`` and inlined into the SPA HTML so the first
paint already uses the right preset.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import TypedDict

from django.conf import settings
from django.db import DatabaseError

logger = logging.getLogger(__name__)

PRESETS: tuple[str, ...] = ("neutral", "openedx", "moodle", "canvas")
DEFAULT_PRESET = "neutral"
DEFAULT_NAME = "Engage"
MAX_NAME_LENGTH = 60

_HEX_COLOUR = re.compile(r"^#[0-9a-fA-F]{6}$")
_URL_FORBIDDEN = re.compile(r"[\s\"'<>\\`]")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class BrandSettings(TypedDict):
    """Validated branding values; an unset or invalid value is the empty string."""

    preset: str
    primary: str
    logo_url: str
    name: str


class Theme(TypedDict):
    """Resolved theme as sent to the browser."""

    preset: str
    primary: str | None
    logoUrl: str | None
    name: str
    campus_timezone: str | None


def _warn(var: str, reason: str) -> None:
    """Log that a branding variable was ignored.

    Args:
        var: Environment variable name.
        reason: Why the value was rejected.
    """
    logger.warning("Ignoring %s: %s", var, reason)


def valid_logo_url(value: str) -> bool:
    """Check that a logo URL is an https URL with a host or a same-origin path.

    Args:
        value: Candidate URL.

    Returns:
        True when the URL is safe to place in an ``img`` ``src``.
    """
    if not value or _URL_FORBIDDEN.search(value) or _CONTROL_CHARS.search(value):
        return False
    if value.startswith("/"):
        return not value.startswith("//")
    match = re.match(r"^https://([^/?#]+)", value)
    return match is not None and "@" not in match.group(1)


def load_brand_settings(environ: Mapping[str, str]) -> BrandSettings:
    """Read and validate the branding environment variables.

    Args:
        environ: Environment mapping, normally ``os.environ``.

    Returns:
        Validated values. Invalid ones are dropped (empty string) after a logged warning.
    """

    def read(name: str) -> str:
        return environ.get(name, "").strip()

    preset = read("ENGAGE_THEME_PRESET").lower()
    if preset and preset not in PRESETS:
        _warn("ENGAGE_THEME_PRESET", f"expected one of {', '.join(PRESETS)}")
        preset = ""

    primary = read("ENGAGE_BRAND_PRIMARY_COLOR")
    if primary and not _HEX_COLOUR.match(primary):
        _warn("ENGAGE_BRAND_PRIMARY_COLOR", "expected a colour like #1D5FA6")
        primary = ""

    logo_url = read("ENGAGE_BRAND_LOGO_URL")
    if logo_url and not valid_logo_url(logo_url):
        _warn("ENGAGE_BRAND_LOGO_URL", "expected an https URL or a same-origin path")
        logo_url = ""

    name = _CONTROL_CHARS.sub("", read("ENGAGE_BRAND_NAME"))[:MAX_NAME_LENGTH].strip()
    return {
        "preset": preset,
        "primary": primary.upper(),
        "logo_url": logo_url,
        "name": name,
    }


def preset_from_connectors() -> str:
    """Pick a preset from the kinds of the enabled connectors.

    Returns:
        The kind's preset when every enabled connector has the same known kind, else neutral.
    """
    from engage.connectors.models import Connector

    try:
        kinds = set(
            Connector.objects.filter(enabled=True).values_list("kind", flat=True).distinct()
        )
    except DatabaseError:
        return DEFAULT_PRESET
    if len(kinds) == 1:
        (kind,) = kinds
        if kind in PRESETS:
            return str(kind)
    return DEFAULT_PRESET


def resolve_theme() -> Theme:
    """Resolve the theme from settings, falling back to the connector kind.

    Returns:
        The preset, the optional primary colour and logo, the brand name, and the campus time zone,
        which is None when ``ENGAGE_TIME_ZONE`` is not set.
    """
    preset = getattr(settings, "ENGAGE_THEME_PRESET", "") or preset_from_connectors()
    return {
        "preset": preset,
        "primary": getattr(settings, "ENGAGE_BRAND_PRIMARY_COLOR", "") or None,
        "logoUrl": getattr(settings, "ENGAGE_BRAND_LOGO_URL", "") or None,
        "name": getattr(settings, "ENGAGE_BRAND_NAME", "") or DEFAULT_NAME,
        "campus_timezone": getattr(settings, "ENGAGE_TIME_ZONE", "") or None,
    }

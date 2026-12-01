"""Web app manifest and service worker, served from the site root.

Both must sit at the root so the worker's scope covers the whole app, and neither can go through
the SPA catch-all, whose pattern skips paths with a file extension.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path
from typing import Any

from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_safe

from engage.branding import Theme, resolve_theme
from engage.media.models import MediaAsset

MANIFEST_CONTENT_TYPE = "application/manifest+json"
JS_CONTENT_TYPE = "text/javascript; charset=utf-8"
# Bundled with the SPA in frontend/public and copied to the static root by collectstatic. They are
# named here as literals so that a manifest never fails over a missing manifest.json hash entry.
DEFAULT_ICON_192 = "/static/icon-192.png"
DEFAULT_ICON_512 = "/static/icon-512.png"
# The neutral preset's primary colour, used when the institution sets no colour of its own.
NEUTRAL_PRIMARY = "#1d5fa6"
BACKGROUND_COLOUR = "#ffffff"
# Only a logo stored in our own media table can be checked for size without fetching a URL.
_MEDIA_PATH = re.compile(r"^/media/([0-9a-f]{64}(?:_[A-Za-z0-9]{7})?\.(?:webp|png))$")
_MIN_LOGO_SIDE = 512
_SQUARE_TOLERANCE = 0.05
_SERVICE_WORKER_PATH = Path(__file__).with_name("sw.js")


def _logo_icons(logo_url: str | None) -> list[dict[str, str]] | None:
    """Return the institution logo as the app icon, when it is a square raster of useful size.

    Args:
        logo_url: The resolved ``ENGAGE_BRAND_LOGO_URL``, or None.

    Returns:
        A one-entry icon list, or None when the logo is external, not square, or too small.
    """
    match = _MEDIA_PATH.match(logo_url or "")
    if match is None:
        return None
    try:
        asset = (
            MediaAsset.objects.filter(file=match.group(1))
            .only("width", "height", "content_type")
            .first()
        )
    except DatabaseError:
        return None
    if asset is None:
        return None
    short_side = min(asset.width, asset.height)
    long_side = max(asset.width, asset.height)
    if short_side < _MIN_LOGO_SIDE or long_side - short_side > _SQUARE_TOLERANCE * long_side:
        return None
    return [
        {
            "src": str(logo_url),
            "sizes": f"{asset.width}x{asset.height}",
            "type": asset.content_type,
            "purpose": "any",
        }
    ]


def build_manifest(theme: Theme) -> dict[str, Any]:
    """Build the web app manifest from the resolved institution theme.

    Args:
        theme: Resolved branding: name, optional primary colour and optional logo URL.

    Returns:
        A manifest dictionary: standalone display at the site root, with the logo or the bundled
        icons.
    """
    name = theme["name"]
    icons = _logo_icons(theme["logoUrl"]) or [
        {"src": DEFAULT_ICON_192, "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": DEFAULT_ICON_512, "sizes": "512x512", "type": "image/png", "purpose": "any"},
    ]
    return {
        "name": name,
        "short_name": name[:12],
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "theme_color": theme["primary"] or NEUTRAL_PRIMARY,
        "background_color": BACKGROUND_COLOUR,
        "icons": icons,
    }


@require_safe
def manifest_view(request: HttpRequest) -> JsonResponse:
    """Serve the web app manifest for the current branding.

    Args:
        request: The incoming request. Only GET and HEAD are allowed.

    Returns:
        The manifest as ``application/manifest+json``, cacheable for five minutes.
    """
    response = JsonResponse(
        build_manifest(resolve_theme()),
        content_type=MANIFEST_CONTENT_TYPE,
    )
    response["Cache-Control"] = "public, max-age=300"
    return response


@functools.lru_cache(maxsize=1)
def _service_worker_source() -> str:
    """Read the worker script once per process.

    Returns:
        The text of ``sw.js``.
    """
    return _SERVICE_WORKER_PATH.read_text(encoding="utf-8")


@require_safe
def service_worker_view(request: HttpRequest) -> HttpResponse:
    """Serve the service worker at ``/sw.js`` so its scope is the whole site.

    Args:
        request: The incoming request. Only GET and HEAD are allowed.

    Returns:
        The script as JavaScript, never cached by the browser's HTTP cache, with an explicit
        ``Service-Worker-Allowed`` scope.
    """
    response = HttpResponse(_service_worker_source(), content_type=JS_CONTENT_TYPE)
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response

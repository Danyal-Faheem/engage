"""HTTP view that serves stored media files from the default storage."""

from __future__ import annotations

import re

from django.core.files.storage import default_storage
from django.http import (
    FileResponse,
    Http404,
    HttpRequest,
    HttpResponseBase,
    HttpResponseNotAllowed,
)

from .models import MediaAsset

# Names are "<sha256>.<ext>", and storage adds "_<7 letters or digits>" when the name is taken.
_STORED_NAME = re.compile(r"^[0-9a-f]{64}(?:_[A-Za-z0-9]{7})?\.(?:webp|png)$")

# Images are immutable: the name is the content hash, so browsers and proxies may cache them.
_CACHE_CONTROL = "public, max-age=31536000, immutable"
# An image must never run script or load anything, even when opened directly.
_CONTENT_SECURITY_POLICY = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


def serve_media(request: HttpRequest, name: str) -> HttpResponseBase:
    """Serve one stored image, but only for a file that an asset row references.

    Args:
        request: The incoming HTTP request.
        name: Storage name from the URL.

    Returns:
        The file, with its recorded content type and headers that stop browsers sniffing it.

    Raises:
        Http404: If the name is malformed, unknown, or the file is missing.
    """
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    if not _STORED_NAME.match(name):
        raise Http404
    asset = MediaAsset.objects.only("content_type").filter(file=name).first()
    if asset is None:
        raise Http404
    try:
        handle = default_storage.open(name, "rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    response = FileResponse(handle, content_type=asset.content_type)
    response["Content-Disposition"] = "inline"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = _CACHE_CONTROL
    response["Content-Security-Policy"] = _CONTENT_SECURITY_POLICY
    return response

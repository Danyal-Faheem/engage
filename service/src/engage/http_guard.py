"""Shared guards for outbound HTTP: origin comparison, body caps, and timeouts.

The Open edX connector client and LTI Dynamic Registration both talk to a remote LMS, and both
must bound what a remote server can make Engage read. The pieces they have in common live here so
there is one implementation of each guard.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterable

DEFAULT_CONNECT_TIMEOUT = 3.0
STREAM_CHUNK_SIZE = 65536
_DEFAULT_PORTS = {"http": 80, "https": 443}


class ResponseTooLarge(Exception):  # noqa: N818
    """Raised when a response body is, or declares itself to be, over the size cap."""

    def __init__(self, max_bytes: int, *, declared: int | None = None) -> None:
        """Initialize the error.

        Args:
            max_bytes: The cap that was exceeded.
            declared: The length announced by Content-Length, when that is what tripped the cap.
        """
        super().__init__(f"Response exceeds {max_bytes} bytes")
        self.max_bytes = max_bytes
        self.declared = declared


def origin_of(url: str) -> tuple[str, str, int | None]:
    """Return the (scheme, host, port) origin of an absolute URL, with default ports filled in.

    Components are parsed, never compared as string prefixes, so ``https://lms.example.edu`` and
    ``https://lms.example.edu.attacker.io`` are different origins.

    Args:
        url: Absolute http or https URL.

    Returns:
        Lower-cased scheme and host, and the explicit or default port.

    Raises:
        ValueError: If the URL has an invalid port.
    """
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or _DEFAULT_PORTS.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def check_declared_length(content_length: str | None, max_bytes: int) -> None:
    """Refuse a response whose Content-Length announces a body over the cap.

    A missing or unparseable header is not an error here. The streaming read enforces the cap
    for bodies that lie about, or omit, their length.

    Args:
        content_length: Raw Content-Length header value, if any.
        max_bytes: Maximum number of body bytes allowed.

    Raises:
        ResponseTooLarge: If the declared length is over max_bytes.
    """
    if content_length is None:
        return
    try:
        declared = int(content_length)
    except ValueError:
        return
    if declared > max_bytes:
        raise ResponseTooLarge(max_bytes, declared=declared)


def read_capped_body(chunks: Iterable[bytes], max_bytes: int) -> bytes:
    """Collect streamed body chunks, aborting as soon as the total passes the cap.

    The caller closes the connection when this raises, so the rest of an oversized body is never
    read.

    Args:
        chunks: Body chunks, in order.
        max_bytes: Maximum number of body bytes allowed.

    Returns:
        The whole body.

    Raises:
        ResponseTooLarge: If the body is longer than max_bytes.
    """
    body = bytearray()
    for chunk in chunks:
        if chunk:
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ResponseTooLarge(max_bytes)
    return bytes(body)

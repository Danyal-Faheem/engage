"""Redact bearer tokens that the app carries in URL paths before they reach a log line.

The invite, SAML hand-off, LTI continue, and deep-link picker routes put a secret in the path, and
query strings can carry tokens too. This module uses only the standard library, so the gunicorn
logger class can import it before Django is configured.
"""

from __future__ import annotations

import re

REDACTED = "[redacted]"

# Each pattern keeps the route prefix in group 1 and replaces the token segment after it. The
# prefixes are not anchored, so a mount point in front of them does not stop the match. The
# deep-link return route carries a UUID and no token, so it does not match the picker pattern.
_SECRET_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(/auth/saml/complete/)[^/?#\s\"']+"),
    re.compile(r"(/lti/continue/)[^/?#\s\"']+"),
    re.compile(r"(/lti/register/)[^/?#\s\"']+"),
    re.compile(r"(/lti/deep-link/)[^/?#\s\"']+(?=/picker)"),
    # The public record link: the API path, and the page the single-page app serves at the same
    # token. The page pattern is unanchored, so a mount point or an absolute URL still matches. The
    # negative lookbehind keeps a student's own /me/record paths, which carry no token, unmatched.
    re.compile(r"(/api/v1/record/)[^/?#\s\"']+"),
    re.compile(r"(?<!/me)(/record/)[^/?#\s\"']+"),
)

# Drops the query string from path-like text. Query parameters can carry secrets, so logs never
# keep them.
_QUERY_PATTERN = re.compile(r"(/[^\s\"'?#]*)\?[^\s\"']*")


def redact_secret_paths(text: str) -> str:
    """Replace the bearer-token path segment of each secret-carrying route with ``[redacted]``.

    Args:
        text: Log text, exception text, or a path that may contain one of the routes.

    Returns:
        The text with each token segment replaced. Other text is returned unchanged.
    """
    result = text
    for pattern in _SECRET_PATH_PATTERNS:
        result = pattern.sub(rf"\1{REDACTED}", result)
    return result


def redact_request_target(text: str) -> str:
    """Drop query strings from path-like text and redact the secret path segments.

    Use this for request targets and request lines, where the query string is not needed.

    Args:
        text: A request target such as ``/lti/continue/<token>/?x=1``, or a full request line.

    Returns:
        The text without query strings and with each token segment replaced.
    """
    return redact_secret_paths(_QUERY_PATTERN.sub(r"\1", text))

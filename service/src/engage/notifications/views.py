"""Public, login-free unsubscribe pages for email notifications."""

from __future__ import annotations

import html
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from .models import NotificationKind
from .services import (
    InvalidUnsubscribeTokenError,
    unsubscribe_kind_for_token,
    unsubscribe_with_token,
)

_BODY_STYLE = (
    "font-family: system-ui, sans-serif; max-width: 36rem; margin: 3rem auto; "
    "padding: 0 1rem; line-height: 1.5;"
)

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Email preferences</title>
</head>
<body style="{body_style}">
<main>
<h1 style="font-size: 1.5rem; margin-top: 0;">{heading}</h1>
<p>{message}</p>
{form}
</main>
</body>
</html>
"""


def _page(heading: str, message: str, form: str = "", status: int = 200) -> HttpResponse:
    """Render the unsubscribe page with escaped text and no-referrer headers.

    The token is in the URL, so no-referrer stops it leaking to other sites through a Referer.

    Args:
        heading: Page heading, escaped here.
        message: Body text, escaped here.
        form: Trusted HTML for the one form, or empty.
        status: HTTP status code.

    Returns:
        The HTML response.
    """
    response = HttpResponse(
        _PAGE.format(
            body_style=_BODY_STYLE,
            heading=html.escape(heading),
            message=html.escape(message),
            form=form,
        ),
        status=status,
        content_type="text/html; charset=utf-8",
    )
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


_INVALID = ("This link is not valid", "The link may be incomplete or out of date.")


@method_decorator(csrf_exempt, name="dispatch")
class NotificationUnsubscribeView(View):
    """Turn off email for one notification kind, using a signed token and no login.

    GET only shows a confirmation with a button, so mail scanners that fetch links cannot change
    a preference. POST performs the change. Mail clients use POST for RFC 8058 one-click
    unsubscribe.
    """

    def get(self, request: HttpRequest, token: str, **_: Any) -> HttpResponse:
        """Show what the link will turn off, and change nothing.

        Args:
            request: The incoming request.
            token: Signed unsubscribe token from the URL.

        Returns:
            Confirmation page, or a 404 page for an invalid token.
        """
        try:
            _user, kind = unsubscribe_kind_for_token(token)
        except InvalidUnsubscribeTokenError:
            return _page(*_INVALID, status=404)
        label = NotificationKind(kind).label.lower()
        form = (
            '<form method="post">'
            '<button type="submit" style="min-height: 44px; padding: 0 1rem;">'
            f"Turn off {html.escape(label)} emails</button></form>"
        )
        return _page(
            "Turn off these emails?",
            f"You will stop getting {label} emails. Your in-app notifications stay the same.",
            form,
        )

    def post(self, request: HttpRequest, token: str, **_: Any) -> HttpResponse:
        """Turn off email for the kind named in the token.

        Args:
            request: The incoming request. Its body is not read.
            token: Signed unsubscribe token from the URL.

        Returns:
            Confirmation page, or a 404 page for an invalid token.
        """
        try:
            kind = unsubscribe_with_token(token)
        except InvalidUnsubscribeTokenError:
            return _page(*_INVALID, status=404)
        label = NotificationKind(kind).label.lower()
        return _page(
            "You are unsubscribed",
            f"You will no longer get {label} emails. Your in-app notifications are unchanged.",
        )

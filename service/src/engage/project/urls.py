"""URL routing configuration for the Engage service."""

from __future__ import annotations

import re
from typing import Any, cast

from django.conf import settings
from django.contrib import admin
from django.http import HttpRequest, JsonResponse
from django.template.response import TemplateResponse
from django.urls import include, path, re_path
from django.utils.decorators import method_decorator
from django.utils.html import json_script
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.generic import TemplateView

from engage.branding import resolve_theme
from engage.jobs.health import get_queue_health

_HTML_TAG = re.compile(r"<html\b([^>]*)>", re.IGNORECASE)
_DATA_THEME = re.compile(r"\sdata-theme=(\"[^\"]*\"|'[^']*')", re.IGNORECASE)


def _inline_theme(response: Any) -> None:
    """Set ``data-theme`` on ``<html>`` and add the theme JSON before ``</head>``.

    The SPA reads the JSON before its first render, so there is no flash of the wrong theme and
    no extra request. ``json_script`` escapes ``<``, ``>`` and ``&``, so a brand name cannot
    break out of the script element.

    Args:
        response: The rendered template response; its content is replaced.
    """
    theme = resolve_theme()
    html = response.content.decode("utf-8")
    attribute = f' data-theme="{theme["preset"]}"'

    def set_attribute(match: re.Match[str]) -> str:
        attrs = _DATA_THEME.sub("", match.group(1))
        return f"<html{attrs}{attribute}>"

    html = _HTML_TAG.sub(set_attribute, html, count=1)
    block = json_script(dict(theme), "engage-theme")
    html = re.sub(r"</head>", lambda _m: f"{block}\n</head>", html, count=1, flags=re.IGNORECASE)
    response.content = html.encode("utf-8")


@method_decorator(ensure_csrf_cookie, name="dispatch")
class SPAIndexView(TemplateView):
    """Serve the compiled React SPA index.html."""

    template_name: str = "index.html"

    def render_to_response(self, context: dict[str, Any], **response_kwargs: Any) -> Any:
        """Render the page, then inline the resolved theme into the HTML.

        Args:
            context: Template context.
            **response_kwargs: Passed to the response class.

        Returns:
            A lazily rendered response whose body carries ``data-theme`` and the theme JSON.
        """
        response = cast(TemplateResponse, super().render_to_response(context, **response_kwargs))
        response.add_post_render_callback(_inline_theme)
        return response


home_view = SPAIndexView.as_view()


def healthz(request: HttpRequest) -> JsonResponse:
    """Return a health check status response, optionally including staff-only queue metrics.

    Args:
        request: The incoming HTTP request.

    Returns:
        A JSON response confirming service health (and queue lag for staff on ``?detail=1``).
    """
    if request.GET.get("detail") == "1":
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.is_staff:
            return JsonResponse({"status": "ok", "queues": get_queue_health()})
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("", home_view, name="home"),
    path("admin/", admin.site.urls),
    path("auth/", include("engage.identity.urls")),
    path("api/v1/", include("engage.api.urls")),
    path("lti/", include("engage.lti.urls")),
    re_path(r"^healthz/?$", healthz, name="healthz"),
]

if getattr(settings, "ENABLE_FAKE_OAUTH", False):
    urlpatterns.insert(
        0,
        path("fake_oauth/", include("engage.fake_oauth.urls", namespace="fake_oauth")),
    )

if getattr(settings, "ENABLE_FAKE_LMS", False):
    urlpatterns.insert(
        0,
        path("fake_lms/", include("engage.fake_lms.urls", namespace="fake_lms")),
    )

if getattr(settings, "ENABLE_FAKE_CANVAS", False):
    urlpatterns.insert(
        0,
        path("fake_canvas/", include("engage.fake_canvas.urls", namespace="fake_canvas")),
    )

if getattr(settings, "ENABLE_FAKE_SSO", False):
    urlpatterns.insert(
        0,
        path("fake_sso/", include("engage.fake_sso.urls", namespace="fake_sso")),
    )

urlpatterns.append(
    re_path(
        r"^(?!(api|admin|lti|auth|fake_oauth|fake_lms|fake_canvas|fake_sso|static|healthz)(/|$)|.*\.[a-zA-Z0-9]+(/|$)).*$",
        home_view,
        name="spa-catchall",
    )
)

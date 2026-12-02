"""URL routing configuration for the Engage service."""

from __future__ import annotations

import re
import secrets
from functools import partial
from typing import Any, cast

from django.conf import settings
from django.contrib import admin
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.template.response import TemplateResponse
from django.urls import include, path, re_path
from django.utils.decorators import method_decorator
from django.utils.html import json_script
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.generic import TemplateView

from engage.branding import resolve_theme
from engage.jobs.health import get_queue_health
from engage.media.views import serve_media
from engage.notifications.views import NotificationUnsubscribeView
from engage.project.cache_health import database_cache_status
from engage.project.observability import render_metrics_text
from engage.project.previews import preview_tags
from engage.pwa.views import manifest_view, service_worker_view

_HTML_TAG = re.compile(r"<html\b([^>]*)>", re.IGNORECASE)
_DATA_THEME = re.compile(r"\sdata-theme=(\"[^\"]*\"|'[^']*')", re.IGNORECASE)
_TITLE = re.compile(r"<title>.*?</title>", re.IGNORECASE | re.DOTALL)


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
    blocks = [json_script(dict(theme), "engage-theme")]
    if getattr(settings, "ENGAGE_DEMO_MODE", False):
        # Read before the first render, so the demo banner is there from the first paint.
        blocks.append(json_script({"enabled": True}, "engage-demo"))
    html = re.sub(
        r"</head>", lambda _m: "\n".join(blocks) + "\n</head>", html, count=1, flags=re.IGNORECASE
    )
    response.content = html.encode("utf-8")


def _inline_link_previews(response: Any, path: str) -> None:
    """Replace the page title and add Open Graph tags before ``</head>``, when the page has any.

    Args:
        response: The rendered template response; its content is replaced when there are tags.
        path: The request path, which decides whether the page has a preview.
    """
    tags = preview_tags(path)
    if not tags:
        return
    html = _TITLE.sub("", response.content.decode("utf-8"), count=1)
    html = re.sub(r"</head>", lambda _m: tags + "\n</head>", html, count=1, flags=re.IGNORECASE)
    response.content = html.encode("utf-8")


@method_decorator(ensure_csrf_cookie, name="dispatch")
class SPAIndexView(TemplateView):
    """Serve the compiled React SPA index.html."""

    template_name: str = "index.html"

    def render_to_response(self, context: dict[str, Any], **response_kwargs: Any) -> Any:
        """Render the page, then inline the resolved theme and any link preview into the HTML.

        Args:
            context: Template context.
            **response_kwargs: Passed to the response class.

        Returns:
            A lazily rendered response whose body carries ``data-theme`` and the theme JSON.
        """
        response = cast(TemplateResponse, super().render_to_response(context, **response_kwargs))
        response.add_post_render_callback(_inline_theme)
        response.add_post_render_callback(partial(_inline_link_previews, path=self.request.path))
        return response


home_view = SPAIndexView.as_view()


def healthz(request: HttpRequest) -> JsonResponse:
    """Return a health check status response, optionally including staff-only diagnostics.

    Plain requests always get ``{"status": "ok"}``. Staff requests with ``?detail=1`` also get queue
    lag and, when DatabaseCache is the default cache, whether its table exists. A missing table
    sets the detail ``status`` to ``"degraded"``; the HTTP status stays 200.

    Args:
        request: The incoming HTTP request.

    Returns:
        A JSON response confirming service health, with staff-only diagnostics on ``?detail=1``.
    """
    if request.GET.get("detail") == "1":
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.is_staff:
            payload: dict[str, object] = {"status": "ok", "queues": get_queue_health()}
            cache = database_cache_status()
            if cache is not None:
                payload["cache"] = {
                    "backend": "database",
                    "table": cache["table"],
                    "present": cache["present"],
                }
                if not cache["present"]:
                    payload["status"] = "degraded"
            return JsonResponse(payload)
    return JsonResponse({"status": "ok"})


def metrics_view(request: HttpRequest) -> HttpResponse:
    """Expose Prometheus text metrics behind a static bearer token.

    DB-backed metrics (queue depths/ages and sync failure totals) reflect cluster-wide state
    across Gunicorn workers, while login failure counters and HTTP request duration histograms
    are per-worker in-process metrics unless running ``GUNICORN_WORKERS=1``.

    Args:
        request: The incoming HTTP request.

    Returns:
        Prometheus 0.0.4 metrics payload, 404 when disabled, or 401 when unauthorized.
    """
    expected_token = str(getattr(settings, "ENGAGE_METRICS_TOKEN", "") or "").strip()
    if not expected_token:
        return HttpResponse("Not found", status=404, content_type="text/plain; charset=utf-8")

    auth_header = str(request.META.get("HTTP_AUTHORIZATION", "") or "")
    scheme, _, supplied = auth_header.partition(" ")
    if (
        scheme.lower() != "bearer"
        or not supplied.strip()
        or not secrets.compare_digest(supplied.strip(), expected_token)
    ):
        response = HttpResponse(
            "Unauthorized",
            status=401,
            content_type="text/plain; charset=utf-8",
        )
        response["WWW-Authenticate"] = "Bearer"
        return response

    return HttpResponse(
        render_metrics_text(),
        content_type="text/plain; version=0.0.4; charset=utf-8",
    )


urlpatterns = [
    path("", home_view, name="home"),
    # Outside the SPA catch-all, which skips paths with a file extension.
    path("manifest.webmanifest", manifest_view, name="pwa-manifest"),
    path("sw.js", service_worker_view, name="pwa-service-worker"),
    path(
        "unsubscribe/<str:token>/",
        NotificationUnsubscribeView.as_view(),
        name="notification-unsubscribe",
    ),
    path("admin/", admin.site.urls),
    path("media/<str:name>", serve_media, name="media-file"),
    path("auth/", include("engage.identity.urls")),
    path("api/v1/", include("engage.api.urls")),
    path("lti/", include("engage.lti.urls")),
    re_path(r"^healthz/?$", healthz, name="healthz"),
    re_path(r"^metrics/?$", metrics_view, name="metrics"),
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

if getattr(settings, "ENGAGE_DEMO_MODE", False):
    urlpatterns.insert(
        0,
        path("auth/demo/", include("engage.demo.urls", namespace="demo")),
    )

urlpatterns.append(
    re_path(
        r"^(?!(api|admin|lti|auth|media|fake_oauth|fake_lms|fake_canvas|fake_sso|static|healthz|metrics)(/|$)|.*\.[a-zA-Z0-9]+(/|$)).*$",
        home_view,
        name="spa-catchall",
    )
)

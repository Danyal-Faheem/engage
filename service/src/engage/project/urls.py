"""URL routing configuration for the Engage service."""

from django.conf import settings
from django.contrib import admin
from django.http import HttpRequest, JsonResponse
from django.urls import include, path, re_path
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.generic import TemplateView


@method_decorator(ensure_csrf_cookie, name="dispatch")
class SPAIndexView(TemplateView):
    """Serve the compiled React SPA index.html."""

    template_name: str = "index.html"


home_view = SPAIndexView.as_view()


def healthz(request: HttpRequest) -> JsonResponse:
    """Return a health check status response.

    Args:
        request: The incoming HTTP request.

    Returns:
        A JSON response confirming service health.
    """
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

urlpatterns.append(
    re_path(
        r"^(?!(api|admin|lti|auth|fake_oauth|fake_lms|static|healthz)(/|$)|.*\.[a-zA-Z0-9]+(/|$)).*$",
        home_view,
        name="spa-catchall",
    )
)

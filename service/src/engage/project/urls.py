"""URL routing configuration for the Engage service."""

from django.conf import settings
from django.contrib import admin
from django.http import HttpRequest, JsonResponse
from django.urls import include, path, re_path
from django.views.generic import TemplateView


class SPAIndexView(TemplateView):
    """Serve the compiled React SPA index.html or fallback to home.html."""

    template_names: list[str] = ["index.html", "home.html"]

    def get_template_names(self) -> list[str]:
        """Return candidate templates in priority order.

        Returns:
            A list of template names to try in order.
        """
        return self.template_names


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
    path("organizations/", include("engage.organizations.urls")),
    path("events/", include("engage.events.urls")),
    path("healthz", healthz, name="healthz"),
]

if getattr(settings, "ENABLE_FAKE_OAUTH", False):
    urlpatterns.insert(
        0,
        path("fake_oauth/", include("engage.fake_oauth.urls", namespace="fake_oauth")),
    )

urlpatterns.append(
    re_path(
        r"^(?!(api|admin|lti|auth|fake_oauth|organizations|events|static|healthz|favicon\.ico|robots\.txt)(/|$)).*$",
        home_view,
        name="spa-catchall",
    )
)

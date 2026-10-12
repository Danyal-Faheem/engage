"""URL routing configuration for the Engage service."""

from django.contrib import admin
from django.http import HttpRequest, JsonResponse
from django.urls import include, path
from django.utils.decorators import method_decorator
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.generic import TemplateView


@method_decorator(xframe_options_exempt, name="dispatch")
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
    path("api/v1/", include("engage.api.urls")),
    path("api/", include("engage.api.urls")),
    path("lti/", include("engage.lti.urls")),
    path("organizations/", include("engage.organizations.urls")),
    path("events/", include("engage.events.urls")),
    path("healthz", healthz, name="healthz"),
]

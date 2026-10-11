from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.generic import TemplateView

home_view = xframe_options_exempt(TemplateView.as_view(template_name="home.html"))

urlpatterns = [
    path("", home_view, name="home"),
    path("admin/", admin.site.urls),
    path("api/v1/", include("engage.api.urls")),
    path("api/", include("engage.api.urls")),
    path("lti/", include("engage.lti.urls")),
    path("organizations/", include("engage.organizations.urls")),
    path("events/", include("engage.events.urls")),
    path("healthz", lambda request: JsonResponse({"status": "ok"}), name="healthz"),
]

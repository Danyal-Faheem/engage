"""Admin mixin that reports service-layer refusals as a visible error instead of a 500."""

from __future__ import annotations

from typing import Any

from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect


class ServiceErrorAdminMixin(admin.ModelAdmin):
    """Redirect back with an error message when a service refuses an admin save.

    Forms check the common rules first and show field errors. This is the safety net for
    rules only the service can see, such as a registration racing a capacity change.
    """

    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        """Render the change form, turning a service ValidationError into an error message.

        Args:
            request: The incoming HTTP request.
            object_id: Primary key of the object being changed, or None when adding.
            form_url: Optional form URL override.
            extra_context: Extra template context.

        Returns:
            The admin response, or a redirect back to the same form when a service refused.
        """
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except ValidationError as exc:
            # The admin transaction has already rolled back, so nothing partial was saved.
            self.message_user(request, "; ".join(exc.messages), level=messages.ERROR)
            return HttpResponseRedirect(request.get_full_path())

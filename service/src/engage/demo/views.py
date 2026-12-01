"""Demo sign-in views: list the seeded demo people, and sign in as one of them without a password.

The routes are mounted only when ``ENGAGE_DEMO_MODE`` is on. Each view also checks the flag and
DEBUG at request time, and refuses any request that does not name a loopback host, so the sign-in
cannot be used from another machine even when the port is reachable.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth import login as auth_login
from django.http import HttpRequest, JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from engage.accounts.models import User

from .personas import PERSONAS, PERSONAS_BY_KEY

LOCAL_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})
NOT_LOCAL_DETAIL = "Demo sign-in only works when the demo is opened on localhost."
NOT_SEEDED_DETAIL = "The demo people are not seeded yet. Run engage_seed_showcase."


def _refusal(request: HttpRequest) -> JsonResponse | None:
    """Return the response that refuses a demo request, or None when it may proceed.

    Args:
        request: The incoming request.

    Returns:
        A 404 when demo mode is off, a 403 when the request does not name a loopback host, or None.
    """
    if not (getattr(settings, "ENGAGE_DEMO_MODE", False) and settings.DEBUG):
        return JsonResponse({"detail": "Not found."}, status=404)
    if urlsplit(f"//{request.get_host()}").hostname not in LOCAL_HOSTNAMES:
        return JsonResponse({"detail": NOT_LOCAL_DETAIL}, status=403)
    return None


@method_decorator(never_cache, name="dispatch")
class DemoPersonasView(View):
    """Lists the demo people who are seeded, so the sign-in page can offer them."""

    http_method_names = ["get"]

    def get(self, request: HttpRequest) -> JsonResponse:
        """Return the seeded demo people as ``{"personas": [{"key", "name"}, ...]}``.

        Args:
            request: The incoming request.

        Returns:
            The list of seeded personas, or a refusal response.
        """
        refusal = _refusal(request)
        if refusal is not None:
            return refusal
        names = dict(
            User.objects.filter(
                email__in=[persona.email for persona in PERSONAS], is_active=True
            ).values_list("email", "display_name")
        )
        personas = [
            {"key": persona.key, "name": names[persona.email]}
            for persona in PERSONAS
            if persona.email in names
        ]
        return JsonResponse({"personas": personas})


@method_decorator(never_cache, name="dispatch")
class DemoSignInView(View):
    """Signs the browser in as one seeded demo person. The CSRF middleware checks its token."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> JsonResponse:
        """Start a session for the chosen persona, with no password.

        Args:
            request: The incoming request, with a JSON body ``{"persona": "student"}``.

        Returns:
            The signed-in name, or a refusal, a 400 for an unknown persona, or a 404 when the
            persona has not been seeded.
        """
        refusal = _refusal(request)
        if refusal is not None:
            return refusal
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            body = None
        key = body.get("persona") if isinstance(body, dict) else None
        persona = PERSONAS_BY_KEY.get(key) if isinstance(key, str) else None
        if persona is None:
            return JsonResponse({"detail": "Choose a demo person to sign in as."}, status=400)
        user = User.objects.filter(email=persona.email, is_active=True).first()
        if user is None:
            return JsonResponse({"detail": NOT_SEEDED_DETAIL}, status=404)
        auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        return JsonResponse({"name": user.display_name})

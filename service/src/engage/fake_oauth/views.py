"""Fake OAuth2 provider views for testing and Playwright E2E automation."""

from __future__ import annotations

from html import escape
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

USER_PROFILES: dict[str, dict[str, Any]] = {
    "learner": {
        "id": 1,
        "username": "learner",
        "name": "Jane Student",
        "email": "learner@campus.edu",
    },
    "officer": {
        "id": 2,
        "username": "officer",
        "name": "Alex Officer",
        "email": "officer@campus.edu",
    },
    "admin": {
        "id": 3,
        "username": "admin",
        "name": "Dean Smith",
        "email": "admin@campus.edu",
    },
}

AUTHORIZE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Fake OAuth Provider Authorization</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #f8fafc;
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 100vh;
      margin: 0;
    }}
    .card {{
      background: white;
      border-radius: 16px;
      padding: 32px;
      box-shadow: 0 4px 12px rgba(0,0,0,0.08);
      max-width: 400px;
      width: 100%;
      text-align: center;
    }}
    h1 {{
      font-size: 20px;
      font-weight: 700;
      margin-bottom: 8px;
      color: #0f172a;
    }}
    p {{
      font-size: 13px;
      color: #64748b;
      margin-bottom: 24px;
    }}
    .btn {{
      display: block;
      width: 100%;
      padding: 12px;
      margin-bottom: 12px;
      border: none;
      border-radius: 8px;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
      transition: opacity 0.2s;
    }}
    .btn-learner {{ background: #0284c7; color: white; }}
    .btn-officer {{ background: #0d9488; color: white; }}
    .btn-admin {{ background: #4f46e5; color: white; }}
    .btn-deny {{ background: #ef4444; color: white; }}
    .btn:hover {{ opacity: 0.9; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Sign In with Campus edX</h1>
    <p>Select an account or deny authorization to continue.</p>
    <form method="POST" action="">
      <input type="hidden" name="redirect_uri" value="{redirect_uri}">
      <input type="hidden" name="state" value="{state}">
      <input type="hidden" name="client_id" value="{client_id}">
      <input type="hidden" name="code_challenge" value="{code_challenge}">

      <button type="submit" name="user" value="learner" class="btn btn-learner">
        Sign In as Learner
      </button>
      <button type="submit" name="user" value="officer" class="btn btn-officer">
        Sign In as Officer
      </button>
      <button type="submit" name="user" value="admin" class="btn btn-admin">
        Sign In as Admin
      </button>
      <button type="submit" name="error" value="access_denied" class="btn btn-deny">
        Deny Authorization
      </button>
    </form>
  </div>
</body>
</html>"""


def _append_query_params(url: str, params: dict[str, str]) -> str:
    """Safely append query parameters to an existing URL.

    Args:
        url: Target destination URL.
        params: Query parameters dictionary to add.

    Returns:
        Combined URL string.
    """
    parsed = urlparse(url)
    existing_params = dict(parse_qsl(parsed.query))
    existing_params.update(params)
    new_query = urlencode(existing_params)
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            new_query,
            parsed.fragment,
        )
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
def authorize_view(request: HttpRequest) -> HttpResponse:
    """Handle OAuth2 authorization request.

    Supports direct bypass via `user` or `error` query/POST parameter,
    or renders an interactive selection screen for Playwright automation.

    Args:
        request: Incoming HTTP request.

    Returns:
        HttpResponse redirecting to redirect_uri or rendering HTML buttons.
    """
    data = request.POST if request.method == "POST" else request.GET

    client_id = data.get("client_id", "")
    redirect_uri = data.get("redirect_uri", "")
    state = data.get("state", "")
    code_challenge = data.get("code_challenge", "")
    user = data.get("user", "").strip()
    error = data.get("error", "").strip()

    if not redirect_uri:
        return JsonResponse(
            {"error": "invalid_request", "detail": "Missing redirect_uri"},
            status=400,
        )

    if error:
        dest = _append_query_params(redirect_uri, {"error": error, "state": state})
        return redirect(dest)

    if user:
        dest = _append_query_params(redirect_uri, {"code": user, "state": state})
        return redirect(dest)

    html = AUTHORIZE_HTML.format(
        redirect_uri=escape(redirect_uri),
        state=escape(state),
        client_id=escape(client_id),
        code_challenge=escape(code_challenge),
    )
    return HttpResponse(html, content_type="text/html; charset=utf-8")


@csrf_exempt
@require_http_methods(["POST"])
def token_view(request: HttpRequest) -> JsonResponse:
    """Exchange authorization code for an OAuth2 bearer access token.

    Args:
        request: Incoming HTTP POST request containing code parameter.

    Returns:
        JsonResponse containing bearer token payload.
    """
    code = request.POST.get("code", "learner").strip()
    if not code:
        code = "learner"

    return JsonResponse(
        {
            "access_token": code,
            "token_type": "Bearer",
            "expires_in": 3600,
        }
    )


@require_GET
def jwks_view(request: HttpRequest) -> JsonResponse:
    """Return empty JWKS to cause OpenEdxOAuthAdapter to fall back to User API.

    Args:
        request: Incoming HTTP GET request.

    Returns:
        JsonResponse with empty keys array.
    """
    return JsonResponse({"keys": []})


@require_GET
def user_me_view(request: HttpRequest) -> JsonResponse:
    """Return Open edX user profile corresponding to the bearer token code.

    Args:
        request: Incoming HTTP GET request with Authorization header.

    Returns:
        JsonResponse with user profile payload.
    """
    auth_header = request.headers.get("Authorization", "")
    token = ""
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()

    profile = USER_PROFILES.get(token, USER_PROFILES["learner"])
    return JsonResponse(profile)

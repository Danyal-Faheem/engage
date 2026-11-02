"""Fake Open edX OAuth2 provider for testing and Playwright E2E automation.

Mirrors the Verawood endpoints the Open edX adapter calls: /oauth2/authorize, /oauth2/access_token
(a JWT access token when token_type=jwt), /auth/jwks.json, /api/user/v1/me (username only) and
/api/user/v1/accounts/{username}.
"""

from __future__ import annotations

import functools
import time
from html import escape
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods
from jwt.algorithms import RSAAlgorithm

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
    "instructor": {
        "id": 4,
        "username": "instructor",
        "name": "Riley Instructor",
        "email": "instructor@campus.edu",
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
    .btn-instructor {{ background: #b45309; color: white; }}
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
      <button type="submit" name="user" value="instructor" class="btn btn-instructor">
        Sign In as Instructor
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


@functools.cache
def _signing_key() -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    """Return the throwaway RSA key that signs fake JWTs, with its public JWK.

    Generated once per process. Runserver is single-process, so the token and JWKS views always
    see the same key.

    Returns:
        Tuple of (private key, public JWK with kid and alg).
    """
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk: dict[str, Any] = RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    jwk.update({"kid": "fake-oauth-test-key", "use": "sig", "alg": "RS512"})
    return private_key, jwk


def _issuer(request: HttpRequest) -> str:
    """Return this provider's issuer, {public base}/oauth2, as seen by the request.

    Args:
        request: Request whose host the issuer is derived from.

    Returns:
        Issuer URL, equal to the adapter's base_url + "/oauth2" when it calls this provider.
    """
    return request.build_absolute_uri(reverse("fake_oauth:authorize")).removesuffix("/authorize")


def _authenticated_username(request: HttpRequest) -> str | None:
    """Resolve the user behind the Authorization header the way the LMS does.

    Args:
        request: Incoming request.

    Returns:
        Username, or None when credentials are missing or invalid.
    """
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    if scheme == "Bearer":
        # Opaque access tokens are the authorization code, which is the username.
        return token if token in USER_PROFILES else None
    if scheme == "JWT":
        try:
            claims = jwt.decode(
                token,
                _signing_key()[0].public_key(),
                algorithms=["RS512"],
                options={"verify_aud": False},
            )
        except jwt.PyJWTError:
            return None
        username = claims.get("preferred_username")
        return username if isinstance(username, str) else None
    return None


@csrf_exempt
@require_http_methods(["POST"])
def token_view(request: HttpRequest) -> JsonResponse:
    """Exchange authorization code for an access token, as JWT when token_type=jwt.

    Args:
        request: Incoming HTTP POST request containing code parameter.

    Returns:
        JsonResponse containing the access token payload.
    """
    code = request.POST.get("code", "learner").strip() or "learner"
    if request.POST.get("token_type", "").lower() != "jwt":
        return JsonResponse({"access_token": code, "token_type": "Bearer", "expires_in": 3600})

    profile = USER_PROFILES.get(code, USER_PROFILES["learner"])
    now = int(time.time())
    claims = {
        "iss": _issuer(request),
        # Upstream sets aud to the platform JWT_AUDIENCE, not the client id.
        "aud": "openedx",
        "iat": now,
        "exp": now + 3600,
        "preferred_username": profile["username"],
        "user_id": profile["id"],
        "email": profile["email"],
        "name": profile["name"],
    }
    # No kid header, as upstream (JWT_AUTH_ADD_KID_HEADER is off): the adapter must match by key.
    token = jwt.encode(claims, _signing_key()[0], algorithm="RS512")
    return JsonResponse({"access_token": token, "token_type": "JWT", "expires_in": 3600})


@require_GET
def jwks_view(request: HttpRequest) -> JsonResponse:
    """Serve the public half of the fake signing key at the LMS path, /auth/jwks.json.

    Args:
        request: Incoming HTTP GET request.

    Returns:
        JsonResponse with a single RS512 public key.
    """
    return JsonResponse({"keys": [_signing_key()[1]]})


@require_GET
def user_me_view(request: HttpRequest) -> JsonResponse:
    """Return only the username for the caller, as Open edX GET /api/user/v1/me does.

    Args:
        request: Incoming HTTP GET request with Authorization header.

    Returns:
        JsonResponse with {"username": ...}, or 401 without valid credentials.
    """
    username = _authenticated_username(request)
    if username is None:
        return JsonResponse({"detail": "Invalid or missing credentials."}, status=401)
    return JsonResponse({"username": username})


@require_GET
def user_account_view(request: HttpRequest, username: str) -> JsonResponse:
    """Return an account by username, as Open edX GET /api/user/v1/accounts/{username} does.

    Args:
        request: Incoming HTTP GET request with Authorization header.
        username: Account username from the URL path.

    Returns:
        JsonResponse with id, username, name and email; 401 without credentials; 404 if unknown.
    """
    if _authenticated_username(request) is None:
        return JsonResponse({"detail": "Invalid or missing credentials."}, status=401)
    profile = USER_PROFILES.get(username)
    if profile is None:
        return JsonResponse({"detail": "Not found."}, status=404)
    return JsonResponse(profile)

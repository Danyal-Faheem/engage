"""Fake OIDC Identity Provider views for testing and Playwright E2E automation."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from html import escape
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import jwt
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from .keys import (
    OIDC_CLIENT_ID,
    OIDC_CLIENT_SECRET,
    OIDC_KEY_ID,
    PERSONAS,
    consume_auth_code,
    ensure_oidc_key,
    is_valid_redirect_uri,
    resolve_access_token,
    store_access_token,
    store_auth_code,
)

_AUTHORIZE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Campus OIDC Sign-In</title>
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
      border-radius: 12px;
      padding: 32px;
      border: 1px solid #e2e8f0;
      max-width: 400px;
      width: 100%;
      text-align: center;
    }}
    h1 {{ font-size: 20px; font-weight: 700; margin: 0 0 8px; color: #0f172a; }}
    p {{ font-size: 14px; color: #475569; margin: 0 0 24px; }}
    .btn {{
      display: block;
      width: 100%;
      padding: 12px;
      margin-bottom: 12px;
      border: none;
      border-radius: 6px;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
    }}
    .btn-student {{ background: #1d4ed8; color: white; }}
    .btn-faculty {{ background: #0f766e; color: white; }}
    .btn-deny {{ background: #b91c1c; color: white; }}
  </style>
</head>
<body>
  <main class="card">
    <h1>Sign In with Campus OIDC</h1>
    <p>Choose an institutional OIDC persona to continue.</p>
    <form method="POST" action="">
      <input type="hidden" name="redirect_uri" value="{redirect_uri}">
      <input type="hidden" name="state" value="{state}">
      <input type="hidden" name="nonce" value="{nonce}">
      <input type="hidden" name="client_id" value="{client_id}">
      <input type="hidden" name="code_challenge" value="{code_challenge}">
      <input type="hidden" name="code_challenge_method" value="{code_challenge_method}">
      <input type="hidden" name="response_type" value="{response_type}">
      <button type="submit" name="user" value="student" class="btn btn-student">
        {student_label}
      </button>
      <button type="submit" name="user" value="faculty" class="btn btn-faculty">
        {faculty_label}
      </button>
      <button type="submit" name="error" value="access_denied" class="btn btn-deny">
        Deny Authorization
      </button>
    </form>
  </main>
</body>
</html>"""


def _configured_oidc_secret() -> str:
    """Return the configured OIDC client secret."""
    return os.environ.get("FAKE_SSO_OIDC_SECRET", "") or OIDC_CLIENT_SECRET


def _issuer(request: HttpRequest) -> str:
    """Compute the OIDC issuer URI matching the discovery endpoint base."""
    discovery_url = request.build_absolute_uri(reverse("fake_sso:oidc_discovery"))
    return discovery_url.removesuffix("/.well-known/openid-configuration")


def _append_query_params(url: str, params: dict[str, str]) -> str:
    """Append query parameters to a validated redirect URL."""
    parsed = urlparse(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing.update(params)
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            urlencode(existing),
            parsed.fragment,
        )
    )


def _extract_client_credentials(request: HttpRequest) -> tuple[str, str]:
    """Extract OAuth client_id and client_secret from POST body or Basic auth header."""
    client_id = request.POST.get("client_id", "").strip()
    client_secret = request.POST.get("client_secret", "")
    auth_header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, encoded = auth_header.partition(" ")
    if scheme.lower() == "basic" and encoded:
        try:
            decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
            basic_id, sep, basic_secret = decoded.partition(":")
            if sep:
                client_id = client_id or basic_id
                client_secret = client_secret or basic_secret
        except Exception:
            pass
    return client_id, client_secret


@require_GET
@never_cache
def oidc_discovery_view(request: HttpRequest) -> JsonResponse:
    """Serve OpenID Connect Discovery metadata matching ``OidcIdentityAdapter``.

    Args:
        request: Incoming HTTP GET request.

    Returns:
        JsonResponse with OIDC provider metadata.
    """
    return JsonResponse(
        {
            "issuer": _issuer(request),
            "authorization_endpoint": request.build_absolute_uri(
                reverse("fake_sso:oidc_authorize")
            ),
            "token_endpoint": request.build_absolute_uri(reverse("fake_sso:oidc_token")),
            "jwks_uri": request.build_absolute_uri(reverse("fake_sso:oidc_jwks")),
            "userinfo_endpoint": request.build_absolute_uri(reverse("fake_sso:oidc_userinfo")),
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
        }
    )


@require_GET
@never_cache
def oidc_jwks_view(request: HttpRequest) -> JsonResponse:
    """Serve the RSA public JWK set used to verify fake OIDC ID tokens.

    Args:
        request: Incoming HTTP GET request.

    Returns:
        JsonResponse containing a single RS256 JWK.
    """
    _, jwk = ensure_oidc_key()
    return JsonResponse({"keys": [jwk]})


@csrf_exempt
@require_http_methods(["GET", "POST"])
@never_cache
def oidc_authorize_view(request: HttpRequest) -> HttpResponse:
    """Handle OIDC authorization requests, rendering a persona picker or redirecting with code.

    Args:
        request: Incoming HTTP GET or POST request.

    Returns:
        HTML persona picker page or HTTP 302 redirect to ``redirect_uri``.
    """
    data = request.POST if request.method == "POST" else request.GET
    redirect_uri = data.get("redirect_uri", "").strip()
    state = data.get("state", "")
    nonce = data.get("nonce", "")
    client_id = data.get("client_id", "").strip()
    response_type = data.get("response_type", "code").strip()
    code_challenge = data.get("code_challenge", "").strip()
    default_method = "plain" if code_challenge else ""
    code_challenge_method = data.get("code_challenge_method", default_method).strip()
    user = data.get("user", "").strip()
    error = data.get("error", "").strip()

    if not is_valid_redirect_uri(redirect_uri, request=request):
        return JsonResponse(
            {"error": "invalid_request", "error_description": "Invalid or missing redirect_uri."},
            status=400,
        )

    if not client_id or not secrets.compare_digest(client_id, OIDC_CLIENT_ID):
        return JsonResponse(
            {"error": "unauthorized_client", "error_description": "Unknown client_id."},
            status=400,
        )

    if error:
        return redirect(_append_query_params(redirect_uri, {"error": error, "state": state}))

    if response_type != "code":
        return redirect(
            _append_query_params(
                redirect_uri, {"error": "unsupported_response_type", "state": state}
            )
        )

    if not nonce or not state:
        return redirect(
            _append_query_params(redirect_uri, {"error": "invalid_request", "state": state})
        )

    if code_challenge and code_challenge_method != "S256":
        return redirect(
            _append_query_params(redirect_uri, {"error": "invalid_request", "state": state})
        )

    if user:
        if user not in PERSONAS:
            return JsonResponse(
                {"error": "invalid_request", "error_description": "Unknown persona."},
                status=400,
            )
        code = secrets.token_urlsafe(24)
        store_auth_code(
            code,
            {
                "persona": user,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": code_challenge_method,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
            },
        )
        return redirect(_append_query_params(redirect_uri, {"code": code, "state": state}))

    html = _AUTHORIZE_HTML.format(
        redirect_uri=escape(redirect_uri, quote=True),
        state=escape(state, quote=True),
        nonce=escape(nonce, quote=True),
        client_id=escape(client_id, quote=True),
        code_challenge=escape(code_challenge, quote=True),
        code_challenge_method=escape(code_challenge_method, quote=True),
        response_type=escape(response_type, quote=True),
        student_label=escape(PERSONAS["student"]["label"], quote=True),
        faculty_label=escape(PERSONAS["faculty"]["label"], quote=True),
    )
    return HttpResponse(html, content_type="text/html; charset=utf-8")


@csrf_exempt
@require_http_methods(["POST"])
@never_cache
def oidc_token_view(request: HttpRequest) -> JsonResponse:
    """Exchange a single-use authorization code for an access token and RS256 ID token.

    Args:
        request: Incoming HTTP POST form request.

    Returns:
        JsonResponse containing ``access_token``, ``token_type``, ``expires_in``, and ``id_token``.
    """
    grant_type = request.POST.get("grant_type", "").strip()
    if grant_type != "authorization_code":
        return JsonResponse({"error": "unsupported_grant_type"}, status=400)

    client_id, client_secret = _extract_client_credentials(request)
    if not secrets.compare_digest(client_id, OIDC_CLIENT_ID) or not secrets.compare_digest(
        client_secret, _configured_oidc_secret()
    ):
        return JsonResponse({"error": "invalid_client"}, status=401)

    code = request.POST.get("code", "").strip()
    redirect_uri = request.POST.get("redirect_uri", "").strip()
    record = consume_auth_code(code)
    if record is None:
        return JsonResponse({"error": "invalid_grant"}, status=400)

    if not secrets.compare_digest(redirect_uri, str(record.get("redirect_uri", ""))):
        return JsonResponse({"error": "invalid_grant"}, status=400)

    expected_challenge = str(record.get("code_challenge", ""))
    if expected_challenge:
        code_verifier = request.POST.get("code_verifier", "").strip()
        if not code_verifier:
            return JsonResponse({"error": "invalid_grant"}, status=400)
        try:
            verifier_bytes = code_verifier.encode("ascii")
        except UnicodeEncodeError:
            return JsonResponse({"error": "invalid_grant"}, status=400)
        digest = hashlib.sha256(verifier_bytes).digest()
        computed_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        if not secrets.compare_digest(computed_challenge, expected_challenge):
            return JsonResponse({"error": "invalid_grant"}, status=400)

    persona_key = str(record.get("persona", ""))
    persona = PERSONAS.get(persona_key)
    if persona is None:
        return JsonResponse({"error": "invalid_grant"}, status=400)

    private_key, _ = ensure_oidc_key()
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": _issuer(request),
        "sub": persona["sub"],
        "aud": client_id,
        "azp": client_id,
        "iat": now,
        "exp": now + 3600,
        "nonce": str(record.get("nonce", "")),
        "email": persona["email"],
        "email_verified": True,
        "preferred_username": persona["username"],
        "name": persona["name"],
    }
    id_token = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": OIDC_KEY_ID})
    access_token = secrets.token_urlsafe(32)
    store_access_token(access_token, persona_key)
    return JsonResponse(
        {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": 3600,
            "id_token": id_token,
        }
    )


@require_GET
@never_cache
def oidc_userinfo_view(request: HttpRequest) -> JsonResponse:
    """Return OIDC UserInfo claims for a valid Bearer access token.

    Args:
        request: Incoming HTTP GET request with ``Authorization: Bearer <token>``.

    Returns:
        JsonResponse with user claims, or 401 when unauthorized.
    """
    auth_header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme != "Bearer" or not token.strip():
        return JsonResponse({"error": "invalid_token"}, status=401)
    persona_key = resolve_access_token(token.strip())
    if persona_key is None or persona_key not in PERSONAS:
        return JsonResponse({"error": "invalid_token"}, status=401)
    persona = PERSONAS[persona_key]
    return JsonResponse(
        {
            "sub": persona["sub"],
            "email": persona["email"],
            "email_verified": True,
            "preferred_username": persona["username"],
            "name": persona["name"],
        }
    )

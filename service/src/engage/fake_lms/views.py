"""HTTP views for the test-only LTI platform.

The flow mirrors a real platform: the course page starts a third-party initiated login at Engage,
the authorization endpoint answers with a signed id_token posted back to Engage's launch URL, and
the Deep Linking return endpoint verifies Engage's signed response against Engage's JWKS.
"""

from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import escape
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .signing import (
    CLIENT_ID,
    CONTENT_ITEMS_CLAIM,
    COURSE_KEY,
    COURSES,
    DEEP_LINKING_KIND,
    DEPLOYMENT_ID,
    KINDS,
    MESSAGE_TYPE_CLAIM,
    PERSONAS,
    RESOURCE_KIND,
    UNMIRRORED_COURSE_KEY,
    LaunchSpec,
    build_id_token,
    platform_jwks,
    verify_deep_link_response,
)

JWKS_FETCH_TIMEOUT_SECONDS = 5


def _issuer(request: HttpRequest) -> str:
    """Return this platform's issuer, derived from the origin the browser used.

    Args:
        request: The incoming HTTP request.

    Returns:
        The issuer URL without a trailing slash, for example ``http://localhost:5173/fake_lms``.
    """
    return request.build_absolute_uri(reverse("fake_lms:index")).rstrip("/")


def _page(title: str, body: str) -> str:
    """Wrap page content in a minimal HTML document.

    Args:
        title: Document title, escaped.
        body: Trusted HTML for the body.

    Returns:
        A complete HTML document.
    """
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title></head>"
        f"<body><main>{body}</main></body></html>"
    )


def _auto_post(action: str, fields: dict[str, str]) -> str:
    """Build the form that returns an authorization response to the tool.

    The form submits itself, and a button covers browsers with scripts disabled.

    Args:
        action: The tool's redirect_uri.
        fields: Hidden fields to post, such as id_token and state.

    Returns:
        An HTML document containing the auto-submitting form.
    """
    inputs = "".join(
        f'<input type="hidden" name="{escape(name)}" value="{escape(value)}">'
        for name, value in fields.items()
    )
    body = (
        f'<form id="platform-response" method="post" action="{escape(action)}">{inputs}'
        '<noscript><button type="submit">Continue to Engage</button></noscript></form>'
        '<script>document.getElementById("platform-response").submit();</script>'
    )
    return _page("Returning to Engage", body)


@require_GET
def index_view(request: HttpRequest) -> HttpResponse:
    """Serve the test course page with its launch links.

    Args:
        request: The incoming HTTP request.

    Returns:
        The course page.
    """
    base = reverse("fake_lms:launch")

    def link(label: str, query: str) -> str:
        """Render one launch link that opens Engage in a new tab, as an LMS does."""
        return (
            f'<li><a href="{base}?{query}" target="_blank" rel="noopener">{escape(label)}</a></li>'
        )

    robotics_links = "".join(
        [
            link(
                "Open Intro to Robotics as learner",
                f"persona=learner&kind={RESOURCE_KIND}",
            ),
            link(
                "Add content to Intro to Robotics",
                f"persona=instructor&kind={DEEP_LINKING_KIND}",
            ),
            link(
                "Add several items to Intro to Robotics",
                f"persona=instructor&kind={DEEP_LINKING_KIND}&accept_multiple=1",
            ),
        ]
    )
    unmirrored_links = link(
        "Open CS101 Introduction to Computing as learner",
        urlencode({"persona": "learner", "kind": RESOURCE_KIND, "course": UNMIRRORED_COURSE_KEY}),
    )
    body = (
        "<h1>Campus edX (test platform)</h1>"
        "<p>A test-only LTI 1.3 platform. It is never enabled outside DJANGO_DEBUG.</p>"
        "<h2>Intro to Robotics (ROBO101)</h2>"
        f"<ul>{robotics_links}</ul>"
        "<h2>CS101 Introduction to Computing</h2>"
        f"<ul>{unmirrored_links}</ul>"
    )
    return HttpResponse(_page("Campus edX (test platform)", body), content_type="text/html")


@require_GET
@never_cache
def launch_view(request: HttpRequest) -> HttpResponse:
    """Start a third-party initiated LTI login at Engage for one persona.

    Args:
        request: The incoming HTTP request with persona, kind and optional launch settings.

    Returns:
        A redirect to Engage's login endpoint, or a bad request for an unknown launch.
    """
    persona = request.GET.get("persona", "")
    kind = request.GET.get("kind", "")
    course_key = request.GET.get("course", COURSE_KEY)
    if persona not in PERSONAS or kind not in KINDS or course_key not in COURSES:
        return HttpResponseBadRequest("Unknown persona, launch kind or course.")

    issuer = _issuer(request)
    spec = LaunchSpec(
        issuer=issuer,
        target=request.build_absolute_uri(reverse("lti:launch")),
        persona=persona,
        kind=kind,
        accept_multiple=request.GET.get("accept_multiple") == "1",
        engage_target=request.GET.get("engage_target", ""),
        course_key=course_key,
        return_url=request.GET.get("return_url", "") if settings.DEBUG else "",
    )
    params = {
        "iss": issuer,
        "client_id": CLIENT_ID,
        "target_link_uri": spec.target,
        "login_hint": persona,
        "lti_message_hint": spec.to_hint(),
        "lti_deployment_id": DEPLOYMENT_ID,
    }
    return redirect(f"{reverse('lti:login')}?{urlencode(params)}")


@require_GET
@never_cache
def authorize_view(request: HttpRequest) -> HttpResponse:
    """Answer Engage's OIDC authentication request with a signed id_token.

    Args:
        request: The OIDC authentication request from Engage.

    Returns:
        An auto-submitting form that posts id_token and state to Engage's launch URL.
    """
    params = request.GET
    try:
        spec = LaunchSpec.from_hint(params.get("lti_message_hint", ""))
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    if (
        params.get("client_id") != CLIENT_ID
        or params.get("response_type") != "id_token"
        or params.get("response_mode") != "form_post"
        or params.get("redirect_uri") != spec.target
        or not params.get("nonce")
        or not params.get("state")
    ):
        return HttpResponseBadRequest("The authorization request does not match the launch.")

    state = secrets.token_urlsafe(16)
    return_url = (
        request.build_absolute_uri(reverse("fake_lms:deep_link_return"))
        + "?"
        + urlencode({"state": state})
    )
    id_token = build_id_token(spec, nonce=params["nonce"], return_url=return_url, data=state)
    response = HttpResponse(
        _auto_post(spec.target, {"id_token": id_token, "state": params["state"]}),
        content_type="text/html; charset=utf-8",
    )
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def jwks_view(request: HttpRequest) -> JsonResponse:
    """Publish the platform's public key, which Engage fetches to verify launches.

    Args:
        request: The incoming HTTP request.

    Returns:
        The JWKS document.
    """
    return JsonResponse(platform_jwks())


def _fetch_engage_jwks(request: HttpRequest) -> dict[str, Any]:
    """Fetch Engage's tool JWKS from the same origin that served this request.

    Args:
        request: The incoming HTTP request.

    Returns:
        The decoded JWKS document.

    Raises:
        requests.RequestException: If the JWKS cannot be fetched or is not JSON.
    """
    response = requests.get(
        request.build_absolute_uri(reverse("lti:jwks")), timeout=JWKS_FETCH_TIMEOUT_SECONDS
    )
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    return data


def _verified_items_html(claims: dict[str, Any]) -> str:
    """Render the content items of a verified response as a list.

    Args:
        claims: Verified Deep Linking response claims.

    Returns:
        Trusted HTML describing each content item.
    """
    rows: list[str] = []
    for item in claims[CONTENT_ITEMS_CLAIM]:
        if not isinstance(item, dict):
            continue
        custom = item.get("custom")
        target = custom.get("engage_target", "") if isinstance(custom, dict) else ""
        rows.append(
            f"<li><strong>{escape(str(item.get('title', '')))}</strong> "
            f"<span>type {escape(str(item.get('type', '')))}</span> "
            f"<code>engage_target={escape(str(target))}</code> "
            f'<a href="{escape(str(item.get("url", "")))}">launch URL</a></li>'
        )
    return f"<ol>{''.join(rows)}</ol>"


@csrf_exempt
@require_POST
@never_cache
def deep_link_return_view(request: HttpRequest) -> HttpResponse:
    """Verify Engage's Deep Linking response and show what the platform would store.

    Args:
        request: The auto-submitted form from Engage, carrying the JWT field and the state query.

    Returns:
        A page listing the verified content items, or a bad request when verification fails.
    """
    token = request.POST.get("JWT", "")
    state = request.GET.get("state", "")
    try:
        claims = verify_deep_link_response(
            token,
            jwks=_fetch_engage_jwks(request),
            issuer=_issuer(request),
            state=state,
        )
    except (ValueError, requests.RequestException) as exc:
        return HttpResponseBadRequest(
            _page("Verification failed", f"<h1>Verification failed</h1><p>{escape(str(exc))}</p>")
        )
    body = (
        "<h1>Verified deep linking response</h1>"
        "<p>Signature checked against the Engage JWKS. Audience, issuer, deployment and the "
        "echoed data all match.</p>"
        f"<p>Message type: <code>{escape(str(claims.get(MESSAGE_TYPE_CLAIM)))}</code></p>"
        f"{_verified_items_html(claims)}"
    )
    return HttpResponse(_page("Verified deep linking response", body), content_type="text/html")

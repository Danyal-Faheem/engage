"""Tests for the installable web app: the branded manifest, the worker script and headers."""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.test import Client

from engage.accounts.models import User
from engage.media.models import MediaAsset
from engage.organizations.services import create_organization
from engage.pwa.views import DEFAULT_ICON_192, DEFAULT_ICON_512, NEUTRAL_PRIMARY, build_manifest

SQUARE_LOGO = "a" * 64 + ".png"


@pytest.fixture
def client(db: None) -> Client:
    """Anonymous Django test client. The manifest reads branding from the database.

    Args:
        db: Enables database access for the test.

    Returns:
        A fresh client.
    """
    return Client()


def _manifest(client: Client) -> dict[str, Any]:
    """Fetch and decode the manifest.

    Args:
        client: Client to fetch with.

    Returns:
        The manifest JSON object.
    """
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    manifest: dict[str, Any] = json.loads(response.content)
    return manifest


def test_manifest_uses_branding_name_and_colour(client: Client, settings: Any) -> None:
    """The name, short name and theme colour follow the institution branding.

    Args:
        client: Anonymous client.
        settings: pytest-django settings fixture.
    """
    settings.ENGAGE_BRAND_NAME = "Riverside Campus Engage"
    settings.ENGAGE_BRAND_PRIMARY_COLOR = "#7A1F3D"
    manifest = _manifest(client)
    assert manifest["name"] == "Riverside Campus Engage"
    assert manifest["short_name"] == "Riverside Ca"
    assert manifest["theme_color"] == "#7A1F3D"
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"


def test_manifest_defaults_to_the_neutral_colour_and_bundled_icons(
    client: Client, settings: Any
) -> None:
    """With no branding set, the manifest uses the neutral colour and the bundled 192 and 512 icons.

    Args:
        client: Anonymous client.
        settings: pytest-django settings fixture.
    """
    settings.ENGAGE_BRAND_NAME = "Engage"
    settings.ENGAGE_BRAND_PRIMARY_COLOR = ""
    settings.ENGAGE_BRAND_LOGO_URL = ""
    manifest = _manifest(client)
    assert manifest["theme_color"] == NEUTRAL_PRIMARY
    assert manifest["icons"] == [
        {"src": DEFAULT_ICON_192, "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": DEFAULT_ICON_512, "sizes": "512x512", "type": "image/png", "purpose": "any"},
    ]


def test_manifest_response_headers(client: Client) -> None:
    """The manifest is served as a web app manifest, cacheable briefly, and only for reads.

    Args:
        client: Anonymous client.
    """
    response = client.get("/manifest.webmanifest")
    assert response["Content-Type"] == "application/manifest+json"
    assert response["Cache-Control"] == "public, max-age=300"
    assert client.post("/manifest.webmanifest").status_code == 405


@pytest.fixture
def staff(db: None) -> User:
    """Staff user who owns the logo asset.

    Returns:
        A new staff user.
    """
    return User.objects.create_user(email="pwa-staff@example.edu", is_staff=True)


def _logo(staff: User, *, name: str, width: int, height: int) -> None:
    """Create a stored logo asset with the given size.

    Args:
        staff: Uploader of the asset.
        name: Stored file name, as the media table keeps it.
        width: Pixel width.
        height: Pixel height.
    """
    club = create_organization(staff, slug=f"logo-{width}x{height}", name="Logo club")
    MediaAsset.objects.create(
        kind=MediaAsset.Kind.ORG_LOGO,
        organization=club,
        file=name,
        content_type="image/png",
        width=width,
        height=height,
        bytes=1000,
        sha256="0" * 64,
        uploaded_by=staff,
    )


def test_a_square_stored_logo_becomes_the_app_icon(
    client: Client, settings: Any, staff: User
) -> None:
    """A square logo of at least 512 pixels from our media store is used at its real size.

    Args:
        client: Anonymous client.
        settings: pytest-django settings fixture.
        staff: Uploader of the logo.
    """
    _logo(staff, name=SQUARE_LOGO, width=512, height=512)
    settings.ENGAGE_BRAND_LOGO_URL = f"/media/{SQUARE_LOGO}"
    (icon,) = _manifest(client)["icons"]
    assert icon == {
        "src": f"/media/{SQUARE_LOGO}",
        "sizes": "512x512",
        "type": "image/png",
        "purpose": "any",
    }


@pytest.mark.parametrize(("width", "height"), [(800, 512), (256, 256)])
def test_a_logo_that_is_not_square_enough_or_too_small_falls_back(
    settings: Any, staff: User, width: int, height: int
) -> None:
    """A wide or small logo is not used as the icon; the bundled icons are.

    Args:
        settings: pytest-django settings fixture.
        staff: Uploader of the logo.
        width: Logo width.
        height: Logo height.
    """
    name = f"{width:x}{height:x}".ljust(64, "b") + ".png"
    _logo(staff, name=name, width=width, height=height)
    settings.ENGAGE_BRAND_LOGO_URL = f"/media/{name}"
    from engage.branding import resolve_theme

    assert build_manifest(resolve_theme())["icons"][0]["src"] == DEFAULT_ICON_192


def test_an_external_logo_is_never_fetched_and_falls_back(settings: Any, db: None) -> None:
    """An https logo on another host cannot be size-checked without fetching it, so it is skipped.

    Args:
        settings: pytest-django settings fixture.
    """
    settings.ENGAGE_BRAND_LOGO_URL = "https://cdn.example.edu/logo-square.png"
    from engage.branding import resolve_theme

    assert build_manifest(resolve_theme())["icons"][0]["src"] == DEFAULT_ICON_192


def test_service_worker_is_served_at_the_root_with_scope_and_no_cache(client: Client) -> None:
    """sw.js is served from the site root as JavaScript, with the scope and cache headers.

    Args:
        client: Anonymous client.
    """
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/javascript")
    assert response["Service-Worker-Allowed"] == "/"
    assert response["Cache-Control"] == "no-cache"
    assert response["X-Content-Type-Options"] == "nosniff"
    body = response.content.decode("utf-8")
    assert 'addEventListener("fetch"' in body
    assert client.post("/sw.js").status_code == 405


def test_worker_and_manifest_are_not_blocked_by_a_script_policy(client: Client) -> None:
    """Engage sets no script, worker or default source policy, so the worker may load.

    Only ``frame-ancestors`` is set by the middleware; a deployment that adds a CSP must allow
    ``'self'`` for ``script-src`` and ``worker-src``.

    Args:
        client: Anonymous client.
    """
    for path in ("/sw.js", "/manifest.webmanifest", "/"):
        policy = client.get(path).get("Content-Security-Policy", "")
        for directive in ("script-src", "worker-src", "default-src", "connect-src"):
            assert directive not in policy, (path, directive)


def test_the_app_shell_links_the_manifest(client: Client) -> None:
    """The HTML shell links the manifest at its root path, so every route can find it.

    Args:
        client: Anonymous client.
    """
    html = client.get("/").content.decode("utf-8")
    assert 'rel="manifest" href="/manifest.webmanifest"' in html


def test_the_worker_path_is_not_swallowed_by_the_spa_catch_all(client: Client) -> None:
    """A dotted root path is still answered by its own view, not the SPA shell.

    Args:
        client: Anonymous client.
    """
    assert client.get("/sw.js")["Content-Type"].startswith("text/javascript")
    assert client.get("/manifest.webmanifest")["Content-Type"] == "application/manifest+json"

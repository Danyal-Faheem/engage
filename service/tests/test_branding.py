"""Tests for institution branding: validation, theme resolution, endpoint and HTML inlining."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from engage.branding import load_brand_settings, resolve_theme, valid_logo_url
from engage.connectors.models import Connector


def _connector(kind: str, base_url: str, enabled: bool = True) -> Connector:
    return Connector.objects.create(kind=kind, name=kind, base_url=base_url, enabled=enabled)


def test_valid_brand_settings_are_kept() -> None:
    brand = load_brand_settings(
        {
            "ENGAGE_THEME_PRESET": "Moodle",
            "ENGAGE_BRAND_PRIMARY_COLOR": "#2b7abc",
            "ENGAGE_BRAND_LOGO_URL": "https://cdn.example.edu/logo.svg",
            "ENGAGE_BRAND_NAME": "  Uni Life ",
        }
    )

    assert brand == {
        "preset": "moodle",
        "primary": "#2B7ABC",
        "logo_url": "https://cdn.example.edu/logo.svg",
        "name": "Uni Life",
    }


def test_invalid_brand_settings_are_ignored_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="engage.branding"):
        brand = load_brand_settings(
            {
                "ENGAGE_THEME_PRESET": "purple",
                "ENGAGE_BRAND_PRIMARY_COLOR": "blue",
                "ENGAGE_BRAND_LOGO_URL": "http://insecure.example/logo.png",
            }
        )

    assert brand["preset"] == ""
    assert brand["primary"] == ""
    assert brand["logo_url"] == ""
    warned = " ".join(record.getMessage() for record in caplog.records)
    for variable in (
        "ENGAGE_THEME_PRESET",
        "ENGAGE_BRAND_PRIMARY_COLOR",
        "ENGAGE_BRAND_LOGO_URL",
    ):
        assert variable in warned


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://cdn.example.edu/a.png", True),
        ("/static/logo.svg", True),
        ("//evil.example/logo.png", False),
        ("http://cdn.example.edu/a.png", False),
        ("javascript:alert(1)", False),
        ("data:image/svg+xml;base64,AAAA", False),
        ("https://user@cdn.example.edu/a.png", False),
        ('https://cdn.example.edu/a".png', False),
        ("https://cdn.example.edu/a b.png", False),
        ("", False),
    ],
)
def test_logo_url_must_be_https_or_same_origin(value: str, expected: bool) -> None:
    assert valid_logo_url(value) is expected


@pytest.mark.django_db
def test_endpoint_defaults_to_neutral_wordmark(client: Client, settings: Any) -> None:
    settings.ENGAGE_TIME_ZONE = ""

    response = client.get(reverse("theme"))

    assert response.status_code == 200
    assert response.json() == {
        "preset": "neutral",
        "primary": None,
        "logoUrl": None,
        "name": "Engage",
        "campus_timezone": None,
    }
    assert response["Cache-Control"] == "public, max-age=300"


@pytest.mark.django_db
def test_endpoint_is_public_and_returns_configured_brand(client: Client, settings: Any) -> None:
    settings.ENGAGE_THEME_PRESET = "canvas"
    settings.ENGAGE_BRAND_PRIMARY_COLOR = "#2B7ABC"
    settings.ENGAGE_BRAND_LOGO_URL = "/static/logo.svg"
    settings.ENGAGE_BRAND_NAME = "Campus Hub"
    settings.ENGAGE_TIME_ZONE = "America/New_York"

    response = client.get("/api/v1/theme/")

    assert response.status_code == 200
    assert response.json() == {
        "preset": "canvas",
        "primary": "#2B7ABC",
        "logoUrl": "/static/logo.svg",
        "name": "Campus Hub",
        "campus_timezone": "America/New_York",
    }


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["openedx", "moodle", "canvas"])
def test_preset_follows_the_connector_kind(kind: str) -> None:
    _connector(kind, "https://lms.example.edu")

    assert resolve_theme()["preset"] == kind


@pytest.mark.django_db
def test_preset_is_neutral_without_or_with_mixed_connectors() -> None:
    assert resolve_theme()["preset"] == "neutral"

    _connector("openedx", "https://a.example.edu")
    _connector("moodle", "https://b.example.edu")
    assert resolve_theme()["preset"] == "neutral"


@pytest.mark.django_db
def test_disabled_connectors_do_not_pick_the_preset() -> None:
    _connector("moodle", "https://b.example.edu", enabled=False)

    assert resolve_theme()["preset"] == "neutral"


@pytest.mark.django_db
def test_explicit_preset_wins_over_connector_kind(settings: Any) -> None:
    _connector("moodle", "https://b.example.edu")
    settings.ENGAGE_THEME_PRESET = "openedx"

    assert resolve_theme()["preset"] == "openedx"


@pytest.mark.django_db
def test_spa_html_carries_data_theme_and_theme_json(client: Client, settings: Any) -> None:
    settings.ENGAGE_THEME_PRESET = "moodle"
    settings.ENGAGE_BRAND_PRIMARY_COLOR = "#2B7ABC"
    settings.ENGAGE_BRAND_NAME = "A </script><b>&"

    html = client.get("/").content.decode()

    assert 'data-theme="moodle"' in html
    assert html.count("data-theme=") == 1
    assert '<script id="engage-theme" type="application/json">' in html
    assert '"primary": "#2B7ABC"' in html
    # json_script escapes markup so the name cannot close the script element.
    assert "</script><b>" not in html
    assert "\\u003C/script\\u003E" in html


@pytest.mark.django_db
def test_spa_catchall_route_is_branded_too(client: Client) -> None:
    html = client.get("/clubs/anything").content.decode()

    assert 'data-theme="neutral"' in html
    assert 'id="engage-theme"' in html

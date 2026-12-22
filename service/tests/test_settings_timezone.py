"""ENGAGE_TIME_ZONE when the settings load: the default, valid names and refused names."""

from __future__ import annotations

import subprocess
import sys

import pytest

PRINT_ZONES = (
    "import engage.project.settings as s; print(repr((s.TIME_ZONE, s.ENGAGE_TIME_ZONE)), end='')"
)


def _load(value: str | None) -> subprocess.CompletedProcess[str]:
    """Load the settings in a new process and print the time zone settings.

    Args:
        value: The value of ENGAGE_TIME_ZONE, or None to leave it unset.

    Returns:
        The finished process.
    """
    env = {"PATH": "", "DJANGO_DEBUG": "1", "ENGAGE_ALLOW_INSECURE_DEV": "1"}
    if value is not None:
        env["ENGAGE_TIME_ZONE"] = value
    return subprocess.run(
        [sys.executable, "-c", PRINT_ZONES], env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("value", [None, "", "  "])
def test_the_zone_is_utc_when_the_setting_is_unset_or_empty(value: str | None) -> None:
    assert _load(value).stdout == "('UTC', '')"


@pytest.mark.parametrize("value", ["America/New_York", "UTC"])
def test_a_valid_zone_is_the_django_time_zone(value: str) -> None:
    """UTC set on purpose is kept apart from no setting, which engage_doctor warns about."""
    assert _load(value).stdout == f"('{value}', '{value}')"


@pytest.mark.parametrize("value", ["Not/AZone", "America", "../UTC", "/etc/localtime"])
def test_an_unknown_zone_stops_the_load_and_names_the_setting(value: str) -> None:
    """A folder of zones and a path are not zone names either."""
    result = _load(value)

    assert result.returncode != 0
    assert "ImproperlyConfigured: ENGAGE_TIME_ZONE must be an IANA time zone" in result.stderr

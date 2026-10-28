import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings


def test_static_root_is_relative_to_the_configured_base_dir():
    assert settings.STATIC_ROOT == settings.BASE_DIR / "staticfiles"


@pytest.mark.parametrize(
    "secret",
    [None, "CHANGE_ME", "CHANGE_ME_generate_a_long_random_value", "local-development-only"],
)
def test_production_settings_reject_missing_or_known_secret(secret):
    environment = os.environ.copy()
    if secret is None:
        environment.pop("DJANGO_SECRET_KEY", None)
    else:
        environment["DJANGO_SECRET_KEY"] = secret
    environment["DJANGO_DEBUG"] = "0"
    environment["DATABASE_URL"] = "postgresql://user:password@localhost/engage"
    environment["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-c", "import engage.project.settings"],
        cwd=Path(__file__).parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "DJANGO_SECRET_KEY" in result.stderr


@pytest.mark.parametrize(
    "database_url",
    [None, "sqlite:///engage.sqlite3", "mysql://user:password@localhost/engage"],
)
def test_production_settings_require_postgres_database(database_url):
    environment = os.environ.copy()
    environment["DJANGO_DEBUG"] = "0"
    environment["DJANGO_SECRET_KEY"] = "production-only-secret-key"
    if database_url is None:
        environment.pop("DATABASE_URL", None)
    else:
        environment["DATABASE_URL"] = database_url
    environment["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")

    result = subprocess.run(
        [sys.executable, "-c", "import engage.project.settings"],
        cwd=Path(__file__).parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "DATABASE_URL" in result.stderr


def _read_setting(name: str, env: dict[str, str | None]) -> subprocess.CompletedProcess[str]:
    """Import engage settings in a fresh interpreter and print one setting as JSON.

    Args:
        name: Settings attribute to print.
        env: Environment overrides; a None value removes the variable.

    Returns:
        The completed subprocess, with the JSON value on stdout when it succeeds.
    """
    environment = os.environ.copy()
    environment.update(
        {
            "DJANGO_DEBUG": "0",
            "DJANGO_SECRET_KEY": "production-only-secret-key",
            "DATABASE_URL": "postgresql://user:password@localhost/engage",
            "APP_PUBLIC_HOSTS": "engage.example.edu",
            "PYTHONPATH": str(Path(__file__).parents[1] / "src"),
        }
    )
    for key in ("ENGAGE_ALLOW_INSECURE_DEV", "ENGAGE_TRUST_PROXY", "CSRF_TRUSTED_ORIGINS"):
        environment.pop(key, None)
    for key, value in env.items():
        if value is None:
            environment.pop(key, None)
        else:
            environment[key] = value
    code = f"import json, engage.project.settings as s; print(json.dumps(s.{name}))"
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("env", "accepted"),
    [
        ({"DJANGO_DEBUG": "1", "DJANGO_SECRET_KEY": None}, False),
        ({"DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": None, "ENGAGE_ALLOW_INSECURE_DEV": "1"}, False),
        ({"DJANGO_DEBUG": "1", "DJANGO_SECRET_KEY": None, "ENGAGE_ALLOW_INSECURE_DEV": "1"}, True),
    ],
)
def test_literal_dev_secret_requires_debug_and_explicit_opt_in(env, accepted):
    result = _read_setting("SECRET_KEY", env)

    if accepted:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert "DJANGO_SECRET_KEY" in result.stderr


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, None),
        ({"ENGAGE_TRUST_PROXY": "1"}, ["HTTP_X_FORWARDED_PROTO", "https"]),
    ],
)
def test_forwarded_proto_is_trusted_only_behind_our_proxy(env, expected):
    result = _read_setting("SECURE_PROXY_SSL_HEADER", env)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (
            {},
            [
                "http://engage.example.edu",
                "https://engage.example.edu",
                "http://localhost",
                "https://localhost",
                "http://127.0.0.1",
                "https://127.0.0.1",
            ],
        ),
        (
            {"DJANGO_DEBUG": "1"},
            [
                "http://engage.example.edu",
                "https://engage.example.edu",
                "http://localhost",
                "https://localhost",
                "http://127.0.0.1",
                "https://127.0.0.1",
            ],
        ),
    ],
)
def test_generated_csrf_origins_include_http_and_https(env, expected):
    result = _read_setting("CSRF_TRUSTED_ORIGINS", env)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected

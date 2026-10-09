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

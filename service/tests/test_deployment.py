import copy
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings
from django.test import override_settings
from gunicorn import glogging as gunicorn_glogging
from gunicorn.util import load_class

from engage.imports.jobs import APPLY_SECONDS

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from verify_version_sync import extract_versions, verify_versions  # noqa: E402


def test_static_root_is_relative_to_the_configured_base_dir() -> None:
    assert settings.STATIC_ROOT == settings.BASE_DIR / "staticfiles"


def test_cookie_names_are_isolated_from_lms_defaults() -> None:
    """Engage uses non-default cookie names to avoid colliding with parent-domain LMS cookies."""
    assert settings.SESSION_COOKIE_NAME == "engage_sessionid"
    assert settings.CSRF_COOKIE_NAME == "engage_csrftoken"


@pytest.mark.parametrize(
    "secret",
    [None, "CHANGE_ME", "CHANGE_ME_generate_a_long_random_value", "local-development-only"],
)
def test_production_settings_reject_missing_or_known_secret(secret: str | None) -> None:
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
def test_production_settings_require_postgres_database(database_url: str | None) -> None:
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


def _run_with_settings(code: str, env: dict[str, str | None]) -> subprocess.CompletedProcess[str]:
    """Run Python code in a fresh interpreter with the engage settings environment.

    Args:
        code: Python source passed to `python -c`.
        env: Environment overrides; a None value removes the variable.

    Returns:
        The completed subprocess.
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
    for key in (
        "ENGAGE_ALLOW_INSECURE_DEV",
        "ENGAGE_INSECURE_LOCAL",
        "ENGAGE_TRUST_PROXY",
        "ENGAGE_TEST_FAKE_OAUTH",
        "ENGAGE_TEST_FAKE_LMS",
        "ENGAGE_TEST_FAKE_CANVAS",
        "ENGAGE_TEST_FAKE_SSO",
        "ENGAGE_DEMO_MODE",
        "ENGAGE_DR_ALLOW_PRIVATE_HOSTS",
        "ENGAGE_PUBLIC_BASE_URL",
        "ENGAGE_SPA_DIR",
        "CSRF_TRUSTED_ORIGINS",
    ):
        environment.pop(key, None)
    for key, value in env.items():
        if value is None:
            environment.pop(key, None)
        else:
            environment[key] = value
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def _read_setting(name: str, env: dict[str, str | None]) -> subprocess.CompletedProcess[str]:
    """Import engage settings in a fresh interpreter and print one setting as JSON.

    Args:
        name: Settings attribute to print.
        env: Environment overrides; a None value removes the variable.

    Returns:
        The completed subprocess, with the JSON value on stdout when it succeeds.
    """
    code = f"import json, engage.project.settings as s; print(json.dumps(s.{name}))"
    return _run_with_settings(code, env)


_FAKE_OAUTH_ROUTE_PROBE = """
import os
import django
os.environ["DJANGO_SETTINGS_MODULE"] = "engage.project.settings"
django.setup()
from django.urls import Resolver404, resolve
try:
    resolve("/fake_oauth/oauth2/access_token")
    print("routed")
except Resolver404:
    print("not routed")
"""


@pytest.mark.parametrize(
    ("env", "enabled"),
    [
        ({"DJANGO_DEBUG": "1", "ENGAGE_TEST_FAKE_OAUTH": None}, False),
        ({"DJANGO_DEBUG": "1", "ENGAGE_TEST_FAKE_OAUTH": "1"}, True),
    ],
)
def test_fake_oauth_is_opt_in_even_in_debug(env: dict[str, str | None], enabled: bool) -> None:
    apps = _read_setting("INSTALLED_APPS", env)
    assert apps.returncode == 0, apps.stderr
    assert ("engage.fake_oauth" in json.loads(apps.stdout)) is enabled

    routed = _run_with_settings(_FAKE_OAUTH_ROUTE_PROBE, env)
    assert routed.returncode == 0, routed.stderr
    assert routed.stdout.strip() == ("routed" if enabled else "not routed")


def test_fake_oauth_is_refused_without_debug() -> None:
    result = _read_setting("INSTALLED_APPS", {"DJANGO_DEBUG": "0", "ENGAGE_TEST_FAKE_OAUTH": "1"})

    assert result.returncode != 0
    assert "ENGAGE_TEST_FAKE_OAUTH requires DJANGO_DEBUG=1" in result.stderr


_FAKE_CANVAS_ROUTE_PROBE = """
import os
import django
os.environ["DJANGO_SETTINGS_MODULE"] = "engage.project.settings"
django.setup()
from django.urls import Resolver404, resolve
try:
    match = resolve("/fake_canvas/login/oauth2/token")
    print(f"routed:{match.view_name}")
except Resolver404:
    print("not routed")
"""


@pytest.mark.parametrize(
    ("env", "enabled"),
    [
        ({"DJANGO_DEBUG": "1", "ENGAGE_TEST_FAKE_CANVAS": None}, False),
        ({"DJANGO_DEBUG": "1", "ENGAGE_TEST_FAKE_CANVAS": "0"}, False),
        ({"DJANGO_DEBUG": "1", "ENGAGE_TEST_FAKE_CANVAS": "1"}, True),
    ],
)
def test_fake_canvas_is_opt_in_even_in_debug(env: dict[str, str | None], enabled: bool) -> None:
    apps = _read_setting("INSTALLED_APPS", env)
    assert apps.returncode == 0, apps.stderr
    assert ("engage.fake_canvas" in json.loads(apps.stdout)) is enabled

    routed = _run_with_settings(_FAKE_CANVAS_ROUTE_PROBE, env)
    assert routed.returncode == 0, routed.stderr
    assert routed.stdout.strip() == ("routed:fake_canvas:oauth_token" if enabled else "not routed")


def test_fake_canvas_is_refused_without_debug() -> None:
    result = _read_setting("INSTALLED_APPS", {"DJANGO_DEBUG": "0", "ENGAGE_TEST_FAKE_CANVAS": "1"})

    assert result.returncode != 0
    assert "ENGAGE_TEST_FAKE_CANVAS requires DJANGO_DEBUG=1" in result.stderr


_FAKE_SSO_ROUTE_PROBE = """
import os
import django
os.environ["DJANGO_SETTINGS_MODULE"] = "engage.project.settings"
django.setup()
from django.urls import Resolver404, resolve
try:
    match = resolve("/fake_sso/oidc/.well-known/openid-configuration")
    print(f"routed:{match.view_name}")
except Resolver404:
    print("not routed")
"""


@pytest.mark.parametrize(
    ("env", "enabled"),
    [
        ({"DJANGO_DEBUG": "1", "ENGAGE_TEST_FAKE_SSO": None}, False),
        ({"DJANGO_DEBUG": "1", "ENGAGE_TEST_FAKE_SSO": "0"}, False),
        ({"DJANGO_DEBUG": "1", "ENGAGE_TEST_FAKE_SSO": "1"}, True),
    ],
)
def test_fake_sso_is_opt_in_even_in_debug(env: dict[str, str | None], enabled: bool) -> None:
    apps = _read_setting("INSTALLED_APPS", env)
    assert apps.returncode == 0, apps.stderr
    assert ("engage.fake_sso" in json.loads(apps.stdout)) is enabled

    routed = _run_with_settings(_FAKE_SSO_ROUTE_PROBE, env)
    assert routed.returncode == 0, routed.stderr
    assert routed.stdout.strip() == ("routed:fake_sso:oidc_discovery" if enabled else "not routed")


def test_fake_sso_is_refused_without_debug() -> None:
    result = _read_setting("INSTALLED_APPS", {"DJANGO_DEBUG": "0", "ENGAGE_TEST_FAKE_SSO": "1"})

    assert result.returncode != 0
    assert "ENGAGE_TEST_FAKE_SSO requires DJANGO_DEBUG=1" in result.stderr


@pytest.mark.parametrize(
    ("env", "accepted"),
    [
        ({"DJANGO_DEBUG": "1", "DJANGO_SECRET_KEY": None}, False),
        (
            {"DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": None, "ENGAGE_ALLOW_INSECURE_DEV": "1"},
            False,
        ),
        ({"DJANGO_DEBUG": "1", "DJANGO_SECRET_KEY": None, "ENGAGE_ALLOW_INSECURE_DEV": "1"}, True),
    ],
)
def test_literal_dev_secret_requires_debug_and_explicit_opt_in(
    env: dict[str, str | None], accepted: bool
) -> None:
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
def test_forwarded_proto_is_trusted_only_behind_our_proxy(
    env: dict[str, str | None], expected: list[str] | None
) -> None:
    result = _read_setting("SECURE_PROXY_SSL_HEADER", env)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (
            {},
            ["https://engage.example.edu", "https://localhost", "https://127.0.0.1"],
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
def test_generated_csrf_origins_are_https_unless_debug(
    env: dict[str, str | None], expected: list[str]
) -> None:
    result = _read_setting("CSRF_TRUSTED_ORIGINS", env)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


def test_version_synchronization_across_packages() -> None:
    """Assert all workspace packages and modules declare identical version strings.

    Validates that root pyproject.toml, service/pyproject.toml, tutor-plugin/pyproject.toml,
    frontend/package.json, and tutorengage.__version__ are identical.
    """
    repo_root = Path(__file__).resolve().parents[2]
    versions = extract_versions(repo_root)

    assert "pyproject.toml" in versions
    assert "service/pyproject.toml" in versions
    assert "tutor-plugin/pyproject.toml" in versions
    assert "frontend/package.json" in versions
    assert "tutor-plugin/tutorengage/__init__.py" in versions

    assert "moodle-plugin/local_engage/version.php" in versions

    errors = verify_versions(repo_root)
    assert not errors, f"Version synchronization errors: {errors}"


def test_version_synchronization_detects_moodle_plugin_drift(tmp_path: Path) -> None:
    """A local_engage release that differs from the package version is reported."""
    repo_root = Path(__file__).resolve().parents[2]
    for rel in (
        "pyproject.toml",
        "service/pyproject.toml",
        "tutor-plugin/pyproject.toml",
        "frontend/package.json",
        "tutor-plugin/tutorengage/__init__.py",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((repo_root / rel).read_text(encoding="utf-8"), encoding="utf-8")
    plugin = tmp_path / "moodle-plugin" / "local_engage"
    plugin.mkdir(parents=True)
    (plugin / "version.php").write_text(
        "<?php\n$plugin->component = 'local_engage';\n$plugin->release = '9.9.9';\n",
        encoding="utf-8",
    )

    errors = verify_versions(tmp_path)
    assert any("mismatch" in err and "local_engage" in err for err in errors)


def test_version_synchronization_tag_verification() -> None:
    """Verify tag verification logic for valid, mismatched, and malformed tags."""
    repo_root = Path(__file__).resolve().parents[2]
    versions = extract_versions(repo_root)
    current_version = versions["pyproject.toml"]

    # Valid tag (e.g. v0.1.0)
    valid_tag = f"v{current_version}"
    assert verify_versions(repo_root, tag=valid_tag) == []

    # Mismatched tag (v9.9.9)
    mismatched_tag = "v9.9.9"
    mismatch_errors = verify_versions(repo_root, tag=mismatched_tag)
    assert len(mismatch_errors) > 0
    assert any("9.9.9" in err for err in mismatch_errors)

    # Malformed tag (not-a-valid-tag)
    malformed_tag = "not-a-valid-tag"
    malformed_errors = verify_versions(repo_root, tag=malformed_tag)
    assert len(malformed_errors) > 0
    assert any("not-a-valid-tag" in err for err in malformed_errors)


def test_s3_static_storage_configuration() -> None:
    """Verify S3 static storage configuration variables when backend is s3."""
    env = {
        "STATIC_STORAGE_BACKEND": "s3",
        "AWS_STORAGE_BUCKET_NAME": "my-bucket",
        "AWS_S3_REGION_NAME": "us-east-1",
        "AWS_S3_ENDPOINT_URL": "https://s3.custom.endpoint",
    }
    res_bucket = _read_setting("AWS_STORAGE_BUCKET_NAME", env)
    assert res_bucket.returncode == 0, res_bucket.stderr
    assert json.loads(res_bucket.stdout) == "my-bucket"

    res_region = _read_setting("AWS_S3_REGION_NAME", env)
    assert res_region.returncode == 0, res_region.stderr
    assert json.loads(res_region.stdout) == "us-east-1"

    res_endpoint = _read_setting("AWS_S3_ENDPOINT_URL", env)
    assert res_endpoint.returncode == 0, res_endpoint.stderr
    assert json.loads(res_endpoint.stdout) == "https://s3.custom.endpoint"


def test_email_backend_configuration() -> None:
    """Verify EMAIL_BACKEND defaults to SMTP and is configurable via ENGAGE_EMAIL_BACKEND."""
    res_default = _read_setting("EMAIL_BACKEND", {})
    assert res_default.returncode == 0, res_default.stderr
    assert json.loads(res_default.stdout) == "django.core.mail.backends.smtp.EmailBackend"

    res_custom = _read_setting(
        "EMAIL_BACKEND", {"ENGAGE_EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend"}
    )
    assert res_custom.returncode == 0, res_custom.stderr
    assert json.loads(res_custom.stdout) == "django.core.mail.backends.locmem.EmailBackend"


_SPA_SETTINGS_PROBE = """
import json
import engage.project.settings as s
print(json.dumps({
    "templates": [str(p) for p in s.TEMPLATES[0]["DIRS"]],
    "static": [str(p) for p in s.STATICFILES_DIRS],
    "package_templates": str(s.PACKAGE_DIR / "templates"),
}))
"""


def test_built_spa_from_env_is_used_for_templates_and_static(tmp_path: Path) -> None:
    spa_dir = tmp_path / "spa"
    spa_dir.mkdir()
    (spa_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")

    repo_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    probe = f"""
import json, pathlib
orig_is_file = pathlib.Path.is_file
def patched_is_file(self):
    if self == pathlib.Path({str(repo_dist / "index.html")!r}):
        return False
    return orig_is_file(self)
pathlib.Path.is_file = patched_is_file
import engage.project.settings as s
print(json.dumps({{
    "templates": [str(p) for p in s.TEMPLATES[0]["DIRS"]],
    "static": [str(p) for p in s.STATICFILES_DIRS],
    "package_templates": str(s.PACKAGE_DIR / "templates"),
}}))
"""
    result = _run_with_settings(probe, {"ENGAGE_SPA_DIR": str(spa_dir)})

    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    assert found["static"] == [str(spa_dir)]
    templates = found["templates"]
    assert templates.index(str(spa_dir)) < templates.index(found["package_templates"])


def test_spa_staticfiles_dirs_keeps_only_highest_precedence_directory(tmp_path: Path) -> None:
    """Only one built SPA directory enters STATICFILES_DIRS to avoid duplicate collectstatic."""
    second_dir = tmp_path / "second_spa"
    second_dir.mkdir()
    (second_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")

    repo_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    probe = f"""
import json, pathlib
orig_is_file = pathlib.Path.is_file
forced_present = {{
    pathlib.Path({str(repo_dist / "index.html")!r}),
    pathlib.Path({str(second_dir / "index.html")!r}),
}}
def patched_is_file(self):
    if self in forced_present:
        return True
    return orig_is_file(self)
pathlib.Path.is_file = patched_is_file
import engage.project.settings as s
print(json.dumps({{
    "static": [str(p) for p in s.STATICFILES_DIRS],
    "templates": [str(p) for p in s.TEMPLATES[0]["DIRS"]],
}}))
"""
    result = _run_with_settings(probe, {"ENGAGE_SPA_DIR": str(second_dir)})
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    assert found["static"] == [str(repo_dist)]
    assert str(second_dir) not in found["templates"]


@pytest.mark.django_db
def test_spa_view_serves_built_index_when_present(client, tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(
        '<script type="module" src="/static/assets/app.js"></script>', encoding="utf-8"
    )
    templates = copy.deepcopy(settings.TEMPLATES)
    templates[0]["DIRS"] = [tmp_path, *templates[0]["DIRS"]]

    with override_settings(TEMPLATES=templates):
        response = client.get("/")

    assert response.status_code == 200
    assert b'src="/static/assets/app.js"' in response.content


def test_dockerignore_keeps_local_state_out_of_the_build_context() -> None:
    """Local state never enters the image build context.

    The Tutor root holds the dev database and secrets (about 600 MB), and the venvs and worktrees
    are large. None of them is copied by service/Dockerfile, so each must stay excluded.
    """
    repo_root = Path(__file__).resolve().parents[2]
    entries = {
        line.strip()
        for line in (repo_root / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    required = {
        ".tutor-root",
        ".venv-tutor",
        ".claude/worktrees",
        "graphify-out",
        ".playwright-mcp",
    }
    assert required <= entries, sorted(required - entries)


def test_compose_init_bootstraps_the_tool_key_before_doctor() -> None:
    """A plain Compose install needs an active LTI tool key before engage_doctor runs.

    Without one, /lti/jwks/ returns no keys and Deep Linking cannot sign. Tutor's init already
    creates the key, so compose must do the same, after the migrations and before the doctor.
    """
    repo_root = Path(__file__).resolve().parents[2]
    compose = (repo_root / "compose.yml").read_text(encoding="utf-8")
    migrate = compose.index("python service/manage.py migrate --noinput")
    cachetable = compose.index("python service/manage.py createcachetable")
    rotate = compose.index("python service/manage.py engage_rotate_tool_key --if-missing")
    doctor = compose.index("python service/manage.py engage_doctor")
    assert migrate < cachetable < rotate < doctor


@pytest.mark.parametrize(("debug", "expected"), [("1", "http://testserver"), ("0", "")])
def test_public_base_url_placeholder_is_a_development_default_only(
    debug: str, expected: str
) -> None:
    """The testserver placeholder exists only under DEBUG. Production starts with no URL set."""
    environment = os.environ.copy()
    environment.pop("ENGAGE_PUBLIC_BASE_URL", None)
    environment["DJANGO_DEBUG"] = debug
    environment["DJANGO_SECRET_KEY"] = "a-very-long-and-secure-random-secret-key-123456789"
    environment["DATABASE_URL"] = "postgresql://user:password@localhost/engage"
    environment["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import engage.project.settings as s; print(s.ENGAGE_PUBLIC_BASE_URL)",
        ],
        cwd=Path(__file__).parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


def test_compose_passes_the_public_base_url_to_init_and_web() -> None:
    """Compose sets ENGAGE_PUBLIC_BASE_URL on the init job, web service, and worker service.

    The init job runs engage_doctor, which fails when the URL is unset. The dev overlay supplies
    a local default so `compose.dev.yml` still starts without the variable across all three
    Engage services (`engage-init`, `engage`, and `engage-worker`).
    """
    repo_root = Path(__file__).resolve().parents[2]
    compose = (repo_root / "compose.yml").read_text(encoding="utf-8")
    dev = (repo_root / "compose.dev.yml").read_text(encoding="utf-8")
    assert compose.count("ENGAGE_PUBLIC_BASE_URL: ${ENGAGE_PUBLIC_BASE_URL:-}") == 3
    assert (
        dev.count("ENGAGE_PUBLIC_BASE_URL: ${ENGAGE_PUBLIC_BASE_URL:-http://localhost:8000}") == 3
    )


@pytest.mark.parametrize(
    ("env", "accepted"),
    [
        ({"DJANGO_DEBUG": "0"}, False),
        ({"DJANGO_DEBUG": "0", "ENGAGE_DR_ALLOW_PRIVATE_HOSTS": "0"}, False),
        ({"DJANGO_DEBUG": "1", "ENGAGE_DR_ALLOW_PRIVATE_HOSTS": "1"}, True),
    ],
)
def test_dynamic_registration_private_host_override_is_off_unless_debug_opts_in(
    env: dict[str, str | None], accepted: bool
) -> None:
    """The SSRF-guard override is off by default and only DEBUG can turn it on."""
    result = _read_setting("ENGAGE_DR_ALLOW_PRIVATE_HOSTS", env)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) is accepted


def test_dynamic_registration_private_host_override_is_refused_without_debug() -> None:
    """A production install that sets the override fails to start, like the fake OAuth switch."""
    result = _read_setting(
        "ENGAGE_DR_ALLOW_PRIVATE_HOSTS",
        {"DJANGO_DEBUG": "0", "ENGAGE_DR_ALLOW_PRIVATE_HOSTS": "1"},
    )

    assert result.returncode != 0
    assert "ENGAGE_DR_ALLOW_PRIVATE_HOSTS requires DJANGO_DEBUG=1" in result.stderr


@pytest.mark.parametrize(
    "value",
    [
        "https://engage.example.edu",
        "https://engage.example.edu/",
        "https://engage.example.edu:8443",
        "http://engage.example.edu",
        "",
    ],
)
def test_public_base_url_accepts_an_origin(value: str) -> None:
    """A plain origin, with or without a trailing slash or port, is accepted as given."""
    result = _read_setting("ENGAGE_PUBLIC_BASE_URL", {"ENGAGE_PUBLIC_BASE_URL": value})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == value


@pytest.mark.parametrize(
    "value",
    [
        "engage.example.edu",
        "ftp://engage.example.edu",
        "https://",
        "https://user:pw@engage.example.edu",
        "https://engage.example.edu/prefix",
        "https://engage.example.edu?x=1",
        "https://engage.example.edu/#frag",
        "https://engage.example.edu:notaport",
    ],
)
def test_public_base_url_rejects_values_that_would_corrupt_built_urls(value: str) -> None:
    """Credentials, a path, a query or a fragment would break every URL built from the value."""
    result = _read_setting("ENGAGE_PUBLIC_BASE_URL", {"ENGAGE_PUBLIC_BASE_URL": value})

    assert result.returncode != 0
    assert "ENGAGE_PUBLIC_BASE_URL" in result.stderr


@pytest.mark.parametrize(
    ("env", "expect_secure_cookies", "expect_origins"),
    [
        (
            {"DJANGO_DEBUG": "0"},
            True,
            ["https://engage.example.edu", "https://localhost", "https://127.0.0.1"],
        ),
        (
            {"DJANGO_DEBUG": "0", "ENGAGE_INSECURE_LOCAL": "0"},
            True,
            ["https://engage.example.edu", "https://localhost", "https://127.0.0.1"],
        ),
        (
            {"DJANGO_DEBUG": "0", "ENGAGE_INSECURE_LOCAL": "false"},
            True,
            ["https://engage.example.edu", "https://localhost", "https://127.0.0.1"],
        ),
        (
            {
                "DJANGO_DEBUG": "0",
                "ENGAGE_INSECURE_LOCAL": "1",
                "ENGAGE_PUBLIC_BASE_URL": "http://localhost:8000",
            },
            False,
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
            {
                "DJANGO_DEBUG": "0",
                "ENGAGE_INSECURE_LOCAL": "true",
                "ENGAGE_PUBLIC_BASE_URL": "http://localhost:8000",
            },
            False,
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
def test_insecure_local_cookie_and_csrf_settings_with_debug_off(
    env: dict[str, str | None],
    expect_secure_cookies: bool,
    expect_origins: list[str],
) -> None:
    """Verify ENGAGE_INSECURE_LOCAL relaxes cookie Secure flags and http CSRF origins."""
    code = (
        "import json, engage.project.settings as s; "
        "print(json.dumps({"
        "'session_secure': s.SESSION_COOKIE_SECURE, "
        "'csrf_secure': s.CSRF_COOKIE_SECURE, "
        "'origins': s.CSRF_TRUSTED_ORIGINS"
        "}))"
    )
    result = _run_with_settings(code, env)

    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["session_secure"] is expect_secure_cookies
    assert data["csrf_secure"] is expect_secure_cookies
    assert data["origins"] == expect_origins


def test_insecure_local_rejects_https_public_base_url() -> None:
    """Contradictory ENGAGE_INSECURE_LOCAL=1 with an https:// public URL must fail fast."""
    result = _read_setting(
        "ENGAGE_INSECURE_LOCAL",
        {
            "DJANGO_DEBUG": "0",
            "ENGAGE_INSECURE_LOCAL": "1",
            "ENGAGE_PUBLIC_BASE_URL": "https://engage.example.edu",
        },
    )

    assert result.returncode != 0
    assert (
        "ENGAGE_INSECURE_LOCAL cannot be enabled when ENGAGE_PUBLIC_BASE_URL uses https://"
        in result.stderr
    )


@pytest.mark.parametrize(
    "public_url",
    [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://engage.local",
        "http://engage.local.openedx.io",
    ],
)
def test_insecure_local_accepts_http_public_base_url(public_url: str) -> None:
    """ENGAGE_INSECURE_LOCAL=1 works with local/private http:// URLs under DJANGO_DEBUG=0."""
    result = _read_setting(
        "ENGAGE_PUBLIC_BASE_URL",
        {
            "DJANGO_DEBUG": "0",
            "ENGAGE_INSECURE_LOCAL": "1",
            "ENGAGE_PUBLIC_BASE_URL": public_url,
        },
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == public_url


@pytest.mark.parametrize(
    ("public_url", "expected_error"),
    [
        ("", "ENGAGE_INSECURE_LOCAL requires ENGAGE_PUBLIC_BASE_URL"),
        (
            "http://engage.example.com",
            "ENGAGE_INSECURE_LOCAL is only permitted for loopback, private, or "
            "local development hosts.",
        ),
        (
            "http://8.8.8.8",
            "ENGAGE_INSECURE_LOCAL is only permitted for loopback, private, or "
            "local development hosts.",
        ),
        (
            "http://testserver",
            "ENGAGE_INSECURE_LOCAL is only permitted for loopback, private, or "
            "local development hosts.",
        ),
        (
            "http://0.0.0.0:8000",
            "ENGAGE_INSECURE_LOCAL is only permitted for loopback, private, or "
            "local development hosts.",
        ),
        (
            "http://[::]:8000",
            "ENGAGE_INSECURE_LOCAL is only permitted for loopback, private, or "
            "local development hosts.",
        ),
    ],
)
def test_insecure_local_rejects_empty_or_public_base_url_in_prod(
    public_url: str, expected_error: str
) -> None:
    """ENGAGE_INSECURE_LOCAL=1 in prod refuses empty URLs and non-local/public hosts."""
    env: dict[str, str | None] = {"DJANGO_DEBUG": "0", "ENGAGE_INSECURE_LOCAL": "1"}
    if public_url:
        env["ENGAGE_PUBLIC_BASE_URL"] = public_url
    result = _read_setting("ENGAGE_INSECURE_LOCAL", env)

    assert result.returncode != 0
    assert expected_error in result.stderr


def test_release_workflow_uses_least_privilege_permissions_and_gates_on_verify() -> None:
    """Release workflow must restrict top-level permissions and gate releases on verify."""
    yaml = pytest.importorskip("yaml")
    repo_root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((repo_root / ".github/workflows/release.yml").read_text("utf-8"))

    top_permissions = workflow.get("permissions", {})
    assert top_permissions == {} or all(scope == "read" for scope in top_permissions.values())

    jobs = workflow["jobs"]
    for release_job in ("docker-release", "packages-release"):
        needs = jobs[release_job]["needs"]
        needs_set = {needs} if isinstance(needs, str) else set(needs)
        assert {"validate-tag", "verify"} <= needs_set

    assert jobs["validate-tag"]["permissions"] == {"contents": "read"}
    assert jobs["verify"]["permissions"] == {"contents": "read"}
    assert jobs["docker-release"]["permissions"] == {"contents": "read", "packages": "write"}
    assert jobs["packages-release"]["permissions"] == {"contents": "write"}


def test_release_candidates_are_prereleases_and_never_latest() -> None:
    """A hyphenated tag such as v0.1.0-rc.1 is a pre-release and must not become "Latest"."""
    yaml = pytest.importorskip("yaml")
    repo_root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((repo_root / ".github/workflows/release.yml").read_text("utf-8"))

    release_steps = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("softprops/action-gh-release@")
    ]
    assert len(release_steps) == 1
    release_inputs = release_steps[0]["with"]
    assert release_inputs["prerelease"] == "${{ contains(github.ref_name, '-') }}"
    assert release_inputs["make_latest"] == "${{ !contains(github.ref_name, '-') }}"


def test_gunicorn_access_log_format_omits_query_strings_and_referers() -> None:
    """Calendar-feed and OAuth URLs carry tokens in the query string, so the access log omits it.

    The CMD is parsed the way the shell parses it, so a quoting mistake fails here as well.
    """
    repo_root = Path(__file__).resolve().parents[2]
    cmd_lines = [
        line
        for line in (repo_root / "service/Dockerfile").read_text("utf-8").splitlines()
        if line.startswith("CMD ")
    ]
    assert len(cmd_lines) == 1
    argv = json.loads(cmd_lines[0].removeprefix("CMD "))
    assert argv[:2] == ["sh", "-c"]

    tokens = shlex.split(argv[2])
    assert tokens[tokens.index("--access-logfile") + 1] == "-"
    log_format = tokens[tokens.index("--access-logformat") + 1]

    atoms = re.findall(r"%\(([^)]*)\)s", log_format)
    assert "U" in atoms, "the path atom is the only one that excludes the query string"
    assert not {"r", "q", "f"} & set(atoms), "raw request, query and referer atoms leak tokens"
    assert not any(atom.startswith("{") for atom in atoms), "request-header atoms are excluded"

    # Route tokens sit in URL paths, so the logger class must redact them. gunicorn resolves the
    # dotted path the same way, so this check fails if the class moves or stops subclassing Logger.
    logger_class = tokens[tokens.index("--logger-class") + 1]
    assert logger_class == "engage.project.gunicorn_logging.RedactingGunicornLogger"
    assert issubclass(load_class(logger_class), gunicorn_glogging.Logger)


def test_compose_exposes_operator_security_and_runtime_env_vars() -> None:
    """Compose init and web services must expose proxy, insecure-local, secrets, and cache vars."""
    yaml = pytest.importorskip("yaml")
    repo_root = Path(__file__).resolve().parents[2]
    compose = yaml.safe_load((repo_root / "compose.yml").read_text("utf-8"))

    for service_name in ("engage-init", "engage"):
        env_vars = compose["services"][service_name]["environment"]
        assert env_vars["ENGAGE_TRUST_PROXY"] == "${ENGAGE_TRUST_PROXY:-1}"
        assert env_vars["ENGAGE_INSECURE_LOCAL"] == "${ENGAGE_INSECURE_LOCAL:-0}"
        assert (
            env_vars["ENGAGE_SECRETS_KEY"]
            == "${ENGAGE_SECRETS_KEY:?set ENGAGE_SECRETS_KEY, see docs/install/docker-compose.md}"
        )
        assert env_vars["ENGAGE_CACHE_DIR"] == "${ENGAGE_CACHE_DIR:-}"
        assert env_vars["ENGAGE_CACHE_URL"] == "${ENGAGE_CACHE_URL:-}"


# Settings that engage-init may lack, because no value of theirs stops Engage at start-up.
_COMPOSE_NOT_IN_INIT = {
    "ENGAGE_BRAND_LOGO_URL",
    "ENGAGE_BRAND_NAME",
    "ENGAGE_BRAND_PRIMARY_COLOR",
    "ENGAGE_LINK_PREVIEWS",
    "ENGAGE_METRICS_TOKEN",
    "ENGAGE_MOODLE_LEARNER_ROLES",
    "ENGAGE_MOODLE_STAFF_ROLES",
    "ENGAGE_PUBLIC_CALENDAR",
    "ENGAGE_THEME_PRESET",
    "ENGAGE_VAPID_PRIVATE_KEY",
    "ENGAGE_VAPID_PUBLIC_KEY",
    "ENGAGE_VAPID_SUBJECT",
    "ENGAGE_WORKER_INTERVAL",
    "GUNICORN_TIMEOUT",
    "GUNICORN_WORKERS",
    "LTI_FRAME_ANCESTORS",
}


def test_compose_init_reads_every_setting_that_can_stop_the_start() -> None:
    """A bad value must stop an upgrade in engage-init, not later in the new web service.

    A setting that this test names is new to engage or engage-worker. Pass it to engage-init too, or
    add it to the list when no value of it raises an error in the settings module.
    """
    yaml = pytest.importorskip("yaml")
    services = yaml.safe_load((_REPO_ROOT / "compose.yml").read_text("utf-8"))["services"]
    passed = {name: set(services[name]["environment"]) for name in _COMPOSE_ENGAGE_SERVICES}

    missing = (passed["engage"] | passed["engage-worker"]) - passed["engage-init"]

    assert missing == _COMPOSE_NOT_IN_INIT
    probe = _run_with_settings(
        _ALL_SETTINGS_PROBE, dict.fromkeys(_COMPOSE_NOT_IN_INIT, "not a valid value")
    )
    assert probe.returncode == 0, probe.stderr


def test_compose_passes_the_club_and_event_policies_to_every_service() -> None:
    """Each policy must reach every service with the same default as the settings module."""
    yaml = pytest.importorskip("yaml")
    services = yaml.safe_load((_REPO_ROOT / "compose.yml").read_text("utf-8"))["services"]

    for name in _COMPOSE_ENGAGE_SERVICES:
        env_vars = services[name]["environment"]
        assert env_vars["ENGAGE_OFFICER_APPOINTMENTS"] == "${ENGAGE_OFFICER_APPOINTMENTS:-staff}"
        assert env_vars["ENGAGE_CLUB_APPLICATIONS"] == "${ENGAGE_CLUB_APPLICATIONS:-open}"
        assert env_vars["ENGAGE_EVENT_APPROVAL"] == "${ENGAGE_EVENT_APPROVAL:-none}"


def test_compose_lets_the_worker_finish_a_piece_of_an_import_before_it_stops_it() -> None:
    """Compose kills a container after 10 seconds, and an import works longer than that at once."""
    yaml = pytest.importorskip("yaml")
    services = yaml.safe_load((_REPO_ROOT / "compose.yml").read_text("utf-8"))["services"]

    grace = services["engage-worker"].get("stop_grace_period", "10s")

    assert int(grace.removesuffix("s")) >= APPLY_SECONDS + 30


def test_compose_requires_the_secrets_key_for_every_service_that_reads_it() -> None:
    """Compose must refuse to start without ENGAGE_SECRETS_KEY, not run with an empty key.

    The init job runs engage_doctor, which fails without the key, and the worker decrypts
    connector secrets, so all three services need it.
    """
    yaml = pytest.importorskip("yaml")
    repo_root = Path(__file__).resolve().parents[2]
    compose = yaml.safe_load((repo_root / "compose.yml").read_text("utf-8"))

    for service_name in ("engage-init", "engage", "engage-worker"):
        env_vars = compose["services"][service_name]["environment"]
        assert env_vars["ENGAGE_SECRETS_KEY"] == (
            "${ENGAGE_SECRETS_KEY:?set ENGAGE_SECRETS_KEY, see docs/install/docker-compose.md}"
        ), service_name


_REPO_ROOT = Path(__file__).resolve().parents[2]
_ALL_SETTINGS_PROBE = """
import json
import engage.project.settings as s
names = [name for name in dir(s) if name.isupper() and not name.startswith("_")]
print(json.dumps({name: repr(getattr(s, name)) for name in names}))
"""


def test_compose_uses_every_setting_that_env_example_offers() -> None:
    """A setting in .env that compose.yml does not name is ignored without a word."""
    example = (_REPO_ROOT / ".env.example").read_text("utf-8")
    offered = set(re.findall(r"^(?:# ?)?([A-Z][A-Z0-9_]*)=", example, flags=re.MULTILINE))
    compose = (_REPO_ROOT / "compose.yml").read_text("utf-8")
    used = set(re.findall(r"\$\{(\w+)", compose))

    assert "ENGAGE_AUDIT_RETENTION_DAYS" in offered
    assert offered - used == set()


_COMPOSE_ENGAGE_SERVICES = {"engage-init", "engage", "engage-worker"}


@pytest.mark.parametrize(
    ("names", "services"),
    [
        # The purge runs in engage-init and engage-worker, and operators run it in engage. A service
        # without the value would purge with the default, and delete data meant to be kept longer.
        (
            (
                "ENGAGE_AUDIT_RETENTION_DAYS",
                "ENGAGE_EVENT_ANSWER_RETENTION_DAYS",
                "ENGAGE_SYNC_RETENTION_DAYS",
                "ENGAGE_IMPORT_RETENTION_DAYS",
                "ENGAGE_IMPORT_UNCLAIMED_DAYS",
            ),
            _COMPOSE_ENGAGE_SERVICES,
        ),
        # The worker gives badges, and the web service checks them again for a shared record.
        (("ENGAGE_IMPORT_COUNTS_FOR_BADGES",), _COMPOSE_ENGAGE_SERVICES),
        (("ENGAGE_IMPORT_MAX_ROWS",), _COMPOSE_ENGAGE_SERVICES),
        (
            (
                "ENGAGE_LOG_FORMAT",
                "ENGAGE_LOG_LEVEL",
                "ENGAGE_SPACE_ARCHIVE_AFTER_DAYS",
                "ENGAGE_SYNC_MAX_ENROLLMENTS",
                "ENGAGE_RECOMMENDATION_MIN_PEERS",
                "ENGAGE_LTI_VALIDATOR",
            ),
            _COMPOSE_ENGAGE_SERVICES,
        ),
        # Operators run engage_sync in engage.
        (
            ("ENGAGE_MOODLE_STAFF_ROLES", "ENGAGE_MOODLE_LEARNER_ROLES"),
            {"engage", "engage-worker"},
        ),
        (("ENGAGE_METRICS_TOKEN",), {"engage"}),
    ],
)
def test_compose_passes_a_setting_to_the_services_that_read_it(
    names: tuple[str, ...], services: set[str]
) -> None:
    """Each setting reaches every service that reads it, and secrets reach no other."""
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((_REPO_ROOT / "compose.yml").read_text("utf-8"))["services"]

    for name in names:
        passed = {
            service: definition["environment"][name]
            for service, definition in compose.items()
            if name in definition["environment"]
        }
        assert passed == dict.fromkeys(services, f"${{{name}:-}}"), name


def test_compose_names_no_aws_variable() -> None:
    """Compose prefers the shell over .env, so naming one would copy the operator's own AWS keys."""
    assert "AWS_" not in (_REPO_ROOT / "compose.yml").read_text("utf-8")


def test_an_empty_compose_setting_means_the_default() -> None:
    """Compose passes a setting that .env leaves out as an empty string, not as an unset one."""
    names = set(re.findall(r"\$\{(\w+):-", (_REPO_ROOT / "compose.yml").read_text("utf-8")))

    unset = _run_with_settings(_ALL_SETTINGS_PROBE, dict.fromkeys(names))
    empty = _run_with_settings(_ALL_SETTINGS_PROBE, dict.fromkeys(names, ""))

    assert unset.returncode == 0, unset.stderr
    assert empty.returncode == 0, empty.stderr
    assert json.loads(empty.stdout) == json.loads(unset.stdout)


def test_an_empty_s3_region_is_left_to_boto3() -> None:
    """boto3 builds an invalid endpoint from an empty region, so an empty value becomes None."""
    result = _read_setting(
        "AWS_S3_REGION_NAME", {"ENGAGE_MEDIA_BACKEND": "s3", "AWS_S3_REGION_NAME": ""}
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) is None


@pytest.mark.parametrize(
    "name",
    [
        "ENGAGE_AUDIT_RETENTION_DAYS",
        "ENGAGE_EVENT_ANSWER_RETENTION_DAYS",
        "ENGAGE_SYNC_RETENTION_DAYS",
        "ENGAGE_IMPORT_RETENTION_DAYS",
        "ENGAGE_IMPORT_UNCLAIMED_DAYS",
    ],
)
@pytest.mark.parametrize("value", ["0", "-1"])
def test_retention_below_one_day_is_refused(name: str, value: str) -> None:
    """Zero or less would make the purge delete every row, so the service does not start."""
    result = _read_setting(name, {name: value})

    assert result.returncode != 0
    assert f"{name} must be an integer >= 1" in result.stderr


def test_demo_database_admin_url_stays_with_the_setup_steps() -> None:
    """The demo's database admin URL must not reach Engage or its worker.

    It lives in its own volume. Only the key writer, postgres (its password file) and engage-init
    may mount that volume. engage-init sources the URL for ensure_db_role.py and unsets it before
    any Django command runs.
    """
    yaml = pytest.importorskip("yaml")
    repo_root = Path(__file__).resolve().parents[2]
    compose = yaml.safe_load((repo_root / "compose.demo.yml").read_text("utf-8"))
    services = compose["services"]

    mounting = {
        name
        for name, service in services.items()
        if any(str(volume).startswith("demo-admin:") for volume in service.get("volumes", []))
    }
    assert mounting == {"demo-keys", "postgres", "engage-init"}
    for name in ("engage", "engage-worker"):
        assert "DATABASE_ADMIN_URL" not in str(services[name])
        assert "demo-admin" not in str(services[name])

    keys_script = services["demo-keys"]["command"][-1]
    app_env_file = keys_script.split("/demo-state/engage.env.tmp <<EOF", 1)[1].split("EOF", 1)[0]
    assert "DATABASE_ADMIN_URL" not in app_env_file

    init_script = services["engage-init"]["command"][-1]
    assert (
        init_script.index("/demo-admin/db-admin.env")
        < init_script.index("ensure_db_role.py")
        < init_script.index("unset DATABASE_ADMIN_URL")
        < init_script.index("python service/manage.py migrate")
    )


_COMPOSE_PROXY_AND_THROTTLE_VARS = (
    "ENGAGE_TRUSTED_PROXY_COUNT",
    "ENGAGE_THROTTLE_USER",
    "ENGAGE_THROTTLE_ANON",
    "ENGAGE_THROTTLE_AUTH_LOGIN",
    "ENGAGE_THROTTLE_AUTH_CALLBACK",
    "ENGAGE_THROTTLE_SAML_ACS",
    "ENGAGE_THROTTLE_CALENDAR_FEED",
    "ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS",
    "ENGAGE_THROTTLE_EXPORT",
    "ENGAGE_THROTTLE_FEEDBACK",
    "ENGAGE_THROTTLE_CALENDAR_TOKEN",
    "ENGAGE_THROTTLE_PUSH_SUBSCRIBE",
    "ENGAGE_THROTTLE_ATTENDANCE_CORRECTION",
    "ENGAGE_THROTTLE_COHOST",
)


def test_compose_gives_every_engage_service_the_campus_time_zone() -> None:
    """The worker rolls up the days that the web service reports, so both need the same zone."""
    yaml = pytest.importorskip("yaml")
    repo_root = Path(__file__).resolve().parents[2]
    compose = yaml.safe_load((repo_root / "compose.yml").read_text("utf-8"))

    for service_name in ("engage-init", "engage", "engage-worker"):
        env_vars = compose["services"][service_name]["environment"]
        assert env_vars["ENGAGE_TIME_ZONE"] == "${ENGAGE_TIME_ZONE:-}", service_name


def test_compose_passes_proxy_and_throttle_variables_with_settings_defaults() -> None:
    """Compose init and web services pass proxy and throttle variables, defaulting to settings.

    Each default is read from ``settings.py``, so compose cannot drift from the application.
    """
    yaml = pytest.importorskip("yaml")
    repo_root = Path(__file__).resolve().parents[2]
    compose = yaml.safe_load((repo_root / "compose.yml").read_text("utf-8"))
    settings_source = (repo_root / "service/src/engage/project/settings.py").read_text("utf-8")

    for service_name in ("engage-init", "engage"):
        env_vars = compose["services"][service_name]["environment"]
        for name in _COMPOSE_PROXY_AND_THROTTLE_VARS:
            match = re.search(
                rf'_validated_\w+\(\s*"{name}",\s*"?([^")\s]+)"?\s*\)', settings_source
            )
            assert match is not None, name
            assert env_vars[name] == f"${{{name}:-{match.group(1)}}}", f"{service_name}: {name}"


@pytest.mark.django_db
def test_insecure_local_sets_non_secure_session_and_csrf_cookies(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With DEBUG=False and ENGAGE_INSECURE_LOCAL=True, session and CSRF cookies omit Secure."""
    from engage.accounts.models import User
    from engage.identity.models import LoginProvider

    monkeypatch.setenv("DEPLOY_TEST_OAUTH_SECRET", "test-secret")
    provider = LoginProvider.objects.create(
        name="Plain HTTP Provider",
        kind="openedx",
        base_url="http://lms.example.edu",
        client_id="client-1",
        client_secret_env="DEPLOY_TEST_OAUTH_SECRET",
        enabled=True,
    )
    user = User.objects.create_user(email="cookie-check@example.edu")

    with override_settings(
        DEBUG=False,
        ENGAGE_INSECURE_LOCAL=True,
        SESSION_COOKIE_SECURE=False,
        CSRF_COOKIE_SECURE=False,
    ):
        session_res = client.get(f"/auth/login/{provider.id}/")
        assert session_res.status_code == 302
        assert settings.SESSION_COOKIE_NAME in session_res.cookies
        assert not session_res.cookies[settings.SESSION_COOKIE_NAME]["secure"]

        client.force_login(user)
        csrf_res = client.get("/api/v1/auth/me/")
        assert csrf_res.status_code == 200
        assert settings.CSRF_COOKIE_NAME in csrf_res.cookies
        assert not csrf_res.cookies[settings.CSRF_COOKIE_NAME]["secure"]


def test_production_cache_defaults_to_database_cache() -> None:
    """When DJANGO_DEBUG=0 and no cache URL/dir is set, CACHES defaults to DatabaseCache."""
    result = _read_setting(
        "CACHES",
        {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_URL": None, "ENGAGE_CACHE_DIR": None},
    )
    assert result.returncode == 0, result.stderr
    caches = json.loads(result.stdout)
    assert caches["default"]["BACKEND"] == "django.core.cache.backends.db.DatabaseCache"
    assert caches["default"]["LOCATION"] == "engage_cache"


@pytest.mark.parametrize("cache_url", ["redis://redis:6379/0", "rediss://redis.internal:6380/1"])
def test_cache_url_configures_redis_cache(cache_url: str) -> None:
    """Valid redis:// or rediss:// ENGAGE_CACHE_URL configures and initializes Django RedisCache."""
    code = (
        "import json, os, django; "
        "os.environ['DJANGO_SETTINGS_MODULE'] = 'engage.project.settings'; "
        "django.setup(); "
        "from django.conf import settings; "
        "from django.core.cache import caches; "
        "client = caches['default']._cache; "
        "print(json.dumps({'caches': settings.CACHES, 'client': type(client).__name__}))"
    )
    result = _run_with_settings(code, {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_URL": cache_url})
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["caches"]["default"]["BACKEND"] == "django.core.cache.backends.redis.RedisCache"
    assert payload["caches"]["default"]["LOCATION"] == cache_url
    assert payload["client"] == "RedisCacheClient"


@pytest.mark.parametrize(
    "bad_url", ["memcached://127.0.0.1:11211", "redis://", "http://redis:6379"]
)
def test_cache_url_rejects_invalid_scheme_or_missing_host(bad_url: str) -> None:
    """Unsupported schemes or missing host in ENGAGE_CACHE_URL raise ImproperlyConfigured."""
    result = _read_setting("CACHES", {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_URL": bad_url})
    assert result.returncode != 0
    assert "ENGAGE_CACHE_URL" in result.stderr


def test_cache_dir_accepts_owned_0700_directory_and_creates_missing_dir(tmp_path: Path) -> None:
    """Owned 0o700 ENGAGE_CACHE_DIR and auto-created missing dir configure FileBasedCache."""
    existing = tmp_path / "owned-cache"
    existing.mkdir(mode=0o700)
    existing.chmod(0o700)
    res_existing = _read_setting("CACHES", {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_DIR": str(existing)})
    assert res_existing.returncode == 0, res_existing.stderr
    caches = json.loads(res_existing.stdout)
    assert caches["default"]["BACKEND"] == "django.core.cache.backends.filebased.FileBasedCache"
    assert caches["default"]["LOCATION"] == str(existing.resolve())

    missing = tmp_path / "auto-created-cache"
    res_missing = _read_setting("CACHES", {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_DIR": str(missing)})
    assert res_missing.returncode == 0, res_missing.stderr
    assert missing.is_dir()
    assert (missing.stat().st_mode & 0o077) == 0


def test_cache_dir_rejects_symlink_relative_and_permissive_dirs(tmp_path: Path) -> None:
    """ENGAGE_CACHE_DIR rejects symlinks, relative paths, non-dirs, and 0o755 directories."""
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    symlink = tmp_path / "symlink-cache"
    symlink.symlink_to(target)
    res_sym = _read_setting("CACHES", {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_DIR": str(symlink)})
    assert res_sym.returncode != 0
    assert "ENGAGE_CACHE_DIR" in res_sym.stderr

    permissive = tmp_path / "permissive-cache"
    permissive.mkdir(mode=0o755)
    permissive.chmod(0o755)
    res_perm = _read_setting("CACHES", {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_DIR": str(permissive)})
    assert res_perm.returncode != 0
    assert "ENGAGE_CACHE_DIR" in res_perm.stderr

    res_rel = _read_setting("CACHES", {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_DIR": "relative-cache"})
    assert res_rel.returncode != 0
    assert "ENGAGE_CACHE_DIR" in res_rel.stderr

    res_dotdot = _read_setting(
        "CACHES", {"DJANGO_DEBUG": "0", "ENGAGE_CACHE_DIR": f"{tmp_path}/../dotdot-cache"}
    )
    assert res_dotdot.returncode != 0
    assert "ENGAGE_CACHE_DIR" in res_dotdot.stderr


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "staff"), ("staff", "staff"), ("Primary_Contact", "primary_contact")],
)
def test_officer_appointments_setting_defaults_to_staff(value: str | None, expected: str) -> None:
    result = _read_setting("ENGAGE_OFFICER_APPOINTMENTS", {"ENGAGE_OFFICER_APPOINTMENTS": value})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


def test_an_unknown_officer_appointments_value_stops_the_app_from_starting() -> None:
    result = _read_setting("ENGAGE_OFFICER_APPOINTMENTS", {"ENGAGE_OFFICER_APPOINTMENTS": "anyone"})

    assert result.returncode != 0
    assert "ENGAGE_OFFICER_APPOINTMENTS must be 'staff' or 'primary_contact'." in result.stderr

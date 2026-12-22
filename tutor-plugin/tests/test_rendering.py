"""Regression checks for Tutor's compose patch insertion points."""

from __future__ import annotations

import base64
import importlib
import uuid

import pytest

yaml = pytest.importorskip("yaml")


@pytest.fixture(scope="module")
def tutor_config():
    tutor = pytest.importorskip("tutor")
    from tutor import config as tutor_config_module
    from tutor import env, hooks
    from tutor.__about__ import __version__
    from tutor.commands import compose, dev, local  # noqa: F401

    assert __version__ == "22.0.2"

    with hooks.Contexts.PLUGINS.enter():
        with hooks.Contexts.app("engage").enter():
            importlib.import_module("tutorengage.plugin")
            hooks.Filters.PLUGINS_LOADED.add_item("engage")

    config = tutor_config_module.load_defaults()
    tutor_config_module.update_with_base(config)
    tutor_config_module.update_with_defaults(config)
    tutor_config_module.render_full(config)
    return tutor, env, config


@pytest.mark.parametrize(
    ("template", "expected_services"),
    [
        (("local", "docker-compose.yml"), {"engage", "engage-postgres"}),
        (("dev", "docker-compose.yml"), {"engage", "engage-postgres"}),
        (("local", "docker-compose.jobs.yml"), {"engage-job"}),
        (("dev", "docker-compose.jobs.yml"), {"engage-job"}),
    ],
)
def test_engage_compose_patches_render_top_level_services(
    tutor_config, template, expected_services
):
    _, env, config = tutor_config

    document = yaml.safe_load(env.render_file(config, *template))
    services = document["services"]

    assert isinstance(services, dict)
    assert expected_services <= services.keys()


@pytest.mark.parametrize(
    "template",
    [
        ("local", "docker-compose.yml"),
        ("dev", "docker-compose.yml"),
    ],
)
def test_engage_compose_patches_render_app_public_hosts(tutor_config, template):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, *template))
    app_public_hosts = document["services"]["engage"]["environment"]["APP_PUBLIC_HOSTS"]
    hosts = [h.strip() for h in app_public_hosts.split(",")]
    assert "engage" in hosts
    assert "localhost" in hosts
    if template[0] == "dev":
        dev_port = config["ENGAGE_DEV_PORT"]
        assert f"localhost:{dev_port}" in hosts
        assert f"127.0.0.1:{dev_port}" in hosts
        assert f"{config['ENGAGE_HOST']}:{dev_port}" in hosts


def test_lti_identifiers_are_generated_per_render(tutor_config):
    from tutor import config as tutor_config_module

    def render() -> tuple[str, str]:
        config = tutor_config_module.load_defaults()
        tutor_config_module.update_with_base(config)
        tutor_config_module.render_full(config)
        return config["ENGAGE_LTI_CLIENT_ID"], config["ENGAGE_LTI_PASSPORT_ID"]

    first, second = render(), render()
    assert first != second
    assert uuid.UUID(first[1]).version == 4


def test_oauth_identifiers_are_generated_per_render(tutor_config):
    from tutor import config as tutor_config_module

    def render() -> tuple[str, str, str]:
        config = tutor_config_module.load_defaults()
        tutor_config_module.update_with_base(config)
        tutor_config_module.render_full(config)
        return (
            config["ENGAGE_OAUTH_CLIENT_ID"],
            config["ENGAGE_OAUTH_CLIENT_SECRET"],
            config["ENGAGE_OAUTH_PROVIDER_ID"],
        )

    first, second = render(), render()
    assert first != second
    assert first[0] != second[0]
    assert first[1] != second[1]
    assert first[2] != second[2]
    assert uuid.UUID(first[2]).version == 4
    assert uuid.UUID(second[2]).version == 4


@pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("dev", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
        (("dev", "docker-compose.jobs.yml"), "engage-job"),
    ],
)
def test_engage_compose_patches_render_oauth_secret(tutor_config, template, service):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, *template))
    env_vars = document["services"][service]["environment"]
    assert env_vars["ENGAGE_OAUTH_OPENEDX_SECRET"] == config["ENGAGE_OAUTH_CLIENT_SECRET"]


def test_secrets_key_is_a_fernet_key_generated_per_render(tutor_config):
    from tutor import config as tutor_config_module

    def render() -> str:
        config = tutor_config_module.load_defaults()
        tutor_config_module.update_with_base(config)
        tutor_config_module.render_full(config)
        return config["ENGAGE_SECRETS_KEY"]

    first, second = render(), render()
    assert first != second
    for key in (first, second):
        # Fernet keys are 32 random bytes in url-safe base64, padding included.
        raw = base64.urlsafe_b64decode(key.encode("ascii"))
        assert len(raw) == 32
        assert base64.urlsafe_b64encode(raw).decode("ascii") == key


EVERY_ENGAGE_SERVICE = pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.yml"), "engage-worker"),
        (("dev", "docker-compose.yml"), "engage"),
        (("dev", "docker-compose.yml"), "engage-worker"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
        (("dev", "docker-compose.jobs.yml"), "engage-job"),
    ],
)


@EVERY_ENGAGE_SERVICE
def test_secrets_key_reaches_every_service_that_stores_check_in_values(
    tutor_config, template, service
):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, *template))
    env_vars = document["services"][service]["environment"]
    assert env_vars["ENGAGE_SECRETS_KEY"] == config["ENGAGE_SECRETS_KEY"]


@EVERY_ENGAGE_SERVICE
def test_campus_time_zone_is_empty_by_default_and_reaches_every_service(
    tutor_config, template, service
):
    _, env, defaults = tutor_config
    new_york = "America/New_York"
    for config, zone in ((defaults, ""), ({**defaults, "ENGAGE_TIME_ZONE": new_york}, new_york)):
        document = yaml.safe_load(env.render_file(config, *template))
        assert document["services"][service]["environment"]["ENGAGE_TIME_ZONE"] == zone


@pytest.mark.parametrize(
    ("enable_https", "expected_scheme"),
    [
        (True, "https"),
        (False, "http"),
    ],
)
def test_lms_init_task_renders_oauth_application_and_scheme(
    tutor_config, enable_https, expected_scheme
):
    from tutor import config as tutor_config_module

    import tutorengage.plugin

    _, env, _ = tutor_config
    config = tutor_config_module.load_defaults()
    tutor_config_module.update_with_base(config)
    tutor_config_module.update_with_defaults(config)
    config["ENABLE_HTTPS"] = enable_https
    tutor_config_module.render_full(config)

    lms_task = tutorengage.plugin.LMS_INIT_PATH.read_text(encoding="utf-8")
    rendered = env.render_str(config, lms_task)

    assert "./manage.py lms manage_user engage_service" in rendered
    assert "--client-secret" not in rendered
    assert "--client-type" not in rendered
    assert "client_type" not in rendered

    expected_redirect_uri = (
        f"{expected_scheme}://{config['ENGAGE_HOST']}/auth/callback/"
        f"{config['ENGAGE_OAUTH_PROVIDER_ID']}/"
    )
    expected_dev_redirect_uri = (
        f"http://{config['ENGAGE_HOST']}:{config['ENGAGE_DEV_PORT']}/auth/callback/"
        f"{config['ENGAGE_OAUTH_PROVIDER_ID']}/"
    )
    assert f'redirect_uris = "{expected_redirect_uri} {expected_dev_redirect_uri}"' in rendered
    assert f'client_id="{config["ENGAGE_OAUTH_CLIENT_ID"]}"' in rendered
    assert "client_secret=oauth_secret" in rendered

    # Verify embedded python script in LMS task is syntactically valid python
    import ast
    import re

    lms_python_match = re.search(r"shell -c '([\s\S]+?)'\s*$", rendered)
    assert lms_python_match is not None
    ast.parse(lms_python_match.group(1))


def test_engage_init_task_renders_login_provider(tutor_config):
    import ast
    import re

    import tutorengage.plugin

    _, env, config = tutor_config
    engage_task = tutorengage.plugin.ENGAGE_INIT_PATH.read_text(encoding="utf-8")
    rendered = env.render_str(config, engage_task)

    assert "from engage.identity.models import LoginProvider" in rendered
    assert f'provider_id = uuid.UUID("{config["ENGAGE_OAUTH_PROVIDER_ID"]}")' in rendered
    assert f'oauth_client_id = "{config["ENGAGE_OAUTH_CLIENT_ID"]}"' in rendered
    assert 'client_secret_env="ENGAGE_OAUTH_OPENEDX_SECRET"' in rendered
    assert 'internal_base_url="http://lms:8000"' in rendered
    assert 'provider.internal_base_url = "http://lms:8000"' in rendered
    assert "LoginProvider.objects.filter(id=provider_id).first()" in rendered
    assert 'kind="openedx"' in rendered
    assert "base_url=issuer" in rendered
    assert "client_id=oauth_client_id" in rendered
    assert "LoginProvider.objects.create" in rendered
    assert "update(id=" not in rendered
    assert "provider.id =" not in rendered
    assert ".update(" not in rendered
    assert "login_provider=provider" in rendered
    assert "reg.login_provider = provider" in rendered
    assert "provider: {provider.id}" in rendered

    # Operator intent preservation: do not overwrite enabled on existing records
    assert "reg.enabled = True" not in rendered
    assert "provider.enabled = True" not in rendered
    assert "enabled=True" in rendered

    # Operations integration
    assert "python service/manage.py engage_purge_expired" in rendered
    assert "python service/manage.py engage_doctor" in rendered

    # Verify execution order: migrate -> createcachetable -> engage_purge_expired -> shell -> doctor
    migrate_idx = rendered.index("python service/manage.py migrate --noinput")
    cachetable_idx = rendered.index("python service/manage.py createcachetable")
    purge_idx = rendered.index("python service/manage.py engage_purge_expired")
    shell_idx = rendered.index("python service/manage.py shell -c")
    doctor_idx = rendered.index("python service/manage.py engage_doctor")
    assert migrate_idx < cachetable_idx < purge_idx < shell_idx < doctor_idx

    # Verify embedded python script in engage task is syntactically valid python
    engage_python_match = re.search(r"shell -c '([\s\S]+?)'(?:\s*&&|$)", rendered)
    assert engage_python_match is not None
    ast.parse(engage_python_match.group(1))


def test_dev_jobs_patch_sets_lms_root_url_for_init(tutor_config):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, "dev", "docker-compose.jobs.yml"))
    env_vars = document["services"]["engage-job"]["environment"]
    assert env_vars["ENGAGE_LMS_ROOT_URL"] == f"http://{config['LMS_HOST']}:8000"


def test_local_jobs_patch_leaves_lms_root_url_to_init_default(tutor_config):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.jobs.yml"))
    assert "ENGAGE_LMS_ROOT_URL" not in document["services"]["engage-job"]["environment"]


def test_engage_init_task_reads_lms_root_url_env(tutor_config):
    import ast
    import re

    import tutorengage.plugin

    _, env, config = tutor_config
    engage_task = tutorengage.plugin.ENGAGE_INIT_PATH.read_text(encoding="utf-8")
    rendered = env.render_str(config, engage_task)

    host = config["LMS_HOST"]
    assert "import os" in rendered
    assert f'issuer = os.environ.get("ENGAGE_LMS_ROOT_URL") or "http://{host}"' in rendered

    engage_python_match = re.search(r"shell -c '([\s\S]+?)'(?:\s*&&|$)", rendered)
    assert engage_python_match is not None
    ast.parse(engage_python_match.group(1))


def test_engage_image_is_built_from_source_dir_when_configured(tutor_config, tmp_path):
    from tutor.commands.images import find_images_to_build

    _, _, config = tutor_config
    source = str(tmp_path / "engage")
    config = {**config, "ENGAGE_SOURCE_DIR": source}

    engage_builds = [item for item in find_images_to_build(config, "engage")]

    assert engage_builds == [
        ("engage", source, config["ENGAGE_DOCKER_IMAGE"], (f"--file={source}/service/Dockerfile",))
    ]


def test_engage_image_is_not_buildable_without_source_dir(tutor_config):
    from tutor.commands.images import ImageNotFoundError, find_images_to_build

    _, _, config = tutor_config
    config = {**config, "ENGAGE_SOURCE_DIR": ""}

    with pytest.raises(ImageNotFoundError):
        list(find_images_to_build(config, "engage"))


@pytest.mark.parametrize("enable_https", [True, False])
@pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.yml"), "engage-worker"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
        (("dev", "docker-compose.yml"), "engage"),
        (("dev", "docker-compose.yml"), "engage-worker"),
        (("dev", "docker-compose.jobs.yml"), "engage-job"),
    ],
)
def test_engage_public_base_url_is_the_address_users_reach(
    tutor_config, template, service, enable_https
):
    """ENGAGE_PUBLIC_BASE_URL is the address Deep Linking launches use, so it must be reachable.

    It follows commands.py: the scheme comes from ENABLE_HTTPS, and dev adds ENGAGE_DEV_PORT.
    The init job runs engage_doctor, so the jobs services need it as well as the web service.
    """
    _, env, config = tutor_config
    config = {**config, "ENABLE_HTTPS": enable_https}
    document = yaml.safe_load(env.render_file(config, *template))

    scheme = "https" if enable_https else "http"
    expected = f"{scheme}://{config['ENGAGE_HOST']}"
    if template[0] == "dev":
        expected += f":{config['ENGAGE_DEV_PORT']}"
    assert document["services"][service]["environment"]["ENGAGE_PUBLIC_BASE_URL"] == expected


@pytest.mark.parametrize(
    ("setting", "expected"),
    [(False, "0"), (True, "1")],
)
def test_link_previews_follow_the_setting(tutor_config, setting, expected):
    """ENGAGE_LINK_PREVIEWS is off unless the operator turns it on, and the web service gets it."""
    _, env, config = tutor_config
    config = {**config, "ENGAGE_LINK_PREVIEWS": setting}
    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))

    assert document["services"]["engage"]["environment"]["ENGAGE_LINK_PREVIEWS"] == expected


@pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.yml"), "engage-worker"),
        (("dev", "docker-compose.yml"), "engage"),
        (("dev", "docker-compose.yml"), "engage-worker"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
        (("dev", "docker-compose.jobs.yml"), "engage-job"),
    ],
)
def test_club_and_event_policies_reach_every_engage_service(tutor_config, template, service):
    """Each policy has the service's own default, and an operator's value replaces it."""
    _, env, config = tutor_config
    defaults = {
        "ENGAGE_OFFICER_APPOINTMENTS": "staff",
        "ENGAGE_CLUB_APPLICATIONS": "open",
        "ENGAGE_EVENT_APPROVAL": "none",
    }
    chosen = {
        "ENGAGE_OFFICER_APPOINTMENTS": "primary_contact",
        "ENGAGE_CLUB_APPLICATIONS": "staff_only",
        "ENGAGE_EVENT_APPROVAL": "all",
    }

    def rendered(settings: dict[str, str]) -> dict[str, str]:
        document = yaml.safe_load(env.render_file(settings, *template))
        environment = document["services"][service]["environment"]
        return {name: environment.get(name) for name in defaults}

    assert rendered(config) == defaults
    assert rendered({**config, **chosen}) == chosen


def test_connector_identifiers_are_generated_per_render(tutor_config):
    from tutor import config as tutor_config_module

    def render() -> tuple[str, str, str, str]:
        config = tutor_config_module.load_defaults()
        tutor_config_module.update_with_base(config)
        tutor_config_module.render_full(config)
        return (
            config["ENGAGE_CONNECTOR_ID"],
            config["ENGAGE_CONNECTOR_CLIENT_ID"],
            config["ENGAGE_CONNECTOR_CLIENT_SECRET"],
            config["ENGAGE_CONNECTOR_KIND"],
        )

    first, second = render(), render()
    assert first != second
    assert first[0] != second[0]
    assert first[1] != second[1]
    assert first[2] != second[2]
    assert uuid.UUID(first[0]).version == 4
    assert uuid.UUID(second[0]).version == 4
    assert first[3] == "openedx"


@pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.yml"), "engage-worker"),
        (("dev", "docker-compose.yml"), "engage"),
        (("dev", "docker-compose.yml"), "engage-worker"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
        (("dev", "docker-compose.jobs.yml"), "engage-job"),
    ],
)
def test_engage_compose_patches_render_connector_secret(tutor_config, template, service):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, *template))
    env_vars = document["services"][service]["environment"]
    assert env_vars["ENGAGE_CONNECTOR_OPENEDX_SECRET"] == config["ENGAGE_CONNECTOR_CLIENT_SECRET"]


def test_engage_compose_patches_render_worker_service(tutor_config):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))
    services = document["services"]
    assert "engage-worker" in services
    worker = services["engage-worker"]
    assert worker["image"] == config["ENGAGE_DOCKER_IMAGE"]
    assert worker["restart"] == "unless-stopped"
    assert worker["stop_signal"] == "SIGTERM"
    # Longer than a piece of an import, which works for up to a minute at once.
    assert worker["stop_grace_period"] == "90s"
    assert worker["command"] == [
        "python",
        "service/manage.py",
        "engage_worker",
        "--loop",
        "--interval",
        "30",
    ]
    assert worker["depends_on"]["engage-postgres"]["condition"] == "service_healthy"
    env_vars = worker["environment"]
    assert env_vars["DJANGO_SECRET_KEY"] == config["ENGAGE_SECRET_KEY"]
    assert env_vars["DJANGO_DEBUG"] == "0"
    assert env_vars["ENGAGE_TRUST_PROXY"] == "1"
    assert (
        env_vars["DATABASE_URL"]
        == f"postgresql://{config['ENGAGE_DB_USER']}:{config['ENGAGE_DB_PASSWORD']}@engage-postgres:5432/{config['ENGAGE_DB_NAME']}"
    )


@pytest.mark.parametrize(
    "template", [("local", "docker-compose.yml"), ("dev", "docker-compose.yml")]
)
def test_sync_worker_is_omitted_when_sync_disabled(tutor_config, template):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file({**config, "ENGAGE_SYNC_ENABLED": False}, *template))
    assert "engage-worker" not in document["services"]
    assert "engage" in document["services"]


@pytest.mark.parametrize(
    "template", [("local", "docker-compose.yml"), ("dev", "docker-compose.yml")]
)
def test_sync_worker_interval_is_templated(tutor_config, template):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file({**config, "ENGAGE_WORKER_INTERVAL": 5}, *template))
    assert document["services"]["engage-worker"]["command"][-2:] == ["--interval", "5"]


@pytest.mark.parametrize(
    "template", [("local", "docker-compose.yml"), ("dev", "docker-compose.yml")]
)
def test_worker_healthcheck_reads_the_heartbeat_file(tutor_config, template):
    """The worker has no web server, so it must not inherit the image's :8000/healthz probe.

    Its healthcheck reads the heartbeat file that the loop touches. The threshold is the 30 minute
    claim window plus five minutes, plus one polling interval.
    """
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file({**config, "ENGAGE_WORKER_INTERVAL": 5}, *template))
    healthcheck = document["services"]["engage-worker"]["healthcheck"]
    assert len(healthcheck["test"]) == 4
    assert healthcheck["test"][:3] == ["CMD", "python", "-c"]
    script = healthcheck["test"][3]
    assert "/tmp/engage-worker-heartbeat" in script
    assert "2105" in script
    assert "8000" not in " ".join(healthcheck["test"])
    # Compose interpolates `$`, so the script must not contain one.
    assert "$" not in " ".join(healthcheck["test"])
    assert healthcheck["interval"] == "30s"


@pytest.mark.parametrize(
    "template", [("local", "docker-compose.yml"), ("dev", "docker-compose.yml")]
)
def test_web_service_keeps_the_image_healthcheck(tutor_config, template):
    """Only the worker gets a patched healthcheck. The web service keeps the image's probe."""
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, *template))
    assert "healthcheck" not in document["services"]["engage"]


def test_dev_worker_mirrors_dev_engage_with_source_mounts(tutor_config):
    _, env, config = tutor_config
    source = {**config, "ENGAGE_SOURCE_DIR": "/src/engage"}
    local = yaml.safe_load(env.render_file(source, "local", "docker-compose.yml"))
    dev = yaml.safe_load(env.render_file(source, "dev", "docker-compose.yml"))
    local_worker = local["services"]["engage-worker"]
    dev_worker = dev["services"]["engage-worker"]

    # Compose merges the dev file over the local one, so the command must agree and the dev
    # scalars must be the ones that differ.
    assert dev_worker["command"] == local_worker["command"]
    assert dev_worker["stop_signal"] == "SIGTERM"
    assert local_worker["environment"]["DJANGO_DEBUG"] == "0"
    assert dev_worker["environment"]["DJANGO_DEBUG"] == "1"
    assert dev_worker["environment"]["PYTHONPATH"] == "/app/service/src"
    assert dev_worker["environment"]["ENGAGE_ALLOW_INSECURE_DEV"] == "1"
    assert dev_worker["volumes"] == [
        "../../data/engage-media:/app/media",
        "/src/engage/service:/app/service",
        "/src/engage/frontend:/app/frontend:ro",
    ]
    assert local_worker["volumes"] == ["../../data/engage-media:/app/media"]
    assert dev_worker["depends_on"]["engage-postgres"]["condition"] == "service_healthy"


def test_dev_worker_has_only_the_media_mount_without_source_dir(tutor_config):
    _, env, config = tutor_config
    dev = yaml.safe_load(env.render_file(config, "dev", "docker-compose.yml"))
    assert dev["services"]["engage-worker"]["volumes"] == ["../../data/engage-media:/app/media"]


@pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.yml"), "engage-worker"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
        (("dev", "docker-compose.yml"), "engage"),
        (("dev", "docker-compose.jobs.yml"), "engage-job"),
    ],
)
def test_media_volume_is_mounted_wherever_uploads_are_written_or_purged(
    tutor_config, template, service
):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, *template))
    assert "../../data/engage-media:/app/media" in document["services"][service]["volumes"]


def test_permissions_service_gives_the_app_user_the_media_directory(tutor_config):
    _, env, config = tutor_config
    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))
    assert "../../data/engage-media:/mounts/engage-media:z" in (
        document["services"]["permissions"]["volumes"]
    )
    script = env.render_file(config, "apps", "permissions", "setowners.sh")
    # Must match the UID pinned by service/Dockerfile.
    assert "setowner 999 /mounts/engage-media" in script


def test_init_job_trusts_the_proxy_only_where_one_fronts_engage(tutor_config):
    """Local Engage sits behind Caddy, so its init job trusts X-Forwarded-Proto as the web does.

    The dev stack publishes runserver directly with no proxy, so its init job must not trust it.
    """
    _, env, config = tutor_config
    local_job = yaml.safe_load(env.render_file(config, "local", "docker-compose.jobs.yml"))
    dev_job = yaml.safe_load(env.render_file(config, "dev", "docker-compose.jobs.yml"))
    assert local_job["services"]["engage-job"]["environment"]["ENGAGE_TRUST_PROXY"] == "1"
    assert "ENGAGE_TRUST_PROXY" not in dev_job["services"]["engage-job"]["environment"]


def test_lms_init_task_renders_connector_configuration(tutor_config):
    import ast
    import re

    import tutorengage.plugin
    from tutorengage.commands import TOOL_KEYSET_URL

    _, env, config = tutor_config
    lms_task = tutorengage.plugin.LMS_INIT_PATH.read_text(encoding="utf-8")
    rendered = env.render_str(config, lms_task)

    expected_manage_user = (
        f"./manage.py lms manage_user engage_connector engage-connector@{config['LMS_HOST']} "
        "--staff --unusable-password"
    )
    assert expected_manage_user in rendered

    # Secrets must not be passed as CLI arguments
    assert "--client-secret" not in rendered
    assert "--client-type" not in rendered
    assert "client_type" not in rendered

    # Secrets must be passed via environment variables to the shell command
    assert f'ENGAGE_OAUTH_CLIENT_SECRET="{config["ENGAGE_OAUTH_CLIENT_SECRET"]}"' in rendered
    expected_connector_secret_env = (
        f'ENGAGE_CONNECTOR_CLIENT_SECRET="{config["ENGAGE_CONNECTOR_CLIENT_SECRET"]}"'
    )
    assert expected_connector_secret_env in rendered

    # In-process call_command is used inside python
    dot_app_call = 'call_command(\n        "create_dot_application",\n        "Engage connector"'
    assert dot_app_call in rendered

    # The keyset URL is the internal service and is reset on every init, not only when empty. It
    # comes from the constant that the demo import uses, because a block with another URL is moved
    # to a new passport.
    assert TOOL_KEYSET_URL == "http://engage:8000/lti/jwks/"
    assert f'tool_keyset_url = "{TOOL_KEYSET_URL}"' in rendered
    assert "if passport.lti_1p3_tool_keyset_url != tool_keyset_url:" in rendered
    assert "if not passport.lti_1p3_tool_keyset_url:" not in rendered

    lms_python_match = re.search(r"shell -c '([\s\S]+?)'(?:\s*&&|$)", rendered)
    assert lms_python_match is not None
    ast.parse(lms_python_match.group(1))


def test_engage_init_task_renders_connector_and_key_rotation(tutor_config):
    import ast
    import re

    import tutorengage.plugin

    _, env, config = tutor_config
    engage_task = tutorengage.plugin.ENGAGE_INIT_PATH.read_text(encoding="utf-8")
    rendered = env.render_str(config, engage_task)

    assert "from engage.connectors.models import Connector" in rendered
    assert f'connector_id = uuid.UUID("{config["ENGAGE_CONNECTOR_ID"]}")' in rendered
    assert f'client_id="{config["ENGAGE_CONNECTOR_CLIENT_ID"]}"' in rendered
    assert 'client_secret_env="ENGAGE_CONNECTOR_OPENEDX_SECRET"' in rendered
    assert 'internal_base_url="http://lms:8000"' in rendered
    assert "Connector.objects.create" in rendered
    assert "connector.save()" in rendered

    # Verify update branch preserves existing operator enabled state
    else_block = rendered.split("else:")[1]
    assert "connector.enabled = True" not in else_block

    # Verify execution order: engage_rotate_tool_key runs before engage_doctor
    shell_idx = rendered.index("python service/manage.py shell -c")
    rotate_idx = rendered.index("python service/manage.py engage_rotate_tool_key --if-missing")
    doctor_idx = rendered.index("python service/manage.py engage_doctor")
    assert shell_idx < rotate_idx < doctor_idx

    engage_python_match = re.search(r"shell -c '([\s\S]+?)'(?:\s*&&|$)", rendered)
    assert engage_python_match is not None
    ast.parse(engage_python_match.group(1))


@pytest.mark.parametrize("service", ["engage", "engage-worker"])
def test_trusted_proxy_count_defaults_to_one_for_tutors_caddy_hop(tutor_config, service):
    """Tutor's Caddy is the one proxy in front of Engage in a stock install, so the count is 1."""
    _, env, config = tutor_config

    assert config["ENGAGE_TRUSTED_PROXY_COUNT"] == 1
    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))
    env_vars = document["services"][service]["environment"]

    assert env_vars["ENGAGE_TRUST_PROXY"] == "1"
    assert env_vars["ENGAGE_TRUSTED_PROXY_COUNT"] == "1"


@pytest.mark.parametrize("service", ["engage", "engage-worker"])
def test_trusted_proxy_count_follows_the_setting(tutor_config, service):
    """An operator who sets the count gets it on both the web and the worker service."""
    _, env, config = tutor_config
    config = {**config, "ENGAGE_TRUSTED_PROXY_COUNT": 2}
    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))
    env_vars = document["services"][service]["environment"]

    assert env_vars["ENGAGE_TRUSTED_PROXY_COUNT"] == "2"


def test_brand_settings_default_to_no_override(tutor_config):
    _, _, config = tutor_config

    assert config["ENGAGE_THEME_PRESET"] == ""
    assert config["ENGAGE_BRAND_PRIMARY_COLOR"] == ""
    assert config["ENGAGE_BRAND_LOGO_URL"] == ""
    assert config["ENGAGE_BRAND_NAME"] == "Engage"


@pytest.mark.parametrize(
    "template",
    [("local", "docker-compose.yml"), ("dev", "docker-compose.yml")],
)
def test_brand_settings_reach_the_web_service_environment(tutor_config, template):
    _, env, config = tutor_config
    config = {
        **config,
        "ENGAGE_THEME_PRESET": "moodle",
        "ENGAGE_BRAND_PRIMARY_COLOR": "#2B7ABC",
        "ENGAGE_BRAND_LOGO_URL": "https://cdn.example.edu/logo.svg",
        "ENGAGE_BRAND_NAME": 'Uni "Life" & Co',
    }

    document = yaml.safe_load(env.render_file(config, *template))
    env_vars = document["services"]["engage"]["environment"]

    assert env_vars["ENGAGE_THEME_PRESET"] == "moodle"
    assert env_vars["ENGAGE_BRAND_PRIMARY_COLOR"] == "#2B7ABC"
    assert env_vars["ENGAGE_BRAND_LOGO_URL"] == "https://cdn.example.edu/logo.svg"
    assert env_vars["ENGAGE_BRAND_NAME"] == 'Uni "Life" & Co'


@pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("dev", "docker-compose.yml"), "engage"),
    ],
)
@pytest.mark.parametrize(
    "key",
    [
        "ENGAGE_THEME_PRESET",
        "ENGAGE_BRAND_PRIMARY_COLOR",
        "ENGAGE_BRAND_LOGO_URL",
        "ENGAGE_BRAND_NAME",
    ],
)
def test_brand_values_dollar_signs_are_escaped_for_compose(tutor_config, template, service, key):
    """Compose interpolates `$` in every value, so brand settings get the same escape as EMAIL_*."""
    _, env, config = tutor_config
    config = {**config, key: "a$b"}
    document = yaml.safe_load(env.render_file(config, *template))
    env_vars = document["services"][service]["environment"]

    assert env_vars[key] == "a$$b"


def test_vapid_settings_default_to_push_off(tutor_config):
    _, _, config = tutor_config

    assert config["ENGAGE_VAPID_PUBLIC_KEY"] == ""
    assert config["ENGAGE_VAPID_PRIVATE_KEY"] == ""
    assert config["ENGAGE_VAPID_SUBJECT"].startswith("mailto:")


@pytest.mark.parametrize(
    "template",
    [("local", "docker-compose.yml"), ("dev", "docker-compose.yml")],
)
@pytest.mark.parametrize("service", ["engage", "engage-worker"])
def test_vapid_settings_reach_the_web_and_worker_services(tutor_config, template, service):
    """The web app builds push jobs and the worker sends them, so both need the keys."""
    _, env, config = tutor_config
    config = {
        **config,
        "ENGAGE_VAPID_PUBLIC_KEY": "BPub-_key",
        "ENGAGE_VAPID_PRIVATE_KEY": "priv_-key",
        "ENGAGE_VAPID_SUBJECT": "mailto:ops@example.edu",
    }

    document = yaml.safe_load(env.render_file(config, *template))
    env_vars = document["services"][service]["environment"]

    assert env_vars["ENGAGE_VAPID_PUBLIC_KEY"] == "BPub-_key"
    assert env_vars["ENGAGE_VAPID_PRIVATE_KEY"] == "priv_-key"
    assert env_vars["ENGAGE_VAPID_SUBJECT"] == "mailto:ops@example.edu"


def test_brand_env_is_empty_by_default_and_not_derived_from_indigo(tutor_config):
    _, env, config = tutor_config

    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))
    env_vars = document["services"]["engage"]["environment"]

    assert env_vars["ENGAGE_BRAND_PRIMARY_COLOR"] == ""
    assert env_vars["ENGAGE_BRAND_NAME"] == "Engage"


def test_insecure_local_defaults_to_false(tutor_config):
    _, _, config = tutor_config

    assert config["ENGAGE_INSECURE_LOCAL"] is False


@pytest.mark.parametrize(
    ("insecure_local", "enable_https", "expected"),
    [
        (False, False, "0"),
        (False, True, "0"),
        (True, False, "1"),
        (True, True, "0"),
        ("false", False, "0"),
        ("0", False, "0"),
        ("true", False, "1"),
        ("1", False, "1"),
        ("true", "true", "0"),
    ],
)
@pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
    ],
)
def test_insecure_local_env_var_follows_config_and_https(
    tutor_config, template, service, insecure_local, enable_https, expected
):
    _, env, config = tutor_config
    rendered_config = {
        **config,
        "ENGAGE_INSECURE_LOCAL": insecure_local,
        "ENABLE_HTTPS": enable_https,
    }
    document = yaml.safe_load(env.render_file(rendered_config, *template))
    env_vars = document["services"][service]["environment"]

    assert env_vars["ENGAGE_INSECURE_LOCAL"] == expected


def test_dev_compose_omits_insecure_local_because_debug_is_enabled(tutor_config):
    """The dev overlay runs DJANGO_DEBUG=1 and merges over local/docker-compose.yml."""
    _, env, config = tutor_config
    document = yaml.safe_load(
        env.render_file({**config, "ENGAGE_INSECURE_LOCAL": "true"}, "dev", "docker-compose.yml")
    )
    env_vars = document["services"]["engage"]["environment"]

    assert env_vars["DJANGO_DEBUG"] == "1"
    assert "ENGAGE_INSECURE_LOCAL" not in env_vars


@pytest.mark.parametrize(
    ("enable_https", "expected_scheme"),
    [
        ("false", "http"),
        ("0", "http"),
        ("no", "http"),
        ("true", "https"),
        ("1", "https"),
        ("yes", "https"),
        ("on", "https"),
    ],
)
def test_enable_https_string_values_render_consistent_scheme_across_all_templates(
    tutor_config, enable_https, expected_scheme
):
    """String ENABLE_HTTPS values ('false'/'0' vs '1'/'true') set scheme across all templates."""
    import tutorengage.plugin

    _, env, config = tutor_config
    rendered_config = {**config, "ENABLE_HTTPS": enable_https}

    for template, service in (
        (("local", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
        (("dev", "docker-compose.yml"), "engage"),
        (("dev", "docker-compose.jobs.yml"), "engage-job"),
    ):
        document = yaml.safe_load(env.render_file(rendered_config, *template))
        public_url = document["services"][service]["environment"]["ENGAGE_PUBLIC_BASE_URL"]
        assert public_url.startswith(f"{expected_scheme}://")

    engage_rendered = env.render_str(
        rendered_config, tutorengage.plugin.ENGAGE_INIT_PATH.read_text(encoding="utf-8")
    )
    assert f'"{expected_scheme}://{config["LMS_HOST"]}"' in engage_rendered

    lms_rendered = env.render_str(
        rendered_config, tutorengage.plugin.LMS_INIT_PATH.read_text(encoding="utf-8")
    )
    expected_callback = (
        f"{expected_scheme}://{config['ENGAGE_HOST']}/auth/callback/"
        f"{config['ENGAGE_OAUTH_PROVIDER_ID']}/"
    )
    assert expected_callback in lms_rendered


def test_email_defaults_follow_tutor_smtp_and_contact_settings(tutor_config):
    """Engage's mail settings default to Tutor's SMTP and contact values, so the stack delivers."""
    _, _, config = tutor_config

    assert config["ENGAGE_EMAIL_HOST"] == config["SMTP_HOST"]
    assert str(config["ENGAGE_EMAIL_PORT"]) == str(config["SMTP_PORT"])
    assert config["ENGAGE_EMAIL_HOST_USER"] == config["SMTP_USERNAME"]
    assert config["ENGAGE_EMAIL_HOST_PASSWORD"] == config["SMTP_PASSWORD"]
    assert str(config["ENGAGE_EMAIL_USE_TLS"]) == str(config["SMTP_USE_TLS"])
    assert str(config["ENGAGE_EMAIL_USE_SSL"]) == str(config["SMTP_USE_SSL"])
    assert config["ENGAGE_DEFAULT_FROM_EMAIL"] == config["CONTACT_EMAIL"]


_EMAIL_SERVICES = [
    (("local", "docker-compose.yml"), "engage"),
    (("local", "docker-compose.yml"), "engage-worker"),
    (("dev", "docker-compose.yml"), "engage"),
    (("dev", "docker-compose.yml"), "engage-worker"),
]


@pytest.mark.parametrize(("template", "service"), _EMAIL_SERVICES)
def test_web_and_worker_receive_email_settings(tutor_config, template, service):
    """Outbox emails are sent by the worker, so both services need the SMTP settings."""
    _, env, config = tutor_config
    config = {
        **config,
        "ENGAGE_EMAIL_HOST": "smtp.example.edu",
        "ENGAGE_EMAIL_PORT": 587,
        "ENGAGE_EMAIL_HOST_USER": "mailer@example.edu",
        "ENGAGE_EMAIL_HOST_PASSWORD": "not-a-real-password",
        "ENGAGE_EMAIL_USE_TLS": True,
        "ENGAGE_EMAIL_USE_SSL": False,
        "ENGAGE_DEFAULT_FROM_EMAIL": "noreply@example.edu",
    }
    document = yaml.safe_load(env.render_file(config, *template))
    env_vars = document["services"][service]["environment"]

    assert env_vars["EMAIL_HOST"] == "smtp.example.edu"
    assert env_vars["EMAIL_PORT"] == "587"
    assert env_vars["EMAIL_HOST_USER"] == "mailer@example.edu"
    assert env_vars["EMAIL_HOST_PASSWORD"] == "not-a-real-password"
    assert env_vars["EMAIL_USE_TLS"] == "1"
    assert env_vars["EMAIL_USE_SSL"] == "0"
    assert env_vars["DEFAULT_FROM_EMAIL"] == "noreply@example.edu"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, "1"),
        ("True", "1"),
        ("yes", "1"),
        ("on", "1"),
        (False, "0"),
        ("False", "0"),
        ("false", "0"),
        ("0", "0"),
    ],
)
def test_email_tls_flags_render_as_one_or_zero(tutor_config, value, expected):
    """Settings read these with _env_bool (1/true/yes/on); 1 and 0 are unambiguous."""
    _, env, config = tutor_config
    config = {**config, "ENGAGE_EMAIL_USE_TLS": value, "ENGAGE_EMAIL_USE_SSL": value}
    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))
    env_vars = document["services"]["engage"]["environment"]

    assert env_vars["EMAIL_USE_TLS"] == expected
    assert env_vars["EMAIL_USE_SSL"] == expected


@pytest.mark.parametrize("service", ["engage", "engage-worker"])
def test_email_password_dollar_signs_are_escaped_for_compose(tutor_config, service):
    """Compose interpolates `$`, so a literal `$` in the SMTP password must be written as `$$`."""
    _, env, config = tutor_config
    password = 'pa$s"w\\rd'
    config = {**config, "ENGAGE_EMAIL_HOST_PASSWORD": password}
    document = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))
    env_vars = document["services"][service]["environment"]

    assert env_vars["EMAIL_HOST_PASSWORD"] == 'pa$$s"w\\rd'


@pytest.mark.parametrize(("template", "service"), _EMAIL_SERVICES)
def test_email_host_login_and_sender_dollar_signs_are_escaped_for_compose(
    tutor_config, template, service
):
    """Compose interpolates `$` in every value, so the host, login, and sender get the same escape.

    Each value is written as a JSON string, so `$$` is the Compose spelling of a literal `$`.
    """
    _, env, config = tutor_config
    config = {
        **config,
        "ENGAGE_EMAIL_HOST": "smtp$relay.example.edu",
        "ENGAGE_EMAIL_HOST_USER": "mail$user@example.edu",
        "ENGAGE_DEFAULT_FROM_EMAIL": "no$reply@example.edu",
    }
    document = yaml.safe_load(env.render_file(config, *template))
    env_vars = document["services"][service]["environment"]

    assert env_vars["EMAIL_HOST"] == "smtp$$relay.example.edu"
    assert env_vars["EMAIL_HOST_USER"] == "mail$$user@example.edu"
    assert env_vars["DEFAULT_FROM_EMAIL"] == "no$$reply@example.edu"


@pytest.mark.parametrize(
    ("template", "service"),
    [
        (("local", "docker-compose.yml"), "engage"),
        (("local", "docker-compose.yml"), "engage-worker"),
        (("local", "docker-compose.jobs.yml"), "engage-job"),
    ],
)
def test_retention_and_logging_reach_every_engage_service(tutor_config, template, service):
    """The purge runs in all three, so one left on the default would delete data kept for longer.

    Tutor dev merges these files under its own, so they are rendered only in the local ones.
    """
    _, env, config = tutor_config
    defaults = {
        "ENGAGE_AUDIT_RETENTION_DAYS": "730",
        "ENGAGE_EVENT_ANSWER_RETENTION_DAYS": "90",
        "ENGAGE_SYNC_RETENTION_DAYS": "30",
        "ENGAGE_IMPORT_RETENTION_DAYS": "30",
        "ENGAGE_IMPORT_UNCLAIMED_DAYS": "400",
        "ENGAGE_IMPORT_MAX_ROWS": "20000",
        "ENGAGE_IMPORT_COUNTS_FOR_BADGES": "0",
        "ENGAGE_LOG_LEVEL": "INFO",
        "ENGAGE_LOG_FORMAT": "text",
    }
    chosen = {
        "ENGAGE_AUDIT_RETENTION_DAYS": 3650,
        "ENGAGE_EVENT_ANSWER_RETENTION_DAYS": 14,
        "ENGAGE_SYNC_RETENTION_DAYS": 60,
        "ENGAGE_IMPORT_RETENTION_DAYS": 7,
        "ENGAGE_IMPORT_UNCLAIMED_DAYS": 200,
        "ENGAGE_IMPORT_MAX_ROWS": 5000,
        "ENGAGE_IMPORT_COUNTS_FOR_BADGES": 1,
        "ENGAGE_LOG_LEVEL": "WARNING",
        "ENGAGE_LOG_FORMAT": "json",
    }

    def rendered(settings):
        document = yaml.safe_load(env.render_file(settings, *template))
        environment = document["services"][service]["environment"]
        return {name: environment.get(name) for name in defaults}

    assert rendered(config) == defaults
    assert rendered({**config, **chosen}) == {name: str(value) for name, value in chosen.items()}


@pytest.mark.parametrize(
    ("token", "expected"),
    [("", ""), (None, ""), ('pa$$ "word"', 'pa$$$$ "word"'), (12345, "12345")],
)
def test_metrics_token_reaches_only_the_web_service(tutor_config, token, expected):
    """Only the web service serves /metrics. Compose reads `$$` as a literal `$`."""
    _, env, config = tutor_config
    config = {**config, "ENGAGE_METRICS_TOKEN": token}
    services = yaml.safe_load(env.render_file(config, "local", "docker-compose.yml"))["services"]
    jobs = yaml.safe_load(env.render_file(config, "local", "docker-compose.jobs.yml"))["services"]

    assert services["engage"]["environment"]["ENGAGE_METRICS_TOKEN"] == expected
    assert "ENGAGE_METRICS_TOKEN" not in services["engage-worker"]["environment"]
    assert "ENGAGE_METRICS_TOKEN" not in jobs["engage-job"]["environment"]

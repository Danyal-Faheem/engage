"""Regression checks for Tutor's compose patch insertion points."""

from __future__ import annotations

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

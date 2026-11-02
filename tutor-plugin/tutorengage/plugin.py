"""Tutor plugin definition for Engage campus platform."""

from __future__ import annotations

import importlib.resources
from pathlib import Path
from typing import Literal

from tutor import hooks

from . import __version__
from .commands import engage_command

TEMPLATES = importlib.resources.files("tutorengage") / "templates"
PATCHES = TEMPLATES / "patches"

hooks.Filters.CONFIG_DEFAULTS.add_items(
    [
        ("ENGAGE_VERSION", __version__),
        ("ENGAGE_DOCKER_IMAGE", "ghcr.io/danyal-faheem/engage:{{ ENGAGE_VERSION }}"),
        ("ENGAGE_BASE_IMAGE", "ghcr.io/danyal-faheem/engage:{{ ENGAGE_VERSION }}"),
        ("ENGAGE_POSTGRES_IMAGE", "postgres:16.4-bookworm"),
        ("ENGAGE_HOST", "engage.{{ LMS_HOST }}"),
        ("ENGAGE_DB_NAME", "engage"),
        ("ENGAGE_DB_ADMIN_USER", "engage_admin"),
        ("ENGAGE_DB_USER", "engage_app"),
        ("ENGAGE_SOURCE_DIR", ""),
        ("ENGAGE_DEV_PORT", 8010),
        # Keep "1": Open edX lti_consumer hard-codes deployment_id 1 for passport tools.
        ("ENGAGE_LTI_DEPLOYMENT_ID", "1"),
        ("ENGAGE_CONNECTOR_KIND", "openedx"),
    ]
)

hooks.Filters.CONFIG_UNIQUE.add_items(
    [
        ("ENGAGE_SECRET_KEY", "{{ 64|random_string }}"),
        ("ENGAGE_DB_ADMIN_PASSWORD", "{{ 32|random_string }}"),
        ("ENGAGE_DB_PASSWORD", "{{ 32|random_string }}"),
        ("ENGAGE_LTI_CLIENT_ID", "{{ 32|random_string }}"),
        ("ENGAGE_LTI_PASSPORT_ID", "{{ 4|uuid }}"),
        ("ENGAGE_OAUTH_CLIENT_ID", "{{ 32|random_string }}"),
        ("ENGAGE_OAUTH_CLIENT_SECRET", "{{ 64|random_string }}"),
        ("ENGAGE_OAUTH_PROVIDER_ID", "{{ 4|uuid }}"),
        ("ENGAGE_CONNECTOR_ID", "{{ 4|uuid }}"),
        ("ENGAGE_CONNECTOR_CLIENT_ID", "{{ 32|random_string }}"),
        ("ENGAGE_CONNECTOR_CLIENT_SECRET", "{{ 64|random_string }}"),
    ]
)


@hooks.Filters.APP_PUBLIC_HOSTS.add()
def _engage_public_hosts(hosts: list[str], context_name: Literal["local", "dev"]) -> list[str]:
    """Register public hosts for Engage web service.

    Args:
        hosts: Existing list of host strings.
        context_name: Execution environment name.

    Returns:
        Updated list of hosts including Engage service host.
    """
    hosts.append("{{ ENGAGE_HOST }}" + (":{{ ENGAGE_DEV_PORT }}" if context_name == "dev" else ""))
    return hosts


hooks.Filters.IMAGES_BUILD.add_items(
    [
        (
            "engage",
            ("plugins", "engage", "build", "engage"),
            "{{ ENGAGE_DOCKER_IMAGE }}",
            (),
        )
    ]
)
hooks.Filters.IMAGES_PULL.add_item(("engage", "{{ ENGAGE_DOCKER_IMAGE }}"))
hooks.Filters.IMAGES_PUSH.add_item(("engage", "{{ ENGAGE_DOCKER_IMAGE }}"))

hooks.Filters.ENV_TEMPLATE_ROOTS.add_item(str(TEMPLATES))
hooks.Filters.ENV_TEMPLATE_TARGETS.add_item(("engage/build", "plugins"))

for patch_path in sorted(Path(PATCHES).iterdir()):
    if patch_path.is_file():
        hooks.Filters.ENV_PATCHES.add_item(
            (patch_path.name, patch_path.read_text(encoding="utf-8"))
        )

# Register CLI command
hooks.Filters.CLI_COMMANDS.add_item(engage_command)

# Initialization tasks
LMS_INIT_PATH = TEMPLATES / "engage" / "tasks" / "lms" / "init"
ENGAGE_INIT_PATH = TEMPLATES / "engage" / "tasks" / "engage" / "init"

hooks.Filters.CLI_DO_INIT_TASKS.add_items(
    [
        ("lms", LMS_INIT_PATH.read_text(encoding="utf-8")),
        ("engage", ENGAGE_INIT_PATH.read_text(encoding="utf-8")),
    ]
)

from __future__ import annotations

import importlib.resources
from pathlib import Path
from typing import Literal

from tutor import hooks

from . import __version__

TEMPLATES = importlib.resources.files("tutorengage") / "templates"
PATCHES = TEMPLATES / "patches"

hooks.Filters.CONFIG_DEFAULTS.add_items(
    [
        ("ENGAGE_VERSION", __version__),
        ("ENGAGE_DOCKER_IMAGE", "ghcr.io/edly/engage:{{ ENGAGE_VERSION }}"),
        ("ENGAGE_BASE_IMAGE", "ghcr.io/edly/engage:latest"),
        ("ENGAGE_POSTGRES_IMAGE", "postgres:16.4-bookworm"),
        ("ENGAGE_HOST", "engage.{{ LMS_HOST }}"),
        ("ENGAGE_DB_NAME", "engage"),
        ("ENGAGE_DB_ADMIN_USER", "engage_admin"),
        ("ENGAGE_DB_USER", "engage_app"),
        ("ENGAGE_SOURCE_DIR", ""),
        ("ENGAGE_DEV_PORT", 8010),
    ]
)

hooks.Filters.CONFIG_UNIQUE.add_items(
    [
        ("ENGAGE_SECRET_KEY", "{{ 64|random_string }}"),
        ("ENGAGE_DB_ADMIN_PASSWORD", "{{ 32|random_string }}"),
        ("ENGAGE_DB_PASSWORD", "{{ 32|random_string }}"),
    ]
)


@hooks.Filters.APP_PUBLIC_HOSTS.add()
def _engage_public_hosts(hosts: list[str], context_name: Literal["local", "dev"]) -> list[str]:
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
hooks.Filters.ENV_TEMPLATE_TARGETS.add_items(
    [("engage/build", "plugins"), ("engage/apps", "plugins")]
)

for patch_path in sorted(Path(PATCHES).iterdir()):
    if patch_path.is_file():
        hooks.Filters.ENV_PATCHES.add_item(
            (patch_path.name, patch_path.read_text(encoding="utf-8"))
        )

hooks.Filters.CLI_DO_INIT_TASKS.add_item(
    (
        "engage",
        "python service/scripts/ensure_db_role.py && python service/manage.py migrate --noinput",
    )
)

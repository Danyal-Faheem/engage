"""Tutor plugin definition for Engage campus platform."""

from __future__ import annotations

import base64
import importlib.resources
import os
import secrets
from pathlib import Path
from typing import Literal

from tutor import hooks
from tutor.types import Config

from . import __version__
from .commands import TOOL_KEYSET_URL, engage_command

TEMPLATES = importlib.resources.files("tutorengage") / "templates"
PATCHES = TEMPLATES / "patches"

hooks.Filters.CONFIG_DEFAULTS.add_items(
    [
        ("ENGAGE_VERSION", __version__),
        ("ENGAGE_DOCKER_IMAGE", "ghcr.io/danyal-faheem/engage:{{ ENGAGE_VERSION }}"),
        ("ENGAGE_POSTGRES_IMAGE", "postgres:16.16-bookworm"),
        ("ENGAGE_HOST", "engage.{{ LMS_HOST }}"),
        ("ENGAGE_DB_NAME", "engage"),
        ("ENGAGE_DB_ADMIN_USER", "engage_admin"),
        ("ENGAGE_DB_USER", "engage_app"),
        ("ENGAGE_SOURCE_DIR", ""),
        ("ENGAGE_DEV_PORT", 8010),
        # Keep "1": Open edX lti_consumer hard-codes deployment_id 1 for passport tools.
        ("ENGAGE_LTI_DEPLOYMENT_ID", "1"),
        ("ENGAGE_CONNECTOR_KIND", "openedx"),
        # Set false for an image that predates engage_worker; the worker otherwise crash-loops.
        ("ENGAGE_SYNC_ENABLED", True),
        ("ENGAGE_WORKER_INTERVAL", 30),
        # Campus time zone, an IANA name such as America/New_York. "" leaves Engage on UTC.
        ("ENGAGE_TIME_ZONE", ""),
        # Branding. "" preset derives from the connector kind; else neutral|openedx|moodle|canvas.
        ("ENGAGE_THEME_PRESET", ""),
        # "#RRGGBB"; "" keeps the preset's colour. Open edX operators can set this to their
        # INDIGO_PRIMARY_COLOR, but it is deliberately not defaulted to it (Indigo may be absent).
        ("ENGAGE_BRAND_PRIMARY_COLOR", ""),
        # https:// or same-origin path; "" shows the name as a wordmark.
        ("ENGAGE_BRAND_LOGO_URL", ""),
        ("ENGAGE_BRAND_NAME", "Engage"),
        ("ENGAGE_INSECURE_LOCAL", False),
        # Campus and club .ics feeds that need no sign-in. Off by default: an institution choice.
        ("ENGAGE_PUBLIC_CALENDAR", False),
        # Open Graph tags on public event and club pages. Off by default, like the public calendar.
        ("ENGAGE_LINK_PREVIEWS", False),
        # Who may do what in clubs and events. The service refuses to start on any other value.
        # "staff" or "primary_contact".
        ("ENGAGE_OFFICER_APPOINTMENTS", "staff"),
        # "open" or "staff_only".
        ("ENGAGE_CLUB_APPLICATIONS", "open"),
        # "none", "campus_audience" or "all".
        ("ENGAGE_EVENT_APPROVAL", "none"),
        # X-Forwarded-For entries between the client and Engage, Tutor's Caddy included. 1 is right
        # for the default Caddy edge (ENABLE_WEB_PROXY=true). With ENABLE_WEB_PROXY=false, add one
        # for each proxy in front of Caddy. Rendered only where ENGAGE_TRUST_PROXY is set.
        ("ENGAGE_TRUSTED_PROXY_COUNT", 1),
        # Outbound mail for the outbox worker. Defaults follow Tutor's SMTP settings, so the
        # Tutor smtp service works out of the box. Rendered as EMAIL_* on the engage services.
        ("ENGAGE_EMAIL_HOST", "{{ SMTP_HOST }}"),
        ("ENGAGE_EMAIL_PORT", "{{ SMTP_PORT }}"),
        ("ENGAGE_EMAIL_HOST_USER", "{{ SMTP_USERNAME }}"),
        ("ENGAGE_EMAIL_HOST_PASSWORD", "{{ SMTP_PASSWORD }}"),
        ("ENGAGE_EMAIL_USE_TLS", "{{ SMTP_USE_TLS }}"),
        ("ENGAGE_EMAIL_USE_SSL", "{{ SMTP_USE_SSL }}"),
        ("ENGAGE_DEFAULT_FROM_EMAIL", "{{ CONTACT_EMAIL }}"),
        # Web Push. Empty keys keep push off. Create a pair with
        # `tutor local exec engage python service/manage.py engage_generate_vapid_keys`, then
        # save both with `tutor config save --set`. The private key is a secret, rendered into
        # the compose files like SMTP_PASSWORD.
        ("ENGAGE_VAPID_PUBLIC_KEY", ""),
        ("ENGAGE_VAPID_PRIVATE_KEY", ""),
        ("ENGAGE_VAPID_SUBJECT", "mailto:{{ CONTACT_EMAIL }}"),
        # Days to keep data, 1 or more. A lower value deletes older rows at the next init or purge.
        ("ENGAGE_AUDIT_RETENTION_DAYS", 730),
        ("ENGAGE_EVENT_ANSWER_RETENTION_DAYS", 90),
        ("ENGAGE_SYNC_RETENTION_DAYS", 30),
        ("ENGAGE_IMPORT_RETENTION_DAYS", 30),
        ("ENGAGE_IMPORT_UNCLAIMED_DAYS", 400),
        # The most rows one import file may have, 1 or more.
        ("ENGAGE_IMPORT_MAX_ROWS", 20000),
        # Whether imported attendance, officer seats and memberships earn badges.
        ("ENGAGE_IMPORT_COUNTS_FOR_BADGES", False),
        ("ENGAGE_LOG_LEVEL", "INFO"),
        # "text" or "json".
        ("ENGAGE_LOG_FORMAT", "text"),
        # Bearer token for GET /metrics, a secret like ENGAGE_VAPID_PRIVATE_KEY. "" keeps it off.
        ("ENGAGE_METRICS_TOKEN", ""),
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
        # Encrypts check-in PINs and stored connector secrets. Fernet needs 32 random bytes,
        # which random_string cannot give, hence the fernet_key filter below.
        ("ENGAGE_SECRETS_KEY", "{{ 32|fernet_key }}"),
    ]
)


def _fernet_key(byte_count: int) -> str:
    """Create a random key in the URL-safe base64 form Fernet expects.

    Args:
        byte_count: Number of random bytes to encode. Fernet keys use 32.

    Returns:
        The key as text, with base64 padding.
    """
    return base64.urlsafe_b64encode(secrets.token_bytes(byte_count)).decode("ascii")


hooks.Filters.ENV_TEMPLATE_FILTERS.add_item(("fernet_key", _fernet_key))
hooks.Filters.ENV_TEMPLATE_VARIABLES.add_item(("engage_tool_keyset_url", TOOL_KEYSET_URL))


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


@hooks.Filters.IMAGES_BUILD.add()
def _engage_build_from_source(
    build_images: list[tuple[str, str | tuple[str, ...], str, tuple[str, ...]]],
    config: Config,
) -> list[tuple[str, str | tuple[str, ...], str, tuple[str, ...]]]:
    """Add the engage image to the build list when ENGAGE_SOURCE_DIR is set.

    The image is built from the checkout's own service/Dockerfile, with the checkout as the build
    context. Without a source directory there is nothing to build, so the published image is used.

    Args:
        build_images: Images registered so far.
        config: Tutor configuration.

    Returns:
        The build list, with engage appended when a source directory is configured.
    """
    source_dir = str(config.get("ENGAGE_SOURCE_DIR") or "")
    if source_dir:
        root = os.path.abspath(os.path.expanduser(source_dir))
        # Tutor joins this path onto its env directory. An absolute path replaces that prefix.
        build_images.append(
            ("engage", root, "{{ ENGAGE_DOCKER_IMAGE }}", (f"--file={root}/service/Dockerfile",))
        )
    return build_images


hooks.Filters.IMAGES_PULL.add_item(("engage", "{{ ENGAGE_DOCKER_IMAGE }}"))
hooks.Filters.IMAGES_PUSH.add_item(("engage", "{{ ENGAGE_DOCKER_IMAGE }}"))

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

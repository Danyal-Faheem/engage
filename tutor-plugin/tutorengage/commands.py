"""CLI commands for tutor-contrib-engage plugin."""

from __future__ import annotations

import copy
import importlib.resources
import io
import os
import shlex
import tarfile
import threading
from typing import TYPE_CHECKING, Literal

import click
from tutor import config as tutor_config
from tutor import fmt
from tutor.commands.context import Context
from tutor.commands.dev import DevContext
from tutor.commands.local import LocalContext

if TYPE_CHECKING:
    from tutor.commands.compose import ComposeTaskRunner

# Where Open edX fetches Engage's public keys: the service address, because the LMS container
# cannot reach the public one. Init sets it on the LTI passport and the demo import on the LTI
# block. The two must be equal, or Open edX moves the block to a new passport and client ID, so
# this is a constant and not a Tutor setting.
TOOL_KEYSET_URL = "http://engage:8000/lti/jwks/"


def _as_bool(value: object) -> bool:
    """Coerce a Tutor config or environment value to a boolean.

    Args:
        value: Raw configuration or environment variable value.

    Returns:
        Boolean interpretation of the value.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def template_demo_course_archive(archive_path: str, base_url: str) -> bytes:
    """Unpack demo course archive in memory, replace target base URL, and repack.

    Replaces any hard-coded default Engage URLs in vertical/vertical1.xml
    with the target dynamic base_url. Decouples PAX headers and removes stale
    size headers to avoid archive corruptions.

    Args:
        archive_path: Path to the demo course tar.gz archive.
        base_url: Dynamic base URL for Engage (e.g. 'http://engage.localhost:8010').

    Returns:
        Repacked tar.gz archive as bytes.
    """
    output_buffer = io.BytesIO()
    with tarfile.open(archive_path, mode="r:gz") as src_tar:
        with tarfile.open(fileobj=output_buffer, mode="w:gz") as dst_tar:
            for member in src_tar.getmembers():
                norm_name = member.name.lstrip("./")
                if member.isfile() and (
                    norm_name == "vertical/vertical1.xml" or norm_name.endswith("/vertical1.xml")
                ):
                    file_obj = src_tar.extractfile(member)
                    if file_obj is not None:
                        content = file_obj.read().decode("utf-8")
                        content = content.replace("http://engage.local.openedx.io:8010", base_url)
                        data = content.encode("utf-8")
                        tarinfo = copy.copy(member)
                        tarinfo.size = len(data)
                        if tarinfo.pax_headers:
                            tarinfo.pax_headers = dict(tarinfo.pax_headers)
                            tarinfo.pax_headers.pop("size", None)
                        dst_tar.addfile(tarinfo, io.BytesIO(data))
                        continue
                if member.isfile():
                    file_obj = src_tar.extractfile(member)
                    if file_obj is not None:
                        dst_tar.addfile(member, file_obj)
                else:
                    dst_tar.addfile(member)

    return output_buffer.getvalue()


def _stream_tar_to_docker_compose(
    runner: ComposeTaskRunner,
    tar_data: bytes,
    *args: str,
) -> int:
    """Stream tar binary data via standard input to docker-compose exec.

    Feeds the tar archive bytes through an operating system pipe connected to
    standard input (file descriptor 0) without inlining base64 strings into the
    shell command.

    Args:
        runner: Tutor task runner.
        tar_data: Binary tar archive bytes to stream.
        args: Command arguments to pass to runner.docker_compose.

    Returns:
        Exit code returned by runner.docker_compose.
    """
    try:
        saved_stdin_fd = os.dup(0)
    except (OSError, ValueError):
        return runner.docker_compose(*args)

    r_fd, w_fd = os.pipe()

    def _feeder() -> None:
        try:
            with os.fdopen(w_fd, "wb") as f:
                f.write(tar_data)
        except OSError:
            pass

    feeder_thread = threading.Thread(target=_feeder, daemon=True)
    feeder_thread.start()

    try:
        os.dup2(r_fd, 0)
        os.close(r_fd)
        return runner.docker_compose(*args)
    finally:
        os.dup2(saved_stdin_fd, 0)
        os.close(saved_stdin_fd)
        feeder_thread.join(timeout=2.0)


@click.group(name="engage", help="Commands for the Engage campus platform.")
def engage_command() -> None:
    """Entry point for Engage campus platform CLI commands."""
    pass


@engage_command.command(
    name="import-demo-course",
    help="Import the Engage demo showcase course into Open edX Studio and LMS.",
)
@click.option(
    "-e",
    "--env",
    "environment",
    type=click.Choice(["dev", "local"]),
    default="dev",
    show_default=True,
    help="Target environment (dev or local).",
)
@click.pass_obj
def import_demo_course(context: Context, environment: Literal["dev", "local"]) -> None:
    """Import the Engage demo showcase course into Open edX Studio and LMS.

    Args:
        context: Tutor runtime execution context.
        environment: Target runtime environment (dev or local).

    Raises:
        click.Abort: If Open edX is not running or import execution fails.
    """
    config = tutor_config.load(context.root)
    passport_id = config["ENGAGE_LTI_PASSPORT_ID"]

    target_ctx = DevContext(context.root) if environment == "dev" else LocalContext(context.root)
    runner = target_ctx.job_runner(config)

    if not runner.is_running():
        fmt.echo_error(
            f"The Open edX platform is not running in the '{environment}' environment. "
            f"Please run 'tutor {environment} start -d' or 'tutor {environment} launch' first."
        )
        raise click.Abort()

    enable_https = _as_bool(config.get("ENABLE_HTTPS", False))
    scheme = "https" if enable_https else "http"
    engage_host = str(config.get("ENGAGE_HOST", "engage.localhost"))
    if environment == "dev":
        dev_port = config.get("ENGAGE_DEV_PORT", 8010)
        base_url = f"{scheme}://{engage_host}:{dev_port}"
    else:
        base_url = f"{scheme}://{engage_host}"

    insecure_configured = _as_bool(config.get("ENGAGE_INSECURE_LOCAL", False))
    insecure_env = environment == "dev" and _as_bool(os.environ.get("ENGAGE_INSECURE_LOCAL", ""))
    if not enable_https and not insecure_configured and not insecure_env:
        if environment == "local":
            guidance = (
                "For local HTTP testing, run "
                "'tutor config save --set ENGAGE_INSECURE_LOCAL=true' to silence this warning."
            )
        else:
            guidance = (
                "For local HTTP testing, run "
                "'tutor config save --set ENGAGE_INSECURE_LOCAL=true' or set "
                "ENGAGE_INSECURE_LOCAL=1 to silence this warning."
            )
        fmt.echo_alert(
            f"Modern browsers require HTTPS for cross-origin LTI cookies in production. {guidance}"
        )

    tar_path = importlib.resources.files("tutorengage") / "data" / "engage_demo_course.tar.gz"
    if not os.path.exists(str(tar_path)):
        fmt.echo_error(f"Course archive not found at: {tar_path}")
        raise click.Abort()

    fmt.echo_info("Templating demo course archive for target environment...")
    repacked_tar = template_demo_course_archive(str(tar_path), base_url)

    fmt.echo_info("Extracting and importing demo course into modulestore...")
    safe_passport_id = shlex.quote(passport_id)
    safe_base_url = shlex.quote(base_url)
    safe_keyset_url = shlex.quote(TOOL_KEYSET_URL)

    import_script = f"""
set -e
IMPORT_DIR=$(mktemp -d)
trap 'rm -rf "$IMPORT_DIR"' EXIT
mkdir -p "$IMPORT_DIR/course_dir"
tar -xzf - -C "$IMPORT_DIR/course_dir"
./manage.py cms import "$IMPORT_DIR" course_dir
export ENGAGE_PASSPORT_ID={safe_passport_id}
export ENGAGE_BASE_URL={safe_base_url}
export ENGAGE_KEYSET_URL={safe_keyset_url}
./manage.py cms shell -c '
import os
from datetime import datetime, timezone
from opaque_keys.edx.locator import CourseLocator
from xmodule.modulestore.django import modulestore
from django.contrib.auth import get_user_model

passport_id = os.environ["ENGAGE_PASSPORT_ID"]
base_url = os.environ["ENGAGE_BASE_URL"]
keyset_url = os.environ["ENGAGE_KEYSET_URL"]

store = modulestore()
course_key = CourseLocator(org="Engage", course="ENG101", run="Demo")
course = store.get_course(course_key)
if course is None:
    raise RuntimeError("Course not found in modulestore after cms import")

User = get_user_model()
admin_user = User.objects.filter(is_staff=True).first() or User.objects.first()
if not admin_user:
    raise RuntimeError("No user found in Open edX database")
user_id = admin_user.id

# Imported courses default to a far-future start that locks learners out; open it in the past.
# The LMS reads the published branch, so publish the course root after updating it.
course.start = datetime(2024, 1, 1, tzinfo=timezone.utc)
store.update_item(course, user_id)
store.publish(course.location, user_id)

# Blocks that someone added to the demo course are in no unit after the import. They cannot be
# published.
for block in store.get_items(
    course_key, qualifiers={{"category": "lti_consumer"}}, include_orphans=False
):
    block.lti_1p3_passport_id = passport_id
    block.lti_1p3_launch_url = base_url + "/lti/launch/"
    block.lti_1p3_oidc_url = base_url + "/lti/login/"
    # Deep Linking reads the keyset from the block. A blank one can also clear it on the passport,
    # and then grades fail.
    block.lti_1p3_tool_key_mode = "keyset_url"
    block.lti_1p3_tool_keyset_url = keyset_url
    store.update_item(block, user_id)
    store.publish(block.location, user_id)
'
"""
    res = _stream_tar_to_docker_compose(
        runner,
        repacked_tar,
        "exec",
        "-T",
        "cms",
        "sh",
        "-c",
        import_script.strip(),
    )
    if res != 0:
        fmt.echo_error(f"Course import failed with exit code {res}.")
        raise click.Abort()

    # Missing users are warned about by name. The script exits 3 only when nobody was enrolled;
    # Tutor raises on any non-zero exit, so that case surfaces as its "Command failed" error.
    enroll_script = """
    ./manage.py lms shell -c '
import sys
from django.contrib.auth import get_user_model
from common.djangoapps.student.models import CourseEnrollment
from opaque_keys.edx.locator import CourseLocator

User = get_user_model()
course_key = CourseLocator(org="Engage", course="ENG101", run="Demo")
enrolled = []
for username in ["admin", "student"]:
    try:
        user = User.objects.get(username=username)
    except User.DoesNotExist:
        print(f"WARNING: demo user {username} does not exist, so it was not enrolled.")
        print(f"Create it with: tutor TUTOR_ENV do createuser {username} EMAIL")
        continue
    CourseEnrollment.enroll(user, course_key)
    enrolled.append(username)
    print(f"Enrolled {username}")
if not enrolled:
    sys.exit(3)
'
    """.replace("TUTOR_ENV", environment)
    res = runner.docker_compose("exec", "-T", "lms", "sh", "-c", enroll_script)
    if res != 0:
        fmt.echo_error(f"Course enrollment failed with exit code {res}.")
        raise click.Abort()

    fmt.echo_info("Engage demo course successfully imported and published!")
    fmt.echo_info("Course Key: course-v1:Engage+ENG101+Demo")
    lms_host = str(config.get("LMS_HOST", "local.openedx.io"))
    # Tutor dev serves the LMS over plain HTTP on :8000 regardless of ENABLE_HTTPS.
    lms_root = f"http://{lms_host}:8000" if environment == "dev" else f"{scheme}://{lms_host}"
    courseware_url = f"{lms_root}/courses/course-v1:Engage+ENG101+Demo/courseware/"
    fmt.echo_info(f"Courseware URL: {courseware_url}")

"""CLI commands for tutor-contrib-engage plugin."""

from __future__ import annotations

import base64
import copy
import importlib.resources
import io
import os
import tarfile
from typing import Literal

import click
from tutor import config as tutor_config
from tutor import fmt
from tutor.commands.context import Context
from tutor.commands.dev import DevContext
from tutor.commands.local import LocalContext


def template_demo_course_archive(archive_path: str, base_url: str) -> bytes:
    """Unpack demo course archive in memory, replace target base URL, and repack.

    Replaces any hard-coded default Engage URLs in vertical/vertical1.xml
    with the target dynamic base_url.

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
                    norm_name == "vertical/vertical1.xml"
                    or norm_name.endswith("/vertical1.xml")
                ):
                    file_obj = src_tar.extractfile(member)
                    if file_obj is not None:
                        content = file_obj.read().decode("utf-8")
                        content = content.replace(
                            "http://engage.local.openedx.io:8010", base_url
                        )
                        data = content.encode("utf-8")
                        tarinfo = copy.copy(member)
                        tarinfo.size = len(data)
                        dst_tar.addfile(tarinfo, io.BytesIO(data))
                        continue
                if member.isfile():
                    file_obj = src_tar.extractfile(member)
                    if file_obj is not None:
                        dst_tar.addfile(member, file_obj)
                else:
                    dst_tar.addfile(member)

    return output_buffer.getvalue()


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

    enable_https = bool(config.get("ENABLE_HTTPS", False))
    scheme = "https" if enable_https else "http"
    engage_host = str(config.get("ENGAGE_HOST", "engage.localhost"))
    if environment == "dev":
        dev_port = config.get("ENGAGE_DEV_PORT", 8010)
        base_url = f"{scheme}://{engage_host}:{dev_port}"
    else:
        base_url = f"{scheme}://{engage_host}"

    if not enable_https and not os.environ.get("ENGAGE_INSECURE_LOCAL"):
        fmt.echo_alert(
            "Modern browsers require HTTPS for cross-origin LTI cookies in production. "
            "For local HTTP testing, set ENGAGE_INSECURE_LOCAL=1 to silence this warning."
        )

    tar_path = importlib.resources.files("tutorengage") / "data" / "engage_demo_course.tar.gz"
    if not os.path.exists(str(tar_path)):
        fmt.echo_error(f"Course archive not found at: {tar_path}")
        raise click.Abort()

    fmt.echo_info("Templating demo course archive for target environment...")
    repacked_tar = template_demo_course_archive(str(tar_path), base_url)
    b64_tar = base64.b64encode(repacked_tar).decode("ascii")

    fmt.echo_info("Extracting and importing demo course into modulestore...")
    import_script = f"""
    rm -rf /tmp/engage_course_import && \\
    mkdir -p /tmp/engage_course_import/course_dir && \\
    echo "{b64_tar}" | base64 -d | tar -xzf - -C /tmp/engage_course_import/course_dir && \\
    ./manage.py cms import /tmp/engage_course_import course_dir && \\
    ./manage.py cms shell -c '
from opaque_keys.edx.locator import CourseLocator
from xmodule.modulestore.django import modulestore
from django.contrib.auth import get_user_model

store = modulestore()
course_key = CourseLocator(org="Engage", course="ENG101", run="Demo")
course = store.get_course(course_key)
if course:
    User = get_user_model()
    admin_user = User.objects.filter(is_staff=True).first()
    user_id = admin_user.id if admin_user else 4
    for block in store.get_items(course_key, qualifiers={{"category": "lti_consumer"}}):
        block.lti_1p3_passport_id = "{passport_id}"
        block.lti_1p3_launch_url = "{base_url}/lti/launch/"
        block.lti_1p3_oidc_url = "{base_url}/lti/login/"
        store.update_item(block, user_id)
        store.publish(block.location, user_id)
' && \\
    rm -rf /tmp/engage_course_import
    """

    res = runner.docker_compose("exec", "-T", "cms", "sh", "-c", import_script)
    if res != 0:
        fmt.echo_error(f"Course import failed with exit code {res}.")
        raise click.Abort()

    enroll_script = """
    ./manage.py lms shell -c '
from django.contrib.auth import get_user_model
from common.djangoapps.student.models import CourseEnrollment
from opaque_keys.edx.locator import CourseLocator

User = get_user_model()
course_key = CourseLocator(org="Engage", course="ENG101", run="Demo")
for username in ["admin", "student"]:
    try:
        user = User.objects.get(username=username)
        CourseEnrollment.enroll(user, course_key)
        print(f"Enrolled {username}")
    except User.DoesNotExist:
        pass
'
    """
    res = runner.docker_compose("exec", "-T", "lms", "sh", "-c", enroll_script)
    if res != 0:
        fmt.echo_error(f"Course enrollment failed with exit code {res}.")
        raise click.Abort()

    fmt.echo_info("Engage demo course successfully imported and published!")
    fmt.echo_info("Course Key: course-v1:Engage+ENG101+Demo")
    courseware_url = (
        "http://local.openedx.io:8000/courses/course-v1:Engage+ENG101+Demo/courseware/"
    )
    fmt.echo_info(f"Courseware URL: {courseware_url}")

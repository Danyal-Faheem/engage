"""CLI commands for tutor-contrib-engage plugin."""

from __future__ import annotations

import importlib.resources
import os
import shutil
import subprocess
import tempfile
from typing import Literal

import click
from tutor import config as tutor_config
from tutor import fmt
from tutor.commands.context import Context
from tutor.commands.dev import DevContext
from tutor.commands.local import LocalContext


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
    passport_id = config.get("ENGAGE_LTI_PASSPORT_ID", "2712b873-f4f7-4bfc-b94f-7540364ab13c")

    target_ctx = DevContext(context.root) if environment == "dev" else LocalContext(context.root)
    runner = target_ctx.job_runner(config)

    if not runner.is_running():
        fmt.echo_error(
            f"The Open edX platform is not running in the '{environment}' environment. "
            f"Please run 'tutor {environment} start -d' or 'tutor {environment} launch' first."
        )
        raise click.Abort()

    project_name = runner.project_name
    cms_container = f"{project_name}-cms-1"

    tar_path = importlib.resources.files("tutorengage") / "data" / "engage_demo_course.tar.gz"
    if not os.path.exists(str(tar_path)):
        fmt.echo_error(f"Course archive not found at: {tar_path}")
        raise click.Abort()

    fmt.echo_info("Uploading demo course archive to CMS container...")
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_tar = os.path.join(tmp_dir, "engage_demo_course.tar.gz")
        shutil.copyfile(str(tar_path), tmp_tar)

        copy_cmd = ["docker", "cp", tmp_tar, f"{cms_container}:/tmp/engage_demo_course.tar.gz"]
        proc = subprocess.run(copy_cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            fmt.echo_error(f"Failed to copy archive to CMS: {proc.stderr}")
            raise click.Abort()

    fmt.echo_info("Extracting and importing demo course into modulestore...")
    import_script = f"""
    rm -rf /tmp/engage_course_import && \
    mkdir -p /tmp/engage_course_import/course_dir && \
    tar -xzf /tmp/engage_demo_course.tar.gz -C /tmp/engage_course_import/course_dir && \
    ./manage.py cms import /tmp/engage_course_import course_dir && \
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
        store.update_item(block, user_id)
        store.publish(block.location, user_id)
' && \
    rm -rf /tmp/engage_course_import /tmp/engage_demo_course.tar.gz
    """

    exec_cmd = ["docker", "exec", cms_container, "bash", "-c", import_script]
    proc = subprocess.run(exec_cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        fmt.echo_error(f"Course import failed: {proc.stderr}\n{proc.stdout}")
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
    lms_container = f"{project_name}-lms-1"
    subprocess.run(
        ["docker", "exec", lms_container, "bash", "-c", enroll_script],
        capture_output=True,
    )

    fmt.echo_info("Engage demo course successfully imported and published!")
    fmt.echo_info("Course Key: course-v1:Engage+ENG101+Demo")
    fmt.echo_info(
        "Courseware URL: http://local.openedx.io:8000/courses/course-v1:Engage+ENG101+Demo/courseware/"
    )

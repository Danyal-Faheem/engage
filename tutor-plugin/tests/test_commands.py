"""Regression and integration checks for Engage Tutor plugin commands and init tasks."""

from __future__ import annotations

import importlib
import importlib.resources
import io
import tarfile
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner
from tutor.exceptions import TutorError

from tutorengage.commands import TOOL_KEYSET_URL, engage_command, template_demo_course_archive


def test_engage_command_structure():
    assert engage_command.name == "engage"
    assert "import-demo-course" in engage_command.commands
    cmd = engage_command.commands["import-demo-course"]
    param_names = [p.name for p in cmd.params]
    assert "environment" in param_names


def test_demo_archive_declares_course_key_used_by_import():
    # commands.py looks up CourseLocator(org="Engage", course="ENG101", run="Demo").
    archive = importlib.resources.files("tutorengage") / "data" / "engage_demo_course.tar.gz"
    with tarfile.open(str(archive)) as tar:
        course_xml = tar.extractfile("./course.xml")
        assert course_xml is not None
        assert b'org="Engage" course="ENG101"' in course_xml.read()


def test_template_demo_course_archive():
    archive_path = importlib.resources.files("tutorengage") / "data" / "engage_demo_course.tar.gz"
    custom_url = "https://campus.engage.edu"

    repacked_bytes = template_demo_course_archive(str(archive_path), custom_url)
    assert isinstance(repacked_bytes, bytes)

    with tarfile.open(fileobj=io.BytesIO(repacked_bytes), mode="r:gz") as tar:
        vertical_members = [
            m for m in tar.getmembers() if m.name.endswith("vertical/vertical1.xml")
        ]
        assert len(vertical_members) == 1
        member = vertical_members[0]
        assert "size" not in (member.pax_headers or {})
        xml_file = tar.extractfile(member)
        assert xml_file is not None
        xml_content = xml_file.read().decode("utf-8")
        assert custom_url in xml_content
        assert "http://engage.local.openedx.io:8010" not in xml_content


def test_template_demo_course_archive_pax_header_cleanup(tmp_path):
    test_tar = tmp_path / "test_course.tar.gz"
    content = b'<vertical url_name="v1">http://engage.local.openedx.io:8010</vertical>'
    with tarfile.open(test_tar, mode="w:gz") as tar:
        ti = tarfile.TarInfo("vertical/vertical1.xml")
        ti.size = len(content)
        ti.pax_headers = {"size": str(len(content)), "custom_header": "preserve_me"}
        tar.addfile(ti, io.BytesIO(content))

    repacked = template_demo_course_archive(str(test_tar), "https://new.engage.edu")
    with tarfile.open(fileobj=io.BytesIO(repacked), mode="r:gz") as tar:
        member = tar.getmember("vertical/vertical1.xml")
        assert member.size == len(b'<vertical url_name="v1">https://new.engage.edu</vertical>')
        assert "size" not in (member.pax_headers or {})
        assert member.pax_headers.get("custom_header") == "preserve_me"
        extracted = tar.extractfile(member)
        assert extracted is not None
        assert extracted.read() == b'<vertical url_name="v1">https://new.engage.edu</vertical>'


def test_import_demo_course_success(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0

    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code == 0
    assert (
        "Courseware URL: http://local.openedx.io:8000/courses/course-v1:Engage+ENG101+Demo/courseware/"
        in result.output
    )
    assert mock_runner.docker_compose.call_count == 2
    cms_call = mock_runner.docker_compose.call_args_list[0]
    assert cms_call.args[2] == "cms"
    lms_call = mock_runner.docker_compose.call_args_list[1]
    assert lms_call.args[2] == "lms"


def test_import_demo_course_cms_failure_aborts(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 1

    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code != 0
    assert "Course import failed" in result.output


def test_import_demo_course_lms_failure_aborts(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.side_effect = [0, 1]

    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code != 0
    assert "Course enrollment failed" in result.output
    assert mock_runner.docker_compose.call_count == 2


def test_import_demo_course_runner_not_running_aborts(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = False

    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code != 0
    assert "The Open edX platform is not running" in result.output
    mock_runner.docker_compose.assert_not_called()


def test_import_demo_course_missing_archive_aborts(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True

    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )
    monkeypatch.setattr("os.path.exists", lambda path: False)

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code != 0
    assert "Course archive not found" in result.output
    mock_runner.docker_compose.assert_not_called()


def test_import_demo_course_warns_insecure_http(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0

    monkeypatch.delenv("ENGAGE_INSECURE_LOCAL", raising=False)
    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": False,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code == 0
    assert "Modern browsers require HTTPS" in result.output
    assert "ENGAGE_INSECURE_LOCAL=true" in result.output
    assert "ENGAGE_INSECURE_LOCAL=1" in result.output
    assert (
        "Courseware URL: http://local.openedx.io:8000/courses/course-v1:Engage+ENG101+Demo/courseware/"
        in result.output
    )


@pytest.mark.parametrize(
    ("config_flag", "env_flag"),
    [
        (True, None),
        ("true", None),
        (False, "1"),
        ("false", "true"),
    ],
)
def test_import_demo_course_suppresses_http_alert_when_insecure_local_configured(
    monkeypatch, config_flag, env_flag
):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0

    if env_flag is None:
        monkeypatch.delenv("ENGAGE_INSECURE_LOCAL", raising=False)
    else:
        monkeypatch.setenv("ENGAGE_INSECURE_LOCAL", env_flag)
    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": False,
            "ENGAGE_INSECURE_LOCAL": config_flag,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code == 0
    assert "Modern browsers require HTTPS" not in result.output


@pytest.mark.parametrize(
    ("config_flag", "env_flag"),
    [
        ("0", None),
        ("false", None),
        ("0", "0"),
        ("false", "false"),
    ],
)
def test_import_demo_course_falsy_string_flags_do_not_suppress_http_alert(
    monkeypatch, config_flag, env_flag
):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0

    if env_flag is None:
        monkeypatch.delenv("ENGAGE_INSECURE_LOCAL", raising=False)
    else:
        monkeypatch.setenv("ENGAGE_INSECURE_LOCAL", env_flag)
    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": False,
            "ENGAGE_INSECURE_LOCAL": config_flag,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code == 0
    assert "Modern browsers require HTTPS" in result.output


def test_import_demo_course_local_ignores_host_env_and_requires_tutor_config(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0

    monkeypatch.setenv("ENGAGE_INSECURE_LOCAL", "1")
    monkeypatch.setattr(
        "tutorengage.commands.LocalContext.job_runner",
        lambda self, config: mock_runner,
    )

    # Host env ENGAGE_INSECURE_LOCAL=1 does not reach local containers, so alert still fires.
    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENABLE_HTTPS": False,
            "ENGAGE_INSECURE_LOCAL": False,
        },
    )
    warn_result = CliRunner().invoke(
        engage_command,
        ["import-demo-course", "--env", "local"],
        obj=Context("/tmp"),
    )
    assert warn_result.exit_code == 0
    assert "Modern browsers require HTTPS" in warn_result.output
    assert "tutor config save --set ENGAGE_INSECURE_LOCAL=true" in warn_result.output
    assert "ENGAGE_INSECURE_LOCAL=1" not in warn_result.output

    # Only Tutor config suppresses the alert for --env local.
    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENABLE_HTTPS": False,
            "ENGAGE_INSECURE_LOCAL": True,
        },
    )
    ok_result = CliRunner().invoke(
        engage_command,
        ["import-demo-course", "--env", "local"],
        obj=Context("/tmp"),
    )
    assert ok_result.exit_code == 0
    assert "Modern browsers require HTTPS" not in ok_result.output


def test_import_demo_course_dev_courseware_url_and_lti_urls_use_ports(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0

    # Real dev config: LMS_HOST has no port; Tutor dev serves the LMS on :8000 over http.
    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.local.openedx.io",
            "LMS_HOST": "local.openedx.io",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": False,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code == 0
    assert (
        "Courseware URL: http://local.openedx.io:8000/courses/course-v1:Engage+ENG101+Demo/courseware/"
        in result.output
    )
    # LTI launch/OIDC URLs are built from the Engage dev URL, which carries the dev port.
    cms_script = mock_runner.docker_compose.call_args_list[0].args[-1]
    assert "ENGAGE_BASE_URL=http://engage.local.openedx.io:8010" in cms_script


def test_import_demo_course_opens_past_start_date_and_publishes_course_root(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0

    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    assert result.exit_code == 0
    cms_script = mock_runner.docker_compose.call_args_list[0].args[-1]
    start = cms_script.index("course.start = datetime(2024, 1, 1, tzinfo=timezone.utc)")
    update = cms_script.index("store.update_item(course, user_id)")
    publish = cms_script.index("store.publish(course.location, user_id)")
    # The start date must be set and saved before the course root is published.
    assert start < update < publish


def test_import_demo_course_sets_the_tool_keyset_before_saving_the_block(monkeypatch):
    import os
    import subprocess
    import sys
    import types

    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0
    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.LocalContext.job_runner",
        lambda self, config: mock_runner,
    )
    result = CliRunner().invoke(
        engage_command,
        ["import-demo-course", "--env", "local"],
        obj=Context("/tmp"),
    )
    assert result.exit_code == 0
    cms_script = mock_runner.docker_compose.call_args_list[0].args[-1]
    subprocess.run(["sh", "-n", "-c", cms_script], check=True)

    # Run the Python that the CMS shell gets, with the environment the script exports.
    saved: list[tuple[str, dict[str, object]]] = []
    block = types.SimpleNamespace(location="lti-block")
    # An import over an edited demo course leaves the added blocks behind, in no unit.
    orphan = types.SimpleNamespace(location="added-block")
    course = types.SimpleNamespace(location="course-root")

    class Store:
        def get_course(self, key: object) -> object:
            return course

        def get_items(
            self, key: object, qualifiers: dict[str, str], include_orphans: bool = True
        ) -> list[object]:
            assert qualifiers == {"category": "lti_consumer"}
            return [orphan, block] if include_orphans else [block]

        def update_item(self, item: types.SimpleNamespace, user_id: int) -> None:
            saved.append((item.location, dict(vars(item))))

        def publish(self, location: str, user_id: int) -> None:
            if location == orphan.location:
                raise LookupError("ItemNotFoundError: its unit is not in the course")
            saved.append((f"publish {location}", {}))

    user_model = MagicMock()
    stubs = {
        "opaque_keys.edx.locator": types.SimpleNamespace(CourseLocator=MagicMock()),
        "xmodule.modulestore.django": types.SimpleNamespace(modulestore=Store),
        "django.contrib.auth": types.SimpleNamespace(get_user_model=lambda: user_model),
    }
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)
    for line in cms_script.splitlines():
        if line.startswith("export "):
            name, _, value = line.removeprefix("export ").partition("=")
            monkeypatch.setitem(os.environ, name, value)
    code = cms_script.split("cms shell -c '", 1)[1].rsplit("'", 1)[0]
    exec(compile(code, "<cms shell>", "exec"), {"__name__": "__main__"})

    assert [step for step, _ in saved][-2:] == ["lti-block", "publish lti-block"]
    fields = saved[-2][1]
    # The names and the mode value are those of the lti_consumer block in Open edX.
    assert fields["lti_1p3_tool_key_mode"] == "keyset_url"
    assert fields["lti_1p3_tool_keyset_url"] == TOOL_KEYSET_URL
    assert fields["lti_1p3_passport_id"] == "test-passport-id"
    assert fields["lti_1p3_launch_url"] == "https://engage.example.com/lti/launch/"


def test_import_demo_course_dynamic_lms_host(monkeypatch):
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.return_value = 0

    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "LMS_HOST": "courses.institution.edu",
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.LocalContext.job_runner",
        lambda self, config: mock_runner,
    )

    runner = CliRunner()
    result = runner.invoke(
        engage_command,
        ["import-demo-course", "--env", "local"],
        obj=Context("/tmp"),
    )
    assert result.exit_code == 0
    assert (
        "Courseware URL: https://courses.institution.edu/courses/course-v1:Engage+ENG101+Demo/courseware/"
        in result.output
    )


def test_engage_plugin_registers_cli_and_init_tasks():
    pytest.importorskip("tutor")
    from tutor import hooks

    with hooks.Contexts.PLUGINS.enter():
        with hooks.Contexts.app("engage").enter():
            importlib.import_module("tutorengage.plugin")
            hooks.Filters.PLUGINS_LOADED.add_item("engage")

    cli_cmds = [cmd.name for cmd in hooks.Filters.CLI_COMMANDS.iterate()]
    assert "engage" in cli_cmds

    init_tasks = list(hooks.Filters.CLI_DO_INIT_TASKS.iterate())
    services = [s for s, _ in init_tasks]
    assert "lms" in services
    assert "engage" in services


@pytest.fixture
def rendered_tutor_config(monkeypatch):
    """Provide a fully rendered Tutor config and stub out loading it from disk."""
    from tutor import config as tutor_config_module
    from tutor import hooks

    with hooks.Contexts.PLUGINS.enter():
        with hooks.Contexts.app("engage").enter():
            importlib.import_module("tutorengage.plugin")
            hooks.Filters.PLUGINS_LOADED.add_item("engage")

    config = tutor_config_module.load_defaults()
    tutor_config_module.update_with_base(config)
    tutor_config_module.update_with_defaults(config)
    tutor_config_module.render_full(config)
    monkeypatch.setattr("tutor.commands.images.tutor_config.load", lambda root: config)
    return config


def test_images_build_engage_passes_source_checkout_to_docker(
    monkeypatch, tmp_path, rendered_tutor_config
):
    from tutor import images as tutor_images
    from tutor.commands.context import Context
    from tutor.commands.images import images_command

    docker_builds: list[tuple[str, str, tuple[str, ...]]] = []
    monkeypatch.setattr(
        tutor_images,
        "build",
        lambda path, tag, *args: docker_builds.append((path, tag, args)),
    )
    source = str(tmp_path / "engage")
    rendered_tutor_config["ENGAGE_SOURCE_DIR"] = source
    tag = rendered_tutor_config["ENGAGE_DOCKER_IMAGE"]

    result = CliRunner().invoke(images_command, ["build", "engage"], obj=Context("/tmp"))

    assert result.exit_code == 0, result.output
    # The absolute source path must survive pathjoin, and the build must use the service Dockerfile.
    assert len(docker_builds) == 1
    path, built_tag, args = docker_builds[0]
    assert path == source
    assert built_tag == tag
    assert f"--file={source}/service/Dockerfile" in args


def test_images_build_engage_without_source_dir_fails_clearly(monkeypatch, rendered_tutor_config):
    from tutor import images as tutor_images
    from tutor.commands.context import Context
    from tutor.commands.images import images_command

    monkeypatch.setattr(tutor_images, "build", lambda *args: pytest.fail("docker must not run"))
    rendered_tutor_config["ENGAGE_SOURCE_DIR"] = ""

    result = CliRunner().invoke(images_command, ["build", "engage"], obj=Context("/tmp"))

    assert result.exit_code != 0
    assert "Image 'engage' could not be found" in str(result.exception)


def _run_demo_import(monkeypatch, lms_exit: int | Exception):
    """Run import-demo-course; the fake runner's LMS enrolment call returns or raises lms_exit."""
    from tutor.commands.context import Context

    mock_runner = MagicMock()
    mock_runner.is_running.return_value = True
    mock_runner.docker_compose.side_effect = [0, lms_exit]
    monkeypatch.setattr(
        "tutorengage.commands.tutor_config.load",
        lambda root: {
            "ENGAGE_LTI_PASSPORT_ID": "test-passport-id",
            "ENGAGE_HOST": "engage.example.com",
            "ENGAGE_DEV_PORT": 8010,
            "ENABLE_HTTPS": True,
        },
    )
    monkeypatch.setattr(
        "tutorengage.commands.DevContext.job_runner",
        lambda self, config: mock_runner,
    )
    result = CliRunner().invoke(
        engage_command,
        ["import-demo-course", "--env", "dev"],
        obj=Context("/tmp"),
    )
    lms_shell_call = mock_runner.docker_compose.call_args_list[1]
    script = lms_shell_call.args[5]
    return result, script


def _exec_lms_enrol_script(monkeypatch, script: str, existing_users: set[str]):
    """Run the LMS enrolment Python against stub Open edX modules.

    Returns:
        A tuple of (users enrolled, exit code or None when the script finished, stdout).
    """
    import sys
    import types

    enrolled: list[str] = []

    class MissingUserError(Exception):
        pass

    class Users:
        def get(self, username: str) -> str:
            if username not in existing_users:
                raise MissingUserError
            return username

    class User:
        objects = Users()
        DoesNotExist = MissingUserError

    class CourseEnrollment:
        @staticmethod
        def enroll(user: str, course_key: object) -> None:
            enrolled.append(user)

    class CourseLocator:
        def __init__(self, **parts: str) -> None:
            self.parts = parts

    stubs = {
        "django.contrib.auth": types.SimpleNamespace(get_user_model=lambda: User),
        "common.djangoapps.student.models": types.SimpleNamespace(
            CourseEnrollment=CourseEnrollment
        ),
        "opaque_keys.edx.locator": types.SimpleNamespace(CourseLocator=CourseLocator),
    }
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)

    code = script.split("-c '", 1)[1].rsplit("'", 1)[0]
    exit_code: int | None = None
    try:
        exec(compile(code, "<lms shell>", "exec"), {"__name__": "__main__"})
    except SystemExit as exc:
        exit_code = int(exc.code) if isinstance(exc.code, int) else None
    return enrolled, exit_code


def test_demo_enrolment_warns_about_missing_users_and_enrols_the_rest(monkeypatch, capsys):
    _, script = _run_demo_import(monkeypatch, lms_exit=0)

    enrolled, exit_code = _exec_lms_enrol_script(monkeypatch, script, existing_users={"admin"})

    out = capsys.readouterr().out
    assert enrolled == ["admin"]
    assert exit_code is None
    assert "WARNING: demo user student does not exist" in out
    assert "Create it with: tutor dev do createuser student EMAIL" in out
    assert "WARNING: demo user admin" not in out


def test_demo_enrolment_exits_3_and_names_users_when_none_exist(monkeypatch, capsys):
    # Tutor raises TutorError on any non-zero exit, so script exit 3 reaches the command this way.
    tutor_error = TutorError("Command failed with status 3: docker compose exec -T lms sh -c")
    result, script = _run_demo_import(monkeypatch, lms_exit=tutor_error)

    enrolled, exit_code = _exec_lms_enrol_script(monkeypatch, script, existing_users=set())

    assert result.exit_code != 0
    assert "successfully imported" not in result.output
    assert "Command failed with status 3" in str(result.exception)
    assert enrolled == []
    assert exit_code == 3
    out = capsys.readouterr().out
    assert "WARNING: demo user admin does not exist" in out
    assert "WARNING: demo user student does not exist" in out


def test_demo_enrolment_is_quiet_when_all_demo_users_exist(monkeypatch, capsys):
    _, script = _run_demo_import(monkeypatch, lms_exit=0)

    enrolled, exit_code = _exec_lms_enrol_script(
        monkeypatch, script, existing_users={"admin", "student"}
    )

    assert enrolled == ["admin", "student"]
    assert exit_code is None
    assert "WARNING" not in capsys.readouterr().out

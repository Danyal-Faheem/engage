"""Regression and integration checks for Engage Tutor plugin commands and init tasks."""

from __future__ import annotations

import importlib
import importlib.resources
import io
import tarfile
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from tutorengage.commands import engage_command, template_demo_course_archive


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
        xml_file = tar.extractfile(vertical_members[0])
        assert xml_file is not None
        xml_content = xml_file.read().decode("utf-8")
        assert custom_url in xml_content
        assert "http://engage.local.openedx.io:8010" not in xml_content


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

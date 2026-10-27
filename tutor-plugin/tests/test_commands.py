"""Regression and integration checks for Engage Tutor plugin commands and init tasks."""

from __future__ import annotations

import importlib
import importlib.resources
import tarfile

import pytest

from tutorengage.commands import engage_command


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

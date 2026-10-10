"""Regression and integration checks for Engage Tutor plugin commands and init tasks."""

from __future__ import annotations

import importlib

import pytest

from tutorengage.commands import engage_command


def test_engage_command_structure():
    assert engage_command.name == "engage"
    assert "import-demo-course" in engage_command.commands
    cmd = engage_command.commands["import-demo-course"]
    param_names = [p.name for p in cmd.params]
    assert "environment" in param_names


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

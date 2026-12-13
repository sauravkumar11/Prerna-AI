# -*- coding: utf-8 -*-
"""Regression tests for command injection through VS Code path arguments.

`path` comes from speech / an LLM plan. It used to reach
subprocess.Popen(["code", path], shell=True), so "x&calc" ran `calc`."""

import pytest

from utils import safe_launch
import tools.coding_tool as coding_tool
import tools.vscode_tool as vscode_tool
from agent.registry import get_tool


def _record_popen(monkeypatch):
    calls = []
    monkeypatch.setattr(safe_launch.subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    return calls


@pytest.mark.parametrize("payload", ["x&calc", "x|calc", "a<b", "a>b", "a^b", "%PATH%", 'a"b', "a\nb"])
def test_cmd_wrapper_rejects_metacharacters(monkeypatch, payload):
    monkeypatch.setattr(safe_launch, "find_vscode", lambda: r"C:\\VSCode\\bin\\code.cmd")
    calls = _record_popen(monkeypatch)

    ok, _ = safe_launch.launch_vscode(payload)

    assert ok is False
    assert calls == []  # nothing was started


def test_real_exe_is_launched_directly_without_shell(monkeypatch):
    monkeypatch.setattr(safe_launch, "find_vscode", lambda: r"C:\\VSCode\\Code.exe")
    calls = _record_popen(monkeypatch)

    ok, _ = safe_launch.launch_vscode(r"C:\\Projects\\R&D")  # '&' is harmless without cmd.exe

    assert ok is True
    (args, kwargs), = calls
    assert args[0] == [r"C:\\VSCode\\Code.exe", r"C:\\Projects\\R&D"]
    assert not kwargs.get("shell")


def test_normal_path_through_cmd_wrapper_has_no_shell(monkeypatch):
    monkeypatch.setattr(safe_launch, "find_vscode", lambda: r"C:\\VSCode\\bin\\code.cmd")
    calls = _record_popen(monkeypatch)

    ok, _ = safe_launch.launch_vscode(r"C:\\Users\\me\\My Project")

    assert ok is True
    (args, kwargs), = calls
    assert not kwargs.get("shell")


def test_missing_vscode_and_empty_path_fail_cleanly(monkeypatch):
    calls = _record_popen(monkeypatch)
    monkeypatch.setattr(safe_launch, "find_vscode", lambda: None)
    assert safe_launch.launch_vscode("C:\\proj")[0] is False
    monkeypatch.setattr(safe_launch, "find_vscode", lambda: "Code.exe")
    assert safe_launch.launch_vscode("   ")[0] is False
    assert calls == []


def test_tool_actions_use_the_safe_launcher(monkeypatch):
    monkeypatch.setattr(safe_launch, "find_vscode", lambda: r"C:\\VSCode\\bin\\code.cmd")
    calls = _record_popen(monkeypatch)

    assert vscode_tool.open_path("x&calc").success is False
    assert coding_tool.open_project("x|calc").success is False
    assert calls == []


def test_git_push_requires_confirmation():
    assert get_tool("coding").actions["git_push"].dangerous is True
    # sanity: a read-only git action stays unconfirmed
    assert get_tool("coding").actions["git_status"].dangerous is False

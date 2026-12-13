# -*- coding: utf-8 -*-
"""Regression tests for command injection in tools.browser_tool.open_specific_browser.

`browser` comes from user text / an LLM plan. The fallback used to do
subprocess.Popen(browser, shell=True), so "chrome & calc" ran two commands."""

import tools.browser_tool as browser_tool


def _record(monkeypatch):
    popen_calls, web_calls = [], []

    def fake_popen(*args, **kwargs):
        popen_calls.append((args, kwargs))

    monkeypatch.setattr(browser_tool.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(browser_tool.webbrowser, "open", lambda url: web_calls.append(url))
    return popen_calls, web_calls


def test_shell_metacharacters_never_reach_a_shell(monkeypatch):
    popen_calls, web_calls = _record(monkeypatch)
    for payload in ["chrome & calc", "firefox; rm -rf /", "x | whoami", "$(calc)", "a && b", "evil.exe"]:
        result = browser_tool.open_specific_browser(payload)
        assert result.success is True  # falls back to the default browser

    assert popen_calls == []  # nothing was executed
    assert len(web_calls) == 6  # default browser used instead


def test_known_browser_fallback_uses_argument_list_without_shell(monkeypatch):
    popen_calls, web_calls = _record(monkeypatch)
    result = browser_tool.open_specific_browser("Firefox")

    assert result.success is True
    assert web_calls == []
    (args, kwargs), = popen_calls
    assert args[0] == ["cmd", "/c", "start", "", "firefox"]  # list, not a string
    assert not kwargs.get("shell")


def test_launch_name_comes_from_allowlist_not_request(monkeypatch):
    popen_calls, _ = _record(monkeypatch)
    browser_tool.open_specific_browser("edge")  # may use the configured exe path first
    for (args, kwargs) in popen_calls:
        assert not kwargs.get("shell")

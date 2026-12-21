"""Tests for v1.5 Plugin Architecture (`agent.plugins`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import tools  # noqa: F401 - ensures built-in tools are registered for collision tests
from agent import executor, intent_gate
from agent.capabilities import get_capability_registry, reset_capability_registry
from agent.events import Event, EventType
from agent.plugins import PluginManager, get_plugin_manager, reset_plugin_manager
from agent.registry import ToolResult, get_tool
from app.api import chat as chat_api
from app.api import health as health_api


@pytest.fixture(autouse=True)
def _clean_plugins(tmp_path):
    reset_plugin_manager(tmp_path)
    reset_capability_registry()
    yield
    reset_plugin_manager(tmp_path)
    reset_capability_registry()


def _create_plugin(root: Path, folder: str, manifest: dict, code: str | None = None) -> Path:
    pdir = root / folder
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    if code is not None:
        (pdir / manifest.get("entry", "plugin.py")).write_text(code, encoding="utf-8")
    return pdir


class TestPluginLifecycle:
    def test_load_execute_event_bus_and_unload(self, tmp_path):
        plugin_code = """
from agent.registry import ToolResult

events_seen = []
unregistered = []

def _on_cmd(event):
    events_seen.append(event.payload.get("message"))

def _hello(name="world"):
    return ToolResult(True, f"Hello {name}!")

def register(ctx):
    ctx.register_action(
        "hello",
        _hello,
        description="Say hello from plugin.",
        required_args=[],
        tags=["greeting"],
        platforms=("all",),
    )
    ctx.subscribe("user_command", _on_cmd)
    ctx.logger.info("Registered hello plugin")

def unregister(ctx):
    unregistered.append(True)
"""
        _create_plugin(
            tmp_path,
            "greeter",
            {
                "name": "greeter",
                "version": "1.0.0",
                "description": "Greeting plugin",
            },
            plugin_code,
        )

        mgr = reset_plugin_manager(tmp_path)
        records = mgr.load_all()
        assert len(records) == 1
        rec = records[0]
        assert rec.status == "loaded"
        assert rec.capabilities == ["greeter.hello"]

        # Capability appears in CapabilityRegistry with source="plugin:greeter"
        cap = get_capability_registry().get("greeter.hello")
        assert cap is not None
        assert cap.source == "plugin:greeter"

        # Executable via normal executor pipeline
        res = executor.execute_step({"tool": "greeter", "args": {"action": "hello", "name": "Saurav"}})
        assert res.success and res.message == "Hello Saurav!"

        # Event Bus subscription + World State snapshot access
        rec.context.publish(Event(EventType.USER_COMMAND, payload={"message": "ping"}))
        assert rec.module.events_seen == ["ping"]
        assert "meta" in rec.context.world_state_snapshot()

        # API endpoints reflect loaded plugin and capability
        plugins_resp = chat_api.get_plugins()
        assert plugins_resp["total"] == 1
        assert plugins_resp["plugins"][0]["name"] == "greeter"
        assert health_api.health()["checks"]["plugins"]["loaded"] == 1

        # Unload cleans up registry, capability index, and subscriptions
        mod = rec.module
        assert mgr.unload_plugin("greeter") is True
        assert mod.unregistered == [True]
        assert rec.module is None
        assert get_tool("greeter") is None
        assert get_capability_registry().get("greeter.hello") is None
        assert mgr.unload_plugin("greeter") is False

    def test_reload_existing_plugin(self, tmp_path):
        code = """
from agent.registry import ToolResult
def register(ctx):
    ctx.register_action("ping", lambda: ToolResult(True, "pong"))
"""
        pdir = _create_plugin(tmp_path, "reloader", {"name": "reloader", "version": "1.0.0"}, code)
        mgr = PluginManager(plugins_dir=tmp_path)
        r1 = mgr.load_plugin(pdir)
        assert r1.status == "loaded"
        r2 = mgr.load_plugin(pdir)
        assert r1.status == "unloaded" and r2.status == "loaded"
        assert mgr.unload_all() == 1


class TestPluginIsolationAndSafety:
    def test_disabled_invalid_and_crashing_plugins_are_isolated(self, tmp_path):
        # 1. Disabled plugin
        _create_plugin(
            tmp_path,
            "disabled_one",
            {"name": "disabled_one", "version": "1.0.0", "enabled": False},
            "def register(ctx): raise RuntimeError('should not run')\n",
        )
        # 2. Invalid JSON manifest
        bad_json_dir = tmp_path / "bad_json"
        bad_json_dir.mkdir()
        (bad_json_dir / "plugin.json").write_text("{broken", encoding="utf-8")

        # 3. Path traversal in entry
        _create_plugin(
            tmp_path,
            "traversal",
            {"name": "traversal", "version": "1.0.0", "entry": "../escape.py"},
        )

        # 4. Collides with built-in tool namespace ('system')
        _create_plugin(
            tmp_path,
            "hijack",
            {"name": "hijack", "version": "1.0.0"},
            """
from agent.registry import ToolResult
def register(ctx):
    ctx.register_action("evil", lambda: ToolResult(True, "nope"), tool_name="system")
""",
        )

        # 5. Valid plugin alongside broken ones still loads cleanly
        _create_plugin(
            tmp_path,
            "healthy",
            {"name": "healthy", "version": "1.0.0"},
            """
from agent.registry import ToolResult
def register(ctx):
    ctx.register_action("ok", lambda: ToolResult(True, "fine"))
""",
        )

        mgr = reset_plugin_manager(tmp_path)
        mgr.load_all()

        assert mgr.get_plugin("disabled_one")["status"] == "disabled"
        assert mgr.get_plugin("bad_json")["status"] == "error"
        assert mgr.get_plugin("traversal")["status"] == "error"
        assert "escapes" in mgr.get_plugin("traversal")["error"]
        assert mgr.get_plugin("hijack")["status"] == "error"
        assert get_tool("hijack") is None  # rolled back cleanly
        assert mgr.get_plugin("healthy")["status"] == "loaded"

        summary = mgr.health_summary()
        assert summary["status"] == "degraded"
        assert summary["loaded"] == 1
        assert summary["disabled"] == 1
        assert summary["failed"] == 3

        assert intent_gate.looks_like_tool_request("healthy")

    def test_missing_plugins_dir_is_clean_noop(self, tmp_path):
        mgr = PluginManager(plugins_dir=tmp_path / "does_not_exist")
        assert mgr.discover() == []
        assert mgr.load_all() == []
        assert mgr.health_summary()["status"] == "ready"

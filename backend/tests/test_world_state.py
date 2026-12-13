"""Tests for v1.3 World State (`agent.world_state`) and its Event Bus / pipeline wiring."""

from __future__ import annotations

import threading
import types
from unittest.mock import patch

import pytest

from agent import context, executor, planner
from agent.event_bus import EventBus, get_event_bus
from agent.events import Event, EventType
from agent.registry import ToolAction, ToolResult
from agent.validation import ValidationResult
from agent.world_state import WorldStateStore, get_world_state, reset_world_state
from app.api import chat as chat_api
from app.api import health as health_api


@pytest.fixture(autouse=True)
def _fresh_world_state():
    reset_world_state()
    yield
    reset_world_state()


class TestWorldStateStoreUnit:
    def test_snapshot_returns_deep_copy_and_reset_clears(self):
        store = WorldStateStore()
        snap = store.snapshot()
        snap["focus"]["current_app"] = "Tampered"
        snap["tasks"]["completed_tasks"].append("fake")

        fresh = store.snapshot()
        assert fresh["focus"]["current_app"] is None
        assert fresh["tasks"]["completed_tasks"] == []

        bus = EventBus()
        store.subscribe_to_bus(bus)
        bus.publish(Event(EventType.BROWSER_OPENED, payload={"site": "github.com"}))
        assert store.snapshot()["focus"]["browser_tab"] == "github.com"

        store.reset()
        assert store.snapshot()["focus"]["browser_tab"] is None

    def test_observe_active_window_emits_only_on_change(self):
        bus = EventBus()
        store = WorldStateStore()
        events = []
        bus.subscribe(EventType.APPLICATION_FOCUSED, events.append)
        store.subscribe_to_bus(bus)

        assert store.observe_active_window(None, bus=bus) is False
        assert store.observe_active_window({}, bus=bus) is False
        assert store.observe_active_window({"title": "Code", "process": "Code.exe"}, bus=bus) is True
        assert store.observe_active_window({"title": "Code", "process": "Code.exe"}, bus=bus) is False
        assert store.observe_active_window({"title": "Chrome", "process": "chrome.exe"}, bus=bus) is True

        assert len(events) == 2
        assert store.snapshot()["active_window"]["title"] == "Chrome"

    def test_event_handlers_and_tool_extractors(self):
        bus = EventBus()
        store = WorldStateStore()
        store.subscribe_to_bus(bus)

        bus.publish(Event(EventType.USER_COMMAND, payload={"message": "play dilbar"}))
        bus.publish(Event(
            EventType.PLAN_CREATED,
            payload={"steps": [
                {"tool": "camera", "args": {"action": "open"}},
                {"tool": "camera", "args": {"action": "take_picture"}},
            ]},
        ))
        assert store.snapshot()["tasks"]["current_task"] == "camera.open then camera.take_picture"

        # YouTube play -> play_pause -> next
        bus.publish(Event(
            EventType.TOOL_EXECUTED,
            payload={"tool": "youtube", "action": "search", "args": {"query": "Dilbar"}, "data": {"title": "Dilbar Song"}},
        ))
        assert store.snapshot()["media"] == {"song": "Dilbar Song", "app": "YouTube", "state": "playing"}
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "youtube", "action": "play_pause"}))
        assert store.snapshot()["media"]["state"] == "paused"
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "youtube", "action": "next"}))
        assert store.snapshot()["media"]["state"] == "playing"

        # WhatsApp, VS Code, browser, file, notepad, screenshot, camera
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "whatsapp", "action": "send_message", "args": {"contact": "Mom"}}))
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "vscode", "action": "open_path", "args": {"path": "C:/proj"}}))
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "browser", "action": "open_site", "args": {"site": "docs"}}))
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "file", "action": "open", "args": {"path": "notes.txt"}}))
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "notepad", "action": "write", "data": {"path": "todo.txt"}}))
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "screenshot", "action": "default", "data": {"path": "s.png"}}))
        # Camera must NOT store unconfirmed saved_to folder guesses
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "camera", "action": "take_picture", "data": {"saved_to": "C:/Camera"}}))
        assert store.snapshot()["artifacts"]["last_photo"] is None
        bus.publish(Event(EventType.TOOL_EXECUTED, payload={"tool": "camera", "action": "take_picture", "data": {"path": "p.jpg"}}))
        assert store.snapshot()["artifacts"]["last_photo"] == "p.jpg"

        # Tool failure records last_action without mutating artifacts
        bus.publish(Event(
            EventType.TOOL_FAILED,
            payload={"tool": "screenshot", "action": "default", "message": "failed", "data": {"path": "bad.png"}},
        ))
        assert store.snapshot()["artifacts"]["last_screenshot"] == "s.png"
        assert store.snapshot()["tasks"]["last_action"]["success"] is False

        # Voice, memory, and task completion
        bus.publish(Event(EventType.VOICE_STARTED, payload={"emotion": "playful"}))
        assert store.snapshot()["voice"] == {"speaking": True, "last_emotion": "PLAYFUL"}
        bus.publish(Event(EventType.VOICE_STOPPED))
        assert store.snapshot()["voice"]["speaking"] is False
        bus.publish(Event(EventType.MEMORY_UPDATED))
        bus.publish(Event(EventType.TASK_COMPLETED, payload={"task": "camera.open then camera.take_picture", "success": True}))
        snap = store.snapshot()
        assert snap["tasks"]["current_task"] is None
        assert "camera.open then camera.take_picture" in snap["tasks"]["completed_tasks"]

        summary = store.to_planner_summary()
        assert "Dilbar Song" in summary
        assert "s.png" in summary
        assert "p.jpg" in summary

    def test_thread_safety_under_concurrent_publishes(self):
        bus = EventBus()
        store = WorldStateStore()
        store.subscribe_to_bus(bus)

        errors = []

        def worker(idx: int):
            try:
                for j in range(25):
                    bus.publish(Event(EventType.USER_COMMAND, payload={"message": f"cmd-{idx}-{j}"}))
                    _ = store.snapshot()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert store.snapshot()["meta"]["event_count"] == 250


class TestWorldStatePipelineIntegration:
    def test_planner_executor_context_and_endpoints_update_world_state(self):
        model = types.SimpleNamespace(
            generate_content=lambda *a, **k: types.SimpleNamespace(
                text='[{"tool": "screenshot", "args": {"action": "default"}, "reason": "capture"}]'
            )
        )
        steps = planner.plan("take screenshot", model, {}, world_state=get_world_state().snapshot())
        assert steps[0]["tool"] == "screenshot"
        assert get_world_state().snapshot()["meta"]["last_command"] == "take screenshot"
        assert get_world_state().snapshot()["meta"]["last_plan_steps"] == ["screenshot.default"]

        tool_action = ToolAction(name="default", handler=lambda **_: ToolResult(True, "ok"), required_args=[])
        outcome = types.SimpleNamespace(ok=True, tool_name="screenshot", action_name="default", action=tool_action, error_message=None)
        with patch("agent.executor.reason", return_value=outcome), \
             patch("agent.executor.validate", return_value=ValidationResult(ok=True)), \
             patch("agent.executor.run_with_verification", return_value=(ToolResult(True, "Saved", data={"path": "shot.png"}), True)), \
             patch("agent.executor.log_activity"):
            res = executor.execute_step(steps[0])

        assert res.success
        assert get_world_state().snapshot()["artifacts"]["last_screenshot"] == "shot.png"

        # Context observes active window and exposes world_state
        with patch.object(context, "_get_memory_context", return_value={"contacts": {}}), \
             patch.object(context, "_get_active_window", return_value={"title": "Terminal", "process": "wt.exe"}):
            p_ctx = context.get_planner_context()
        assert p_ctx["world_state"]["active_window"]["title"] == "Terminal"
        assert chat_api.get_state()["artifacts"]["last_screenshot"] == "shot.png"

        health_res = health_api.health()
        assert health_res["checks"]["world_state"]["status"] == "ready"
        assert health_res["checks"]["world_state"]["active_window"] == "Terminal"

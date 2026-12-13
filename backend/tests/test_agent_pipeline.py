"""Tests for agent pipeline modules: intent_gate, validation, context, predictor, planner."""

from __future__ import annotations

import types
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

import tools  # noqa: F401
from agent import context, intent_gate, planner, predictor, validation
from agent.events import EventType
from agent.registry import ToolAction, ToolResult


# ── intent_gate ─────────────────────────────────────────────────────────────

class TestIntentGate:
    def test_empty_or_whitespace_returns_false(self):
        assert not intent_gate.looks_like_tool_request("")
        assert not intent_gate.looks_like_tool_request("   ")

    def test_pure_chat_returns_false(self):
        intent_gate.refresh_vocab()
        assert not intent_gate.looks_like_tool_request("Main thak gaya hu yaar")
        assert not intent_gate.looks_like_tool_request("I am feeling quite happy")

    def test_command_verbs_and_multiword_phrases_match(self):
        assert intent_gate.looks_like_tool_request("please open chrome")
        assert intent_gate.looks_like_tool_request("ye kaam kar do")
        assert intent_gate.looks_like_tool_request("volume up")

    def test_registry_action_description_words_populate_vocab(self):
        intent_gate.refresh_vocab()
        vocab = intent_gate._get_vocab()
        assert "whatsapp" in vocab
        assert "screenshot" in vocab


# ── validation ──────────────────────────────────────────────────────────────

class TestValidation:
    def _action(self, required=None, dangerous=False, description="Do thing"):
        return ToolAction(
            name="a",
            description=description,
            handler=lambda **k: ToolResult(True, "ok"),
            required_args=required or [],
            dangerous=dangerous,
        )

    def test_missing_and_blank_required_args(self):
        act = self._action(required=["path", "name"])
        res = validation.validate(act, {"path": "  ", "extra": 1}, confirmed=False)
        assert not res.ok
        assert res.missing_args == ["path", "name"]
        assert "path, name" in res.error_message

    def test_dangerous_requires_confirmation(self):
        act = self._action(dangerous=True, description="Delete everything")
        unconfirmed = validation.validate(act, {}, confirmed=False)
        assert not unconfirmed.ok
        assert unconfirmed.needs_confirmation
        assert "delete everything" in unconfirmed.error_message.lower()

        confirmed = validation.validate(act, {}, confirmed=True)
        assert confirmed.ok
        assert not confirmed.needs_confirmation

    def test_non_dangerous_valid_passes(self):
        act = self._action(required=["query"], dangerous=False)
        res = validation.validate(act, {"query": "cats"}, confirmed=False)
        assert res.ok


# ── context ─────────────────────────────────────────────────────────────────

class TestContext:
    def test_get_active_window_handles_errors_gracefully(self):
        with patch("tools.window_tool.get_active_window_info", side_effect=RuntimeError("boom")):
            assert context._get_active_window() == {}

    def test_get_planner_and_persona_context(self):
        fake_mem = {
            "contacts": {"Mom": "Mom"},
            "short_term": [{"role": "user", "content": f"msg {i}"} for i in range(10)],
            "profile": {"name": "Saurav"},
            "habits": ["coffee"],
            "preferences": {"theme": "dark"},
            "last_emotion": "PLAYFUL",
            "recent_actions": [{"action": "volume.up"}],
        }
        with patch.object(context, "_get_memory_context", return_value=fake_mem), \
             patch("tools.window_tool.get_active_window_info", return_value={"title": "Code", "process": "Code.exe"}), \
             patch.object(context, "get_session_state", return_value={"current_app": "vscode"}), \
             patch.object(context._mood_state, "get_mood", return_value={"warmth": 0.6}), \
             patch.object(context._mood_state, "describe_mood", return_value="warm"), \
             patch.object(context._mood_state, "get_open_events", return_value=["interview"]):
            p_ctx = context.get_planner_context()
            assert p_ctx["contacts"] == {"Mom": "Mom"}
            assert p_ctx["active_window"]["title"] == "Code"
            assert p_ctx["session"]["current_app"] == "vscode"

            c_ctx = context.get_persona_context(max_turns=4)
            assert len(c_ctx["recent_turns"]) == 4
            assert c_ctx["mood_description"] == "warm"
            assert c_ctx["open_events"] == ["interview"]


# ── predictor ───────────────────────────────────────────────────────────────

class TestPredictor:
    @pytest.mark.parametrize("msg,hour,recent,expected_substr", [
        ("I'm going to sleep now, good night", 22, [], "shut down the laptop"),
        ("good night", 23, ["system.shutdown", "alarm.set"], None),
        ("I'm leaving now", 10, [], "open Maps"),
        ("nikal raha hu", 10, ["search.maps", "whatsapp.send_message"], None),
        ("feeling very stressed today", 14, [], "calming music"),
        ("got office work and a meeting", 9, [], "Outlook and WhatsApp"),
        ("doing some coding on python", 15, ["vscode.open"], "open Chrome"),
        ("going to gym workout", 7, [], "Spotify"),
        ("hello there", 5, [], "Spotify"),  # 5 AM gym trigger
        ("I am so hungry", 13, [], "restaurants"),
        ("so bored right now", 20, [], "play some music"),
        ("so bored right now", 11, [], "open YouTube?"),
    ])
    def test_predict_scenarios(self, msg, hour, recent, expected_substr):
        fake_dt = MagicMock()
        fake_dt.now.return_value = datetime(2026, 1, 1, hour, 0, 0)
        with patch.object(predictor, "datetime", fake_dt), \
             patch.object(predictor, "get_recent_actions", return_value=[{"action": a} for a in recent]):
            res = predictor.predict(msg, {})
        if expected_substr is None:
            assert res == []
        else:
            assert len(res) == 1
            assert expected_substr in res[0]

    def test_higher_weight_trigger_beats_lower_weight(self):
        fake_dt = MagicMock()
        fake_dt.now.return_value = datetime(2026, 1, 1, 22, 0, 0)
        with patch.object(predictor, "datetime", fake_dt), \
             patch.object(predictor, "get_recent_actions", return_value=[]):
            # "sleep" has weight 3 vs "bored" weight 1
            res = predictor.predict("I am bored and want to sleep", {})
        assert len(res) == 1
        assert "alarm" in res[0].lower()


# ── planner ─────────────────────────────────────────────────────────────────

class TestPlanner:
    def test_format_helpers(self):
        assert planner._format_recent_turns([]) == "(none yet)"
        assert planner._format_recent_turns([{"role": "user", "content": " "}]) == "(none yet)"
        formatted = planner._format_recent_turns([{"role": "user", "content": "hi"}])
        assert formatted == "user: hi"

        assert "unavailable" in planner._format_active_window({})
        assert "Code.exe" in planner._format_active_window({"title": "App", "process": "Code.exe"})

        assert "nothing tracked" in planner._format_session_state(None)
        assert "nothing tracked" in planner._format_session_state({})
        state_text = planner._format_session_state({
            "current_app": "youtube",
            "song": "Dilbar",
            "whatsapp_chat": "Mom",
            "browser_tab": "github",
            "folder": "C:/proj",
            "document": "notes.txt",
            "last_screenshot": "s.png",
            "last_photo": "p.jpg",
            "current_task": "testing",
        })
        for expected in ("youtube", "Dilbar", "Mom", "github", "C:/proj", "notes.txt", "s.png", "p.jpg", "testing"):
            assert expected in state_text

    def _model_returning(self, text: str):
        return types.SimpleNamespace(
            generate_content=lambda prompt, generation_config=None: types.SimpleNamespace(text=text)
        )

    def test_plan_parses_markdown_fenced_list_and_publishes_event(self):
        published = []
        bus = MagicMock()
        bus.publish.side_effect = published.append
        model = self._model_returning('```json\n[{"tool": "volume", "args": {"action": "up"}}]\n```')

        with patch.object(planner, "get_event_bus", return_value=bus):
            steps = planner.plan("volume up", model, {"Mom": "Mom"}, [{"role": "user", "content": "hey"}])

        assert steps == [{"tool": "volume", "args": {"action": "up"}, "reason": ""}]
        assert len(published) == 2
        assert published[0].event_type == EventType.USER_COMMAND
        assert published[0].payload == {"message": "volume up"}
        assert published[1].event_type == EventType.PLAN_CREATED
        assert published[1].payload["step_count"] == 1

    def test_plan_accepts_bare_dict_and_filters_invalid_entries(self):
        bus = MagicMock()
        model = self._model_returning('{"tool": "chat"}')
        with patch.object(planner, "get_event_bus", return_value=bus):
            steps = planner.plan("hi", model, {})
        assert steps == [{"tool": "chat", "args": {}, "reason": ""}]

        model_bad_items = self._model_returning('["not-a-dict"]')
        with patch.object(planner, "get_event_bus", return_value=bus):
            steps2 = planner.plan("hi", model_bad_items, {})
        assert steps2[0]["tool"] == "chat"

    def test_plan_handles_invalid_json_and_unexpected_shape(self):
        bus = MagicMock()
        with patch.object(planner, "get_event_bus", return_value=bus):
            bad_json = planner.plan("hi", self._model_returning("not json"), {})
            empty_list = planner.plan("hi", self._model_returning("[]"), {})
        assert bad_json[0]["tool"] == "chat"
        assert empty_list[0]["tool"] == "chat"

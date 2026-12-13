"""Tests for app.persona, app.api.health, app.api.tts, and app.api.chat."""

from __future__ import annotations

import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from agent.registry import ToolResult
from app import persona
from app.api import chat as chat_api
from app.api import health as health_api
from app.api import tts as tts_api
from app.models import ChatRequest, TTSRequest


# ── persona ─────────────────────────────────────────────────────────────────

class TestPersona:
    def test_matches_sleep_intent_positive_and_negative(self):
        assert not persona.matches_sleep_intent("")
        assert persona.matches_sleep_intent("Good night!")
        assert persona.matches_sleep_intent("gn")
        assert persona.matches_sleep_intent("Main sone ja raha hu")
        assert persona.matches_sleep_intent("ab so ja")
        # Guard against "sone" meaning gold
        assert not persona.matches_sleep_intent("sone chandi ka rate kya hai")

    def test_sleep_response_with_and_without_open_events(self):
        with_event = persona.sleep_response(["your exam tomorrow"])
        assert "your exam tomorrow" in with_event
        without_event = persona.sleep_response([])
        assert without_event.startswith("[CARING]")

    def test_build_chat_prompt_formats_dict_and_object_history(self):
        history = [
            {"role": "user", "content": "hi"},
            types.SimpleNamespace(role="assistant", content="hello!"),
        ]
        prompt = persona.build_chat_prompt(
            user_message="how are you?",
            profile={"name": "Saurav", "job": "Engineer"},
            contacts={"Mom": "Mom"},
            habits=["tea"],
            preferences={"music": "indie"},
            history=history,
            mood_description="cheerful",
            open_events=["hackathon"],
        )
        assert "Saurav" in prompt
        assert "User: hi" in prompt
        assert "Assistant: hello!" in prompt
        assert "hackathon" in prompt


# ── health router ───────────────────────────────────────────────────────────

class TestHealthRouter:
    def test_root(self):
        assert health_api.root() == {"message": "Prerna Backend Running"}

    def test_health_ok_and_degraded(self, tmp_path):
        fake_mgr = types.SimpleNamespace(_models=["gemini-flash"])
        fake_session = types.SimpleNamespace(_driver=object(), _engine={"name": "chrome"}, _is_alive=lambda d: True)
        with patch("app.dependencies._manager", fake_mgr), \
             patch("tools.chrome_session.get_chrome_session", return_value=fake_session), \
             patch.object(health_api, "MEMORY_DIR", tmp_path):
            res = health_api.health()
        assert res["status"] == "ok"
        assert res["checks"]["gemini"]["status"] == "ready"
        assert res["checks"]["chrome_session"]["status"] == "attached"

        stale_session = types.SimpleNamespace(_driver=object(), _engine=None, _is_alive=lambda d: False)
        with patch("app.dependencies._manager", None), \
             patch("tools.chrome_session.get_chrome_session", return_value=stale_session), \
             patch.object(health_api, "MEMORY_DIR", tmp_path / "missing"):
            degraded = health_api.health()
        assert degraded["status"] == "degraded"
        assert degraded["checks"]["gemini"]["status"] == "not_initialized"
        assert degraded["checks"]["chrome_session"]["status"] == "stale"
        assert degraded["checks"]["memory"]["status"] == "not_writable"


# ── tts router ──────────────────────────────────────────────────────────────

class TestTTSRouter:
    def test_tts_success_and_error(self):
        import asyncio

        with patch.object(tts_api, "generate_audio_bytes", new=AsyncMock(return_value=b"mp3data")):
            resp = asyncio.run(tts_api.tts(TTSRequest(message="hello", emotion="PLAYFUL")))
        assert resp.body == b"mp3data"
        assert resp.media_type == "audio/mpeg"

        with patch.object(tts_api, "generate_audio_bytes", new=AsyncMock(side_effect=RuntimeError("403"))):
            with pytest.raises(HTTPException) as exc_info:
                asyncio.run(tts_api.tts(TTSRequest(message="hello", emotion="CALM")))
        assert exc_info.value.status_code == 503
        assert "403" not in exc_info.value.detail


# ── chat router ─────────────────────────────────────────────────────────────

class TestChatRouter:
    def test_strip_memory_line(self):
        cleaned, note = chat_api._strip_memory_line("[CALM] Hello!\nMEMORY: Saurav has an interview.")
        assert cleaned == "[CALM] Hello!"
        assert note == "Saurav has an interview."

        unchanged, none_note = chat_api._strip_memory_line("[CALM] Just chatting.")
        assert unchanged == "[CALM] Just chatting."
        assert none_note is None

    def test_sleep_shortcut(self):
        with patch.object(chat_api.mood_state, "get_open_events", return_value=[]), \
             patch.object(chat_api, "add_conversation_turn"), \
             patch.object(chat_api, "set_last_emotion"), \
             patch.object(chat_api.mood_state, "update_from_tag"):
            res = chat_api.chat(ChatRequest(message="good night"))
        assert res["response"].startswith("[CARING]")

    def test_tier0_instant_execution_and_confirmation(self):
        step = {"tool": "volume", "args": {"action": "up"}}
        with patch.object(chat_api.mood_state, "get_open_events", return_value=[]), \
             patch.object(chat_api, "instant_match", return_value=step), \
             patch.object(chat_api, "add_conversation_turn"), \
             patch.object(chat_api, "set_last_emotion"), \
             patch.object(chat_api, "execute_plan", return_value=ToolResult(True, "Turned up.", speech="Up.")):
            res = chat_api.chat(ChatRequest(message="volume up"))
        assert res == {"response": "[CALM] Turned up.", "speech": "Up."}

        # Tier-0 confirmation path
        confirm_res = ToolResult(False, "Sure?", data={"requires_confirmation": True, "step": step})
        with patch.object(chat_api.mood_state, "get_open_events", return_value=[]), \
             patch.object(chat_api, "instant_match", return_value=step), \
             patch.object(chat_api, "add_conversation_turn"), \
             patch.object(chat_api, "execute_plan", return_value=confirm_res), \
             patch.object(chat_api.confirmations, "issue", return_value="tok-123"):
            res_c = chat_api.chat(ChatRequest(message="shutdown"))
        assert res_c["requires_confirmation"] is True
        assert res_c["confirmation_token"] == "tok-123"

    def test_confirmed_step_retry_and_goal_loop_tool_paths(self):
        step = {"tool": "system", "args": {"action": "shutdown"}}
        with patch.object(chat_api.mood_state, "get_open_events", return_value=[]), \
             patch.object(chat_api, "load_memory", return_value={}), \
             patch.object(chat_api, "get_planner_context", return_value={"contacts": {}, "active_window": {}, "session": {}}), \
             patch.object(chat_api, "get_persona_context", return_value={"recent_turns": [], "mood_description": ""}), \
             patch.object(chat_api, "predict", return_value=[]), \
             patch.object(chat_api, "_get_model", return_value=MagicMock()), \
             patch.object(chat_api, "add_conversation_turn"), \
             patch.object(chat_api, "set_last_emotion"), \
             patch.object(chat_api.confirmations, "resolve", return_value=(True, step)), \
             patch.object(chat_api, "execute_step", return_value=ToolResult(True, "Shutting down.")):
            res = chat_api.chat(ChatRequest(message="yes", confirmed=True, confirmation_token="tok"))
        assert res["response"] == "[CALM] Shutting down."

        # Goal loop requiring confirmation
        confirm_data = ToolResult(False, "Confirm delete?", data={"requires_confirmation": True, "step": step})
        with patch.object(chat_api.mood_state, "get_open_events", return_value=[]), \
             patch.object(chat_api, "instant_match", return_value=None), \
             patch.object(chat_api, "load_memory", return_value={}), \
             patch.object(chat_api, "get_planner_context", return_value={"contacts": {}, "active_window": {}, "session": {}}), \
             patch.object(chat_api, "get_persona_context", return_value={"recent_turns": [], "mood_description": ""}), \
             patch.object(chat_api, "predict", return_value=[]), \
             patch.object(chat_api, "_get_model", return_value=MagicMock()), \
             patch.object(chat_api, "add_conversation_turn"), \
             patch.object(chat_api, "looks_like_tool_request", return_value=True), \
             patch.object(chat_api, "run_goal", return_value=confirm_data), \
             patch.object(chat_api.confirmations, "issue", return_value="tok-2"):
            res2 = chat_api.chat(ChatRequest(message="delete file"))
        assert res2["confirmation_token"] == "tok-2"

    def test_pure_chat_with_emotion_memory_prediction_and_error(self):
        fake_model = types.SimpleNamespace(
            generate_content=lambda *a, **k: types.SimpleNamespace(
                text="[EXCITED] Congrats!\nMEMORY: Cracked interview."
            )
        )
        remembered = []
        with patch.object(chat_api.mood_state, "get_open_events", return_value=[]), \
             patch.object(chat_api, "instant_match", return_value=None), \
             patch.object(chat_api, "load_memory", return_value={}), \
             patch.object(chat_api, "get_planner_context", return_value={"contacts": {}, "active_window": {}, "session": {}}), \
             patch.object(chat_api, "get_persona_context", return_value={"recent_turns": [], "mood_description": ""}), \
             patch.object(chat_api, "predict", return_value=["Should I celebrate?"]), \
             patch.object(chat_api, "_get_model", return_value=fake_model), \
             patch.object(chat_api, "add_conversation_turn"), \
             patch.object(chat_api, "set_last_emotion") as mock_set_em, \
             patch.object(chat_api.mood_state, "update_from_tag"), \
             patch.object(chat_api.mood_state, "remember_event", side_effect=remembered.append), \
             patch.object(chat_api, "looks_like_tool_request", return_value=False), \
             patch.object(chat_api, "execute_plan", return_value=ToolResult(True, "", data={"is_chat": True})):
            res = chat_api.chat(ChatRequest(message="hello", confirmed=True))

        assert "[Suggestion] Should I celebrate?" in res["response"]
        assert "MEMORY:" not in res["response"]
        assert res["speech"] == "[EXCITED] Congrats!"
        mock_set_em.assert_called_with("EXCITED")
        assert remembered == ["Cracked interview."]

        # Exception path -> friendly fallback response (no 500 crash)
        with patch.object(chat_api.mood_state, "get_open_events", side_effect=RuntimeError("db down")):
            err_res = chat_api.chat(ChatRequest(message="hello"))
        assert "something went wrong" in err_res["response"].lower()

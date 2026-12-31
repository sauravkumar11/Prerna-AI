"""Tests for v1.6 Memory Refactor: JsonStore race safety, corrupt recovery, EventBus wiring, and search."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

import pytest

import memory.memory_manager as mm
import memory.mood_state as ms
from agent.event_bus import get_event_bus
from agent.events import EventType
from agent.world_state import get_world_state, reset_world_state
from app.api import chat as chat_api
from app.api import health as health_api


@pytest.fixture(autouse=True)
def _isolated_memory_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mm, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(mm, "LOG_FILE", tmp_path / "activity_log.json")
    monkeypatch.setattr(mm, "CONVERSATION_FILE", tmp_path / "conversation_log.json")
    monkeypatch.setattr(ms, "MOOD_FILE", tmp_path / "mood_state.json")
    monkeypatch.setattr(health_api, "MEMORY_DIR", tmp_path)
    mm._invalidate_cache()
    with mm._short_term_lock:
        mm._SHORT_TERM.clear()
        mm._LAST_EMOTION = "CALM"
    reset_world_state()
    yield
    mm._invalidate_cache()
    reset_world_state()


class TestConcurrencyAndCorruptRecovery:
    def test_concurrent_log_activity_and_conversation_turns_lose_zero_entries(self, monkeypatch):
        monkeypatch.setattr(mm, "MAX_ACTIVITY_LOG_ENTRIES", 500)
        monkeypatch.setattr(mm, "MAX_CONVERSATION_TURNS", 500)

        errors = []

        def worker(tid: int):
            try:
                for i in range(10):
                    mm.log_activity(f"act.{tid}.{i}", success=True)
                    mm.add_conversation_turn("user", f"msg-{tid}-{i}")
                    ms.update_from_tag("PLAYFUL", closeness_bump=0.001)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert len(mm.get_recent_actions(500)) == 80
        assert len(mm.get_conversation_history(500)) == 80
        assert ms.get_mood()["closeness"] > 0.1

    def test_corrupt_logs_conversations_and_mood_are_backed_up(self, tmp_path: Path):
        (tmp_path / "activity_log.json").write_text("{not a list", encoding="utf-8")
        (tmp_path / "conversation_log.json").write_text('{"wrong": "type"}', encoding="utf-8")
        (tmp_path / "mood_state.json").write_text("[1, 2, 3]", encoding="utf-8")

        assert mm.get_recent_actions(10) == []
        assert mm.get_conversation_history(10) == []
        assert ms.get_mood()["closeness"] == 0.1

        assert len(list(tmp_path.glob("activity_log.corrupt-*.json"))) == 1
        assert len(list(tmp_path.glob("conversation_log.corrupt-*.json"))) == 1
        assert len(list(tmp_path.glob("mood_state.corrupt-*.json"))) == 1


class TestEventsSearchAndEndpoints:
    def test_mutations_emit_memory_updated_to_world_state(self):
        events = []
        bus = get_event_bus()
        bus.subscribe(EventType.MEMORY_UPDATED, events.append)
        try:
            before_count = get_world_state().snapshot()["meta"]["event_count"]
            mm.add_contact("mom", "Sunita")
            mm.set_preference("music", "lo-fi")
            mm.remember("projects", ["Prerna"])
            mm.set_last_emotion("EXCITED")
            ms.remember_event("Demo day tomorrow")
            assert len(events) >= 5
            assert get_world_state().snapshot()["meta"]["event_count"] >= before_count + 5
        finally:
            bus.unsubscribe(EventType.MEMORY_UPDATED, events.append)

    def test_search_memory_and_api_endpoints(self):
        mm.save_memory({
            "profile": {"name": "Saurav", "city": "Bengaluru"},
            "contacts": {"Varsha Di": "Varsha"},
            "habits": ["morning coffee"],
            "preferences": {"editor": "VS Code"},
        })
        mm.add_conversation_turn("user", "Remind me about the Bengaluru hackathon")
        mm.log_activity("vscode.open", success=True, details="opened prerna project")
        ms.remember_event("Bengaluru hackathon pitch")

        assert mm.search_memory("   ") == []
        hits = mm.search_memory("Bengaluru", limit=10)
        sources = {h["source"] for h in hits}
        assert {"long_term", "conversation", "mood_event"} <= sources

        api_res = chat_api.memory_search(q="Bengaluru", limit=5)
        assert api_res["query"] == "Bengaluru"
        assert api_res["total"] >= 3

        with patch("app.dependencies._manager", None), \
             patch("tools.chrome_session.get_chrome_session", side_effect=RuntimeError("skip")):
            h_res = health_api.health()
        mem_check = h_res["checks"]["memory"]
        assert mem_check["status"] == "ok"
        assert mem_check["stats"]["contacts"] == 1
        assert mem_check["stats"]["conversation_turns"] == 1
        assert mem_check["stats"]["activity_entries"] == 1
        assert mem_check["stats"]["open_events"] == 1

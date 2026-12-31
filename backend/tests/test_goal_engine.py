"""Tests for v1.7 Goal Engine (`agent.goal_engine`) and /goals API."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from agent import goal_engine
from agent.events import EventType
from agent.goal_engine import GoalEngine, reset_goal_engine
from agent.registry import ToolResult
from agent.world_state import get_world_state, reset_world_state
from app.api import chat as chat_api
from app.api import health as health_api
from app.models import GoalCreateRequest


@pytest.fixture(autouse=True)
def _isolated_goals(tmp_path: Path):
    reset_goal_engine(tmp_path / "goals.json")
    reset_world_state()
    yield
    reset_goal_engine(tmp_path / "goals.json")
    reset_world_state()


class TestGoalEngineLifecycle:
    def test_create_start_complete_fail_cancel_and_events(self, tmp_path: Path):
        engine = GoalEngine(goals_file=tmp_path / "goals.json")

        with pytest.raises(ValueError):
            engine.create_goal("   ")
        with pytest.raises(ValueError):
            engine.create_goal("bad", priority="urgent")

        g1 = engine.create_goal("Deploy release", description="run deploy", priority="high", max_attempts=2)
        assert g1.status == "pending"
        assert engine.get_goal(g1.id).title == "Deploy release"

        started = engine.start_goal(g1.id)
        assert started.status == "in_progress"

        # Waiting for confirmation does not mark terminal
        waiting = engine.record_attempt(g1.id, success=False, message="Confirm?", requires_confirmation=True)
        assert waiting.status == "waiting_confirmation"
        assert waiting.attempts == 1

        # Completing emits TASK_COMPLETED and updates WorldState
        done = engine.record_attempt(g1.id, success=True, message="Deployed!")
        assert done.status == "completed"
        assert done.completed_at is not None
        assert "Deploy release" in get_world_state().snapshot()["tasks"]["completed_tasks"]

        # Exhausting max_attempts transitions to failed
        g2 = engine.create_goal("Fix flaky test", max_attempts=2)
        assert engine.record_attempt(g2.id, success=False, message="err1").status == "in_progress"
        failed = engine.record_attempt(g2.id, success=False, message="err2")
        assert failed.status == "failed"
        assert failed.last_error == "err2"

        # Cancelling pending goal
        g3 = engine.create_goal("Optional cleanup")
        cancelled = engine.cancel_goal(g3.id)
        assert cancelled.status == "cancelled"
        assert engine.cancel_goal("nonexistent") is None

        # Filtering
        assert [g.id for g in engine.list_goals(status="completed")] == [g1.id]
        assert len(engine.list_goals()) == 3

        summary = engine.health_summary()
        assert summary["total"] == 3
        assert summary["completed"] == 1
        assert summary["failed"] == 1
        assert summary["cancelled"] == 1

    def test_run_tracked_goal_delegates_to_goal_loop(self, tmp_path: Path):
        engine = GoalEngine(goals_file=tmp_path / "goals.json")
        g = engine.create_goal("Open Chrome", description="open chrome")

        with patch.object(goal_engine, "run_goal", return_value=ToolResult(True, "Opening Chrome.")):
            updated, res = engine.run_tracked_goal(g.id, None, {}, [], None, None)
        assert res.success
        assert updated.status == "completed"

        g_confirm = engine.create_goal("Shutdown PC", description="shut down")
        confirm_res = ToolResult(False, "Are you sure?", data={"requires_confirmation": True})
        with patch.object(goal_engine, "run_goal", return_value=confirm_res):
            updated2, _ = engine.run_tracked_goal(g_confirm.id, None, {}, [], None, None)
        assert updated2.status == "waiting_confirmation"

        with pytest.raises(KeyError):
            engine.run_tracked_goal("missing", None, {}, [], None, None)

    def test_concurrent_goal_creation_loses_zero_goals(self, tmp_path: Path):
        engine = GoalEngine(goals_file=tmp_path / "goals.json")
        errors = []

        def worker(tid: int):
            try:
                for i in range(8):
                    engine.create_goal(f"goal-{tid}-{i}")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert len(engine.list_goals(limit=100)) == 40


class TestGoalEndpoints:
    def test_create_list_cancel_and_health(self):
        created = chat_api.create_goal(GoalCreateRequest(title="Write report", priority="high"))
        assert created["status"] == "pending"

        listed = chat_api.list_goals()
        assert listed["total"] == 1
        assert listed["goals"][0]["id"] == created["id"]

        cancelled = chat_api.cancel_goal(created["id"])
        assert cancelled["status"] == "cancelled"

        with pytest.raises(HTTPException) as exc_info:
            chat_api.cancel_goal("does-not-exist")
        assert exc_info.value.status_code == 404

        health_res = health_api.health()
        assert health_res["checks"]["goals"]["total"] == 1
        assert health_res["checks"]["goals"]["cancelled"] == 1

"""Tests for v1.9 Autonomous Execution (`agent.autonomy`) and /autonomy endpoints."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from agent import goal_engine
from agent.autonomy import AutonomousPolicy, AutonomousRunner, reset_autonomous_runner
from agent.goal_engine import GoalEngine, reset_goal_engine
from agent.registry import ToolResult
from app.api import chat as chat_api
from app.api import health as health_api


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path):
    eng = reset_goal_engine(tmp_path / "goals.json")
    reset_autonomous_runner(goal_engine=eng)
    yield
    reset_goal_engine(tmp_path / "goals.json")
    reset_autonomous_runner()


class TestAutonomousRunner:
    def test_priority_ordering_and_tick_execution(self, tmp_path: Path):
        eng = GoalEngine(goals_file=tmp_path / "goals.json")
        g_low = eng.create_goal("Low task", priority="low")
        g_high = eng.create_goal("High task", priority="high")
        g_norm = eng.create_goal("Normal task", priority="normal")

        runner = AutonomousRunner(goal_engine=eng, policy=AutonomousPolicy(max_goals_per_tick=1))
        assert runner.select_next_goal().id == g_high.id

        with patch.object(goal_engine, "run_goal", return_value=ToolResult(True, "ok")):
            r1 = runner.run_tick(None, {}, [], None, None)
            r2 = runner.run_tick(None, {}, [], None, None)
            r3 = runner.run_tick(None, {}, [], None, None)
            r4 = runner.run_tick(None, {}, [], None, None)

        assert r1["goals"][0]["goal_id"] == g_high.id
        assert r2["goals"][0]["goal_id"] == g_norm.id
        assert r3["goals"][0]["goal_id"] == g_low.id
        assert r4["executed"] is False and r4["reason"] == "no_pending_goals"
        assert runner.status()["goals_processed"] == 3

    def test_pause_resume_stop_and_tick_budget(self, tmp_path: Path):
        eng = GoalEngine(goals_file=tmp_path / "goals.json")
        eng.create_goal("Task 1")
        eng.create_goal("Task 2")

        runner = AutonomousRunner(goal_engine=eng, policy=AutonomousPolicy(max_ticks_per_session=1))
        assert runner.pause()["state"] == "paused"
        assert runner.run_tick(None, {}, [], None, None)["reason"] == "paused"

        assert runner.resume()["state"] == "idle"
        with patch.object(goal_engine, "run_goal", return_value=ToolResult(True, "done")):
            assert runner.run_tick(None, {}, [], None, None)["executed"] is True
        exhausted = runner.run_tick(None, {}, [], None, None)
        assert exhausted["executed"] is False and exhausted["reason"] == "tick_budget_exhausted"

        assert runner.stop()["state"] == "stopped"
        assert runner.resume()["state"] == "stopped"  # kill switch cannot be resumed
        assert runner.run_tick(None, {}, [], None, None)["reason"] == "stopped"
        assert runner.reset_state()["state"] == "idle"

    def test_confirmation_gate_stops_tick_without_auto_confirming(self, tmp_path: Path):
        eng = GoalEngine(goals_file=tmp_path / "goals.json")
        g1 = eng.create_goal("Dangerous", priority="high")
        eng.create_goal("Second", priority="normal")

        seen_confirmed = []

        def fake_run_goal(*args, **kwargs):
            seen_confirmed.append(kwargs.get("confirmed"))
            return ToolResult(False, "Confirm?", data={"requires_confirmation": True})

        runner = AutonomousRunner(
            goal_engine=eng,
            policy=AutonomousPolicy(max_goals_per_tick=2, allow_dangerous=False),
        )
        with patch.object(goal_engine, "run_goal", side_effect=fake_run_goal):
            res = runner.run_tick(None, {}, [], None, None, confirmed=True)

        assert seen_confirmed == [False]  # policy blocked auto-confirmation
        assert len(res["goals"]) == 1
        assert res["goals"][0]["goal_id"] == g1.id
        assert res["goals"][0]["status"] == "waiting_confirmation"


class TestAutonomyEndpoints:
    def test_status_pause_resume_stop_and_health(self):
        assert chat_api.autonomy_status()["state"] == "idle"
        assert chat_api.autonomy_pause()["state"] == "paused"
        assert chat_api.autonomy_resume()["state"] == "idle"
        assert health_api.health()["checks"]["autonomy"]["status"] == "ready"
        assert chat_api.autonomy_stop()["state"] == "stopped"
        assert health_api.health()["checks"]["autonomy"]["status"] == "not_started"

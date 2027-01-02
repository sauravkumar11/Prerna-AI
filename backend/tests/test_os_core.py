"""Tests for Prerna Core v2.0 kernel facade (`agent.os_core`)."""

from __future__ import annotations

from pathlib import Path

import pytest

import tools  # noqa: F401 - ensure built-in tools are registered
from agent.autonomy import reset_autonomous_runner
from agent.goal_engine import reset_goal_engine
from agent.os_core import CORE_VERSION, reset_os
from agent.plugins import reset_plugin_manager
from agent.world_state import reset_world_state
from app.api import chat as chat_api
from app.api import health as health_api


@pytest.fixture(autouse=True)
def _isolated_os(tmp_path: Path):
    eng = reset_goal_engine(tmp_path / "goals.json")
    reset_plugin_manager(tmp_path / "plugins")
    reset_autonomous_runner(goal_engine=eng)
    reset_world_state()
    os_core = reset_os()
    yield os_core
    reset_os()
    reset_autonomous_runner()


class TestPrernaOS:
    def test_boot_status_overview_and_shutdown(self):
        os_core = reset_os()
        assert os_core.version == CORE_VERSION == "2.0.0"
        assert os_core.booted is False

        boot_info = os_core.boot()
        assert boot_info["booted"] is True
        assert boot_info["version"] == "2.0.0"
        assert boot_info["capabilities_total"] > 0
        assert os_core.booted is True

        status = chat_api.os_status()
        assert status["version"] == "2.0.0"
        assert status["booted"] is True
        assert set(status["subsystems"].keys()) == {
            "event_bus",
            "world_state",
            "capabilities",
            "plugins",
            "memory",
            "goals",
            "vision",
            "autonomy",
        }

        overview = chat_api.os_overview()
        assert "world_state" in overview
        assert "active_goals" in overview
        assert "domains" in overview
        assert "plugins" in overview

        health_res = health_api.health()
        assert health_res["version"] == "2.0.0"

        shut_info = os_core.shutdown()
        assert shut_info["booted"] is False
        assert os_core.booted is False

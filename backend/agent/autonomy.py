"""
Autonomous Execution (Prerna Core v1.9)
=======================================
Bounded, confirmation-safe runner that orchestrates pending goals from
`agent.goal_engine.GoalEngine` under explicit policy limits and
pause/resume/stop controls.

Design principles:
  - Never runs automatically at startup without explicit caller invocation.
  - Never bypasses confirmation gates: `allow_dangerous` defaults to False,
    so any dangerous step halts in `waiting_confirmation` for human approval.
  - Thread-safe with hard tick budgets (`max_ticks_per_session`) and an
    immediate kill switch (`stop()`).
"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from agent.goal_engine import Goal, GoalEngine, get_goal_engine
from utils.logger import get_logger

logger = get_logger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class AutonomousPolicy:
    """Safety and pacing limits for autonomous execution."""

    max_goals_per_tick: int = 1
    max_ticks_per_session: int = 50
    allow_dangerous: bool = False
    priority_order: Tuple[str, ...] = ("high", "normal", "low")

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["priority_order"] = list(self.priority_order)
        return data


class AutonomousRunner:
    """Bounded orchestrator for pending goals in `GoalEngine`."""

    def __init__(
        self,
        goal_engine: Optional[GoalEngine] = None,
        policy: Optional[AutonomousPolicy] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._goal_engine = goal_engine
        self._policy = policy or AutonomousPolicy()
        self._state: str = "idle"  # "idle" | "running" | "paused" | "stopped"
        self._ticks: int = 0
        self._goals_processed: int = 0
        self._last_tick_at: Optional[str] = None
        self._last_result: Optional[Dict[str, Any]] = None

    def _engine(self) -> GoalEngine:
        return self._goal_engine if self._goal_engine is not None else get_goal_engine()

    # ── Lifecycle controls ──────────────────────────────────────────────

    def pause(self) -> Dict[str, Any]:
        with self._lock:
            if self._state != "stopped":
                self._state = "paused"
            return self.status()

    def resume(self) -> Dict[str, Any]:
        with self._lock:
            if self._state == "stopped":
                return self.status()
            self._state = "idle"
            return self.status()

    def stop(self) -> Dict[str, Any]:
        """Kill switch: halts all future autonomous ticks."""
        with self._lock:
            self._state = "stopped"
            return self.status()

    def reset_state(self) -> Dict[str, Any]:
        """Re-arm runner after a stop (used by tests or explicit reset)."""
        with self._lock:
            self._state = "idle"
            self._ticks = 0
            self._goals_processed = 0
            self._last_tick_at = None
            self._last_result = None
            return self.status()

    # ── Goal selection & tick execution ─────────────────────────────────

    def select_next_goal(self) -> Optional[Goal]:
        """Pick the highest-priority pending goal (oldest first on ties)."""
        pending = self._engine().list_goals(status="pending", limit=100)
        if not pending:
            return None
        rank = {p: idx for idx, p in enumerate(self._policy.priority_order)}
        # list_goals() returns newest-first; sort ascending by (priority_rank, created_at).
        pending.sort(key=lambda g: (rank.get(g.priority, len(rank)), g.created_at))
        return pending[0]

    def run_tick(
        self,
        model: Any,
        contacts: Dict[str, Any],
        recent_turns: List[Dict[str, Any]],
        active_window: Optional[Dict[str, Any]],
        session_state: Optional[Dict[str, Any]],
        *,
        world_state: Optional[Dict[str, Any]] = None,
        confirmed: bool = False,
    ) -> Dict[str, Any]:
        """Execute up to `max_goals_per_tick` pending goals safely."""
        with self._lock:
            if self._state in ("paused", "stopped"):
                return {"executed": False, "reason": self._state, "goals": []}
            if self._ticks >= self._policy.max_ticks_per_session:
                self._state = "paused"
                return {"executed": False, "reason": "tick_budget_exhausted", "goals": []}
            self._state = "running"

        effective_confirmed = bool(confirmed and self._policy.allow_dangerous)
        outcomes: List[Dict[str, Any]] = []
        try:
            for _ in range(max(1, self._policy.max_goals_per_tick)):
                goal = self.select_next_goal()
                if goal is None:
                    break
                updated, result = self._engine().run_tracked_goal(
                    goal.id,
                    model,
                    contacts,
                    recent_turns,
                    active_window,
                    session_state,
                    confirmed=effective_confirmed,
                    world_state=world_state,
                )
                outcomes.append({
                    "goal_id": updated.id,
                    "title": updated.title,
                    "status": updated.status,
                    "success": result.success,
                    "message": result.message,
                })
                if updated.status == "waiting_confirmation":
                    break
        finally:
            with self._lock:
                self._ticks += 1
                self._goals_processed += len(outcomes)
                self._last_tick_at = _now_iso()
                summary = {
                    "executed": bool(outcomes),
                    "reason": "ok" if outcomes else "no_pending_goals",
                    "goals": outcomes,
                    "tick": self._ticks,
                }
                self._last_result = summary
                if self._state == "running":
                    self._state = "idle"

        return summary

    # ── Status & observability ──────────────────────────────────────────

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "ticks": self._ticks,
                "max_ticks_per_session": self._policy.max_ticks_per_session,
                "goals_processed": self._goals_processed,
                "last_tick_at": self._last_tick_at,
                "last_result": self._last_result,
                "policy": self._policy.to_dict(),
            }

    def health_summary(self) -> Dict[str, Any]:
        with self._lock:
            status = "ready" if self._state != "stopped" else "not_started"
            return {
                "status": status,
                "state": self._state,
                "ticks": self._ticks,
                "goals_processed": self._goals_processed,
            }


_runner: Optional[AutonomousRunner] = None
_runner_lock = threading.Lock()


def get_autonomous_runner() -> AutonomousRunner:
    global _runner
    if _runner is None:
        with _runner_lock:
            if _runner is None:
                _runner = AutonomousRunner()
    return _runner


def reset_autonomous_runner(
    goal_engine: Optional[GoalEngine] = None,
    policy: Optional[AutonomousPolicy] = None,
) -> AutonomousRunner:
    global _runner
    with _runner_lock:
        _runner = AutonomousRunner(goal_engine=goal_engine, policy=policy)
        return _runner

"""
Goal Engine (Prerna Core v1.7)
=============================
Structured, persistent goal tracking layered cleanly over `agent.goal_loop`,
`agent.event_bus`, `agent.world_state`, and `memory.store.JsonStore`.

Design principles:
  - Preserves `agent.goal_loop.run_goal()` unchanged for existing callers.
  - Never auto-bypasses confirmation gates — a goal requiring confirmation
    transitions to `waiting_confirmation` until the user explicitly confirms.
  - Persists goals atomically in `goals.json` via `JsonStore` so active and
    recent goals survive restarts with corrupt-file recovery.
  - Publishes `EventType.TASK_COMPLETED` on terminal transitions (`completed`,
    `failed`, `cancelled`) so `WorldState` stays synchronized automatically.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from agent.event_bus import EventBus, get_event_bus
from agent.events import Event, EventType
from agent.goal_loop import run_goal
from agent.registry import ToolResult
from config.settings import MEMORY_DIR
from memory.store import JsonStore
from utils.logger import get_logger

logger = get_logger(__name__)

GOALS_FILE: Path = MEMORY_DIR / "goals.json"

_MAX_GOALS = 100
_VALID_PRIORITIES = {"low", "normal", "high"}
_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_ACTIVE_STATUSES = {"pending", "in_progress", "waiting_confirmation"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Goal:
    """Persistent goal record."""

    id: str
    title: str
    description: str = ""
    status: str = "pending"
    priority: str = "normal"
    steps: List[Dict[str, Any]] = field(default_factory=list)
    attempts: int = 0
    max_attempts: int = 3
    last_error: Optional[str] = None
    last_message: Optional[str] = None
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    completed_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "Goal":
        return cls(
            id=str(raw["id"]),
            title=str(raw["title"]),
            description=str(raw.get("description") or ""),
            status=str(raw.get("status") or "pending"),
            priority=str(raw.get("priority") or "normal"),
            steps=list(raw.get("steps") or []),
            attempts=int(raw.get("attempts") or 0),
            max_attempts=int(raw.get("max_attempts") or 3),
            last_error=raw.get("last_error"),
            last_message=raw.get("last_message"),
            created_at=str(raw.get("created_at") or _now_iso()),
            updated_at=str(raw.get("updated_at") or _now_iso()),
            completed_at=raw.get("completed_at"),
        )


def _prune_goals(goals: List[Dict[str, Any]], max_items: int = _MAX_GOALS) -> List[Dict[str, Any]]:
    """Keep active goals first; prune oldest terminal goals when over limit."""
    if len(goals) <= max_items:
        return goals
    active = [g for g in goals if g.get("status") not in _TERMINAL_STATUSES]
    terminal = [g for g in goals if g.get("status") in _TERMINAL_STATUSES]
    keep_terminal = max(0, max_items - len(active))
    kept = active + (terminal[-keep_terminal:] if keep_terminal > 0 else [])
    return kept[-max_items:]


class GoalEngine:
    """Thread-safe, JsonStore-backed manager for tracked goals."""

    def __init__(
        self,
        goals_file: Optional[Path] = None,
        bus: Optional[EventBus] = None,
    ) -> None:
        self._goals_file = goals_file
        self._bus = bus or get_event_bus()
        self._lock = threading.RLock()
        self._store = JsonStore(
            lambda: self._goals_file if self._goals_file is not None else GOALS_FILE,
            list,
            list,
            indent=2,
        )

    def _emit_task_completed(self, goal: Goal) -> None:
        self._bus.publish(
            Event(
                EventType.TASK_COMPLETED,
                payload={
                    "goal_id": goal.id,
                    "task": goal.title,
                    "status": goal.status,
                    "success": goal.status == "completed",
                },
                source="goal_engine",
            )
        )

    def create_goal(
        self,
        title: str,
        *,
        description: str = "",
        priority: str = "normal",
        steps: Optional[List[Dict[str, Any]]] = None,
        max_attempts: int = 3,
    ) -> Goal:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Goal title cannot be empty")
        norm_priority = priority.strip().lower() if priority else "normal"
        if norm_priority not in _VALID_PRIORITIES:
            raise ValueError(f"Priority must be one of {sorted(_VALID_PRIORITIES)}")

        goal = Goal(
            id=uuid.uuid4().hex[:10],
            title=clean_title,
            description=(description or "").strip(),
            status="pending",
            priority=norm_priority,
            steps=list(steps or []),
            max_attempts=max(1, int(max_attempts)),
        )

        def _mutate(goals: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            goals.append(goal.to_dict())
            return _prune_goals(goals)

        with self._lock:
            self._store.update(_mutate)
        return goal

    def get_goal(self, goal_id: str) -> Optional[Goal]:
        with self._lock:
            for raw in self._store.read():
                if raw.get("id") == goal_id:
                    return Goal.from_dict(raw)
        return None

    def list_goals(self, *, status: Optional[str] = None, limit: int = 25) -> List[Goal]:
        status_l = status.strip().lower() if status else None
        with self._lock:
            raw_goals = self._store.read()
        goals = [
            Goal.from_dict(g)
            for g in reversed(raw_goals)
            if not status_l or str(g.get("status", "")).lower() == status_l
        ]
        return goals[: max(1, limit)]

    def start_goal(self, goal_id: str) -> Optional[Goal]:
        updated_goal: Optional[Goal] = None

        def _mutate(goals: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            nonlocal updated_goal
            for raw in goals:
                if raw.get("id") == goal_id:
                    if raw.get("status") not in _TERMINAL_STATUSES:
                        raw["status"] = "in_progress"
                        raw["updated_at"] = _now_iso()
                    updated_goal = Goal.from_dict(raw)
                    break
            return goals

        with self._lock:
            self._store.update(_mutate)
        return updated_goal

    def record_attempt(
        self,
        goal_id: str,
        *,
        success: bool,
        message: str = "",
        requires_confirmation: bool = False,
        steps: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Goal]:
        updated_goal: Optional[Goal] = None
        became_terminal = False

        def _mutate(goals: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            nonlocal updated_goal, became_terminal
            for raw in goals:
                if raw.get("id") != goal_id:
                    continue
                was_terminal = raw.get("status") in _TERMINAL_STATUSES
                raw["attempts"] = int(raw.get("attempts") or 0) + 1
                raw["last_message"] = message
                raw["updated_at"] = _now_iso()
                if steps is not None:
                    raw["steps"] = list(steps)

                if was_terminal:
                    updated_goal = Goal.from_dict(raw)
                    break

                if requires_confirmation:
                    raw["status"] = "waiting_confirmation"
                    raw["last_error"] = None
                elif success:
                    raw["status"] = "completed"
                    raw["last_error"] = None
                    raw["completed_at"] = _now_iso()
                    became_terminal = True
                else:
                    raw["last_error"] = message
                    if raw["attempts"] >= int(raw.get("max_attempts") or 3):
                        raw["status"] = "failed"
                        raw["completed_at"] = _now_iso()
                        became_terminal = True
                    else:
                        raw["status"] = "in_progress"

                updated_goal = Goal.from_dict(raw)
                break
            return goals

        with self._lock:
            self._store.update(_mutate)

        if became_terminal and updated_goal is not None:
            self._emit_task_completed(updated_goal)
        return updated_goal

    def cancel_goal(self, goal_id: str) -> Optional[Goal]:
        updated_goal: Optional[Goal] = None
        became_terminal = False

        def _mutate(goals: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            nonlocal updated_goal, became_terminal
            for raw in goals:
                if raw.get("id") != goal_id:
                    continue
                if raw.get("status") not in _TERMINAL_STATUSES:
                    raw["status"] = "cancelled"
                    raw["updated_at"] = _now_iso()
                    raw["completed_at"] = _now_iso()
                    became_terminal = True
                updated_goal = Goal.from_dict(raw)
                break
            return goals

        with self._lock:
            self._store.update(_mutate)

        if became_terminal and updated_goal is not None:
            self._emit_task_completed(updated_goal)
        return updated_goal

    def run_tracked_goal(
        self,
        goal_id: str,
        model: Any,
        contacts: Dict[str, Any],
        recent_turns: List[Dict[str, Any]],
        active_window: Optional[Dict[str, Any]],
        session_state: Optional[Dict[str, Any]],
        *,
        confirmed: bool = False,
        world_state: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Goal, ToolResult]:
        """Execute a tracked goal through `agent.goal_loop.run_goal()`."""
        goal = self.start_goal(goal_id)
        if goal is None:
            raise KeyError(f"Goal '{goal_id}' not found")

        message = goal.description or goal.title
        remaining = max(1, goal.max_attempts - goal.attempts)
        if world_state is not None:
            result = run_goal(
                message,
                model,
                contacts,
                recent_turns,
                active_window,
                session_state,
                confirmed=confirmed,
                max_iterations=remaining,
                world_state=world_state,
            )
        else:
            result = run_goal(
                message,
                model,
                contacts,
                recent_turns,
                active_window,
                session_state,
                confirmed=confirmed,
                max_iterations=remaining,
            )

        needs_confirm = bool(result.data and result.data.get("requires_confirmation"))
        updated = self.record_attempt(
            goal_id,
            success=result.success,
            message=result.message,
            requires_confirmation=needs_confirm,
        )
        return (updated or goal), result

    def health_summary(self) -> Dict[str, Any]:
        with self._lock:
            raw_goals = self._store.read()
        active = sum(1 for g in raw_goals if g.get("status") in _ACTIVE_STATUSES)
        completed = sum(1 for g in raw_goals if g.get("status") == "completed")
        failed = sum(1 for g in raw_goals if g.get("status") == "failed")
        cancelled = sum(1 for g in raw_goals if g.get("status") == "cancelled")
        return {
            "status": "ready",
            "total": len(raw_goals),
            "active": active,
            "completed": completed,
            "failed": failed,
            "cancelled": cancelled,
        }


_goal_engine: Optional[GoalEngine] = None
_goal_engine_lock = threading.Lock()


def get_goal_engine() -> GoalEngine:
    global _goal_engine
    if _goal_engine is None:
        with _goal_engine_lock:
            if _goal_engine is None:
                _goal_engine = GoalEngine()
    return _goal_engine


def reset_goal_engine(goals_file: Optional[Path] = None) -> GoalEngine:
    global _goal_engine
    with _goal_engine_lock:
        _goal_engine = GoalEngine(goals_file=goals_file)
        return _goal_engine

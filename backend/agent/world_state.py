"""
World State (Prerna Core v1.3)
==============================
Structured, event-driven, in-memory model of Prerna's live desktop and
execution environment ("what is true right now").

Design principles:
  - Subscribes to v1.2's Event Bus (`agent.event_bus`) rather than requiring
    every tool to know about World State directly.
  - Thread-safe via `threading.RLock`; `snapshot()` returns a deep copy so
    callers cannot accidentally mutate internal state.
  - Strictly transient (not persisted to disk), matching `agent.session` —
    desktop state is stale across backend restarts.
  - Fully backward compatible with `agent.session.get_session_state()`.
"""

from __future__ import annotations

import copy
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from agent.event_bus import EventBus, get_event_bus
from agent.events import Event, EventType
from utils.logger import get_logger

logger = get_logger(__name__)

_MAX_COMPLETED_TASKS = 10


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _initial_state() -> Dict[str, Any]:
    now = _now_iso()
    return {
        "active_window": {
            "title": None,
            "process": None,
            "updated_at": None,
        },
        "focus": {
            "current_app": None,
            "browser_tab": None,
            "whatsapp_chat": None,
            "folder": None,
            "document": None,
        },
        "media": {
            "song": None,
            "app": None,
            "state": None,
        },
        "artifacts": {
            "last_screenshot": None,
            "last_photo": None,
        },
        "tasks": {
            "current_task": None,
            "pending_tasks": [],
            "completed_tasks": [],
            "last_action": None,
        },
        "voice": {
            "speaking": False,
            "last_emotion": "CALM",
        },
        "meta": {
            "started_at": now,
            "last_updated_at": now,
            "event_count": 0,
            "last_command": None,
            "last_plan_steps": [],
        },
    }


class WorldStateStore:
    """Thread-safe container for Prerna's live World State."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state: Dict[str, Any] = _initial_state()

    def reset(self) -> None:
        """Reset all tracked state (for tests or a fresh session)."""
        with self._lock:
            self._state = _initial_state()

    def snapshot(self) -> Dict[str, Any]:
        """Return a deep copy of the current World State."""
        with self._lock:
            return copy.deepcopy(self._state)

    def _touch_locked(self, increment_events: bool = True) -> None:
        self._state["meta"]["last_updated_at"] = _now_iso()
        if increment_events:
            self._state["meta"]["event_count"] += 1

    # ── Passive observation ─────────────────────────────────────────────

    def observe_active_window(
        self,
        window_info: Optional[Dict[str, Any]],
        bus: Optional[EventBus] = None,
    ) -> bool:
        """Record the currently focused OS window and emit APPLICATION_FOCUSED
        only if it actually changed. Safe no-op when window_info is empty."""
        if not window_info:
            return False
        title = (window_info.get("title") or "").strip() or None
        process = (window_info.get("process") or "").strip() or None
        if not title and not process:
            return False

        changed = False
        with self._lock:
            aw = self._state["active_window"]
            if aw["title"] != title or aw["process"] != process:
                aw["title"] = title
                aw["process"] = process
                aw["updated_at"] = _now_iso()
                self._touch_locked(increment_events=False)
                changed = True

        if changed:
            target_bus = bus or get_event_bus()
            target_bus.publish(
                Event(
                    EventType.APPLICATION_FOCUSED,
                    payload={"title": title, "process": process},
                    source="world_state",
                )
            )
        return changed

    # ── Event Bus subscriptions ─────────────────────────────────────────

    def subscribe_to_bus(self, bus: Optional[EventBus] = None) -> None:
        """Subscribe World State handlers to `bus` (idempotent)."""
        target_bus = bus or get_event_bus()
        bindings = (
            (EventType.USER_COMMAND, self._on_user_command),
            (EventType.PLAN_CREATED, self._on_plan_created),
            (EventType.TOOL_EXECUTED, self._on_tool_executed),
            (EventType.TOOL_FAILED, self._on_tool_failed),
            (EventType.TASK_COMPLETED, self._on_task_completed),
            (EventType.APPLICATION_FOCUSED, self._on_application_focused),
            (EventType.BROWSER_OPENED, self._on_browser_opened),
            (EventType.VOICE_STARTED, self._on_voice_started),
            (EventType.VOICE_STOPPED, self._on_voice_stopped),
            (EventType.MEMORY_UPDATED, self._on_memory_updated),
        )
        for event_type, handler in bindings:
            target_bus.subscribe(event_type, handler)

    def _on_user_command(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        message = payload.get("message")
        with self._lock:
            if message:
                self._state["meta"]["last_command"] = str(message)
            self._touch_locked()

    def _on_plan_created(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        steps = payload.get("steps") or []
        summary = [
            f"{s.get('tool')}.{(s.get('args') or {}).get('action', '')}".rstrip(".")
            for s in steps
            if isinstance(s, dict) and s.get("tool")
        ]
        with self._lock:
            self._state["meta"]["last_plan_steps"] = summary
            real_steps = [s for s in summary if s != "chat"]
            if len(real_steps) > 1:
                self._state["tasks"]["current_task"] = " then ".join(real_steps)
            self._touch_locked()

    def _on_tool_executed(self, event: Event) -> None:
        self._record_tool_outcome(event, success=True)

    def _on_tool_failed(self, event: Event) -> None:
        self._record_tool_outcome(event, success=False)

    def _record_tool_outcome(self, event: Event, *, success: bool) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        tool = payload.get("tool") or ""
        action = payload.get("action") or ""
        args = payload.get("args") or {}
        data = payload.get("data") or {}
        message = payload.get("message") or ""

        with self._lock:
            self._state["tasks"]["last_action"] = {
                "tool": tool,
                "action": action,
                "success": success,
                "message": str(message)[:200],
                "timestamp": _now_iso(),
            }
            if success:
                extractor = _TOOL_EXTRACTORS.get(tool)
                if extractor is not None:
                    extractor(self._state, action, args, data)
            self._touch_locked()

    def _on_task_completed(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        task = payload.get("task") or "task"
        success = bool(payload.get("success", True))
        label = task if success else f"{task} (failed)"
        with self._lock:
            if self._state["tasks"]["current_task"] == task:
                self._state["tasks"]["current_task"] = None
            completed = self._state["tasks"]["completed_tasks"]
            completed.append(label)
            self._state["tasks"]["completed_tasks"] = completed[-_MAX_COMPLETED_TASKS:]
            self._touch_locked()

    def _on_application_focused(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        title = payload.get("title")
        process = payload.get("process")
        with self._lock:
            aw = self._state["active_window"]
            if title:
                aw["title"] = title
            if process:
                aw["process"] = process
            aw["updated_at"] = _now_iso()
            self._touch_locked()

    def _on_browser_opened(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        tab = payload.get("url") or payload.get("site") or payload.get("tab")
        with self._lock:
            self._state["focus"]["current_app"] = "Browser"
            if tab:
                self._state["focus"]["browser_tab"] = str(tab)
            self._touch_locked()

    def _on_voice_started(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        emotion = payload.get("emotion")
        with self._lock:
            self._state["voice"]["speaking"] = True
            if emotion:
                self._state["voice"]["last_emotion"] = str(emotion).upper()
            self._touch_locked()

    def _on_voice_stopped(self, event: Event) -> None:
        with self._lock:
            self._state["voice"]["speaking"] = False
            self._touch_locked()

    def _on_memory_updated(self, event: Event) -> None:
        with self._lock:
            self._touch_locked()

    # ── Views / Formatting ──────────────────────────────────────────────

    def to_planner_summary(self) -> str:
        """Compact, deterministic summary of current World State for prompts."""
        snap = self.snapshot()
        lines: List[str] = []
        aw = snap["active_window"]
        if aw.get("title"):
            lines.append(f"Active window: {aw['title']} ({aw.get('process') or '?'})")

        focus = snap["focus"]
        if focus.get("current_app"):
            lines.append(f"Current app in use: {focus['current_app']}")
        if focus.get("browser_tab"):
            lines.append(f"Last browser tab/site: {focus['browser_tab']}")
        if focus.get("whatsapp_chat"):
            lines.append(f"Open WhatsApp chat: {focus['whatsapp_chat']}")
        if focus.get("folder"):
            lines.append(f"Last folder/project touched: {focus['folder']}")
        if focus.get("document"):
            lines.append(f"Last file touched: {focus['document']}")

        media = snap["media"]
        if media.get("song"):
            state_part = f" [{media['state']}]" if media.get("state") else ""
            lines.append(f"Media: {media['song']}{state_part}")

        artifacts = snap["artifacts"]
        if artifacts.get("last_screenshot"):
            lines.append(f"Last screenshot saved at: {artifacts['last_screenshot']}")
        if artifacts.get("last_photo"):
            lines.append(f"Last photo saved at: {artifacts['last_photo']}")

        tasks = snap["tasks"]
        if tasks.get("current_task"):
            lines.append(f"In-progress multi-step task: {tasks['current_task']}")
        last_action = tasks.get("last_action")
        if last_action:
            status = "succeeded" if last_action.get("success") else "failed"
            lines.append(f"Last action: {last_action.get('tool')}.{last_action.get('action')} ({status})")

        return "\n".join(lines) if lines else "(nothing tracked yet this session)"

    def health_summary(self) -> Dict[str, Any]:
        """Lightweight read-only status for /health."""
        with self._lock:
            return {
                "status": "ready",
                "event_count": self._state["meta"]["event_count"],
                "last_updated_at": self._state["meta"]["last_updated_at"],
                "active_app": self._state["focus"]["current_app"],
                "active_window": self._state["active_window"]["title"],
            }


# ── Per-tool state extractors (conservative — never guess) ──────────────────

def _extract_youtube(state: Dict[str, Any], action: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
    state["focus"]["current_app"] = "YouTube"
    state["media"]["app"] = "YouTube"
    title = data.get("title") or args.get("query")
    if action in ("search", "play_first_result") and title:
        state["media"]["song"] = title
        state["media"]["state"] = "playing"
    elif action == "play_pause":
        prev = state["media"]["state"]
        state["media"]["state"] = "paused" if prev == "playing" else "playing"
    elif action in ("next", "previous"):
        state["media"]["state"] = "playing"


def _extract_whatsapp(state: Dict[str, Any], action: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
    state["focus"]["current_app"] = "WhatsApp"
    contact = args.get("contact")
    if action in ("send_message", "voice_call", "video_call", "open_chat", "read_messages") and contact:
        state["focus"]["whatsapp_chat"] = contact


def _extract_vscode(state: Dict[str, Any], action: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
    state["focus"]["current_app"] = "VS Code"
    if args.get("path"):
        state["focus"]["folder"] = args["path"]


def _extract_browser(state: Dict[str, Any], action: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
    state["focus"]["current_app"] = "Browser"
    tab = args.get("site") or args.get("url") or args.get("query")
    if tab:
        state["focus"]["browser_tab"] = tab


def _extract_file(state: Dict[str, Any], action: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
    if action in ("create", "append", "open") and args.get("path"):
        state["focus"]["document"] = args["path"]


def _extract_notepad(state: Dict[str, Any], action: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
    state["focus"]["current_app"] = "Notepad"
    if data.get("path"):
        state["focus"]["document"] = data["path"]


def _extract_camera(state: Dict[str, Any], action: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
    state["focus"]["current_app"] = "Camera"
    # Store ONLY confirmed file path (never a folder-level guess like saved_to).
    if data.get("path"):
        state["artifacts"]["last_photo"] = data["path"]


def _extract_screenshot(state: Dict[str, Any], action: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
    if data.get("path"):
        state["artifacts"]["last_screenshot"] = data["path"]


_TOOL_EXTRACTORS: Dict[str, Callable[[Dict[str, Any], str, Dict[str, Any], Dict[str, Any]], None]] = {
    "youtube": _extract_youtube,
    "whatsapp": _extract_whatsapp,
    "vscode": _extract_vscode,
    "coding": _extract_vscode,
    "browser": _extract_browser,
    "file": _extract_file,
    "notepad": _extract_notepad,
    "camera": _extract_camera,
    "screenshot": _extract_screenshot,
}


# ── Process-wide singleton ──────────────────────────────────────────────────

_world_state: Optional[WorldStateStore] = None
_world_state_lock = threading.Lock()


def get_world_state() -> WorldStateStore:
    """Return the process-wide WorldStateStore, subscribed to the Event Bus."""
    global _world_state
    if _world_state is None:
        with _world_state_lock:
            if _world_state is None:
                store = WorldStateStore()
                store.subscribe_to_bus(get_event_bus())
                _world_state = store
    return _world_state


def reset_world_state() -> WorldStateStore:
    """Reset the singleton (primarily for tests) and ensure bus subscription."""
    store = get_world_state()
    store.reset()
    store.subscribe_to_bus(get_event_bus())
    return store

"""
Mood State (v1.6 Refactored)
============================
Persistent, decaying emotional context — the functional difference between
"she picked a mood-tag for this one reply" and "she's actually been in a
mood, and she remembers why."

v1.6 refactor:
- Delegates persistence & read-modify-write locking to `memory.store.JsonStore`
  so concurrent mood/event updates are atomic and corrupt mood_state.json files
  are backed up cleanly.
- Emits `EventType.MEMORY_UPDATED` when mood or events change.
"""

from __future__ import annotations

import copy
import time
from typing import Any, Dict, List, Optional

from config.settings import MEMORY_DIR
from memory.store import JsonStore, emit_memory_updated
from utils.logger import get_logger

logger = get_logger(__name__)

MOOD_FILE = MEMORY_DIR / "mood_state.json"

_VALENCE_HALF_LIFE_H = 6.0
_ENERGY_HALF_LIFE_H = 4.0
_CLOSENESS_HALF_LIFE_H = 24.0 * 14

_MAX_EVENTS = 25
_EVENT_STALE_DAYS = 10

_TAG_DELTAS: Dict[str, tuple[float, float]] = {
    "EXCITED":   (0.15, 0.20),
    "PLAYFUL":   (0.10, 0.10),
    "CARING":    (0.05, -0.02),
    "SAD":       (-0.15, -0.15),
    "ANGRY":     (-0.10, 0.10),
    "SHY":       (0.02, -0.05),
    "SURPRISED": (0.05, 0.15),
    "CALM":      (0.0, -0.05),
}

_DEFAULT_STATE: Dict[str, Any] = {
    "valence": 0.0,
    "energy": 0.0,
    "closeness": 0.1,
    "last_interaction_ts": None,
    "events": [],
}


def _default_state() -> Dict[str, Any]:
    return copy.deepcopy(_DEFAULT_STATE)


_mood_store = JsonStore(lambda: MOOD_FILE, dict, _default_state, indent=2)


def _merge_defaults(data: Dict[str, Any]) -> Dict[str, Any]:
    merged = {**_default_state(), **data}
    events = data.get("events")
    merged["events"] = list(events) if isinstance(events, list) else []
    return merged


def _load() -> Dict[str, Any]:
    return _merge_defaults(_mood_store.read())


def _save(state: Dict[str, Any]) -> None:
    _mood_store.write(state)


def _decay_value(value: float, hours_elapsed: float, half_life_h: float, floor: float = 0.0) -> float:
    """Exponential decay of `value` toward `floor` over `hours_elapsed`."""
    if hours_elapsed <= 0 or half_life_h <= 0:
        return value
    decay_factor = 0.5 ** (hours_elapsed / half_life_h)
    return floor + (value - floor) * decay_factor


def _apply_decay(state: Dict[str, Any]) -> Dict[str, Any]:
    now = time.time()
    last_ts = state.get("last_interaction_ts")
    if last_ts:
        hours = (now - last_ts) / 3600.0
        state["valence"] = round(_decay_value(state["valence"], hours, _VALENCE_HALF_LIFE_H), 4)
        state["energy"] = round(_decay_value(state["energy"], hours, _ENERGY_HALF_LIFE_H), 4)
        state["closeness"] = round(
            _decay_value(state["closeness"], hours, _CLOSENESS_HALF_LIFE_H, floor=0.05), 4
        )
    return state


def get_mood() -> Dict[str, Any]:
    """Current mood, with time-decay already applied."""
    return _apply_decay(_load())


def update_from_tag(tag: str, closeness_bump: float = 0.01) -> Dict[str, Any]:
    """Nudge mood atomically after Prerna's reply used a given emotion tag."""
    dv, de = _TAG_DELTAS.get((tag or "").upper(), (0.0, 0.0))

    def _mutate(raw: Dict[str, Any]) -> Dict[str, Any]:
        state = _apply_decay(_merge_defaults(raw))
        state["valence"] = max(-1.0, min(1.0, state["valence"] + dv))
        state["energy"] = max(-1.0, min(1.0, state["energy"] + de))
        state["closeness"] = max(0.0, min(1.0, state["closeness"] + closeness_bump))
        state["last_interaction_ts"] = time.time()
        return state

    updated = _mood_store.update(_mutate)
    emit_memory_updated("mood", {"tag": (tag or "").upper()})
    return updated


def remember_event(text: str) -> None:
    """Record a notable emotional event atomically."""
    if not text or not text.strip():
        return
    clean = text.strip()

    def _mutate(raw: Dict[str, Any]) -> Dict[str, Any]:
        state = _merge_defaults(raw)
        events: List[Dict[str, Any]] = state["events"]
        events.append({"text": clean, "created_ts": time.time(), "resolved": False})
        state["events"] = events[-_MAX_EVENTS:]
        return state

    _mood_store.update(_mutate)
    emit_memory_updated("mood_event", {"action": "remember"})
    logger.info("Mood: remembered event — %s", clean)


def resolve_event(index_or_text: Any) -> None:
    """Mark an event resolved atomically so it stops surfacing as a follow-up."""

    def _mutate(raw: Dict[str, Any]) -> Dict[str, Any]:
        state = _merge_defaults(raw)
        events = state["events"]
        if isinstance(index_or_text, int):
            if 0 <= index_or_text < len(events):
                events[index_or_text]["resolved"] = True
        else:
            for ev in events:
                if ev.get("text") == index_or_text:
                    ev["resolved"] = True
        return state

    _mood_store.update(_mutate)
    emit_memory_updated("mood_event", {"action": "resolve"})


def get_open_events(max_items: int = 3) -> List[str]:
    """Unresolved, not-too-stale events — most recent first."""
    state = _load()
    now = time.time()
    cutoff = now - (_EVENT_STALE_DAYS * 86400)
    open_events = [
        ev["text"] for ev in reversed(state.get("events", []))
        if not ev.get("resolved") and ev.get("created_ts", 0) >= cutoff
    ]
    return open_events[:max_items]


def describe_mood(state: Optional[Dict[str, Any]] = None) -> str:
    """Short natural-language mood summary for the prompt."""
    state = state or get_mood()
    v, e, c = state["valence"], state["energy"], state["closeness"]

    if v > 0.3:
        tone = "warm and upbeat"
    elif v < -0.3:
        tone = "a little heavy, gentler than usual"
    else:
        tone = "even-keeled"

    if e > 0.3:
        energy_desc = "high energy"
    elif e < -0.3:
        energy_desc = "low energy, subdued"
    else:
        energy_desc = "normal energy"

    closeness_desc = "still getting to know him" if c < 0.25 else (
        "comfortably familiar" if c < 0.6 else "very close, long-standing rapport"
    )

    return f"{tone}, {energy_desc}; {closeness_desc} (valence={v:+.2f}, energy={e:+.2f}, closeness={c:.2f})"

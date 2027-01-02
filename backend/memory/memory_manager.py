"""
Memory Manager (v1.6 Refactored)
================================
Everything Prerna remembers, split into a few kinds of memory:

- Long-term memory   -> memory.json (profile, contacts, habits, preferences)
- Activity memory    -> activity_log.json (every tool call, success/fail)
- Short-term memory  -> in-process ring buffer of the current session
- Conversation memory-> rolling log of recent chat turns (persisted)
- Emotion memory     -> last emotion tag Prerna used, so tone stays consistent
- Context memory     -> get_context() merges all of the above into one dict

v1.6 refactor:
- Delegates persistence & read-modify-write locking to `memory.store.JsonStore`
  so concurrent `/chat` requests cannot lose activity logs, conversation turns,
  or long-term updates.
- Emits `EventType.MEMORY_UPDATED` on mutations via `emit_memory_updated`.
- Adds `search_memory(query, limit)` for keyword-ranked recall across memory.

All public functions and module-level file attributes (`MEMORY_FILE`, `LOG_FILE`,
`CONVERSATION_FILE`) keep their original names and signatures for 100% backward
compatibility.
"""

from __future__ import annotations

import copy
import re
import threading
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional

from config.settings import (
    MAX_ACTIVITY_LOG_ENTRIES,
    MAX_CONVERSATION_TURNS,
    MEMORY_DIR,
)
from memory.store import JsonStore, emit_memory_updated
from utils.logger import get_logger

logger = get_logger(__name__)

MEMORY_FILE = MEMORY_DIR / "memory.json"
LOG_FILE = MEMORY_DIR / "activity_log.json"
CONVERSATION_FILE = MEMORY_DIR / "conversation_log.json"

_DEFAULT_MEMORY: Dict[str, Any] = {
    "profile": {},
    "habits": [],
    "preferences": {},
    "contacts": {},
}

_WORD_RE = re.compile(r"[a-zA-Z0-9_]{2,}")


def _default_memory() -> Dict[str, Any]:
    return copy.deepcopy(_DEFAULT_MEMORY)


_memory_store = JsonStore(
    lambda: MEMORY_FILE,
    dict,
    _default_memory,
    indent=4,
    use_cache=True,
)
_log_store = JsonStore(
    lambda: LOG_FILE,
    list,
    list,
    indent=2,
)
_conversation_store = JsonStore(
    lambda: CONVERSATION_FILE,
    list,
    list,
    indent=2,
)

# Short-term / emotion memory (in-process, resets on backend restart)
_short_term_lock = threading.Lock()
_SHORT_TERM: Deque[Dict[str, Any]] = deque(maxlen=20)
_LAST_EMOTION: str = "CALM"


def _invalidate_cache() -> None:
    _memory_store.invalidate_cache()


# ==========================
# Long-term memory (memory.json)
# ==========================

def load_memory() -> Dict[str, Any]:
    return _memory_store.read()


def save_memory(memory: Dict[str, Any]) -> None:
    _memory_store.write(memory)
    emit_memory_updated("long_term", {"action": "save"})


def get_contact(name: str) -> str:
    memory = load_memory()
    contacts = memory.get("contacts", {})
    for key, value in contacts.items():
        if key.lower() == name.lower():
            return value
    return name


def add_contact(alias: str, real_name: str) -> None:
    def _mutate(mem: Dict[str, Any]) -> Dict[str, Any]:
        mem.setdefault("contacts", {})[alias] = real_name
        return mem

    _memory_store.update(_mutate)
    emit_memory_updated("long_term", {"field": "contacts", "alias": alias})


def remove_contact(alias: str) -> bool:
    removed = False

    def _mutate(mem: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal removed
        contacts = mem.get("contacts", {})
        for key in list(contacts.keys()):
            if key.lower() == alias.lower():
                del contacts[key]
                removed = True
                break
        return mem

    _memory_store.update(_mutate)
    if removed:
        emit_memory_updated("long_term", {"field": "contacts", "removed": alias})
    return removed


def get_profile() -> Dict[str, Any]:
    return load_memory().get("profile", {})


def get_preferences() -> Dict[str, Any]:
    return load_memory().get("preferences", {})


def set_preference(key: str, value: Any) -> None:
    def _mutate(mem: Dict[str, Any]) -> Dict[str, Any]:
        mem.setdefault("preferences", {})[key] = value
        return mem

    _memory_store.update(_mutate)
    emit_memory_updated("long_term", {"field": "preferences", "key": key})


def get_habits() -> Any:
    return load_memory().get("habits", [])


def remember(key: str, value: Any) -> None:
    """Generic long-term memory setter, e.g. remember('projects', [...])."""
    def _mutate(mem: Dict[str, Any]) -> Dict[str, Any]:
        mem[key] = value
        return mem

    _memory_store.update(_mutate)
    emit_memory_updated("long_term", {"field": key})


# ==========================
# Activity memory (activity_log.json)
# ==========================

def log_activity(action: str, success: Optional[bool] = None, details: str = "") -> None:
    entry: Dict[str, Any] = {
        "action": action,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if success is not None:
        entry["success"] = success
    if details:
        entry["details"] = details

    def _mutate(logs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        logs.append(entry)
        return logs[-MAX_ACTIVITY_LOG_ENTRIES:]

    _log_store.update(_mutate)
    emit_memory_updated("activity", {"action": action, "success": success})


def get_recent_actions(n: int = 10) -> List[Dict[str, Any]]:
    logs = _log_store.read()
    return logs[-n:] if n > 0 else []


# ==========================
# Short-term / conversation memory
# ==========================

def add_short_term(role: str, content: str) -> None:
    """Track a turn in the in-process short-term buffer (survives this run only)."""
    with _short_term_lock:
        _SHORT_TERM.append({
            "role": role,
            "content": content,
            "time": datetime.now().isoformat(),
        })


def get_short_term() -> List[Dict[str, Any]]:
    with _short_term_lock:
        return list(_SHORT_TERM)


def add_conversation_turn(role: str, content: str) -> None:
    """Persist a turn to disk so conversation memory survives restarts."""
    add_short_term(role, content)
    turn = {"role": role, "content": content, "time": datetime.now().isoformat()}

    def _mutate(turns: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        turns.append(turn)
        return turns[-MAX_CONVERSATION_TURNS:]

    _conversation_store.update(_mutate)
    emit_memory_updated("conversation", {"role": role})


def get_conversation_history(n: int = 20) -> List[Dict[str, Any]]:
    turns = _conversation_store.read()
    return turns[-n:] if n > 0 else []


# ==========================
# Emotion memory
# ==========================

def set_last_emotion(emotion: str) -> None:
    global _LAST_EMOTION
    with _short_term_lock:
        _LAST_EMOTION = emotion
    emit_memory_updated("emotion", {"emotion": emotion})


def get_last_emotion() -> str:
    with _short_term_lock:
        return _LAST_EMOTION


# ==========================
# Unified search & stats (v1.6)
# ==========================

def _score_text(query_l: str, tokens: set[str], text: str) -> int:
    text_l = text.lower()
    score = 4 if query_l in text_l else 0
    for tok in tokens:
        if tok in text_l:
            score += 2
    return score


def search_memory(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Keyword-ranked search across long-term facts, conversations, activity, and mood events."""
    q = (query or "").strip().lower()
    if not q:
        return []
    tokens = set(_WORD_RE.findall(q)) or {q}
    results: List[Dict[str, Any]] = []

    mem = load_memory()
    for section, value in mem.items():
        if isinstance(value, dict):
            for k, v in value.items():
                text = f"{section}.{k}: {v}"
                score = _score_text(q, tokens, text)
                if score > 0:
                    results.append({"source": "long_term", "key": f"{section}.{k}", "text": str(v), "score": score})
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                text = f"{section}: {item}"
                score = _score_text(q, tokens, text)
                if score > 0:
                    results.append({"source": "long_term", "key": f"{section}[{idx}]", "text": str(item), "score": score})
        elif value is not None:
            text = f"{section}: {value}"
            score = _score_text(q, tokens, text)
            if score > 0:
                results.append({"source": "long_term", "key": section, "text": str(value), "score": score})

    for turn in _conversation_store.read():
        content = str(turn.get("content") or "")
        score = _score_text(q, tokens, content)
        if score > 0:
            results.append({
                "source": "conversation",
                "role": turn.get("role", "?"),
                "text": content,
                "time": turn.get("time"),
                "score": score,
            })

    for act in _log_store.read():
        text = f"{act.get('action', '')} {act.get('details', '')}".strip()
        score = _score_text(q, tokens, text)
        if score > 0:
            results.append({
                "source": "activity",
                "action": act.get("action"),
                "text": text,
                "time": act.get("time"),
                "score": score,
            })

    try:
        from memory import mood_state
        for ev in mood_state._load().get("events", []):
            ev_text = str(ev.get("text") or "")
            score = _score_text(q, tokens, ev_text)
            if score > 0:
                results.append({
                    "source": "mood_event",
                    "resolved": bool(ev.get("resolved")),
                    "text": ev_text,
                    "score": score,
                })
    except Exception:
        pass

    results.sort(key=lambda r: (-r["score"], r.get("source", "")))
    return results[: max(1, limit)]


def get_memory_stats() -> Dict[str, int]:
    """Non-leaky counts for /health reporting."""
    mem = load_memory()
    turns = _conversation_store.read()
    logs = _log_store.read()
    open_events_count = 0
    try:
        from memory import mood_state
        open_events_count = len(mood_state.get_open_events(max_items=25))
    except Exception:
        pass
    return {
        "contacts": len(mem.get("contacts") or {}),
        "conversation_turns": len(turns),
        "activity_entries": len(logs),
        "open_events": open_events_count,
    }


# ==========================
# Context memory - single entry point for prompt building
# ==========================

def get_context() -> Dict[str, Any]:
    """Merge every memory type into one dict, ready to drop into a prompt."""
    memory = load_memory()
    return {
        "profile": memory.get("profile", {}),
        "habits": memory.get("habits", []),
        "preferences": memory.get("preferences", {}),
        "contacts": memory.get("contacts", {}),
        "recent_actions": get_recent_actions(5),
        "last_emotion": get_last_emotion(),
        "short_term": get_short_term(),
    }

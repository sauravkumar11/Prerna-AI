"""
Memory Store Primitives (Prerna Core v1.6)
==========================================
Thread-safe, race-free JSON storage and Event Bus notification helpers shared
by `memory.memory_manager` and `memory.mood_state`.

Key fixes over pre-v1.6 direct file I/O:
  - One `threading.RLock` per store guards the ENTIRE read-modify-write cycle
    (`update()`), preventing concurrent `/chat` requests from dropping log
    entries, conversation turns, or mood updates.
  - Consistent corrupt-file recovery (`<stem>.corrupt-<timestamp>.json`) across
    all memory stores instead of silently swallowing errors.
  - Emits `EventType.MEMORY_UPDATED` lazily via `agent.event_bus`.
"""

from __future__ import annotations

import copy
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Type, TypeVar

from utils.atomic_io import atomic_write_json
from utils.logger import get_logger

logger = get_logger(__name__)

T = TypeVar("T")


def emit_memory_updated(kind: str, details: Optional[Dict[str, Any]] = None) -> None:
    """Publish `EventType.MEMORY_UPDATED` on the Event Bus (best-effort)."""
    try:
        from agent.event_bus import get_event_bus
        from agent.events import Event, EventType

        payload: Dict[str, Any] = {"kind": kind}
        if details:
            payload.update(details)
        get_event_bus().publish(
            Event(EventType.MEMORY_UPDATED, payload=payload, source="memory")
        )
    except Exception:
        logger.debug("MEMORY_UPDATED event publish skipped", exc_info=True)


class JsonStore:
    """Thread-safe JSON store with atomic writes, corrupt-file backup, and optional caching."""

    def __init__(
        self,
        path_getter: Callable[[], Path],
        expected_type: Type[Any],
        default_factory: Callable[[], Any],
        *,
        indent: int = 2,
        use_cache: bool = False,
    ) -> None:
        self._path_getter = path_getter
        self._expected_type = expected_type
        self._default_factory = default_factory
        self._indent = indent
        self._use_cache = use_cache
        self._lock = threading.RLock()
        self._cache: Any = None
        self._cached_path: Optional[Path] = None

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cache = None
            self._cached_path = None

    def _backup_corrupt_file(self, path: Path, reason: Exception) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.stem}.corrupt-{stamp}{path.suffix}")
        counter = 1
        while backup.exists():
            backup = path.with_name(f"{path.stem}.corrupt-{stamp}-{counter}{path.suffix}")
            counter += 1
        try:
            path.replace(backup)
            logger.error(
                "%s was unreadable (%s); moved to %s and started fresh.",
                path.name, reason, backup.name,
            )
        except OSError:
            logger.error("%s was unreadable (%s); starting fresh.", path.name, reason)

    def _read_from_disk_locked(self, path: Path) -> Any:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, self._expected_type):
                raise ValueError(
                    f"{path.name} must contain a JSON {self._expected_type.__name__}"
                )
            return data
        except FileNotFoundError:
            logger.info("%s not found - starting with empty default.", path.name)
            return self._default_factory()
        except (json.JSONDecodeError, ValueError, OSError) as exc:
            if path.exists():
                self._backup_corrupt_file(path, exc)
            return self._default_factory()

    def read(self) -> Any:
        """Read current value, returning cached value if caching is enabled."""
        with self._lock:
            path = self._path_getter()
            if self._use_cache and self._cache is not None and self._cached_path == path:
                return self._cache
            data = self._read_from_disk_locked(path)
            if self._use_cache:
                self._cache = data
                self._cached_path = path
            return data

    def write(self, data: Any) -> None:
        """Atomically persist `data` and refresh/invalidate cache under the lock."""
        with self._lock:
            path = self._path_getter()
            atomic_write_json(path, data, indent=self._indent, ensure_ascii=False)
            if self._use_cache:
                self._cache = copy.deepcopy(data)
                self._cached_path = path

    def update(self, mutator: Callable[[Any], Any]) -> Any:
        """Atomically execute read -> mutator(data) -> write under one lock."""
        with self._lock:
            path = self._path_getter()
            if self._use_cache and self._cache is not None and self._cached_path == path:
                current = copy.deepcopy(self._cache)
            else:
                current = self._read_from_disk_locked(path)
            updated = mutator(current)
            atomic_write_json(path, updated, indent=self._indent, ensure_ascii=False)
            if self._use_cache:
                self._cache = copy.deepcopy(updated)
                self._cached_path = path
            return updated

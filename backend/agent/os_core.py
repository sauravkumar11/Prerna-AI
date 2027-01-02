"""
Prerna OS Core Kernel Facade (Prerna Core v2.0)
===============================================
Unified orchestration and introspection entry point spanning:
  - Event Bus            (v1.2)
  - World State          (v1.3)
  - Capability Registry  (v1.4)
  - Plugin Architecture  (v1.5)
  - Refactored Memory    (v1.6)
  - Goal Engine          (v1.7)
  - Vision Engine        (v1.8)
  - Autonomous Execution (v1.9)

Design principles:
  - Thin facade: delegates all real work to each subsystem module rather than
    duplicating logic.
  - Safe lifecycle: `boot()` initializes/syncs subsystems idempotently without
    auto-starting autonomous execution; `shutdown()` stops autonomy, unloads
    plugins, and drains the Event Bus gracefully.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from agent import intent_gate
from agent.autonomy import get_autonomous_runner
from agent.capabilities import get_capability_registry
from agent.event_bus import get_event_bus
from agent.goal_engine import get_goal_engine
from agent.plugins import get_plugin_manager
from agent.vision_engine import get_vision_engine
from agent.world_state import get_world_state
from memory.memory_manager import get_memory_stats
from utils.logger import get_logger

logger = get_logger(__name__)

CORE_VERSION = "2.0.0"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PrernaOS:
    """Unified kernel facade for Prerna Core v2.0."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._booted: bool = False
        self._booted_at: Optional[str] = None

    @property
    def version(self) -> str:
        return CORE_VERSION

    @property
    def booted(self) -> bool:
        with self._lock:
            return self._booted

    def boot(self) -> Dict[str, Any]:
        """Initialize/sync all core subsystems cleanly (idempotent)."""
        with self._lock:
            # Ensure Event Bus + World State subscription are active first.
            get_event_bus()
            get_world_state()

            # Load plugins (isolated per plugin; never crashes boot).
            plugin_records = get_plugin_manager().load_all()

            # Sync capabilities & intent gate vocabulary to reflect all tools + plugins.
            cap_count = get_capability_registry().sync()
            intent_gate.refresh_vocab()

            self._booted = True
            self._booted_at = _now_iso()

            summary = {
                "version": CORE_VERSION,
                "booted": True,
                "booted_at": self._booted_at,
                "plugins_loaded": sum(1 for r in plugin_records if r.status == "loaded"),
                "capabilities_total": cap_count,
            }
            logger.info(
                "PrernaOS v%s booted (%d plugins loaded, %d capabilities).",
                CORE_VERSION,
                summary["plugins_loaded"],
                cap_count,
            )
            return summary

    def shutdown(self) -> Dict[str, Any]:
        """Gracefully halt autonomy, unload plugins, and drain the Event Bus."""
        with self._lock:
            get_autonomous_runner().stop()
            unloaded = get_plugin_manager().unload_all()
            get_event_bus().shutdown(wait=True, timeout=2.0)
            self._booted = False
            logger.info("PrernaOS v%s shut down (%d plugins unloaded).", CORE_VERSION, unloaded)
            return {
                "version": CORE_VERSION,
                "booted": False,
                "plugins_unloaded": unloaded,
            }

    def status(self) -> Dict[str, Any]:
        """Non-leaky subsystem status summary across Prerna Core v2.0."""
        with self._lock:
            booted = self._booted
            booted_at = self._booted_at

        return {
            "version": CORE_VERSION,
            "booted": booted,
            "booted_at": booted_at,
            "subsystems": {
                "event_bus": {"status": "ready"},
                "world_state": get_world_state().health_summary(),
                "capabilities": get_capability_registry().health_summary(),
                "plugins": get_plugin_manager().health_summary(),
                "memory": {"status": "ready", **get_memory_stats()},
                "goals": get_goal_engine().health_summary(),
                "vision": get_vision_engine().health_summary(),
                "autonomy": get_autonomous_runner().health_summary(),
            },
        }

    def overview(self) -> Dict[str, Any]:
        """Detailed operational snapshot for authenticated diagnostics."""
        return {
            **self.status(),
            "world_state": get_world_state().snapshot(),
            "active_goals": [
                g.to_dict() for g in get_goal_engine().list_goals(limit=10)
            ],
            "plugins": get_plugin_manager().list_plugins(),
            "domains": get_capability_registry().domains(),
        }


_os_instance: Optional[PrernaOS] = None
_os_lock = threading.Lock()


def get_os() -> PrernaOS:
    """Return the process-wide PrernaOS singleton."""
    global _os_instance
    if _os_instance is None:
        with _os_lock:
            if _os_instance is None:
                _os_instance = PrernaOS()
    return _os_instance


def reset_os() -> PrernaOS:
    """Reset the singleton (primarily for tests)."""
    global _os_instance
    with _os_lock:
        _os_instance = PrernaOS()
        return _os_instance

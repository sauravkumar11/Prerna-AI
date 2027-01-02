"""
Plugin Architecture (Prerna Core v1.5)
======================================
Fault-isolated, manifest-driven plugin loader layered over Event Bus (v1.2),
World State (v1.3), and Capability Registry (v1.4).

Design principles:
  - One broken plugin (invalid manifest, import error, exception in register())
    is recorded as status="error" and NEVER crashes Prerna or blocks others.
  - Plugins receive a scoped `PluginContext` instead of mutating core globals.
  - Plugins cannot silently overwrite built-in tools in `agent.registry`.
  - Unloading a plugin cleanly unsubscribes its Event Bus handlers, removes
    its registered tools, and refreshes `CapabilityRegistry` + `intent_gate`.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from agent import intent_gate
from agent.capabilities import get_capability_registry
from agent.event_bus import EventBus, Handler, get_event_bus
from agent.events import Event
from agent.registry import action as register_action_decorator
from agent.registry import get_registry, unregister_tool
from agent.world_state import get_world_state
from config.settings import PLUGINS_DIR
from utils.logger import get_logger

logger = get_logger(__name__)

_PLUGIN_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


@dataclass(frozen=True)
class PluginManifest:
    """Validated contents of a plugin's `plugin.json`."""

    name: str
    version: str
    description: str = ""
    entry: str = "plugin.py"
    enabled: bool = True
    author: str = ""
    directory: Path = field(default_factory=Path)

    @property
    def entry_path(self) -> Path:
        return (self.directory / self.entry).resolve()


def _parse_manifest(plugin_dir: Path) -> PluginManifest:
    manifest_path = plugin_dir / "plugin.json"
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("plugin.json must contain a JSON object")

    name = str(raw.get("name") or "").strip()
    if not _PLUGIN_NAME_RE.match(name):
        raise ValueError(
            f"Invalid plugin name {name!r}: must match ^[a-z0-9][a-z0-9_-]{{0,63}}$"
        )

    version = str(raw.get("version") or "").strip()
    if not version:
        raise ValueError("plugin.json must specify a non-empty 'version'")

    entry = str(raw.get("entry") or "plugin.py").strip()
    if not entry:
        raise ValueError("plugin.json 'entry' cannot be empty")

    # Reject path traversal / entries escaping the plugin's own directory.
    resolved_dir = plugin_dir.resolve()
    entry_path = (resolved_dir / entry).resolve()
    try:
        entry_path.relative_to(resolved_dir)
    except ValueError as exc:
        raise ValueError(f"Plugin entry {entry!r} escapes plugin directory") from exc

    if not entry_path.is_file():
        raise FileNotFoundError(f"Plugin entry file not found: {entry}")

    enabled_raw = raw.get("enabled", True)
    if not isinstance(enabled_raw, bool):
        raise ValueError("plugin.json 'enabled' must be a boolean")

    return PluginManifest(
        name=name,
        version=version,
        description=str(raw.get("description") or "").strip(),
        entry=entry,
        enabled=enabled_raw,
        author=str(raw.get("author") or "").strip(),
        directory=resolved_dir,
    )


class PluginContext:
    """Scoped API passed to a plugin's `register(ctx)` / `unregister(ctx)`."""

    def __init__(
        self,
        plugin_name: str,
        description: str = "",
        bus: Optional[EventBus] = None,
    ) -> None:
        self.plugin_name = plugin_name
        self.description = description
        self._bus = bus or get_event_bus()
        self.logger = get_logger(f"plugins.{plugin_name}")
        self._registered_tools: List[str] = []
        self._registered_capabilities: List[str] = []
        self._subscriptions: List[Tuple[Any, Handler]] = []

    def register_action(
        self,
        action_name: str,
        handler: Callable,
        *,
        description: str = "",
        required_args: Optional[List[str]] = None,
        dangerous: bool = False,
        tool_description: str = "",
        domain: Optional[str] = None,
        tags: Optional[List[str]] = None,
        platforms: Optional[Tuple[str, ...]] = None,
        tool_name: Optional[str] = None,
    ) -> Callable:
        """Register a capability under the plugin's namespace."""
        target_tool = (tool_name or self.plugin_name).strip()
        if not target_tool:
            raise ValueError("tool_name cannot be empty")

        existing = get_registry().get(target_tool)
        if existing is not None and target_tool not in self._registered_tools:
            # Never let a plugin hijack an existing built-in or another plugin's tool.
            raise ValueError(
                f"Tool namespace '{target_tool}' is already owned by another component"
            )

        wrapped = register_action_decorator(
            target_tool,
            action_name,
            description=description,
            required_args=required_args,
            dangerous=dangerous,
            tool_description=tool_description or self.description,
            domain=domain or "plugin",
            tags=tags,
            platforms=platforms,
            source=f"plugin:{self.plugin_name}",
        )(handler)

        if target_tool not in self._registered_tools:
            self._registered_tools.append(target_tool)
        cap_id = f"{target_tool}.{action_name}"
        if cap_id not in self._registered_capabilities:
            self._registered_capabilities.append(cap_id)
        return wrapped

    def subscribe(self, event_type: Any, handler: Handler) -> None:
        self._bus.subscribe(event_type, handler)
        pair = (event_type, handler)
        if pair not in self._subscriptions:
            self._subscriptions.append(pair)

    def publish(self, event: Event) -> None:
        self._bus.publish(event)

    def world_state_snapshot(self) -> Dict[str, Any]:
        return get_world_state().snapshot()

    def cleanup(self) -> None:
        for event_type, handler in reversed(self._subscriptions):
            self._bus.unsubscribe(event_type, handler)
        self._subscriptions.clear()

        for tool_name in reversed(self._registered_tools):
            unregister_tool(tool_name)
        self._registered_tools.clear()
        self._registered_capabilities.clear()


@dataclass
class PluginRecord:
    """Runtime status record for a discovered plugin."""

    name: str
    version: str
    description: str
    status: str  # "loaded" | "disabled" | "error" | "unloaded"
    path: str
    error: Optional[str] = None
    tools: List[str] = field(default_factory=list)
    capabilities: List[str] = field(default_factory=list)
    manifest: Optional[PluginManifest] = None
    module: Any = None
    context: Optional[PluginContext] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "status": self.status,
            "error": self.error,
            "path": self.path,
            "tools": list(self.tools),
            "capabilities": list(self.capabilities),
        }


class PluginManager:
    """Thread-safe discovery, loading, and teardown of Prerna plugins."""

    def __init__(
        self,
        plugins_dir: Optional[Path] = None,
        bus: Optional[EventBus] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._plugins_dir = Path(plugins_dir) if plugins_dir is not None else PLUGINS_DIR
        self._bus = bus or get_event_bus()
        self._records: Dict[str, PluginRecord] = {}

    @property
    def plugins_dir(self) -> Path:
        return self._plugins_dir

    def discover(self) -> List[Path]:
        """Return sorted subdirectories containing a `plugin.json` manifest."""
        if not self._plugins_dir.is_dir():
            return []
        candidates = [
            entry
            for entry in sorted(self._plugins_dir.iterdir(), key=lambda p: p.name.lower())
            if entry.is_dir() and (entry / "plugin.json").is_file()
        ]
        return candidates

    def load_all(self) -> List[PluginRecord]:
        """Discover and load every plugin in `plugins_dir` with full isolation."""
        records: List[PluginRecord] = []
        for plugin_dir in self.discover():
            records.append(self.load_plugin(plugin_dir))
        return records

    def load_plugin(self, plugin_dir: Path) -> PluginRecord:
        plugin_dir = Path(plugin_dir)
        try:
            manifest = _parse_manifest(plugin_dir)
        except Exception as exc:
            logger.warning("Skipping invalid plugin at %s: %s", plugin_dir, exc)
            rec = PluginRecord(
                name=plugin_dir.name,
                version="0.0.0",
                description="",
                status="error",
                path=str(plugin_dir),
                error=str(exc),
            )
            with self._lock:
                self._records[rec.name] = rec
            return rec

        if not manifest.enabled:
            rec = PluginRecord(
                name=manifest.name,
                version=manifest.version,
                description=manifest.description,
                status="disabled",
                path=str(manifest.directory),
                manifest=manifest,
            )
            with self._lock:
                self._records[manifest.name] = rec
            return rec

        # Unload any previous instance of the same plugin before reloading.
        with self._lock:
            if manifest.name in self._records and self._records[manifest.name].status == "loaded":
                self.unload_plugin(manifest.name)

        ctx = PluginContext(manifest.name, description=manifest.description, bus=self._bus)
        module_name = f"prerna_plugin_{manifest.name}_{uuid.uuid4().hex[:8]}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, manifest.entry_path)
            if spec is None or spec.loader is None:
                raise ImportError(f"Could not load module spec for {manifest.entry_path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)

            register_fn = getattr(module, "register", None)
            if not callable(register_fn):
                raise AttributeError(f"Plugin '{manifest.name}' must define callable register(ctx)")

            register_fn(ctx)
        except Exception as exc:
            ctx.cleanup()
            sys.modules.pop(module_name, None)
            logger.exception("Failed to load plugin '%s': %s", manifest.name, exc)
            rec = PluginRecord(
                name=manifest.name,
                version=manifest.version,
                description=manifest.description,
                status="error",
                path=str(manifest.directory),
                error=str(exc),
                manifest=manifest,
            )
            with self._lock:
                self._records[manifest.name] = rec
            self._sync_indexes()
            return rec

        rec = PluginRecord(
            name=manifest.name,
            version=manifest.version,
            description=manifest.description,
            status="loaded",
            path=str(manifest.directory),
            tools=list(ctx._registered_tools),
            capabilities=list(ctx._registered_capabilities),
            manifest=manifest,
            module=module,
            context=ctx,
        )
        with self._lock:
            self._records[manifest.name] = rec
        self._sync_indexes()
        logger.info("Loaded plugin '%s' v%s (%d capabilities)", rec.name, rec.version, len(rec.capabilities))
        return rec

    def unload_plugin(self, name: str) -> bool:
        with self._lock:
            rec = self._records.get(name)
            if rec is None or rec.status != "loaded":
                return False

            if rec.module is not None:
                unregister_fn = getattr(rec.module, "unregister", None)
                if callable(unregister_fn):
                    try:
                        unregister_fn(rec.context)
                    except Exception:
                        logger.exception("Plugin '%s' unregister() raised", name)
                mod_name = getattr(rec.module, "__name__", None)
                if mod_name:
                    sys.modules.pop(mod_name, None)

            if rec.context is not None:
                rec.context.cleanup()

            rec.status = "unloaded"
            rec.tools = []
            rec.capabilities = []
            rec.module = None
            rec.context = None

        self._sync_indexes()
        logger.info("Unloaded plugin '%s'", name)
        return True

    def unload_all(self) -> int:
        with self._lock:
            loaded_names = [n for n, r in self._records.items() if r.status == "loaded"]
        count = 0
        for name in loaded_names:
            if self.unload_plugin(name):
                count += 1
        return count

    def _sync_indexes(self) -> None:
        get_capability_registry().sync()
        intent_gate.refresh_vocab()

    def list_plugins(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [r.to_dict() for r in self._records.values()]

    def get_plugin(self, name: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            rec = self._records.get(name)
            return rec.to_dict() if rec is not None else None

    def health_summary(self) -> Dict[str, Any]:
        with self._lock:
            records = list(self._records.values())
        loaded = sum(1 for r in records if r.status == "loaded")
        disabled = sum(1 for r in records if r.status == "disabled")
        failed = sum(1 for r in records if r.status == "error")
        return {
            "status": "degraded" if failed > 0 else "ready",
            "total": len(records),
            "loaded": loaded,
            "disabled": disabled,
            "failed": failed,
        }


_plugin_manager: Optional[PluginManager] = None
_plugin_manager_lock = threading.Lock()


def get_plugin_manager() -> PluginManager:
    """Return the process-wide PluginManager singleton."""
    global _plugin_manager
    if _plugin_manager is None:
        with _plugin_manager_lock:
            if _plugin_manager is None:
                _plugin_manager = PluginManager()
    return _plugin_manager


def reset_plugin_manager(plugins_dir: Optional[Path] = None) -> PluginManager:
    """Unload any loaded plugins and reset the singleton (primarily for tests)."""
    global _plugin_manager
    with _plugin_manager_lock:
        if _plugin_manager is not None:
            _plugin_manager.unload_all()
        _plugin_manager = PluginManager(plugins_dir=plugins_dir)
        return _plugin_manager

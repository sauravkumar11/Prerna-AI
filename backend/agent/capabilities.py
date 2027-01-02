"""
Capability Registry (Prerna Core v1.4)
======================================
Structured, domain-organized, searchable capability layer built on top of
`agent.registry` (`@action(...)`).

Design principles:
  - Preserves existing `@action` registration and `agent.reasoning` unchanged.
  - Classifies all built-in tools centrally (`_TOOL_METADATA`) while honoring
    optional per-action metadata (`domain`, `tags`, `platforms`) on `ToolAction`.
  - Thread-safe via `threading.RLock`.
  - Includes `source="builtin"` on each `Capability` record so v1.5 Plugin
    Architecture can register plugin-provided capabilities alongside built-ins.
"""

from __future__ import annotations

import re
import threading
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from agent.registry import ToolAction, get_registry
from utils.logger import get_logger

logger = get_logger(__name__)

_WORD_RE = re.compile(r"[a-zA-Z0-9_]{2,}")

# Central metadata for built-in tools so existing tool modules don't need
# boilerplate edits. ToolAction-level domain/tags/platforms override this.
_TOOL_METADATA: Dict[str, Dict[str, Any]] = {
    "whatsapp": {
        "domain": "communication",
        "platforms": ("win32",),
        "tags": ("chat", "messaging", "call", "desktop"),
    },
    "email": {
        "domain": "communication",
        "platforms": ("all",),
        "tags": ("mail", "gmail", "compose"),
    },
    "instagram": {
        "domain": "communication",
        "platforms": ("all",),
        "tags": ("social", "dm", "reels"),
    },
    "youtube": {
        "domain": "media",
        "platforms": ("win32",),
        "tags": ("video", "music", "playback", "browser"),
    },
    "volume": {
        "domain": "media",
        "platforms": ("win32",),
        "tags": ("audio", "sound", "mute"),
    },
    "camera": {
        "domain": "media",
        "platforms": ("win32",),
        "tags": ("photo", "picture", "webcam"),
    },
    "screenshot": {
        "domain": "media",
        "platforms": ("win32",),
        "tags": ("capture", "screen", "image"),
    },
    "file": {
        "domain": "files",
        "platforms": ("all",),
        "tags": ("filesystem", "folder", "document"),
    },
    "notepad": {
        "domain": "productivity",
        "platforms": ("win32",),
        "tags": ("text", "dictation", "editor"),
    },
    "notes": {
        "domain": "productivity",
        "platforms": ("all",),
        "tags": ("memory", "notes", "search"),
    },
    "reminder_tool": {
        "domain": "productivity",
        "platforms": ("all",),
        "tags": ("tasks", "todo", "schedule", "reminder"),
    },
    "alarm": {
        "domain": "productivity",
        "platforms": ("win32",),
        "tags": ("clock", "timer", "schedule"),
    },
    "timer": {
        "domain": "productivity",
        "platforms": ("win32",),
        "tags": ("countdown", "clock"),
    },
    "browser": {
        "domain": "browser",
        "platforms": ("all",),
        "tags": ("web", "url", "tab", "search"),
    },
    "search": {
        "domain": "search",
        "platforms": ("all",),
        "tags": ("weather", "news", "maps", "web"),
    },
    "system": {
        "domain": "system",
        "platforms": ("win32",),
        "tags": ("os", "apps", "power", "windows"),
    },
    "window": {
        "domain": "system",
        "platforms": ("win32",),
        "tags": ("focus", "active", "ui"),
    },
    "clipboard": {
        "domain": "system",
        "platforms": ("all",),
        "tags": ("copy", "paste"),
    },
    "wifi": {
        "domain": "system",
        "platforms": ("win32",),
        "tags": ("network", "connectivity"),
    },
    "bluetooth": {
        "domain": "system",
        "platforms": ("win32",),
        "tags": ("devices", "connectivity"),
    },
    "vscode": {
        "domain": "developer",
        "platforms": ("win32",),
        "tags": ("editor", "ide", "code"),
    },
    "coding": {
        "domain": "developer",
        "platforms": ("all",),
        "tags": ("git", "repo", "localhost", "vscode"),
    },
}


@dataclass(frozen=True)
class Capability:
    """Immutable metadata record describing one executable capability."""

    id: str
    tool: str
    action: str
    description: str
    domain: str = "general"
    required_args: Tuple[str, ...] = ()
    dangerous: bool = False
    has_verifier: bool = False
    max_retries: int = 0
    platforms: Tuple[str, ...] = ("all",)
    tags: Tuple[str, ...] = ()
    source: str = "builtin"
    extra: Dict[str, Any] = field(default_factory=dict)

    def supports_platform(self, platform: str) -> bool:
        if "all" in self.platforms:
            return True
        return platform.lower() in {p.lower() for p in self.platforms}

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["required_args"] = list(self.required_args)
        data["platforms"] = list(self.platforms)
        data["tags"] = list(self.tags)
        return data


def _build_capability(tool_name: str, act: ToolAction, source: Optional[str] = None) -> Capability:
    meta = _TOOL_METADATA.get(tool_name, {})
    domain = act.domain or meta.get("domain") or "general"
    resolved_source = source or getattr(act, "source", None) or "builtin"

    platforms_raw = act.platforms if act.platforms and act.platforms != ("all",) else meta.get("platforms", ("all",))
    platforms = tuple(dict.fromkeys(str(p).lower() for p in platforms_raw)) or ("all",)

    tag_tokens: List[str] = [tool_name.lower(), act.name.lower(), domain.lower()]
    tag_tokens.extend(str(t).lower() for t in meta.get("tags", ()))
    tag_tokens.extend(str(t).lower() for t in act.tags)
    tags = tuple(dict.fromkeys(tag_tokens))

    return Capability(
        id=f"{tool_name}.{act.name}",
        tool=tool_name,
        action=act.name,
        description=act.description,
        domain=domain,
        required_args=tuple(act.required_args),
        dangerous=bool(act.dangerous),
        has_verifier=act.verify is not None,
        max_retries=int(act.max_retries),
        platforms=platforms,
        tags=tags,
        source=resolved_source,
    )


class CapabilityRegistry:
    """Thread-safe index over registered tool capabilities."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._capabilities: Dict[str, Capability] = {}

    def sync(self) -> int:
        """Rebuild capabilities from `agent.registry.get_registry()`. Returns count."""
        registry = get_registry()
        rebuilt: Dict[str, Capability] = {}
        for tool_name, tool in registry.items():
            for act in tool.actions.values():
                cap = _build_capability(tool_name, act)
                rebuilt[cap.id] = cap
        with self._lock:
            self._capabilities = rebuilt
            return len(self._capabilities)

    def _ensure_synced(self) -> None:
        with self._lock:
            if not self._capabilities and get_registry():
                self.sync()

    def get(self, capability_id: str) -> Optional[Capability]:
        self._ensure_synced()
        with self._lock:
            return self._capabilities.get(capability_id)

    def list_all(
        self,
        *,
        domain: Optional[str] = None,
        tag: Optional[str] = None,
        platform: Optional[str] = None,
        dangerous: Optional[bool] = None,
    ) -> List[Capability]:
        self._ensure_synced()
        domain_l = domain.strip().lower() if domain else None
        tag_l = tag.strip().lower() if tag else None
        platform_l = platform.strip().lower() if platform else None

        with self._lock:
            items = list(self._capabilities.values())

        result: List[Capability] = []
        for cap in items:
            if domain_l and cap.domain.lower() != domain_l:
                continue
            if tag_l and tag_l not in cap.tags:
                continue
            if platform_l and not cap.supports_platform(platform_l):
                continue
            if dangerous is not None and cap.dangerous != dangerous:
                continue
            result.append(cap)

        result.sort(key=lambda c: c.id)
        return result

    def domains(self) -> Dict[str, int]:
        self._ensure_synced()
        counts: Dict[str, int] = {}
        with self._lock:
            for cap in self._capabilities.values():
                counts[cap.domain] = counts.get(cap.domain, 0) + 1
        return dict(sorted(counts.items()))

    def search(self, query: str, limit: int = 10) -> List[Capability]:
        """Ranked keyword search over capability IDs, tags, domains, and descriptions."""
        self._ensure_synced()
        q = (query or "").strip().lower()
        if not q:
            return []
        tokens = set(_WORD_RE.findall(q)) or {q}

        with self._lock:
            items = list(self._capabilities.values())

        scored: List[Tuple[int, Capability]] = []
        for cap in items:
            score = 0
            if q == cap.id.lower():
                score += 10
            elif q in cap.id.lower():
                score += 5
            if q in cap.tags:
                score += 4
            for tok in tokens:
                if tok in cap.tags:
                    score += 3
                if tok in cap.id.lower():
                    score += 2
                if tok in cap.description.lower():
                    score += 1
            if score > 0:
                scored.append((score, cap))

        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return [cap for _, cap in scored[: max(1, limit)]]

    def describe_by_domain(self, domain: Optional[str] = None) -> str:
        caps = self.list_all(domain=domain)
        if not caps:
            return "(no matching capabilities registered)"
        grouped: Dict[str, List[Capability]] = {}
        for cap in caps:
            grouped.setdefault(cap.domain, []).append(cap)
        lines: List[str] = []
        for dom, items in sorted(grouped.items()):
            lines.append(f"[{dom}]")
            for cap in items:
                danger = " [dangerous]" if cap.dangerous else ""
                lines.append(f"  - {cap.id}{danger}: {cap.description}")
        return "\n".join(lines)

    def to_dict_list(
        self,
        *,
        domain: Optional[str] = None,
        tag: Optional[str] = None,
        platform: Optional[str] = None,
        query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if query:
            caps = self.search(query, limit=50)
            if domain:
                caps = [c for c in caps if c.domain.lower() == domain.strip().lower()]
            if tag:
                caps = [c for c in caps if tag.strip().lower() in c.tags]
            if platform:
                caps = [c for c in caps if c.supports_platform(platform)]
        else:
            caps = self.list_all(domain=domain, tag=tag, platform=platform)
        return [c.to_dict() for c in caps]

    def health_summary(self) -> Dict[str, Any]:
        self._ensure_synced()
        domains = self.domains()
        with self._lock:
            total = len(self._capabilities)
        return {
            "status": "ready" if total > 0 else "not_started",
            "total": total,
            "domains": domains,
        }


_capability_registry: Optional[CapabilityRegistry] = None
_capability_lock = threading.Lock()


def get_capability_registry() -> CapabilityRegistry:
    """Return the process-wide CapabilityRegistry, synced with `agent.registry`."""
    global _capability_registry
    if _capability_registry is None:
        with _capability_lock:
            if _capability_registry is None:
                reg = CapabilityRegistry()
                reg.sync()
                _capability_registry = reg
    return _capability_registry


def reset_capability_registry() -> CapabilityRegistry:
    """Reset and re-sync the singleton (primarily for tests)."""
    reg = get_capability_registry()
    reg.sync()
    return reg

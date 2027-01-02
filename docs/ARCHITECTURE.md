# Prerna Architecture

Current Version

Prerna Core v2.0 (Prerna AI Operating System)

## Philosophy

Incremental evolution.

Every architectural improvement should preserve existing functionality.

Never perform massive rewrites.

---

## Current Architecture

Frontend

↓

API

↓

Conversation

↓

Planner

↓

Executor

↓

Tools

↓

Operating System

---

## Event Bus (v1.2 — foundation only, not yet the primary communication path)

Introduced as infrastructure other modules CAN use, not a replacement for
the direct calls shown in Current Architecture above. Everything in
Current Architecture still works exactly as it did before this version —
the Event Bus coexists with it rather than routing through it.

**What exists:**
- `agent/events.py` — `Event` (generic envelope: type, payload, id,
  timestamp, source, metadata, trace_id) and `EventType` (the initial
  catalogue: `USER_COMMAND`, `PLAN_CREATED`, `TOOL_EXECUTED`,
  `TOOL_FAILED`, `TASK_COMPLETED`, `VOICE_STARTED`, `VOICE_STOPPED`,
  `BROWSER_OPENED`, `MEMORY_UPDATED`, `NOTIFICATION_ARRIVED`,
  `APPLICATION_FOCUSED`). Only `USER_COMMAND` is actually published
  anywhere yet — the rest are defined so future modules have a shared
  vocabulary to grow into, per the "define, don't force adoption" v1.2
  scope.
- `agent/event_bus.py` — `EventBus`: `subscribe()` / `unsubscribe()` /
  `publish()` (synchronous, immediate) / `publish_async()`
  (non-blocking, backed by a `queue.Queue` + background
  `threading.Thread`, not `asyncio` — see design note below) /
  `shutdown()` (graceful, drains the queue first). Process-wide singleton
  via `get_event_bus()`.
- `Event.trace_id` reuses the existing request-tracing system
  (`utils/trace.py`, from v1.1.1) rather than inventing a second
  correlation-id mechanism — an event published during a `/chat` request
  automatically carries that request's trace ID.

**Design decision — why threading, not asyncio:** most of this codebase
is fundamentally synchronous (`/chat` is a sync FastAPI route, run in
Starlette's thread pool). An asyncio-based queue would only work reliably
when called from inside a running event loop, which most of this code
isn't. `queue.Queue` is thread-safe by construction and callable
identically from sync or async code with no event-loop dependency —
trading "modern asyncio" for "actually fits the codebase as it is today."

**The one integration point wired up this version** (deliberately minimal
— see NON-GOALS below):

```
Planner.plan()
     |
     v  publish(Event(EventType.USER_COMMAND, ...))
Event Bus
     |
     v  (executor.py subscribed at import time)
Executor's _on_user_command() — currently just logs
```

`planner.py`'s `plan()` publishes a `USER_COMMAND` event as its first
line — a pure additive side effect; the function's signature, return
value, and existing logic are unchanged. `executor.py` subscribes to it
at module load time. The subscriber is deliberately inert beyond logging:
`execute_step()` / `execute_plan()` are still called directly by
`app/api/chat.py` exactly as before, unchanged. This proves the
publish → subscribe wiring works end-to-end without migrating any real
control flow onto it yet.

**Explicitly NOT done this version** (see the v1.2 brief's own NON-GOALS —
these are future versions, not oversights):
- World State, Capability Registry, Plugin System, Goal Engine, Knowledge
  Graph, Vision Engine, Multi-Agent System.
- No other module (Memory, Voice, Browser tools) publishes or subscribes
  to anything yet — only the one Planner → Executor path above.
- The event types beyond `USER_COMMAND` (`PLAN_CREATED`, `TOOL_EXECUTED`,
  etc.) are defined, not wired to anything — a future version's job.

---

## World State (v1.3 — event-driven live desktop & task model)

`agent/world_state.py` maintains a thread-safe, transient `WorldStateStore`
updated reactively via the `v1.2` Event Bus:

- `planner.plan()` publishes `USER_COMMAND` and `PLAN_CREATED`.
- `executor.execute_step()` / `execute_plan()` publish `TOOL_EXECUTED`,
  `TOOL_FAILED`, and `TASK_COMPLETED`.
- `context.get_planner_context()` observes the focused OS window via
  `observe_active_window()` (emitting `APPLICATION_FOCUSED` on change) and
  provides `world_state` alongside `session` for backward compatibility.
- `GET /health` reports a lightweight `world_state` summary, and `GET /state`
  (token-protected when `PRERNA_API_TOKEN` is set) returns the deep-copied
  snapshot.

---

## Capability Registry (v1.4 — structured capability metadata & discovery)

`agent/capabilities.py` layers a thread-safe `CapabilityRegistry` over
`agent/registry.py` without modifying existing tool implementations:

- `@action(...)` and `ToolAction` accept optional `domain`, `tags`, and
  `platforms` metadata while keeping all existing decorators compatible.
- Built-in tools are classified via `_TOOL_METADATA` into domains
  (`communication`, `media`, `files`, `productivity`, `browser`, `search`,
  `system`, `developer`) and platform targets (`win32` vs `all`), with
  `source="builtin"` ready for `v1.5` plugins.
- `GET /capabilities` (token-protected when `PRERNA_API_TOKEN` is set) exposes
  filtered/searchable capabilities, and `GET /health` reports domain totals.

---

## Plugin Architecture (v1.5 — fault-isolated, manifest-driven plugins)

`agent/plugins.py` loads local plugins from `PLUGINS_DIR` (`plugin.json` +
entry module) into a scoped `PluginContext`:

- Plugins register capabilities (`source="plugin:<name>"`) into
  `agent.registry` without colliding with built-in tool namespaces, subscribe
  to Event Bus events, and read `WorldState` snapshots.
- Broken manifests, path-traversal entries, and exceptions inside `register(ctx)`
  are isolated as `status="error"` without affecting startup or other plugins.
- `main.py` loads plugins on startup and unloads on shutdown; `GET /plugins`
  and `GET /health` expose plugin status.

---

## Memory Refactor (v1.6 — race-free JsonStore, Event Bus sync, search)

`memory/store.py` provides `JsonStore` (single `RLock` around read-modify-write
`update()`, atomic writes, and corrupt-file backup recovery) and
`emit_memory_updated()`:

- `memory/memory_manager.py` and `memory/mood_state.py` delegate persistence to
  `JsonStore` while keeping all legacy functions and path globals intact.
- Mutations publish `EventType.MEMORY_UPDATED` into `agent.event_bus`.
- `search_memory()` enables ranked keyword recall across long-term facts,
  conversations, activity logs, and mood events (exposed via token-protected
  `GET /memory/search`, with non-leaky counts in `GET /health`).

---

## Goal Engine (v1.7 — persistent tracked goals)

`agent/goal_engine.py` adds a `JsonStore`-backed `GoalEngine` layered over
`agent/goal_loop.py`:

- Tracks goals through `pending`, `in_progress`, `waiting_confirmation`,
  `completed`, `failed`, and `cancelled` in `goals.json`.
- Emits `EventType.TASK_COMPLETED` on terminal transitions to keep `WorldState`
  in sync.
- Exposed via token-protected `GET /goals`, `POST /goals`, and
  `POST /goals/{goal_id}/cancel`, with summary counts in `GET /health`.

---

## Vision Engine (v1.8 — unified UIA + OCR observation layer)

`agent/vision_engine.py` unifies `agent/ui_vision.py` (Tier 1 semantic UI
Automation) and `agent/ocr.py` (Tier 2 Tesseract OCR fallback):

- Returns structured `VisionObservation` objects with honest `source`
  (`"uia" | "ocr" | "none"`) and never guesses coordinates or fabricates text.
- Exposed via token-protected `GET /vision/status` and `GET /health`.

---

## Autonomous Execution (v1.9 — bounded, confirmation-safe goal runner)

`agent/autonomy.py` provides `AutonomousRunner` and `AutonomousPolicy`:

- Picks pending `GoalEngine` goals by priority (`high` > `normal` > `low`).
- Enforces `max_goals_per_tick`, `max_ticks_per_session`, `pause()`, `resume()`,
  and `stop()` (kill switch), and never auto-bypasses confirmation gates.
- Exposed via token-protected `/autonomy/status`, `/autonomy/pause`,
  `/autonomy/resume`, `/autonomy/stop`, and `GET /health`.

---

## Prerna AI Operating System (v2.0 — unified kernel facade)

`agent/os_core.py` provides `PrernaOS` (`get_os()`) as the unified lifecycle
and introspection entry point over Event Bus, World State, Capability Registry,
Plugin Architecture, Refactored Memory, Goal Engine, Vision Engine, and
Autonomous Execution:

- `main.py` calls `get_os().boot()` on startup and `get_os().shutdown()` on
  shutdown (autonomy remains explicitly opt-in).
- Exposed via token-protected `GET /os/status`, `GET /os/overview`, and
  `version: "2.0.0"` in `GET /health`.

---

## Future Architecture

Presentation Layer

↓

Core

↓

Event Bus

↓

World State

↓

Intelligence

↓

Memory

↓

Execution

↓

Connectors
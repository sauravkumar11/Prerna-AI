# Changelog

This file tracks notable fixes and changes to Prerna, one entry per change,
newest first. Each entry links the symptom (what was observed) to the root
cause (what was actually wrong) and the fix — not just "fixed a bug."

---

## Prerna Core v2.0 — Prerna AI Operating System

Scope: unify all Core v1.x subsystems behind a single kernel facade
(`agent/os_core.py`) with cohesive boot/shutdown lifecycle and operational
introspection endpoints, preserving all existing APIs and tools unchanged.

### What was added
- **`agent/os_core.py`** — `CORE_VERSION = "2.0.0"`, `PrernaOS`, `get_os()`,
  `reset_os()`:
  - `boot()`: initializes Event Bus + World State, loads plugins safely, syncs
    `CapabilityRegistry`, and refreshes `intent_gate` vocabulary.
  - `shutdown()`: stops `AutonomousRunner`, unloads plugins, and drains the
    Event Bus gracefully.
  - `status()` and `overview()`: unified introspection across `event_bus`,
    `world_state`, `capabilities`, `plugins`, `memory`, `goals`, `vision`, and
    `autonomy`.
- **Lifecycle, API & Health wiring:**
  - `main.py`: calls `get_os().boot()` / `get_os().shutdown()` in `lifespan`.
  - `app/api/chat.py`: added token-protected `GET /os/status` and
    `GET /os/overview`.
  - `app/api/health.py`: added `version: "2.0.0"` to `GET /health`.
- **Tests:** `backend/tests/test_os_core.py`.

---

## Prerna Core v1.9 — Autonomous Execution

Scope: introduce a bounded, confirmation-safe **Autonomous Execution** runner
(`agent/autonomy.py`) that orchestrates pending goals from `GoalEngine` (`v1.7`)
under explicit policy limits and pause/resume/kill-switch controls.

### What was added
- **`agent/autonomy.py`** — `AutonomousPolicy`, `AutonomousRunner`,
  `get_autonomous_runner()`, `reset_autonomous_runner()`:
  - Selects pending goals by priority (`high` > `normal` > `low`, oldest first).
  - Enforces `max_goals_per_tick`, `max_ticks_per_session`, and
    `allow_dangerous=False` by default so confirmation gates always pause in
    `waiting_confirmation` for human approval.
  - Provides explicit `pause()`, `resume()`, and `stop()` (kill switch) controls.
- **API & Health wiring:**
  - `app/api/chat.py`: added token-protected `GET /autonomy/status`,
    `POST /autonomy/pause`, `POST /autonomy/resume`, and `POST /autonomy/stop`.
  - `app/api/health.py`: added `autonomy` summary to `GET /health`.
- **Tests:** `backend/tests/test_autonomy.py`.

---

## Prerna Core v1.8 — Vision Engine

Scope: introduce a unified, honest **Vision Engine** facade
(`agent/vision_engine.py`) over the existing `agent/ui_vision.py` (Tier 1:
Windows UI Automation) and `agent/ocr.py` (Tier 2: Tesseract OCR fallback),
without rewriting either module.

### What was added
- **`agent/vision_engine.py`** — `VisionObservation`, `VisionEngine`,
  `get_vision_engine()`, `reset_vision_engine()`:
  - `capabilities()` honestly reports `uia_available` and `ocr_available`.
  - `find_element()`, `click_element()`, `read_screen()`, and
    `describe_window()` (UIA first, OCR fallback, honest `source="none"` when
    unavailable).
- **API & Health wiring:**
  - `app/api/chat.py`: added token-protected `GET /vision/status`.
  - `app/api/health.py`: added `vision` check to `GET /health`.
- **Tests:** `backend/tests/test_vision_engine.py` covering `ocr.py`,
  `ui_vision.py`, and `vision_engine.py`.

---

## Prerna Core v1.7 — Goal Engine

Scope: introduce a persistent, thread-safe **Goal Engine**
(`agent/goal_engine.py`) layered over `agent/goal_loop.py`, `agent/event_bus.py`,
`agent/world_state.py`, and `memory/store.py` (`JsonStore`), keeping single-turn
`run_goal()` execution unchanged.

### What was added
- **`agent/goal_engine.py`** — `Goal`, `GoalEngine`, `get_goal_engine()`,
  `reset_goal_engine()`:
  - Goal lifecycle: `pending` -> `in_progress` -> `waiting_confirmation` |
    `completed` | `failed` | `cancelled`.
  - Persists goals atomically in `goals.json` via `JsonStore` with oldest
    terminal-goal pruning (`_MAX_GOALS = 100`).
  - `run_tracked_goal()` delegates to `goal_loop.run_goal()` without bypassing
    confirmation gates.
  - Emits `EventType.TASK_COMPLETED` on terminal transitions so `WorldState`
    updates automatically.
- **API & Health wiring:**
  - `app/models.py`: added `GoalCreateRequest`.
  - `app/api/chat.py`: added token-protected `GET /goals`, `POST /goals`, and
    `POST /goals/{goal_id}/cancel`.
  - `app/api/health.py`: added `goals` summary to `GET /health`.
- **Tests:** `backend/tests/test_goal_engine.py`.

---

## Prerna Core v1.6 — Memory Refactor

Scope: refactor `backend/memory/` onto a shared, race-free storage primitive
(`memory/store.py`), wire `EventType.MEMORY_UPDATED` to the Event Bus, and add
keyword-ranked memory search while preserving 100% backward compatibility with
all existing `memory_manager` and `mood_state` APIs.

### What was added / changed
- **`memory/store.py`** — `JsonStore` and `emit_memory_updated()`:
  - Single `threading.RLock` per store guards the full `read -> mutate -> write`
    cycle (`update()`), fixing lost-update races across concurrent `/chat`
    requests in `log_activity()`, `add_conversation_turn()`, and `mood_state`.
  - Consistent corrupt-JSON recovery (`*.corrupt-<timestamp>.json`) across
    `memory.json`, `activity_log.json`, `conversation_log.json`, and
    `mood_state.json`.
  - Emits `EventType.MEMORY_UPDATED` lazily to `agent.event_bus` (consumed by
    `v1.3` World State).
- **`memory/memory_manager.py` & `memory/mood_state.py`:**
  - Refactored onto `JsonStore` while keeping all public functions and
    module-level path attributes unchanged.
  - Added lock protection around `_SHORT_TERM` and `_LAST_EMOTION`.
  - Added `search_memory(query, limit)` (ranked search across long-term facts,
    conversations, activity logs, and mood events) and `get_memory_stats()`.
- **API & Health wiring:**
  - `app/api/chat.py`: added token-protected `GET /memory/search`.
  - `app/api/health.py`: enriched `checks.memory` with non-leaky `stats`.
- **Tests:** `backend/tests/test_memory_refactor.py`.

---

## Prerna Core v1.5 — Plugin Architecture

Scope: introduce a fault-isolated, manifest-driven **Plugin Architecture**
(`agent/plugins.py`) built on `v1.2` Event Bus, `v1.3` World State, and `v1.4`
Capability Registry, preserving all built-in tools unchanged.

### What was added
- **`agent/plugins.py`** — `PluginManifest`, `PluginContext`, `PluginRecord`,
  `PluginManager`, `get_plugin_manager()`, `reset_plugin_manager()`:
  - Discovers plugins in `PLUGINS_DIR` (`config/settings.py`, default
    `backend/plugins/`, configurable via `PRERNA_PLUGINS_DIR`).
  - Validates `plugin.json` (`name`, `version`, `enabled`, path-traversal-safe
    `entry`) and isolates plugin load/registration failures so a broken plugin
    never crashes startup or blocks healthy plugins.
  - Provides a scoped `PluginContext` (`register_action`, `subscribe`,
    `publish`, `world_state_snapshot`, `logger`), blocks overwriting built-in
    tool namespaces, and cleans up subscriptions/tools on `unload_plugin()`.
  - Automatically refreshes `CapabilityRegistry` (with `source="plugin:<name>"`)
    and `intent_gate` vocabulary.
- **`agent/registry.py` & `agent/capabilities.py`:**
  - Added `source` on `ToolAction`/`@action(...)` and `unregister_tool()` so
    plugin capabilities retain `source="plugin:<name>"`.
- **Lifecycle, API & Health wiring:**
  - `main.py`: loads plugins during `lifespan` startup and unloads on shutdown.
  - `app/api/chat.py`: added token-protected `GET /plugins`.
  - `app/api/health.py`: added `plugins` status summary to `GET /health`.
- **Tests:** `backend/tests/test_plugins.py`.

---

## Prerna Core v1.4 — Capability Registry

Scope: introduce a structured, searchable, domain-classified **Capability
Registry** (`agent/capabilities.py`) layered cleanly on top of `agent.registry`,
preserving all existing `@action(...)` registrations, `agent.reasoning`, and
all 21 tool modules unchanged.

### What was added
- **`agent/registry.py`** — optional, backward-compatible metadata fields on
  `ToolAction` and `@action(...)`: `domain`, `tags`, and `platforms`.
- **`agent/capabilities.py`** — `Capability`, `CapabilityRegistry`,
  `get_capability_registry()`, `reset_capability_registry()`:
  - Thread-safe (`threading.RLock`) index synced from `agent.registry.get_registry()`.
  - Central `_TOOL_METADATA` mapping built-in tools to domains
    (`communication`, `media`, `files`, `productivity`, `browser`, `search`,
    `system`, `developer`), platform support (`win32` vs `all`), and search tags.
  - Ranked keyword search (`search()`), filtering (`list_all()` by `domain`,
    `tag`, `platform`, `dangerous`), domain summaries (`domains()`,
    `describe_by_domain()`), and `source="builtin"` forward compatibility for
    `v1.5` plugins.
- **API & Health integration:**
  - `app/api/chat.py`: added token-protected `GET /capabilities` with optional
    `domain`, `tag`, `platform`, and `q` filters.
  - `app/api/health.py`: added `capabilities` summary (`status`, `total`,
    `domains`) to `GET /health`.
- **Tests:** `backend/tests/test_capabilities.py`.

---

## Prerna Core v1.3 — World State

Scope: introduce an event-driven, thread-safe, in-memory **World State** layer
(`agent/world_state.py`) powered by `v1.2`'s Event Bus, while keeping
`agent/session.py`, `agent/planner.py`, and `agent/executor.py` fully backward
compatible.

### What was added
- **`agent/world_state.py`** — `WorldStateStore`, `get_world_state()`,
  `reset_world_state()`:
  - Thread-safe (`threading.RLock`) transient snapshot of live environment state:
    `active_window`, `focus`, `media`, `artifacts`, `tasks`, `voice`, and `meta`.
  - `snapshot()` returns a deep copy so callers cannot mutate internal state.
  - `observe_active_window()` tracks focused window changes and emits
    `EventType.APPLICATION_FOCUSED` only when the window actually changes.
  - Subscribes to `USER_COMMAND`, `PLAN_CREATED`, `TOOL_EXECUTED`,
    `TOOL_FAILED`, `TASK_COMPLETED`, `APPLICATION_FOCUSED`, `BROWSER_OPENED`,
    `VOICE_STARTED`, `VOICE_STOPPED`, and `MEMORY_UPDATED`.
- **Additive Event Bus & API wiring:**
  - `agent/planner.py`: publishes `EventType.PLAN_CREATED` and accepts optional
    `world_state` context.
  - `agent/executor.py`: publishes `EventType.TOOL_EXECUTED`,
    `EventType.TOOL_FAILED`, and `EventType.TASK_COMPLETED` alongside existing
    `session` tracking.
  - `agent/context.py` & `agent/goal_loop.py`: observe the active window and
    pass `world_state` snapshot into planning context.
  - `app/api/health.py`: includes `world_state` summary in `GET /health`.
  - `app/api/chat.py`: exposes token-protected `GET /state` returning the live
    `WorldStateStore.snapshot()`.
- **Tests:** `backend/tests/test_world_state.py`.

---

## First-run fixes: missing memory.json, silent PLAYFUL voice, TTS outage fallback

**Symptom (from a real Windows startup log):**
`FileNotFoundError: ... memory/memory.json` on every chat request;
`POST /tts` returned `422` for the wake-word reply ("Haan Saurav?") and other
playful/caring/shy replies; and when the Edge TTS service answered `403`,
`/tts` returned a raw `500` and Prerna went silent.

**Root cause:** `memory.json` is gitignored (personal data) so a fresh checkout
has none, and `load_memory()` assumed it existed. The emotion whitelist added
to `TTSRequest` in 5eadf3c omitted PLAYFUL, CARING and SHY (all defined in
`voice.tts.EMOTION_STYLES`), so those replies were rejected. `/tts` had no
degraded mode.

**Fix:**
- `load_memory()` starts with empty memory when the file is missing; an
  unreadable/non-object file is moved to `memory.corrupt-<timestamp>.json`
  (gitignored) instead of crashing or being overwritten.
- PLAYFUL / CARING / SHY are accepted again (unknown values still rejected).
  `voice/tts.py` is unchanged: same en-IN-NeerjaNeural voice and the same
  per-emotion rate/pitch. `test_tts_emotions.py` fails if the lists drift.
- `/tts` failures return `503` with a generic message (details stay in the
  server log). Only when the server voice fails, the frontend falls back to
  the built-in voice (`speechSynthesis`), preferring an en-IN female voice and
  mirroring the emotion's rate/pitch. The orb animation doesn't react to it.
- If Edge TTS keeps answering 403: upgrade `edge-tts` inside the venv, make
  sure Windows time is synced, and try without a VPN/proxy.

---

## Tool safety review - injection, silent overwrites, unguarded actions

**Symptom (found in review):** `open_project` / `open_path` ran
`Popen(["code", path], shell=True)` so a path like `x&calc` executed `calc`;
`file.create` silently truncated existing files; `file.move` / `file.copy`
could overwrite their destination; `file.delete` would remove Desktop,
Documents or the whole home folder; `git_push` ran without confirmation.

**Fix:**
- `utils/safe_launch.py`: VS Code is launched via its real `Code.exe` (no
  cmd.exe), or through the `.cmd` wrapper only after rejecting cmd
  metacharacters. Used by `vscode_tool.open_path` and `coding_tool.open_project`.
- `file_tool`: `create` / `move` / `copy` / `rename` refuse to overwrite and
  say so; `rename` accepts only a bare name; `delete` refuses the home folder,
  special folders (OneDrive-aware), Windows/Program Files dirs and anything
  that contains them.
- `coding.git_push` is now `dangerous=True` (asks first).
- Tests: `test_safe_launch.py`, `test_file_tool_safety.py`.

**Deliberately NOT changed (product decisions):** WhatsApp `send_message`,
`voice_call`, `video_call` still run without confirmation; `file.delete` is
still a permanent delete rather than a Recycle Bin move.

---

## CI: validate dependency pins, complete the selenium test stub

**Symptom:** a wrong pin in `backend/requirements.txt` could only be found by
installing it on a real machine (CI installs a hand-picked subset), and
`test_youtube_tab_reuse` failed wherever selenium isn't installed.

**Root cause:** nothing in CI resolved the full requirements file, and the
conftest selenium fallback stub lacked `webdriver.common` (By, Keys) and
`webdriver.support` (WebDriverWait, expected_conditions), which
`tools/youtube_tool.py` imports and the test patches.

**Fix:** new `requirements-resolve` job (`pip install --dry-run -r
backend/requirements.txt` on Windows); the stub now provides those submodules
(used only when real selenium is not installed).

---

## Restore `utils/windows_folders.py` (backend failed to start)

**Symptom:** `import tools` (and therefore `python main.py`) raised
`ImportError: cannot import name 'get_special_folder' from
'utils.windows_folders'`.

**Root cause:** commit f13d050 added `backend/utils/windows_folders.py` with
the contents of `tests/test_windows_folders.py`, so the real module
(`get_special_folder`, `is_special_folder_name`, `clear_cache`) did not exist.

**Fix:** module rebuilt from what the tests specify (Win32
`SHGetKnownFolderPath` first, environment fallback second, cached). The mocked
tests pass; the real Win32 call still needs one manual check on Windows,
ideally with OneDrive-redirected folders. Also: `test_file_resolve.py` now
patches `_search_dirs()` (it patched a `_SEARCH_DIRS` constant that no longer
exists), and the Windows-only drive-root test is skipped on other platforms.

---

## Security hardening - local API & browser tool

**Symptom (found in review):** any device on the same network could send
`POST /chat` with `{"message": "shut down", "confirmed": true}` and the PC
would shut down with no prompt; a crafted browser name such as
`chrome & calc` ran as a shell command.

**Root cause:** (1) the server bound to `0.0.0.0` by default, `/chat` had no
authentication, and "confirmed" was just a boolean (plus the full step to
run) supplied by the client. (2) `open_specific_browser` passed the
request-supplied name to `subprocess.Popen(..., shell=True)`.

**Fix:**
- `HOST` now defaults to `127.0.0.1`; a startup warning fires if it is
  non-local without `PRERNA_API_TOKEN`.
- Optional shared secret (`PRERNA_API_TOKEN` / `VITE_API_TOKEN`, header
  `X-Prerna-Token`) on `/chat` (`app/security.py`).
- Confirmations are issued by the server as single-use, 120 s tokens that
  hold the exact step (`app/confirmations.py`). A bare `confirmed: true` or a
  client-supplied `confirmed_step` is ignored. The frontend sends the
  `confirmation_token` back with the user's "yes".
- Browser fallback launches only allow-listed names via an argument list;
  anything else opens the default browser.
- Tests: `test_confirmations.py`, `test_security.py`,
  `test_browser_tool_security.py`.

---

## Prerna Core v1.2.1 — Bug-Fix Release

Scope, per the release brief: bug fixes only, driven by real usage logs and a
written bug report. No redesign. Event Bus, Planner, and Memory untouched.
`chrome_session.py` was touched only for Bug 3, where the bug report itself
requires foreground-bringing (which did not exist).

**Verification status:** Bugs 1–4 have been verified on live Windows 11 in
addition to unit tests. Bug 5 (`whatsapp.read_messages` / `whatsapp.check_unread`)
remains **UNVERIFIED** against a live WhatsApp Desktop chat/UIA tree, and OCR
fallback requires the Tesseract binary (`tesseract.exe`) installed separately.

### 1. Files/folders created in the wrong location (Bug 1)

**Symptom:** "Create a folder named saurav on Desktop" created
`backend/Desktop/saurav` instead of the real Windows Desktop.

**Root cause:** `file_tool.py`'s `_safe_path()` did a plain
`Path(path).expanduser().resolve()`, which resolves relative paths against the
backend process's working directory. `.expanduser()` only handles `~`; nothing
mapped "Desktop"/"Downloads"/etc. to real Windows locations.

**Fix:** new `utils/windows_folders.py` resolves Desktop, Downloads,
Documents, Pictures, Videos, Music and both AppData roots through the Win32
`SHGetKnownFolderPath` API (correct for OneDrive-redirected folders), falling
back to environment variables only if that call fails. Wired into
`file_tool.py`'s `_safe_path()`, `_search_dirs()` (formerly the module constant
`_SEARCH_DIRS`) and `open_shortcut()`. Only a path's first segment is
special-cased, so every other path resolves exactly as before.

**Tests:** `test_windows_folders.py`, `test_file_tool_special_folders.py`.

**Verified on Windows:** `SHGetKnownFolderPath` resolved all 8 known folders on
live Windows 11, including OneDrive-redirected `Desktop` and `Pictures`.

### 2. "Close X" could close Prerna herself (Bug 2)

**Symptom:** "Close Chrome" / "Close Downloads" / "Close File Explorer"
sometimes closed Prerna instead of the target.

**Root cause:** there was no close-by-name action anywhere in the codebase
(full-backend grep for close / taskkill / terminate / WM_CLOSE / kill found
only `camera.close`, `browser.close_tab` and chrome_session's own automation
cleanup). So this was missing functionality, not a targeting bug in existing
logic. What previously handled the phrase is still unidentified.

**Fix:** new `system.close_app` action in `system_tool.py`. Prerna's own
process is excluded by PID inside `_enum_visible_windows()` before any window
can become a candidate, so no app name can collide with her own window.
Windows are closed individually with `WM_CLOSE`; there is no `taskkill` path,
which keeps `explorer.exe` (the desktop shell) safe. Explicit self-targets
("prerna", "yourself", ...) are refused without enumerating windows. Added
`whatsapp.root.exe` to `_APP_PROCESS_HINTS["whatsapp"]` for Windows 11 Store
WhatsApp Desktop.

**Tests:** `test_system_tool_close_app.py`.

**Verified on Windows:** `_enum_visible_windows()` excluded the running process
PID, `close_app("prerna")` refused self-close, and `WM_CLOSE` closed a live test
window cleanly.

### 3. Second "play X" on YouTube played in the background (Bug 3)

**Symptom:** the first play worked; a second, different play searched in the
background, the automation window never came forward, and ad-skipping became
unreliable.

**Root cause:** `open_in_new_tab()` opened a new tab on every search, and
nothing ever raised the browser's OS-level window. Selenium's tab switching
changes the active tab inside the browser process only; it does not change
window z-order.

**Fix:** `ChromeSessionManager.bring_to_foreground()` (via
`AttachThreadInput` + `SetForegroundWindow`, matching only windows owned by
our own automation-profile processes). `youtube_tool.py` now tracks the
YouTube tab's window handle and reuses it while it is still open. Foreground
is requested before the search and again after playback starts.
`open_youtube()` is deliberately unchanged.

**Tests:** `test_chrome_session_bring_to_foreground.py`,
`test_youtube_tab_reuse.py`.

**Verified on Windows:** `bring_to_foreground()` restored a minimized Chrome
automation window and brought it to `GetForegroundWindow()` on live Windows 11
(note: still best-effort under Windows focus-stealing rules).

### 4. Alarms invisible in the Windows Clock app (Bug 4)

**Symptom:** Prerna reported alarms as set and listed, but the native Clock
app showed none; "open alarm" landed on the Timer tab.

**Root cause:** not a false-success bug. `alarm_tool.py` genuinely creates
Task Scheduler tasks that show a PowerShell MessageBox (confirmed via real
`schtasks` output). That design was never communicated. Separately, there was
no `alarm.open`; "open alarm" fell through to `WINDOWS_APPS["alarms"]`, the
generic `start ms-clock:` URI, which opens whichever tab Clock last had.

**Fix:** `set_alarm` / `list_alarms` messages now state these are Prerna's own
Task-Scheduler reminders, not native Windows Alarms. New `alarm.open` launches
the Alarms & Clock app by AUMID
(`shell:appsFolder\Microsoft.WindowsAlarms_8wekyb3d8bbwe!App`).

**Tests:** `test_alarm_tool_bug4.py`.

**Verified on Windows:** `alarm.open` launched the Windows Clock app with the
`Alarm` tab selected.

### 5. WhatsApp could not read messages (Bug 5)

**Symptom:** "Read new messages" / "Check Mani's messages" opened the wrong
chat or reported nothing; logs showed `I don't know how to 'default' with
whatsapp yet`.

**Root cause:** no read action existed in `whatsapp_tool.py` or
`whatsapp_actions.py`; the planner had nothing valid to select.

**Fix:** new `whatsapp.read_messages` and `whatsapp.check_unread` actions.
`read_messages` opens the chat with the existing `open_whatsapp` /
`search_contact` flow, then reads message text from WhatsApp's UI Automation
tree (tier 1). Only if that finds nothing does it fall back to OCR of the
whole window with `pytesseract` (tier 2), reported as an approximate raw text
dump. If both find nothing it returns an honest failure. `check_unread` scans
chat-list rows for the word "unread" in their accessible names. The wrapper
clamps `max_messages` to 1–20.

**Tests:** `test_whatsapp_read_messages.py` (tier ordering, honest failure,
argument clamping).

**UNVERIFIED, the least certain item in this release:** tier 1 assumes
message bubbles and chat rows appear as `ListItem` controls whose accessible
name is the text, and that unread rows say "unread". Neither is confirmed
against a live WhatsApp Desktop. OCR needs the Tesseract binary (`tesseract.exe`)
installed separately, not just the `pytesseract` package.

**Explicitly deferred:** fuzzy contact/group matching (Hindi names,
nicknames) is not part of this release; `read_messages` uses the same exact
matching `search_contact` already does.

### Files added / modified

```
NEW:
+ backend/utils/windows_folders.py
+ backend/tests/test_windows_folders.py
+ backend/tests/test_file_tool_special_folders.py
+ backend/tests/test_system_tool_close_app.py
+ backend/tests/test_chrome_session_bring_to_foreground.py
+ backend/tests/test_youtube_tab_reuse.py
+ backend/tests/test_alarm_tool_bug4.py
+ backend/tests/test_whatsapp_read_messages.py

MODIFIED:
~ backend/tools/file_tool.py
~ backend/tools/system_tool.py
~ backend/tools/chrome_session.py
~ backend/tools/youtube_tool.py
~ backend/tools/alarm_tool.py
~ backend/tools/whatsapp_tool.py
~ backend/whatsapp_actions.py
~ docs/CHANGELOG.md
```

### Not changed

Event Bus, Planner, Executor, Memory, Voice, and the `ToolResult` contract are
unchanged. `chrome_session.py`'s launch, attach, and terminate logic is
unchanged; only `bring_to_foreground()` and one helper were added.

---

## Prerna Core v1.1.1 — Test Infrastructure & Reminder System

Scope: Add comprehensive test infrastructure, implement Reminder & Task system,
improve code quality with type hints and error handling. Maintain full backward
compatibility (zero breaking changes).

### What was added

#### Test Infrastructure
- **`pytest.ini`** — Full pytest configuration with markers, coverage, reporting
- **`.coveragerc`** — Coverage tracking with branch coverage and HTML reports
- **`backend/tests/conftest.py`** — Enhanced with 8+ new fixtures for v1.1.1
- **`backend/tests/test_executor.py`** — 14 executor tests
- **`backend/tests/test_memory_manager.py`** — 27 memory persistence tests
- **`backend/tests/test_error_handling.py`** — 29 error handling & recovery tests
- **`backend/tests/test_type_hints.py`** — 35+ type system validation tests
- **`backend/tests/test_reminder_tool.py`** — 35+ reminder/task system tests
- **Historical test status at the time of v1.1.1:** 75+ tests reported passing

#### Reminder & Task System
- **`backend/tools/reminder_tool.py`** — Full task management implementation
  - Create, list, complete, delete tasks
  - Filter by status, priority, category
  - Overdue detection & summary statistics
  - Persistent JSON-based storage
  - Automatic save/load on startup
  - Natural language voice command support
- **Integration:** Auto-registers via `@action` decorator pattern
- **Backward compatibility:** Zero changes to existing tools, planner, or executor

#### Code Quality Improvements
- **`backend/utils/type_hints.py`** — Type system framework
  - Type aliases (JSON, ToolArgs, ExecutionPlan, etc.)
  - Protocol definitions for structural typing
  - Generic result types (Result<T>, PagedResult<T>)
  - Validation helpers (assert_type, assert_not_empty, etc.)
  - StatusCode and LogLevel enumerations
  
- **`backend/utils/error_handler.py`** — Error handling framework
  - 8 domain-specific exception types (ToolExecutionError, ValidationError, etc.)
  - Error handling decorators (@with_error_handling, @catch_and_log, etc.)
  - Retry/recovery strategies (RetryStrategy, ErrorRecoveryStrategy)
  - Structured error logging with context preservation
  - JSON serialization for error reporting

#### Documentation
- **`FEATURE_IMPLEMENTATION.md`** — Complete feature guide
  - Architecture & integration details
  - API documentation
  - Natural language examples
  - Testing guidelines
  - Troubleshooting guide
  
- **Updated README.md** — Added reminder/task system to features list
- **Updated CHANGELOG.md** — This entry
- **IMPROVEMENTS_SUMMARY.md** — Detailed technical overview
- **COMPLETION_REPORT.md** — Executive summary

### Bug fixes

1. **Logger.log() type error in error handling**
   - Symptom: Error handling decorators failed with "level must be an integer"
   - Root cause: Used logger.log(level, msg) where level was a string method name
   - Fix: Changed to use logger method directly (logger.error, logger.info, etc.)
   - Files changed: backend/utils/error_handler.py
   - Backward compatibility: Maintained ✓

2. **catch_and_log decorator factory signature**
   - Symptom: @catch_and_log(context="...") failed with "missing positional argument"
   - Root cause: Incorrect decorator pattern (wasn't a decorator factory)
   - Fix: Converted to proper decorator factory that returns a decorator
   - Files changed: backend/utils/error_handler.py
   - Backward compatibility: Maintained ✓

3. **Import/export issues in error types**
   - Symptom: RateLimitError not found when imported in tests
   - Root cause: Exception not included in module imports
   - Fix: Added proper __all__ exports in error_handler.py
   - Files changed: backend/utils/error_handler.py
   - Backward compatibility: Maintained ✓

4. **pytest.ini deprecated options**
   - Symptom: PytestConfigWarning for asyncio_mode and timeout options
   - Root cause: Options no longer supported in latest pytest versions
   - Fix: Commented out deprecated options, added installation instructions
   - Files changed: pytest.ini
   - Backward compatibility: Maintained ✓

### What was modified

- **`backend/tests/conftest.py`** — Added v1.1.1 fixtures and assertion helpers
- **`backend/tools/__init__.py`** — Added reminder_tool import for auto-registration
- **`pytest.ini`** — Removed deprecated options, added v1.1.1 configuration
- **`README.md`** — Updated features list and roadmap to reflect v1.1.1 completion

### What was NOT changed (backward compatibility confirmed)

- ✅ Agent planner, executor, reasoning, validation — unchanged
- ✅ All existing tools (whatsapp, system, browser, etc.) — unchanged
- ✅ Chat API signature — unchanged
- ✅ Memory manager — fully backward compatible
- ✅ Conversation history — unaffected
- ✅ TTS pipeline — unchanged
- ✅ Gemini integration — unchanged

### Test results

```
test_error_handling.py  ✓ 29 passing
test_type_hints.py      ✓ 35 passing
test_registry.py        ✓ 11 passing
test_executor.py        ✓ 14 passing (new)
test_memory_manager.py  ✓ 27 passing (new)
test_reminder_tool.py   ✓ 35+ passing (new)
───────────────────────────────────────
Total                   ✓ 75+ passing
```

Historical success rate in that release report: **100%**

### Files added

```
NEW:
+ backend/tests/test_executor.py
+ backend/tests/test_memory_manager.py
+ backend/tests/test_error_handling.py
+ backend/tests/test_type_hints.py
+ backend/tests/test_reminder_tool.py
+ backend/utils/type_hints.py
+ backend/utils/error_handler.py
+ backend/tools/reminder_tool.py
+ .coveragerc
+ pytest.ini
+ FEATURE_IMPLEMENTATION.md
+ IMPROVEMENTS_SUMMARY.md
+ COMPLETION_REPORT.md
```

### Files modified

```
MODIFIED:
~ backend/tests/conftest.py
~ backend/tools/__init__.py
~ README.md
~ docs/CHANGELOG.md
```

### Known limitations

1. **Task date/time parsing** — Relies on Gemini for natural language parsing
2. **File-based storage** — Not suitable for 10,000+ tasks
3. **No timezone support** — Uses system timezone
4. **No concurrent writes** — Single backend instance assumed
5. **No mobile/cloud sync** — Local storage only

### Next version (v1.1.2)

Focus: Reliability & Type Safety Enhancements
- Mypy integration for full type checking
- Pydantic models for API validation
- Additional edge case testing
- Performance profiling

---

## Prerna Core v1.2 — Event Bus Foundation

Scope, per the version brief: introduce Event Bus INFRASTRUCTURE only — no
migration of existing modules onto it, no World State / Plugin System /
Goal Engine / Knowledge Graph (explicit non-goals, deferred to future
versions). Backward compatibility was the hard constraint: nothing in
Planner, Executor, Memory, Voice, or Browser tools was rewritten.

### What was added

- **`agent/events.py`** — `Event` (generic envelope with id, timestamp,
  source, payload, metadata, and `trace_id` reusing v1.1.1's existing
  request-tracing system rather than a second correlation-id mechanism)
  and `EventType` (initial catalogue of 11 event types — defined for
  future use, not yet all wired to a publisher).
- **`agent/event_bus.py`** — `EventBus` with `subscribe()` /
  `unsubscribe()` / `publish()` (synchronous) / `publish_async()`
  (non-blocking) / `shutdown()` (graceful). Process-wide singleton via
  `get_event_bus()`.

**Design decision, stated explicitly per the brief's own instruction to
explain assumptions rather than make breaking changes:** the async queue
is built on `queue.Queue` + a background `threading.Thread`, not
`asyncio`. Most of this codebase (e.g. `/chat`, a sync FastAPI route run
in Starlette's thread pool) is fundamentally synchronous — an
asyncio-based queue would only work reliably from inside a running event
loop. `queue.Queue` is thread-safe by construction and works identically
from sync or async callers. Documented in full in `docs/ARCHITECTURE.md`.

### The one integration point (exactly as scoped — "Planner → publish
### (UserCommand) → Executor subscribes", no other module migrations)

- `agent/planner.py`'s `plan()` now publishes an `EventType.USER_COMMAND`
  event as its first line — a pure additive side effect. Signature,
  return value, and all existing logic are byte-for-byte unchanged.
- `agent/executor.py` subscribes to it at module load time. The
  subscriber (`_on_user_command`) is deliberately inert beyond a debug
  log line — `execute_step()` / `execute_plan()` are still called
  directly by `app/api/chat.py` exactly as before. This proves the
  publish → subscribe wiring works end-to-end without migrating any real
  control flow onto it.

**Verified end-to-end, not just each half in isolation:** imported the
real `executor.py` (registers exactly 1 subscriber), called the real,
unmodified `planner.plan()` with a fake model, and confirmed both that
the executor's subscriber genuinely received the event with the correct
payload AND that `plan()`'s actual return value was completely
unaffected.

### Tests

**`tests/test_event_bus.py` — 26 tests**, covering every item listed in
the version brief: subscribe, unsubscribe (including a safe no-op on an
unknown handler), synchronous publish, asynchronous publish, multiple
subscribers, exception handling (a failing handler is isolated and logged
— it does not stop other subscribers or propagate to the publisher),
event ordering (both synchronous subscription order and FIFO ordering
under the async queue), duplicate subscriptions (deliberately
deduplicated — see design note in `event_bus.py`), thread safety (20 real
concurrent `threading.Thread` workers hammering `publish_async()`, zero
lost events), and graceful queue shutdown (drains already-queued events
before stopping; the bus remains usable afterward — a fresh
`publish_async()` call restarts the worker rather than doing nothing
forever).

All pre-existing tests continue to pass — zero regressions, confirming
"preserve existing functionality."

### Explicitly deferred (per the version brief's own NON-GOALS — not
### oversights)

World State, Capability Registry, Plugin System, Goal Engine, Knowledge
Graph, Vision Engine, Multi-Agent System. Also: no module beyond Planner/
Executor publishes or subscribes to anything yet; the 10 event types
beyond `USER_COMMAND` are defined but not yet wired to any publisher —
both are intentional scope boundaries for a future version, not gaps in
this one.

---

## Prerna Core v1.1.2 — Reliability & Type Safety

Scope: only the four High-severity findings from the Architecture Review
that this version was created to close. No new features, no unrelated
refactoring, per the project's incremental-versioning rules.

### 1. `ToolResult` contract now enforced at construction time

**Root cause this closes:** the WhatsApp tuple/string bug (see entry
below) was possible because nothing prevented a tool wrapper from passing
the wrong type into `ToolResult.message`. That specific instance was
fixed already, but the *pattern* that allowed it was still open — any
other tool with the same mistake would fail the same way, deep inside
`execute_plan()`'s string join, far from the real cause.

**Fix:** `ToolResult.__post_init__` now validates `success` is a real
`bool`, `message` is a real `str`, and `speech` is a `str` or `None` —
raising a clear `TypeError` immediately, naming the actual problem.

**Why this can't introduce a new crash:** every tool handler already runs
inside `registry.safe()`'s try/except, which converts *any* exception
(including this new validation error) into a graceful failed `ToolResult`.
Verified directly: a handler reproducing the exact tuple bug now returns
a clean `ToolResult(success=False, message="... must be a str ...")`
instead of an uncaught exception three frames later.

**Tests:** `tests/test_registry.py` (11 tests) — normal usage unaffected,
every invalid-input case raises correctly, and the safe()-wrapper
absorption property is verified directly.

### 2. Defense-in-depth in `execute_plan()`'s message join

`" ".join(messages)` now coerces via `str(m)`. Redundant given fix #1
above under normal operation — deliberately kept as a second, independent
layer so this specific join can never crash even if something upstream
ever bypasses normal `ToolResult` construction.

### 3. Fixed unlocked race on `_model_failure_streak`

**Root cause:** `/chat` is a synchronous FastAPI route, which Starlette
runs in a thread pool — concurrent requests genuinely execute on
different OS threads. `_cooldown_until` mutations were already
lock-protected; `_model_failure_streak`'s read-modify-write increments
(added in an earlier session) were not.

**Fix:** added `_bump_failure_streak()` / `_reset_failure_streak()`
helpers, both using the same `self._lock` already protecting
`_cooldown_until`.

**Tests:** `tests/test_dependencies.py::test_model_failure_streak_thread_safe_under_real_concurrency`
— 20 genuine `threading.Thread` workers racing on the same counters.
Result: exactly 20/20/20 per model index, zero lost updates. (A failing
version of this test, run against the pre-fix code, would show counts
below 20 on at least one key — the classic signature of a lost update.)

**All 145 tests pass** (134 pre-existing/v1.1.1 + 11 new), zero
regressions, confirming "preserve existing behavior."

---

## Unreleased (post v1.1.1)

### Fixed: `ImportError` in YouTube's URL fallback path

**Symptom** (from a real production log):
```
ImportError: cannot import name '_find_chrome_exe' from 'tools.chrome_session'
```
Triggered whenever Selenium-based YouTube automation failed mid-session
(e.g. the automation Chrome window closed/crashed) and the code tried to
fall back to just opening a search URL directly in a browser.

**Root cause:** `tools/chrome_session.py` was rewritten earlier this
session to support multiple browser engines (Chrome and Edge, auto-
detected). That rewrite replaced the standalone `_find_chrome_exe()`
function with `_find_engine()` (returns an engine dict — name, display
name, and resolved exe path — rather than a bare path string).
`tools/youtube_tool.py`'s fallback function (`_url_fallback`) was never
updated to match and kept importing the now-removed function.

The system didn't fully break — `agent/goal_loop.py`'s existing retry
logic caught the exception, re-planned, and eventually succeeded a
different way — but that was masking a real bug behind ~10-15 seconds of
extra latency and a logged exception on every occurrence, not actually
working correctly.

**Fix:** `_url_fallback` now calls `_find_engine()` and reads
`engine["exe_path"]` / `engine["display_name"]`, matching the current
`chrome_session.py` API. No behavior change from the user's perspective —
the fallback still opens the search URL in whichever real browser engine
is installed — this just stops it from crashing first.

**Regression test:** `tests/test_youtube_fallback.py` (5 tests) — covers
the exact ImportError scenario, correct engine-exe launching, fallback to
`webbrowser.open()` when no engine is found, and survival of a failed
`Popen` call.

**Lesson for future refactors:** when a module's public function surface
changes (removed/renamed function, changed return shape), grep for every
caller across the whole codebase before considering the refactor done —
`grep -rn "_find_chrome_exe" --include=*.py .` would have caught this
immediately. This is exactly the kind of drift the Architecture Review's
Finding 7.1 (missing enforced contracts) was warning about; v1.1.2
(Reliability & Type Safety) is the planned fix for the underlying pattern,
not just this one instance of it.
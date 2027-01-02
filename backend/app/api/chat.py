"""
Chat router  —  POST /chat
==========================
"""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException

from agent.planner import plan
from agent.executor import execute_plan, execute_step
from agent.goal_loop import run_goal
from agent.predictor import predict
from agent.context import get_planner_context, get_persona_context
from agent.intent_gate import looks_like_tool_request
from agent.instant_engine import match as instant_match
from agent.autonomy import get_autonomous_runner
from agent.capabilities import get_capability_registry
from agent.goal_engine import get_goal_engine
from agent.os_core import get_os
from agent.plugins import get_plugin_manager
from agent.vision_engine import get_vision_engine
from agent.world_state import get_world_state
from app import confirmations
from app.models import ChatRequest, GoalCreateRequest
from app.persona import (
    build_chat_prompt,
    matches_sleep_intent,
    sleep_response,
    EMOTION_TAGS,
)
from config.settings import GEMINI_CHAT_TEMPERATURE
from memory import mood_state
from memory.memory_manager import (
    load_memory,
    add_conversation_turn,
    set_last_emotion,
    search_memory,
)
from utils.logger import get_logger
from utils.trace import new_trace

logger = get_logger(__name__)
router = APIRouter()

# Same whitelist the frontend's EMOTION_REGEX enforces. Previously this was
# `\[(\w+)\]` — any bracketed word — so a Gemini reply with an off-list tag
# (typo or an invented mood) would match here, get stored as the "last
# emotion", but silently fail the frontend's stricter regex and leak into
# the displayed chat bubble as raw "[TAG] ..." text instead of being
# stripped. Keeping both regexes in sync fixes that.
_EMOTION_NAMES = "|".join(tag.strip("[]") for tag in EMOTION_TAGS)
EMOTION_REGEX = re.compile(rf"^\[({_EMOTION_NAMES})\]", re.IGNORECASE)

# Gemini is asked to append `MEMORY: <note>` on its own line when something
# emotionally significant came up — this pulls it out of the reply before
# it's shown/spoken, and feeds it into persistent mood/event memory.
_MEMORY_LINE_REGEX = re.compile(r"(?im)^\s*MEMORY:\s*(.+)\s*$")


def _get_model():
    from app.dependencies import get_gemini_model
    return get_gemini_model()


def _strip_memory_line(reply: str) -> tuple[str, str | None]:
    match = _MEMORY_LINE_REGEX.search(reply)
    if not match:
        return reply, None
    note = match.group(1).strip()
    cleaned = _MEMORY_LINE_REGEX.sub("", reply).strip()
    return cleaned, note


@router.get("/state")
def get_state():
    """Return the current World State snapshot (protected by API token when enabled)."""
    return get_world_state().snapshot()


@router.get("/capabilities")
def get_capabilities(
    domain: str | None = None,
    tag: str | None = None,
    platform: str | None = None,
    q: str | None = None,
):
    """Return registered capabilities and domain summary (protected by API token)."""
    registry = get_capability_registry()
    items = registry.to_dict_list(domain=domain, tag=tag, platform=platform, query=q)
    return {
        "total": len(items),
        "domains": registry.domains(),
        "capabilities": items,
    }


@router.get("/plugins")
def get_plugins():
    """Return discovered/loaded/errored plugins (protected by API token when enabled)."""
    plugins = get_plugin_manager().list_plugins()
    return {
        "total": len(plugins),
        "plugins": plugins,
    }


@router.get("/memory/search")
def memory_search(q: str = "", limit: int = 10):
    """Search memory across long-term facts, conversations, actions, and mood events."""
    bounded = max(1, min(50, limit))
    results = search_memory(q, limit=bounded)
    return {
        "query": q,
        "total": len(results),
        "results": results,
    }


@router.get("/goals")
def list_goals(status: str | None = None, limit: int = 25):
    """List tracked goals (protected by API token when enabled)."""
    bounded = max(1, min(100, limit))
    goals = [g.to_dict() for g in get_goal_engine().list_goals(status=status, limit=bounded)]
    return {"total": len(goals), "goals": goals}


@router.post("/goals")
def create_goal(request: GoalCreateRequest):
    """Create a tracked goal (protected by API token when enabled)."""
    goal = get_goal_engine().create_goal(
        request.title,
        description=request.description,
        priority=request.priority,
        max_attempts=request.max_attempts,
    )
    return goal.to_dict()


@router.post("/goals/{goal_id}/cancel")
def cancel_goal(goal_id: str):
    """Cancel an active or pending goal (protected by API token when enabled)."""
    goal = get_goal_engine().cancel_goal(goal_id)
    if goal is None:
        raise HTTPException(status_code=404, detail=f"Goal '{goal_id}' not found.")
    return goal.to_dict()


@router.get("/vision/status")
def vision_status():
    """Return honest Vision Engine backend availability (protected by API token)."""
    return get_vision_engine().health_summary()


@router.get("/autonomy/status")
def autonomy_status():
    """Return AutonomousRunner status and policy (protected by API token)."""
    return get_autonomous_runner().status()


@router.post("/autonomy/pause")
def autonomy_pause():
    """Pause autonomous goal execution (protected by API token)."""
    return get_autonomous_runner().pause()


@router.post("/autonomy/resume")
def autonomy_resume():
    """Resume autonomous goal execution from paused state (protected by API token)."""
    return get_autonomous_runner().resume()


@router.post("/autonomy/stop")
def autonomy_stop():
    """Stop (kill switch) autonomous goal execution (protected by API token)."""
    return get_autonomous_runner().stop()


@router.get("/os/status")
def os_status():
    """Return unified PrernaOS v2.0 subsystem status (protected by API token)."""
    return get_os().status()


@router.get("/os/overview")
def os_overview():
    """Return full PrernaOS v2.0 operational snapshot (protected by API token)."""
    return get_os().overview()


@router.post("/chat")
def chat(request: ChatRequest):
    user_message = request.message.strip()

    # Everything in this request — including every logger.info() call in
    # every module it touches (planner, executor, dependencies, tools,
    # ...), none of which needed to change — now carries this same Trace
    # ID automatically via contextvars. See utils/trace.py + utils/logger.py.
    with new_trace(user_message[:60]) as trace:
        try:
            lower_message = user_message.lower()

            logger.info("Chat: %s", user_message)

            # Security: the request's `confirmed`/`confirmed_step` are only
            # claims. They count only if backed by a valid single-use token
            # the server issued with the confirmation prompt, and the step
            # that re-executes is the server-held one (never the client's).
            confirmed, confirmed_step = confirmations.resolve(
                request.confirmed or bool(request.confirmed_step),
                request.confirmation_token,
                user_message,
            )
            if (request.confirmed or request.confirmed_step) and not confirmed:
                logger.warning("Ignoring confirmation claim without a valid token.")

            open_events = mood_state.get_open_events()

            # ── Going-to-sleep shortcut (zero Gemini quota, intent-detected —
            # not a literal hardcoded phrase match) ─────────────────────────
            if matches_sleep_intent(lower_message):
                reply = sleep_response(open_events)
                add_conversation_turn("user", user_message)
                add_conversation_turn("assistant", reply)
                set_last_emotion("CARING")
                mood_state.update_from_tag("CARING")
                return {"response": reply, "speech": reply}

            # ── Tier 0: Instant Engine — zero-LLM, zero-context-loading fast
            # path for unambiguous commands (volume, lock, screenshot, brightness
            # with a plain number, opening a known app, ...). Checked before ANY
            # memory/context loading or Gemini call — this is what actually
            # makes "volume up" feel instant instead of waiting on a full
            # pipeline built for compound, ambiguous requests. A miss here is
            # always safe: falls through to the normal pipeline below exactly
            # as if this check didn't exist. Skipped during a confirmation
            # retry (request.confirmed_step), which is handled explicitly below.
            if not confirmed_step:
                with trace.stage("tier0_check"):
                    instant_step = instant_match(user_message)
                if instant_step is not None:
                    add_conversation_turn("user", user_message)
                    with trace.stage("tier0_execute"):
                        tool_result = execute_plan([instant_step], confirmed=confirmed)

                    if tool_result.data and tool_result.data.get("requires_confirmation"):
                        reply = f"[CALM] {tool_result.message}"
                        speech = tool_result.speech or tool_result.message
                        add_conversation_turn("assistant", reply)
                        return {
                            "response": reply,
                            "speech": speech,
                            "requires_confirmation": True,
                            "pending_step": tool_result.data.get("step"),
                            "confirmation_token": confirmations.issue(tool_result.data.get("step"), user_message),
                        }

                    reply = f"[CALM] {tool_result.message}"
                    speech = tool_result.speech or tool_result.message
                    set_last_emotion("CALM")
                    add_conversation_turn("assistant", reply)
                    return {"response": reply, "speech": speech}

            # ── Memory ────────────────────────────────────────────────────────
            with trace.stage("context_load"):
                memory = load_memory()
                profile      = memory.get("profile", {})
                habits       = memory.get("habits", {})
                preferences  = memory.get("preferences", {})
                planner_ctx   = get_planner_context()
                contacts      = planner_ctx["contacts"]
                active_window = planner_ctx["active_window"]
                session_state = planner_ctx["session"]
                world_state   = planner_ctx.get("world_state")
                persona_ctx   = get_persona_context()
                recent_turns  = persona_ctx["recent_turns"]

                # ── Predictive suggestions ────────────────────────────────────
                suggestions    = predict(user_message, memory)
                prediction_text = suggestions[0] if suggestions else ""

                model = _get_model()

            # ── Intent gate: skip the planner's Gemini call entirely for
            # messages that don't plausibly need a tool (saves ~half the
            # Gemini calls for ordinary conversation, which is most of usage
            # and where quota exhaustion hits hardest) ─────────────────────
            add_conversation_turn("user", user_message)

            if confirmed_step:
                # Deterministic confirmation retry: re-execute the EXACT step
                # that asked for confirmation, instead of resending the
                # original text through the planner again. Two Gemini planning
                # calls for the literal same message aren't guaranteed to agree
                # — this is what actually fixes a dangerous action silently
                # rerouting to plain chat several turns after the user already
                # said yes (observed in practice with whatsapp.block).
                with trace.stage("confirmed_step_execute"):
                    tool_result = execute_step(confirmed_step, confirmed=True)
            elif looks_like_tool_request(user_message):
                # goal_loop: plan + execute, and on a genuine failure (not
                # chat, not a confirmation gate), re-plan with that failure as
                # context and retry — bounded, and identical latency/behavior
                # to the old direct plan()+execute_plan() call whenever the
                # first attempt already succeeds (the common case).
                with trace.stage("planner_and_execute"):
                    if world_state is not None:
                        tool_result = run_goal(
                            user_message, model, contacts, recent_turns, active_window, session_state,
                            confirmed=confirmed, world_state=world_state,
                        )
                    else:
                        tool_result = run_goal(
                            user_message, model, contacts, recent_turns, active_window, session_state,
                            confirmed=confirmed,
                        )
            else:
                with trace.stage("chat_plan_step"):
                    tool_result = execute_plan(
                        [{"tool": "chat", "args": {}, "reason": "No tool vocabulary detected — pure conversation."}],
                        confirmed=confirmed,
                    )
            is_chat = bool(tool_result.data and tool_result.data.get("is_chat"))

            # Tool executed — return immediately, NO second Gemini call needed
            if not is_chat:
                if tool_result.data and tool_result.data.get("requires_confirmation"):
                    reply = f"[CALM] {tool_result.message}"
                    speech = tool_result.speech or tool_result.message
                    add_conversation_turn("assistant", reply)
                    return {
                        "response": reply,
                        "speech": speech,
                        "requires_confirmation": True,
                        # The frontend stores this and sends it back verbatim as
                        # confirmed_step if the user says yes — see above.
                        "pending_step": tool_result.data.get("step"),
                        "confirmation_token": confirmations.issue(tool_result.data.get("step"), user_message),
                    }

                reply = f"[CALM] {tool_result.message}"
                speech = tool_result.speech or tool_result.message
                set_last_emotion("CALM")
                add_conversation_turn("assistant", reply)
                return {"response": reply, "speech": speech}

            # ── Pure conversation — 1 Gemini call ─────────────────────────────
            with trace.stage("prompt_build"):
                prompt = build_chat_prompt(
                    user_message=user_message,
                    profile=profile,
                    contacts=contacts,
                    habits=habits,
                    preferences=preferences,
                    history=request.history,
                    mood_description=persona_ctx["mood_description"],
                    open_events=open_events,
                )

            # generate_content NEVER raises on quota — manager handles it
            with trace.stage("gemini_chat_call"):
                response = model.generate_content(
                    prompt,
                    generation_config={"temperature": GEMINI_CHAT_TEMPERATURE},
                )

            reply = (
                response.text.strip()
                if response.text
                else "[CALM] I'm sorry Saurav, something went wrong."
            )

            reply, memory_note = _strip_memory_line(reply)
            speech = reply  # capture before appending the text-only suggestion tail

            if prediction_text:
                reply += f"\n\n[Suggestion] {prediction_text}"

            emotion_match = EMOTION_REGEX.match(reply)
            if emotion_match:
                tag = emotion_match.group(1).upper()
                set_last_emotion(tag)
                mood_state.update_from_tag(tag)

            if memory_note:
                mood_state.remember_event(memory_note)

            add_conversation_turn("assistant", reply)
            return {"response": reply, "speech": speech}

        except Exception as exc:
            logger.exception("Chat error: %s", exc)
            # Return a friendly response instead of a 500 that crashes the frontend
            friendly = "[CALM] Sorry Saurav, something went wrong on my end. Try again."
            return {"response": friendly, "speech": friendly}
        finally:
            logger.info(trace.summary())
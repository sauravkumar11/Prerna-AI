# -*- coding: utf-8 -*-
"""Tests for app.confirmations - the server-side gate that stops a client
from simply claiming `confirmed: true` to skip the "Are you sure?" prompt."""

from app import confirmations
from app.confirmations import ConfirmationStore

STEP = {"tool": "system", "args": {"action": "shutdown"}}


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_token_is_single_use():
    store = ConfirmationStore()
    token = store.issue(STEP, "shut down")
    first = store.consume(token)
    assert first is not None and first.step == STEP
    assert store.consume(token) is None  # replay rejected


def test_missing_or_unknown_token_rejected():
    store = ConfirmationStore()
    store.issue(STEP, "shut down")
    assert store.consume(None) is None
    assert store.consume("") is None
    assert store.consume("not-a-real-token") is None


def test_token_expires():
    clock = FakeClock()
    store = ConfirmationStore(ttl_seconds=60, clock=clock)
    token = store.issue(STEP, "shut down")
    clock.now += 61
    assert store.consume(token) is None


def test_token_valid_just_before_expiry():
    clock = FakeClock()
    store = ConfirmationStore(ttl_seconds=60, clock=clock)
    token = store.issue(STEP, "shut down")
    clock.now += 59
    assert store.consume(token) is not None


def test_store_is_bounded_and_drops_oldest():
    store = ConfirmationStore(max_pending=3)
    tokens = [store.issue({"n": i}, "m") for i in range(5)]
    assert len(store) <= 3
    assert store.consume(tokens[0]) is None  # oldest evicted
    assert store.consume(tokens[-1]) is not None  # newest kept


def test_stored_step_is_a_copy():
    store = ConfirmationStore()
    step = {"tool": "system", "args": {"action": "shutdown"}}
    token = store.issue(step, "m")
    step["args"]["action"] = "something_else"  # caller mutates afterwards
    assert store.consume(token).step["args"]["action"] == "shutdown"


# ── resolve(): what chat.py actually calls ──────────────────────────────────

def test_resolve_unclaimed_is_not_confirmed():
    assert confirmations.resolve(False, None, "hello") == (False, None)


def test_resolve_claim_without_token_is_rejected():
    # The attack: {"message": "shut down", "confirmed": true}
    assert confirmations.resolve(True, None, "shut down") == (False, None)


def test_resolve_claim_with_forged_token_is_rejected():
    assert confirmations.resolve(True, "forged", "shut down") == (False, None)


def test_resolve_valid_token_returns_server_held_step():
    token = confirmations.issue(STEP, "shut down")
    confirmed, step = confirmations.resolve(True, token, "shut down")
    assert confirmed is True
    assert step == STEP


def test_resolve_token_cannot_be_replayed():
    token = confirmations.issue(STEP, "shut down")
    assert confirmations.resolve(True, token, "shut down")[0] is True
    assert confirmations.resolve(True, token, "shut down") == (False, None)


def test_resolve_legacy_no_step_requires_same_message():
    ok_token = confirmations.issue(None, "delete my file")
    assert confirmations.resolve(True, ok_token, "  delete my file ") == (True, None)

    other_token = confirmations.issue(None, "delete my file")
    # Same token, different message: must not unlock a different action.
    assert confirmations.resolve(True, other_token, "format the disk") == (False, None)

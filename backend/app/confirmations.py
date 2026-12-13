"""
Confirmations
=============
Server-side bookkeeping for the "Are you sure?" round trip on dangerous
actions (shutdown, restart, delete, ...).

WHY THIS EXISTS
---------------
Previously the client alone decided whether an action was confirmed: the
request body carried ``confirmed: true`` and even the full ``confirmed_step``
to execute. Anything that could reach ``POST /chat`` could therefore skip the
prompt and run any tool action directly.

Now the server is the only party that can authorise a confirmation:

1. A dangerous step comes back from the executor needing confirmation.
2. The server stores that exact step under a random, single-use token and
   returns the token to the client with the prompt.
3. When the user says yes, the client sends the token back. The server looks
   the step up itself and ignores any step/flag the client supplied that is
   not backed by a valid token.

Tokens expire quickly, work exactly once, and the store is bounded so it
can't grow without limit. Pure standard library - no FastAPI/config imports,
so it is trivially unit-testable.
"""

from __future__ import annotations

import copy
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

DEFAULT_TTL_SECONDS = 120.0
DEFAULT_MAX_PENDING = 50


@dataclass(frozen=True)
class PendingConfirmation:
    """A step the user has been asked to confirm."""

    step: Optional[Dict[str, Any]]
    message: str
    expires_at: float


class ConfirmationStore:
    def __init__(
        self,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_pending: int = DEFAULT_MAX_PENDING,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max_pending
        self._clock = clock
        self._pending: Dict[str, PendingConfirmation] = {}
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        for token in [t for t, p in self._pending.items() if p.expires_at <= now]:
            del self._pending[token]
        # Bounded: if still over the cap, drop the oldest entries first
        # (dicts keep insertion order).
        while len(self._pending) >= self._max:
            del self._pending[next(iter(self._pending))]

    def issue(self, step: Optional[Dict[str, Any]], message: str = "") -> str:
        """Remember ``step`` and return the single-use token that unlocks it."""
        token = secrets.token_urlsafe(24)
        now = self._clock()
        with self._lock:
            self._prune(now)
            self._pending[token] = PendingConfirmation(
                step=copy.deepcopy(step) if step is not None else None,
                message=(message or "").strip(),
                expires_at=now + self._ttl,
            )
        return token

    def consume(self, token: Optional[str]) -> Optional[PendingConfirmation]:
        """Return and invalidate the pending confirmation, or None if the
        token is missing, unknown, already used, or expired."""
        if not token:
            return None
        now = self._clock()
        with self._lock:
            pending = self._pending.pop(token, None)
        if pending is None or pending.expires_at <= now:
            return None
        return pending

    def __len__(self) -> int:
        with self._lock:
            return len(self._pending)


# Process-wide store used by the chat router.
store = ConfirmationStore()


def issue(step: Optional[Dict[str, Any]], message: str = "") -> str:
    return store.issue(step, message)


def resolve(
    claimed: bool,
    token: Optional[str],
    message: str,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Decide whether a request that CLAIMS to be confirmed really is.

    Returns ``(confirmed, step)``:
      * ``(False, None)`` - not confirmed (nothing claimed, or the token is
        missing/unknown/used/expired). The caller must treat the request as
        an ordinary, unconfirmed one - dangerous actions will simply ask
        again.
      * ``(True, step)``  - confirmed; re-execute this server-held ``step``.
      * ``(True, None)``  - confirmed with no stored step (legacy fallback);
        only honoured when the message is the one that was confirmed.
    """
    if not claimed:
        return False, None
    pending = store.consume(token)
    if pending is None:
        return False, None
    if pending.step is not None:
        return True, pending.step
    if pending.message and pending.message == (message or "").strip():
        return True, None
    return False, None

"""
Security helpers
================
Optional shared-secret protection for the API, plus a helper for spotting
non-local bind addresses.

The backend can drive the whole desktop (shutdown, files, WhatsApp, ...), so
it must never be reachable by other machines unauthenticated:

* By default it binds to 127.0.0.1 (see config.settings.HOST).
* If you deliberately expose it (HOST=0.0.0.0, a tunnel, a container), set
  PRERNA_API_TOKEN in backend/.env and VITE_API_TOKEN for the frontend; every
  /chat request must then send the secret in the X-Prerna-Token
  header.
"""

from __future__ import annotations

import hmac
from typing import Optional

from fastapi import Header, HTTPException

from config import settings

TOKEN_HEADER = "X-Prerna-Token"

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def is_loopback_host(host: str) -> bool:
    """True when ``host`` only accepts connections from this machine."""
    return (host or "").strip().lower() in _LOOPBACK_HOSTS


def token_is_valid(provided: Optional[str], expected: str) -> bool:
    """Constant-time comparison. No expected token configured -> allowed."""
    if not expected:
        return True
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def require_api_token(x_prerna_token: Optional[str] = Header(default=None)) -> None:
    """FastAPI dependency: reject the request unless the token matches."""
    if not token_is_valid(x_prerna_token, settings.API_TOKEN):
        raise HTTPException(status_code=401, detail="Missing or invalid API token.")

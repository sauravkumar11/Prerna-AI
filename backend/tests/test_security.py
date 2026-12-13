# -*- coding: utf-8 -*-
"""Tests for app.security - optional API token + loopback detection."""

import pytest
from fastapi import HTTPException

from app import security
from config import settings


def test_no_token_configured_allows_everything():
    assert security.token_is_valid(None, "") is True
    assert security.token_is_valid("anything", "") is True


def test_token_configured_requires_exact_match():
    assert security.token_is_valid("s3cret", "s3cret") is True
    assert security.token_is_valid("wrong", "s3cret") is False
    assert security.token_is_valid("", "s3cret") is False
    assert security.token_is_valid(None, "s3cret") is False


def test_require_api_token_rejects_with_401(monkeypatch):
    monkeypatch.setattr(settings, "API_TOKEN", "s3cret")
    with pytest.raises(HTTPException) as exc:
        security.require_api_token(None)
    assert exc.value.status_code == 401
    with pytest.raises(HTTPException):
        security.require_api_token("nope")
    assert security.require_api_token("s3cret") is None


def test_require_api_token_open_when_unset(monkeypatch):
    monkeypatch.setattr(settings, "API_TOKEN", "")
    assert security.require_api_token(None) is None


@pytest.mark.parametrize("host,expected", [
    ("127.0.0.1", True), ("localhost", True), ("::1", True),
    ("0.0.0.0", False), ("192.168.1.5", False), ("", False),
])
def test_is_loopback_host(host, expected):
    assert security.is_loopback_host(host) is expected


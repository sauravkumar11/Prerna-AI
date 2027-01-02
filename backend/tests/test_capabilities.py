"""Tests for v1.4 Capability Registry (`agent.capabilities`) and API wiring."""

from __future__ import annotations

import pytest

import tools  # noqa: F401 - ensures all built-in tools are registered
from agent.capabilities import (
    CapabilityRegistry,
    get_capability_registry,
    reset_capability_registry,
)
from agent.registry import ToolResult, action, get_registry
from app.api import chat as chat_api
from app.api import health as health_api


@pytest.fixture(autouse=True)
def _fresh_cap_registry():
    reset_capability_registry()
    yield
    reset_capability_registry()


class TestCapabilityRegistry:
    def test_sync_indexes_all_builtin_actions_without_general_fallback(self):
        reg = get_capability_registry()
        total = reg.sync()
        assert total > 0

        # Every built-in action registered by tools/* should appear in CapabilityRegistry
        raw_count = sum(len(t.actions) for t in get_registry().values())
        assert total == raw_count

        # Verify all built-in tools have an explicit domain (not falling back to 'general')
        all_caps = reg.list_all()
        assert all(c.domain != "general" for c in all_caps), [c.id for c in all_caps if c.domain == "general"]

    def test_lookup_and_filtering(self):
        reg = get_capability_registry()
        cap = reg.get("whatsapp.read_messages")
        assert cap is not None
        assert cap.domain == "communication"
        assert cap.required_args == ("contact",)
        assert cap.supports_platform("win32")
        assert not cap.supports_platform("linux")

        # Cross-platform capability
        file_cap = reg.get("file.create")
        assert file_cap is not None
        assert file_cap.supports_platform("linux")
        assert file_cap.supports_platform("win32")

        # Domain + dangerous filters
        comm_caps = reg.list_all(domain="communication")
        assert len(comm_caps) >= 5
        assert all(c.domain == "communication" for c in comm_caps)

        dangerous_caps = reg.list_all(dangerous=True)
        assert any(c.id == "system.shutdown" for c in dangerous_caps)
        assert all(c.dangerous for c in dangerous_caps)

        linux_caps = reg.list_all(platform="linux")
        assert all(c.supports_platform("linux") for c in linux_caps)
        assert not any(c.id == "whatsapp.read_messages" for c in linux_caps)

        tagged = reg.list_all(tag="git")
        assert any(c.id == "coding.git_status" for c in tagged)

    def test_search_ranking_and_serialization(self):
        reg = get_capability_registry()
        hits = reg.search("whatsapp.read_messages", limit=5)
        assert hits and hits[0].id == "whatsapp.read_messages"

        weather_hits = reg.search("weather")
        assert any(c.id == "search.weather" for c in weather_hits)

        assert reg.search("   ") == []

        dicts = reg.to_dict_list(query="weather", domain="search", platform="linux")
        assert len(dicts) >= 1
        assert isinstance(dicts[0]["required_args"], list)
        assert isinstance(dicts[0]["tags"], list)
        assert dicts[0]["source"] == "builtin"

        summary_text = reg.describe_by_domain("search")
        assert "[search]" in summary_text
        assert "search.weather" in summary_text
        assert "no matching capabilities" in reg.describe_by_domain("nonexistent_domain")

    def test_custom_action_metadata_and_sync_pickup(self):
        reg = CapabilityRegistry()

        @action(
            "custom_cap_test",
            "ping",
            "Test capability metadata override.",
            domain="diagnostics",
            tags=["healthcheck", "probe"],
            platforms=("linux", "win32"),
        )
        def _ping() -> ToolResult:
            return ToolResult(True, "pong")

        try:
            reg.sync()
            cap = reg.get("custom_cap_test.ping")
            assert cap is not None
            assert cap.domain == "diagnostics"
            assert "healthcheck" in cap.tags
            assert cap.platforms == ("linux", "win32")
            assert cap.supports_platform("linux")
            assert not cap.supports_platform("darwin")
        finally:
            get_registry().pop("custom_cap_test", None)


class TestCapabilityEndpoints:
    def test_get_capabilities_and_health_summary(self):
        all_resp = chat_api.get_capabilities()
        assert all_resp["total"] > 0
        assert "communication" in all_resp["domains"]

        filtered = chat_api.get_capabilities(domain="search", q="weather", platform="linux")
        assert filtered["total"] >= 1
        assert all(item["domain"] == "search" for item in filtered["capabilities"])

        health_resp = health_api.health()
        cap_health = health_resp["checks"]["capabilities"]
        assert cap_health["status"] == "ready"
        assert cap_health["total"] == all_resp["total"]

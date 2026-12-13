"""
Tests for v1.2.1 Bug 5: whatsapp_actions.read_messages / has_unread_messages
and their whatsapp_tool.py wrappers.

These verify DECISION LOGIC only — tier ordering (UI Automation first, OCR
only as fallback), honest failure when nothing is found, and argument
clamping in the wrapper. Whether WhatsApp Desktop's real accessibility tree
exposes message text the way tier 1 assumes can ONLY be confirmed against a
live install; see the unverified-caveat comments in whatsapp_actions.py.
"""
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import whatsapp_actions as wa  # noqa: E402
from tools import whatsapp_tool as wt  # noqa: E402


@pytest.fixture
def chat_opens_ok():
    """Make the open/search/focus steps succeed without touching a real UI."""
    with patch.object(wa, "open_whatsapp", return_value=(True, "WhatsApp is open.")), \
         patch.object(wa, "search_contact", return_value=True), \
         patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
         patch.object(wa.time, "sleep"):
        yield


class TestReadMessagesTierOrder:
    def test_uses_uia_result_and_never_runs_ocr_when_uia_succeeds(self, chat_opens_ok):
        with patch.object(wa, "_read_messages_via_uia", return_value=["hi", "how are you"]), \
             patch.object(wa, "_read_messages_via_ocr") as mock_ocr:
            ok, message = wa.read_messages("Mani", 5)
        assert ok is True
        assert message == "hi\nhow are you"
        mock_ocr.assert_not_called()

    def test_falls_back_to_ocr_only_when_uia_finds_nothing(self, chat_opens_ok):
        with patch.object(wa, "_read_messages_via_uia", return_value=[]), \
             patch.object(wa, "_read_messages_via_ocr", return_value="raw screen text"):
            ok, message = wa.read_messages("Mani", 5)
        assert ok is True
        assert "raw screen text" in message
        assert "couldn't read individual messages precisely" in message

    def test_honest_failure_when_both_tiers_find_nothing(self, chat_opens_ok):
        with patch.object(wa, "_read_messages_via_uia", return_value=[]), \
             patch.object(wa, "_read_messages_via_ocr", return_value=""):
            ok, message = wa.read_messages("Mani", 5)
        assert ok is False
        assert "couldn't read the messages" in message


class TestReadMessagesOpenFailures:
    def test_fails_cleanly_if_whatsapp_wont_open(self):
        with patch.object(wa, "open_whatsapp", return_value=(False, "not installed")):
            ok, message = wa.read_messages("Mani")
        assert ok is False
        assert message == "not installed"

    def test_fails_cleanly_if_search_loses_focus(self):
        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "search_contact", return_value=False):
            ok, message = wa.read_messages("Mani")
        assert ok is False
        assert "Mani" in message


class TestReadMessagesViaUia:
    def test_returns_only_last_n_non_empty_texts(self):
        def item(text):
            m = MagicMock()
            m.window_text.return_value = text
            return m

        fake_window = MagicMock()
        fake_window.descendants.return_value = [item("a"), item(""), item("b"), item("c"), item("d")]
        fake_desktop_cls = MagicMock()
        fake_desktop_cls.return_value.window.return_value = fake_window

        with patch.dict(sys.modules, {"pywinauto": MagicMock(Desktop=fake_desktop_cls)}), \
             patch.object(wa, "_nudge_accessibility_engine"):
            result = wa._read_messages_via_uia(2)
        assert result == ["c", "d"]

    def test_returns_empty_list_when_pywinauto_missing(self):
        import builtins
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "pywinauto":
                raise ImportError("no pywinauto")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=fake_import):
            assert wa._read_messages_via_uia(5) == []


class TestHasUnreadMessages:
    def _patched_window(self, names):
        def row(name):
            m = MagicMock()
            m.window_text.return_value = name
            return m

        fake_window = MagicMock()
        fake_window.descendants.return_value = [row(n) for n in names]
        fake_desktop_cls = MagicMock()
        fake_desktop_cls.return_value.window.return_value = fake_window
        return patch.dict(sys.modules, {"pywinauto": MagicMock(Desktop=fake_desktop_cls)})

    def test_reports_rows_that_mention_unread(self):
        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
             patch.object(wa, "_nudge_accessibility_engine"), \
             self._patched_window(["Mani, 3 unread messages", "Dad, last seen today"]):
            ok, message = wa.has_unread_messages()
        assert ok is True
        assert "Mani" in message
        assert "Dad" not in message

    def test_reports_none_when_no_row_mentions_unread(self):
        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
             patch.object(wa, "_nudge_accessibility_engine"), \
             self._patched_window(["Mani", "Dad"]):
            ok, message = wa.has_unread_messages()
        assert ok is True
        assert "No unread" in message

    def test_fails_cleanly_if_whatsapp_wont_open(self):
        with patch.object(wa, "open_whatsapp", return_value=(False, "not installed")):
            ok, message = wa.has_unread_messages()
        assert ok is False


class TestToolWrappers:
    def test_read_messages_wrapper_passes_through_success_and_message(self):
        with patch.object(wt, "_read_messages", return_value=(True, "hello")) as mock_read:
            result = wt.read_messages("Mani", 3)
        assert result.success is True
        assert result.message == "hello"
        mock_read.assert_called_once_with("Mani", 3)

    def test_read_messages_wrapper_passes_through_honest_failure(self):
        with patch.object(wt, "_read_messages", return_value=(False, "nope")):
            result = wt.read_messages("Mani")
        assert result.success is False

    @pytest.mark.parametrize("raw,expected", [(0, 1), (100, 20), ("7", 7), ("abc", 5), (None, 5)])
    def test_read_messages_wrapper_clamps_max_messages(self, raw, expected):
        with patch.object(wt, "_read_messages", return_value=(True, "x")) as mock_read:
            wt.read_messages("Mani", raw)
        mock_read.assert_called_once_with("Mani", expected)

    def test_check_unread_wrapper_passes_through(self):
        with patch.object(wt, "_has_unread_messages", return_value=(True, "none")):
            result = wt.check_unread()
        assert result.success is True
        assert result.message == "none"
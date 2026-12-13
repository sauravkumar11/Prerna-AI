"""Tests for whatsapp_actions and agent.verification with mocked OS/UI layers."""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock, patch

import whatsapp_actions as wa
from agent import verification
from agent.registry import ToolResult


# ── whatsapp_actions ────────────────────────────────────────────────────────

class TestWhatsAppActions:
    def _mock_focus_and_sleep(self, focused: bool = True):
        return (
            patch.object(wa, "open_whatsapp", return_value=(focused, "ok" if focused else "fail")),
            patch.object(wa, "_ensure_whatsapp_focused", return_value=focused),
            patch.object(wa.time, "sleep"),
            patch.object(wa.pyautogui, "hotkey"),
            patch.object(wa.pyautogui, "press"),
            patch.object(wa.pyperclip, "copy"),
        )

    def test_ensure_focused_and_open_whatsapp(self):
        fake_win32 = types.SimpleNamespace(
            GetForegroundWindow=lambda: 1,
            GetWindowText=lambda h: "WhatsApp",
        )
        with patch.dict(sys.modules, {"win32gui": fake_win32}), \
             patch.object(wa.subprocess, "Popen"):
            ok, msg = wa.open_whatsapp()
        assert ok and "open" in msg.lower()

        not_wa = types.SimpleNamespace(
            GetForegroundWindow=lambda: 1,
            GetWindowText=lambda h: "Notepad",
        )
        t_vals = iter([0.0, 0.5, 11.0])
        with patch.dict(sys.modules, {"win32gui": not_wa}), \
             patch.object(wa.time, "time", side_effect=lambda: next(t_vals, 12.0)), \
             patch.object(wa.time, "sleep"), \
             patch.object(wa.subprocess, "Popen"):
            ok2, _ = wa.open_whatsapp()
        assert not ok2

    def test_search_contact_and_send_message(self):
        with patch.object(wa, "_ensure_whatsapp_focused", return_value=False):
            assert not wa.search_contact("Mom")

        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
             patch.object(wa.time, "sleep"), \
             patch.object(wa.pyautogui, "hotkey"), \
             patch.object(wa.pyautogui, "press"), \
             patch.object(wa.pyperclip, "copy"):
            ok, msg = wa.send_message("Mom", "Hello")
        assert ok and "Mom" in msg

        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "search_contact", return_value=False):
            ok_fail, _ = wa.send_message("Mom", "Hello")
        assert not ok_fail

    def test_voice_and_video_call(self):
        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "search_contact", return_value=True), \
             patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
             patch.object(wa.time, "sleep"), \
             patch.object(wa.pyautogui, "locateOnScreen", return_value=(10, 20)), \
             patch.object(wa.pyautogui, "click"):
            assert wa.voice_call("Dad")[0]
            assert wa.video_call("Dad")[0]

        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "search_contact", return_value=True), \
             patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
             patch.object(wa.time, "sleep"), \
             patch.object(wa.pyautogui, "locateOnScreen", return_value=None):
            assert not wa.voice_call("Dad")[0]
            assert not wa.video_call("Dad")[0]

    def test_keyboard_shortcut_chat_actions(self):
        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "search_contact", return_value=True), \
             patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
             patch.object(wa.time, "sleep"), \
             patch.object(wa.pyautogui, "hotkey"), \
             patch.object(wa.pyautogui, "press"):
            assert wa.archive_chat("A")[0]
            ok_unarch, msg_unarch = wa.unarchive_chat("A")
            assert ok_unarch and "Unarchived" in msg_unarch
            assert wa.mute_contact("A")[0]
            assert wa.delete_chat("A")[0]
            assert wa.mark_as_unread("A")[0]
            assert wa.mark_as_read("A")[0]

        with patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "search_contact", return_value=False):
            assert not wa.archive_chat("A")[0]
            assert not wa.mute_contact("A")[0]
            assert not wa.delete_chat("A")[0]
            assert not wa.mark_as_unread("A")[0]
            assert not wa.mark_as_read("A")[0]

    def test_context_menu_actions_uia_and_fallbacks(self, tmp_path):
        # Fast-fail when neither pywinauto nor template exists
        with patch.object(wa, "_uia_available", return_value=False), \
             patch.dict(wa.MENU_ICON_HINTS, {"block": str(tmp_path / "missing.png")}):
            ok_fast, msg_fast = wa.block_contact("Spam")
        assert not ok_fast and "pywinauto" in msg_fast

        # UIA menu item found & clicked
        fake_item = MagicMock()
        fake_item.exists.return_value = True
        fake_win = MagicMock()
        fake_win.child_window.return_value = fake_item
        fake_desktop = MagicMock()
        fake_desktop.return_value.window.return_value = fake_win

        with patch.dict(sys.modules, {"pywinauto": types.SimpleNamespace(Desktop=fake_desktop)}), \
             patch.object(wa, "_nudge_accessibility_engine"), \
             patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "search_contact", return_value=True), \
             patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
             patch.object(wa.time, "sleep"), \
             patch.object(wa.pyautogui, "press"), \
             patch.object(wa.pyautogui, "hotkey"):
            assert wa.block_contact("Spam")[0]
            assert wa.unblock_contact("Spam")[0]
            assert wa.pin_chat("Mom")[0]
            assert wa.unpin_chat("Mom")[0]

        # Not found -> honest failure + escape
        fake_item.exists.return_value = False
        with patch.dict(sys.modules, {"pywinauto": types.SimpleNamespace(Desktop=fake_desktop)}), \
             patch.object(wa, "_nudge_accessibility_engine"), \
             patch.object(wa, "_uia_available", return_value=True), \
             patch.object(wa, "open_whatsapp", return_value=(True, "ok")), \
             patch.object(wa, "search_contact", return_value=True), \
             patch.object(wa, "_ensure_whatsapp_focused", return_value=True), \
             patch.object(wa.time, "sleep"), \
             patch.object(wa.pyautogui, "press"), \
             patch.object(wa.pyautogui, "hotkey"):
            assert not wa.block_contact("Spam")[0]
            assert not wa.unblock_contact("Spam")[0]
            assert not wa.pin_chat("Mom")[0]
            assert not wa.unpin_chat("Mom")[0]


# ── agent.verification ──────────────────────────────────────────────────────

class TestVerificationHelpers:
    def test_process_running_and_window_title_verifiers(self):
        fake_psutil = types.SimpleNamespace(
            process_iter=lambda attrs: [types.SimpleNamespace(info={"name": "chrome.exe"})]
        )
        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            assert verification.process_running("chrome")({}, None) is True
            assert verification.process_running("firefox")({}, None) is False

        fake_win32 = types.SimpleNamespace(
            IsWindowVisible=lambda h: True,
            GetWindowText=lambda h: "YouTube - Chrome",
            EnumWindows=lambda cb, extra: cb(1, extra),
        )
        with patch.dict(sys.modules, {"win32gui": fake_win32}):
            assert verification.window_title_contains("youtube")({}, None) is True
            assert verification.window_title_absent("notepad")({}, None) is True
            assert verification.window_title_absent("youtube")({}, None) is False

    def test_any_of_and_run_with_verification_edge_cases(self):
        assert verification.any_of(lambda a, r: False, lambda a, r: True)({}, None) is True
        assert verification.any_of(lambda a, r: False, lambda a, r: False)({}, None) is False
        assert verification.any_of(lambda a, r: False, lambda a, r: None)({}, None) is None

        res, ver = verification.run_with_verification(lambda: ToolResult(True, "ok"), None, {})
        assert res.success and ver is None

        res2, ver2 = verification.run_with_verification(lambda: ToolResult(False, "fail"), lambda a, r: True, {})
        assert not res2.success and ver2 is False

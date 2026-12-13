"""Tests for backend tools and voice.tts with mocked OS/external calls."""

from __future__ import annotations

import asyncio
import io
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

from tools import (
    bluetooth_tool,
    browser_tool,
    clipboard_tool,
    coding_tool,
    email_tool,
    instagram_tool,
    notepad_tool,
    notes_tool,
    screenshot_tool,
    search_tool,
    volume_tool,
    vscode_tool,
    wifi_tool,
    window_tool,
)
from voice import tts as voice_tts


# ── notes_tool ──────────────────────────────────────────────────────────────

class TestNotesTool:
    def test_create_append_and_search_notes(self, tmp_path, monkeypatch):
        notes_file = tmp_path / "notes.json"
        monkeypatch.setattr(notes_tool, "_NOTES_FILE", notes_file)

        # Appending when empty creates a new note
        r1 = notes_tool.append_note("buy milk", title="Groceries")
        assert r1.success and "Groceries" in r1.message

        r2 = notes_tool.create_note("finish unit tests")
        assert r2.success

        r3 = notes_tool.append_note("buy eggs", title="Groceries")
        assert r3.success and "Groceries" in r3.message

        found = notes_tool.search_notes("eggs")
        assert found.success and len(found.data["matches"]) == 1

        not_found = notes_tool.search_notes("zzzz")
        assert not_found.success and "No notes found" in not_found.message


# ── screenshot_tool ─────────────────────────────────────────────────────────

class TestScreenshotTool:
    def _fake_img(self):
        img = MagicMock()
        def _save(dest, fmt=None):
            if isinstance(dest, (str, Path)):
                Path(dest).write_bytes(b"PNG")
            else:
                dest.write(b"BM" + b"\x00" * 30)
        img.save.side_effect = _save
        img.convert.return_value = img
        return img

    def test_default_window_region_and_clipboard(self, tmp_path, monkeypatch):
        monkeypatch.setattr(screenshot_tool, "SCREENSHOT_DIR", tmp_path)
        fake_img = self._fake_img()
        fake_win32 = types.SimpleNamespace(
            GetForegroundWindow=lambda: 1,
            GetWindowRect=lambda hwnd: (0, 0, 100, 100),
        )
        fake_clip = types.SimpleNamespace(
            CF_DIB=8,
            OpenClipboard=MagicMock(),
            EmptyClipboard=MagicMock(),
            SetClipboardData=MagicMock(),
            CloseClipboard=MagicMock(),
        )
        with patch.object(screenshot_tool.pyautogui, "screenshot", return_value=fake_img), \
             patch.dict(sys.modules, {"win32gui": fake_win32, "win32clipboard": fake_clip}):
            assert screenshot_tool.take_screenshot().success
            assert screenshot_tool.screenshot_window().success
            assert screenshot_tool.screenshot_region(1, 2, 50, 60).success
            assert screenshot_tool.screenshot_to_clipboard().success
            fake_clip.SetClipboardData.assert_called_once()


# ── window_tool ─────────────────────────────────────────────────────────────

class TestWindowTool:
    def test_get_active_window_info_and_action(self):
        fake_win32gui = types.SimpleNamespace(GetForegroundWindow=lambda: 42, GetWindowText=lambda h: "Code")
        fake_win32proc = types.SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, 999))
        fake_psutil = types.SimpleNamespace(Process=lambda pid: types.SimpleNamespace(name=lambda: "Code.exe"))
        with patch.dict(sys.modules, {
            "win32gui": fake_win32gui,
            "win32process": fake_win32proc,
            "psutil": fake_psutil,
        }):
            res = window_tool.get_active()
        assert res.success
        assert res.data == {"title": "Code", "process": "Code.exe"}

        no_hwnd = types.SimpleNamespace(GetForegroundWindow=lambda: 0)
        with patch.dict(sys.modules, {"win32gui": no_hwnd, "win32process": fake_win32proc, "psutil": fake_psutil}):
            res2 = window_tool.get_active()
        assert not res2.success


# ── browser_tool ────────────────────────────────────────────────────────────

class TestBrowserTool:
    def test_open_site_url_search_and_close_tab(self):
        with patch.object(browser_tool.webbrowser, "open") as mock_open:
            assert browser_tool.open_browser().success
            assert browser_tool.open_site("github").success
            assert browser_tool.open_site("example.com").success
            assert browser_tool.search("python", engine="duckduckgo").success
            assert mock_open.call_count == 4

        fake_win32gui = types.SimpleNamespace(
            GetForegroundWindow=lambda: 10,
            GetWindowText=lambda h: "GitHub - Google Chrome",
        )
        fake_win32proc = types.SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, 100))
        fake_psutil = types.SimpleNamespace(Process=lambda pid: types.SimpleNamespace(name=lambda: "chrome.exe"))
        with patch.dict(sys.modules, {
            "win32gui": fake_win32gui,
            "win32process": fake_win32proc,
            "psutil": fake_psutil,
        }), patch.object(browser_tool.pyautogui, "hotkey") as mock_hotkey:
            closed = browser_tool.close_tab()
        assert closed.success
        assert closed.data["closed_title"] == "GitHub - Google Chrome"
        mock_hotkey.assert_called_once_with("ctrl", "w")

        # Verify _verify_close_tab checks title change
        fake_win32gui_after = types.SimpleNamespace(
            GetForegroundWindow=lambda: 10,
            GetWindowText=lambda h: "New Tab - Google Chrome",
        )
        with patch.dict(sys.modules, {"win32gui": fake_win32gui_after}):
            assert browser_tool._verify_close_tab({}, closed) is True

        # Non-browser foreground window is refused
        non_browser_psutil = types.SimpleNamespace(Process=lambda pid: types.SimpleNamespace(name=lambda: "notepad.exe"))
        with patch.dict(sys.modules, {
            "win32gui": fake_win32gui,
            "win32process": fake_win32proc,
            "psutil": non_browser_psutil,
        }):
            refused = browser_tool.close_tab()
        assert not refused.success


# ── coding_tool & vscode_tool ───────────────────────────────────────────────

class TestCodingAndVSCodeTools:
    def test_git_commands_and_localhost(self):
        ok_proc = types.SimpleNamespace(returncode=0, stdout="ok", stderr="")
        fail_proc = types.SimpleNamespace(returncode=1, stdout="", stderr="err")
        with patch.object(coding_tool.subprocess, "run", return_value=ok_proc):
            assert coding_tool.git_status(".").success
            assert coding_tool.git_pull(".").success
            assert coding_tool.git_push(".").success
            assert coding_tool.git_commit(".", "msg").success
        with patch.object(coding_tool.subprocess, "run", return_value=fail_proc):
            assert not coding_tool.git_status(".").success
            assert not coding_tool.git_pull(".").success
            assert not coding_tool.git_push(".").success
            assert not coding_tool.git_commit(".", "msg").success

        with patch.object(coding_tool.webbrowser, "open") as mock_open:
            assert coding_tool.open_localhost(5173).success
            mock_open.assert_called_once_with("http://localhost:5173")

        with patch.object(vscode_tool.subprocess, "Popen") as mock_popen:
            assert vscode_tool.open_editor().success
            mock_popen.assert_called_once()


# ── clipboard / volume / wifi / bluetooth / notepad / search / ig / email ──

class TestSimpleTools:
    def test_clipboard_tool(self):
        with patch.object(clipboard_tool.pyperclip, "copy") as mock_copy, \
             patch.object(clipboard_tool.pyperclip, "paste", side_effect=["", "hello"]):
            assert clipboard_tool.copy("abc").success
            assert "empty" in clipboard_tool.read().message.lower()
            assert "hello" in clipboard_tool.read().message
            assert clipboard_tool.clear().success
            assert mock_copy.call_count == 2

    def test_volume_tool(self):
        with patch.object(volume_tool, "_press") as mock_press:
            assert volume_tool.volume_up(3).success
            assert volume_tool.volume_down(2).success
            assert volume_tool.mute().success
            assert volume_tool.unmute().success
            assert mock_press.call_count == 4

    def test_wifi_and_bluetooth_tools(self):
        with patch.object(wifi_tool, "_try_netsh", side_effect=[True, False]), \
             patch.object(wifi_tool.subprocess, "Popen") as mock_popen:
            assert wifi_tool.wifi_on().success
            assert "settings" in wifi_tool.wifi_off().message.lower()
            mock_popen.assert_called_once()

        with patch.object(bluetooth_tool, "_try_powershell_toggle", side_effect=[True, False]), \
             patch.object(bluetooth_tool.subprocess, "Popen") as mock_popen:
            assert bluetooth_tool.bluetooth_on().success
            assert "settings" in bluetooth_tool.bluetooth_off().message.lower()
            mock_popen.assert_called_once()

    def test_notepad_tool(self, tmp_path, monkeypatch):
        monkeypatch.setattr(notepad_tool, "_NOTES_DIR", tmp_path)
        with patch.object(notepad_tool.subprocess, "Popen") as mock_popen:
            assert notepad_tool.open_notepad().success
            w = notepad_tool.write_text("hello world", filename="todo")
            assert w.success and (tmp_path / "todo.txt").read_text() == "hello world"
            a = notepad_tool.append_text("todo", "line 2")
            assert a.success and "line 2" in (tmp_path / "todo.txt").read_text()
            assert mock_popen.call_count == 2

    def test_search_instagram_and_email_tools(self):
        with patch("webbrowser.open") as mock_open:
            for fn, arg in [
                (search_tool.weather, "Delhi"),
                (search_tool.news, "AI"),
                (search_tool.maps, "Mumbai"),
                (search_tool.stocks, "AAPL"),
                (search_tool.crypto, "BTC"),
                (search_tool.flights, "DEL to BOM"),
                (search_tool.hotels, "Goa"),
                (search_tool.restaurants, "Pune"),
                (search_tool.medicine, "paracetamol"),
            ]:
                assert fn(arg).success
            assert mock_open.call_count == 9

            assert instagram_tool.open_instagram().success
            assert instagram_tool.open_profile("@saurav").success
            assert instagram_tool.open_reels().success
            assert instagram_tool.open_messages().success
            assert mock_open.call_count == 13

            assert email_tool.compose("a@b.com", "Hi", "Body").success
            assert email_tool.search_gmail("invoice").success
            assert mock_open.call_count == 15


# ── voice.tts ───────────────────────────────────────────────────────────────

class TestVoiceTTS:
    def test_parse_helpers_and_generate_audio_bytes(self):
        assert voice_tts._parse_percent("+20%") == 20
        assert voice_tts._parse_percent("bad") == 0
        assert voice_tts._parse_hz("-5Hz") == -5
        assert voice_tts._parse_hz("bad") == 0

        class _FakeComm:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            async def save(self, filename):
                Path(filename).write_bytes(b"MP3")

        with patch.object(voice_tts.edge_tts, "Communicate", _FakeComm):
            single = asyncio.run(voice_tts.generate_audio_bytes("Hello there.", "PLAYFUL"))
            assert single == b"MP3"

            multi = asyncio.run(voice_tts.generate_audio_bytes("First sentence. Second sentence! Third one?", "CARING"))
            assert multi.startswith(b"MP3")

            path = asyncio.run(voice_tts.generate_audio("Hello", "CALM"))
            assert Path(path).exists()
            Path(path).unlink(missing_ok=True)

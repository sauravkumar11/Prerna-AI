"""Tests for v1.8 Vision Engine (`agent.vision_engine`, `agent.ui_vision`, `agent.ocr`)."""

from __future__ import annotations

import types
from unittest.mock import MagicMock, patch

from agent import ocr, ui_vision
from agent.vision_engine import VisionEngine, reset_vision_engine
from app.api import chat as chat_api
from app.api import health as health_api


class _FakeRect:
    def __init__(self, left, top, right, bottom):
        self.left = left
        self.top = top
        self.right = right
        self.bottom = bottom


class _FakeControl:
    def __init__(self, name="", control_type="PaneControl", automation_id="", rect=None, children=None, enabled=True):
        self.Name = name
        self.ControlTypeName = control_type
        self.AutomationId = automation_id
        self.BoundingRectangle = rect
        self._children = children or []
        self.IsEnabled = enabled

    def GetChildren(self):
        return self._children


class TestOCR:
    def test_to_pyautogui_region(self):
        assert ocr._to_pyautogui_region((10, 20, 110, 70)) == (10, 20, 100, 50)

    def test_read_screen_unavailable_and_success(self):
        with patch.object(ocr, "_tesseract_binary_available", return_value=False):
            assert ocr.read_screen() is None

        fake_pytesseract = types.SimpleNamespace(
            get_tesseract_version=lambda: "5.3",
            image_to_string=lambda img: "  Hello World  ",
        )
        fake_pyautogui = types.SimpleNamespace(screenshot=lambda region=None: object())
        with patch.object(ocr, "_HAS_PYTESSERACT", True), \
             patch.object(ocr, "pytesseract", fake_pytesseract, create=True), \
             patch.dict("sys.modules", {"pyautogui": fake_pyautogui}):
            assert ocr.read_screen(region=(0, 0, 100, 50)) == "Hello World"

    def test_tesseract_binary_missing_returns_false(self):
        fake_pytesseract = types.SimpleNamespace(
            get_tesseract_version=MagicMock(side_effect=RuntimeError("missing"))
        )
        with patch.object(ocr, "_HAS_PYTESSERACT", True), \
             patch.object(ocr, "pytesseract", fake_pytesseract, create=True):
            assert ocr._tesseract_binary_available() is False


class TestUIVision:
    def test_walk_matches_and_search(self):
        send_btn = _FakeControl("Send", "ButtonControl", "btn-send", _FakeRect(100, 200, 180, 240))
        deep_btn = _FakeControl("Deep", "ButtonControl", "btn-deep", _FakeRect(0, 0, 10, 10))
        nested = _FakeControl("Wrap", children=[_FakeControl("Wrap2", children=[deep_btn])])
        root = _FakeControl("WhatsApp", children=[send_btn, nested])

        found = ui_vision.search(root, name="send", control_type="ButtonControl")
        assert found is send_btn

        info = ui_vision._to_element_info(send_btn)
        assert info.center == (140, 220)
        assert info.automation_id == "btn-send"

        # Respects max_depth
        assert ui_vision.search(root, name="deep", max_depth=1) is None
        assert ui_vision.search(root, name="deep", max_depth=5) is deep_btn

        # Invisible control (no rect) never matches
        assert ui_vision._matches(_FakeControl("Ghost", rect=None), "ghost", None) is False

    def test_find_window_find_element_click_and_verifier(self):
        btn = _FakeControl("OK", "ButtonControl", "ok", _FakeRect(10, 20, 50, 60))
        win = _FakeControl("Dialog", children=[btn])
        fake_auto = types.SimpleNamespace(GetRootControl=lambda: _FakeControl("Root", children=[win]))
        fake_pyautogui = types.SimpleNamespace(click=MagicMock())

        with patch.object(ui_vision, "_HAS_UIA", True), \
             patch.object(ui_vision, "auto", fake_auto, create=True), \
             patch.dict("sys.modules", {"pyautogui": fake_pyautogui}):
            found_win = ui_vision.find_window("dialog", timeout=0.5)
            assert found_win is win
            assert ui_vision.click_by_name("dialog", "ok", control_type="ButtonControl", timeout=0.5) is True
            fake_pyautogui.click.assert_called_once_with(30, 40)

            verifier = ui_vision.element_visible("dialog", "ok", "ButtonControl")
            assert verifier({}, None) is True

        with patch.object(ui_vision, "_HAS_UIA", False):
            assert ui_vision.find_window("dialog", timeout=0.1) is None
            assert ui_vision.find_element("dialog", "ok", timeout=0.1) is None
            assert ui_vision.element_visible("dialog", "ok")({}, None) is None


class TestVisionEngine:
    def test_tier_ordering_and_honest_degradation(self):
        engine = reset_vision_engine()
        elem = ui_vision.ElementInfo("Send", "ButtonControl", "id1", (0, 0, 100, 40), True)

        # Tier 1 UIA hit short-circuits OCR
        with patch.object(ui_vision, "_HAS_UIA", True), \
             patch.object(ui_vision, "find_element", return_value=elem), \
             patch.object(ocr, "read_screen") as mock_ocr:
            obs = engine.describe_window("WhatsApp", name="Send")
        assert obs.ok and obs.source == "uia"
        assert obs.element["center"] == [50, 20]
        assert obs.to_dict()["source"] == "uia"
        mock_ocr.assert_not_called()

        # Tier 1 miss -> Tier 2 OCR fallback
        with patch.object(ui_vision, "_HAS_UIA", True), \
             patch.object(ui_vision, "find_element", return_value=None), \
             patch.object(ocr, "read_screen", return_value="Visible text"):
            obs2 = engine.describe_window("Canvas", name="Play")
        assert obs2.ok and obs2.source == "ocr" and obs2.text == "Visible text"

        # Both unavailable -> honest source="none"
        with patch.object(ui_vision, "_HAS_UIA", False), \
             patch.object(ocr, "read_screen", return_value=None), \
             patch.object(ocr, "_tesseract_binary_available", return_value=False):
            obs3 = engine.describe_window("Canvas", name="Play")
            assert not obs3.ok and obs3.source == "none"
            assert not engine.click_element("Canvas", "Play").ok
            assert engine.health_summary()["status"] == "not_started"

        # Empty OCR string returns ok=False, source="ocr"
        with patch.object(ocr, "read_screen", return_value=""):
            empty_ocr = engine.read_screen()
        assert not empty_ocr.ok and empty_ocr.source == "ocr"

        # Click success
        with patch.object(ui_vision, "_HAS_UIA", True), \
             patch.object(ui_vision, "click_by_name", return_value=True):
            assert engine.click_element("WhatsApp", "Send").ok

    def test_vision_status_and_health_endpoints(self):
        with patch.object(ui_vision, "_HAS_UIA", False), \
             patch.object(ocr, "_tesseract_binary_available", return_value=False):
            status = chat_api.vision_status()
            assert status["status"] == "not_started"
            assert status["uia_available"] is False
            assert status["ocr_available"] is False

            health_res = health_api.health()
            assert health_res["checks"]["vision"]["status"] == "not_started"

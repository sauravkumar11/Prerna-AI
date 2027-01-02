"""
Vision Engine (Prerna Core v1.8)
================================
Unified facade over:
  - Tier 1 (primary):  `agent.ui_vision` (semantic Windows UI Automation)
  - Tier 2 (fallback): `agent.ocr` (Tesseract OCR for canvas/image content)

Design principles:
  - Keeps `ui_vision.py` and `ocr.py` untouched and directly usable.
  - Reports capability availability honestly (`uia_available`, `ocr_available`)
    and degrades cleanly to `source="none"` without guessing coordinates or
    faking text when optional dependencies are absent.
"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Tuple

from agent import ocr, ui_vision
from utils.logger import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class VisionObservation:
    """Structured result from a VisionEngine query."""

    ok: bool
    source: str  # "uia" | "ocr" | "none"
    message: str
    text: Optional[str] = None
    element: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _element_to_dict(elem: ui_vision.ElementInfo) -> Dict[str, Any]:
    return {
        "name": elem.name,
        "control_type": elem.control_type,
        "automation_id": elem.automation_id,
        "rect": list(elem.rect),
        "center": list(elem.center),
        "is_enabled": elem.is_enabled,
    }


class VisionEngine:
    """Two-tier desktop observation layer (UIA first, OCR fallback)."""

    def capabilities(self) -> Dict[str, bool]:
        return {
            "uia_available": bool(ui_vision._HAS_UIA),
            "ocr_available": bool(ocr._tesseract_binary_available()),
        }

    def find_element(
        self,
        window_title: str,
        name: Optional[str] = None,
        control_type: Optional[str] = None,
        timeout: float = 3.0,
    ) -> VisionObservation:
        if not ui_vision._HAS_UIA:
            return VisionObservation(
                ok=False,
                source="none",
                message="UI Automation isn't available on this environment.",
            )
        elem = ui_vision.find_element(
            window_title, name=name, control_type=control_type, timeout=timeout
        )
        if elem is None:
            return VisionObservation(
                ok=False,
                source="none",
                message=f"Could not find element matching name={name!r} in '{window_title}'.",
            )
        return VisionObservation(
            ok=True,
            source="uia",
            message=f"Found {elem.control_type or 'element'} '{elem.name}'.",
            text=elem.name or None,
            element=_element_to_dict(elem),
        )

    def click_element(
        self,
        window_title: str,
        name: str,
        control_type: Optional[str] = None,
        timeout: float = 3.0,
    ) -> VisionObservation:
        if not ui_vision._HAS_UIA:
            return VisionObservation(
                ok=False,
                source="none",
                message="UI Automation isn't available on this environment.",
            )
        clicked = ui_vision.click_by_name(
            window_title, name=name, control_type=control_type, timeout=timeout
        )
        if not clicked:
            return VisionObservation(
                ok=False,
                source="none",
                message=f"Could not click '{name}' in '{window_title}'.",
            )
        return VisionObservation(
            ok=True,
            source="uia",
            message=f"Clicked '{name}' in '{window_title}'.",
        )

    def read_screen(
        self,
        region: Optional[Tuple[int, int, int, int]] = None,
    ) -> VisionObservation:
        text = ocr.read_screen(region=region)
        if text is None:
            return VisionObservation(
                ok=False,
                source="none",
                message="OCR isn't available (requires pytesseract and the Tesseract binary).",
            )
        if not text:
            return VisionObservation(
                ok=False,
                source="ocr",
                text="",
                message="OCR ran, but no readable text was found.",
            )
        return VisionObservation(
            ok=True,
            source="ocr",
            text=text,
            message="Read text via OCR.",
        )

    def describe_window(
        self,
        window_title: str,
        *,
        name: Optional[str] = None,
        control_type: Optional[str] = None,
        timeout: float = 2.0,
        region: Optional[Tuple[int, int, int, int]] = None,
    ) -> VisionObservation:
        """Tier 1: semantic UIA lookup. Tier 2: OCR fallback only if UIA misses."""
        if ui_vision._HAS_UIA:
            obs = self.find_element(
                window_title, name=name, control_type=control_type, timeout=timeout
            )
            if obs.ok:
                return obs

        ocr_obs = self.read_screen(region=region)
        if ocr_obs.ok:
            return ocr_obs

        return VisionObservation(
            ok=False,
            source="none",
            message=f"Could not observe '{window_title}' via UI Automation or OCR.",
        )

    def health_summary(self) -> Dict[str, Any]:
        caps = self.capabilities()
        available = caps["uia_available"] or caps["ocr_available"]
        return {
            "status": "ready" if available else "not_started",
            **caps,
        }


_vision_engine: Optional[VisionEngine] = None
_vision_lock = threading.Lock()


def get_vision_engine() -> VisionEngine:
    global _vision_engine
    if _vision_engine is None:
        with _vision_lock:
            if _vision_engine is None:
                _vision_engine = VisionEngine()
    return _vision_engine


def reset_vision_engine() -> VisionEngine:
    global _vision_engine
    with _vision_lock:
        _vision_engine = VisionEngine()
        return _vision_engine

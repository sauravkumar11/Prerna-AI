"""
Windows special-folder resolution  (v1.2.1 Bug 1)
=================================================
Resolves names like "Desktop" or "downloads" to the user's REAL folder via
the Win32 Known Folder API, instead of guessing %USERPROFILE%\\Desktop.

Why: OneDrive (and corporate redirection) frequently moves Desktop,
Documents and Pictures somewhere else, so the naive guess points at an empty
or non-existent folder. SHGetKnownFolderPath returns the actual location.

Public API (used by tools/file_tool.py):
    is_special_folder_name(name) -> bool
    get_special_folder(name)     -> Path | None
    clear_cache()

Resolution order for a recognised name:
    1. SHGetKnownFolderPath (Windows only)  - OneDrive-aware
    2. Environment-variable based fallback  - APPDATA / USERPROFILE
Unrecognised names return None so callers fall through to ordinary path
handling.

NOTE: this module was reconstructed from tests/test_windows_folders.py after
the original file was overwritten with a copy of those tests. The real Win32
call (_sh_get_known_folder_path) cannot run off Windows and is not covered by
the mocked tests - verify once on a real machine, ideally one with
OneDrive-redirected folders.
"""

from __future__ import annotations

import os
import sys
import threading
import uuid
from pathlib import Path
from typing import Dict, Optional

# Canonical key -> Known Folder ID (FOLDERID_*)
_KNOWN_FOLDER_IDS: Dict[str, str] = {
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "appdata_roaming": "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D",
    "appdata_local": "F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
}

# Spoken / typed alias (lower-case) -> canonical key.
_ALIASES: Dict[str, str] = {
    "desktop": "desktop",
    "download": "downloads",
    "downloads": "downloads",
    "document": "documents",
    "documents": "documents",
    "picture": "pictures",
    "pictures": "pictures",
    "video": "videos",
    "videos": "videos",
    "music": "music",
    "appdata": "appdata_roaming",
    "appdata_roaming": "appdata_roaming",
    "appdata_local": "appdata_local",
    "localappdata": "appdata_local",
}

# Folder name under %USERPROFILE% for the simple (non-AppData) fallbacks.
_FALLBACK_DIRNAMES: Dict[str, str] = {
    "desktop": "Desktop",
    "downloads": "Downloads",
    "documents": "Documents",
    "pictures": "Pictures",
    "videos": "Videos",
    "music": "Music",
}

_cache: Dict[str, Path] = {}
_cache_lock = threading.Lock()


def _canonical_key(name: str) -> Optional[str]:
    if not name:
        return None
    return _ALIASES.get(name.strip().lower())


def is_special_folder_name(name: str) -> bool:
    """True if ``name`` is a recognised special-folder name or alias."""
    return _canonical_key(name) is not None


def _user_profile() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def _fallback_path(key: str) -> Path:
    """Best-effort path built from environment variables (no Win32 call)."""
    if key == "appdata_roaming":
        env = os.environ.get("APPDATA")
        return Path(env) if env else _user_profile() / "AppData" / "Roaming"
    if key == "appdata_local":
        env = os.environ.get("LOCALAPPDATA")
        return Path(env) if env else _user_profile() / "AppData" / "Local"
    return _user_profile() / _FALLBACK_DIRNAMES[key]


def _sh_get_known_folder_path(key: str) -> Optional[Path]:
    """Ask Windows for the real location of a known folder.

    Returns None on non-Windows platforms or on any failure, so callers can
    fall back to environment-based paths.
    """
    if sys.platform != "win32":
        return None
    folder_id = _KNOWN_FOLDER_IDS.get(key)
    if not folder_id:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        raw = uuid.UUID(folder_id).bytes_le
        guid = _GUID.from_buffer_copy(raw)

        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None

        buf = ctypes.c_void_p()
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(buf))
        try:
            if hr != 0 or not buf.value:
                return None
            return Path(ctypes.wstring_at(buf.value))
        finally:
            if buf.value:
                ole32.CoTaskMemFree(buf)
    except Exception:
        return None


def get_special_folder(name: str) -> Optional[Path]:
    """Resolve a special-folder name/alias to its real path, or None if the
    name isn't a recognised special folder. Results are cached per folder."""
    key = _canonical_key(name)
    if key is None:
        return None

    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached

    resolved = _sh_get_known_folder_path(key)
    if resolved is None:
        resolved = _fallback_path(key)

    with _cache_lock:
        _cache[key] = resolved
    return resolved


def clear_cache() -> None:
    """Forget cached results (used by tests and after folder redirection changes)."""
    with _cache_lock:
        _cache.clear()

"""
Safe launching of external programs
===================================
Helpers for starting programs with a path that came from user speech or an
LLM plan (i.e. untrusted text).

The pitfall: ``subprocess.Popen(["code", path], shell=True)`` hands the
command line to cmd.exe. Python only quotes arguments that contain
whitespace, so a path such as ``x&calc`` (no space) reaches cmd unquoted and
runs ``calc`` as a second command. The same applies to launching a ``.cmd``
wrapper like VS Code's ``code.cmd`` even without shell=True, because cmd.exe
parses its arguments.

So: prefer launching the real executable directly (no cmd.exe involved), and
when a ``.cmd``/``.bat`` wrapper is unavoidable, refuse arguments containing
cmd metacharacters.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Optional, Tuple

# Characters cmd.exe treats specially (plus line breaks / NUL).
CMD_METACHARACTERS = set('&|<>^%"\r\n\x00')


def has_cmd_metacharacters(text: str) -> bool:
    return any(ch in CMD_METACHARACTERS for ch in text)


def find_vscode() -> Optional[str]:
    """Locate VS Code. Returns the real Code.exe when it can be derived from
    the ``code`` CLI wrapper (<install>/bin/code.cmd -> <install>/Code.exe),
    otherwise the wrapper itself, otherwise None."""
    wrapper = shutil.which("code")
    if not wrapper:
        return None
    exe = Path(wrapper).parent.parent / "Code.exe"
    return str(exe) if exe.exists() else wrapper


def launch_vscode(path: str) -> Tuple[bool, str]:
    """Open ``path`` in VS Code without ever passing it through a shell.

    Returns ``(ok, message)``."""
    path = (path or "").strip()
    if not path:
        return False, "I need a folder or file to open."

    program = find_vscode()
    if program is None:
        return False, "I couldn't find VS Code's `code` command on PATH."

    if program.lower().endswith((".cmd", ".bat")) and has_cmd_metacharacters(path):
        return False, (
            "I won't open that path - it contains characters (like & | < > ^ %) "
            "that could be misread as extra commands."
        )

    try:
        subprocess.Popen([program, path])
    except OSError as exc:
        return False, f"I couldn't start VS Code: {exc}"
    return True, f"Opening {path} in VS Code."

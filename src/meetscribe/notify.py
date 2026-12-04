"""Уведомления macOS (на других системах — просто печать)."""
from __future__ import annotations

import subprocess
import sys


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def send(title: str, message: str) -> None:
    print(f"[notify] {title}: {message}", flush=True)
    if sys.platform != "darwin":
        return
    script = f'display notification "{_esc(message)}" with title "{_esc(title)}"'
    try:
        subprocess.run(["osascript", "-e", script], timeout=5, check=False, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass

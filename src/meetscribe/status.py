"""Статус обработки сессии и очередь заявок. Только стандартная библиотека."""
from __future__ import annotations

import time
from pathlib import Path

from .util import now_iso, read_json, write_json_atomic

MARKER = ".transcribe_requested"
RAW_TRACKS = ("mic.wav", "system.wav")
ACTIVE_STATES = {"recording", "running", "done", "discarded"}
# Что записано при старте записи и должно пережить все смены статуса: приложение, в котором шла встреча.
STICKY = ("app",)


def write_status(session_dir: Path, state: str, message: str = "", **extra) -> None:
    session_dir = Path(session_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    old = read_status(session_dir)
    data = {"state": state, "message": message, "updated_at": now_iso(),
            **{k: old[k] for k in STICKY if old.get(k)}, **extra}
    write_json_atomic(session_dir / "status.json", data)


def read_status(session_dir: Path) -> dict:
    return read_json(Path(session_dir) / "status.json", {}) or {}


def sessions(recordings_dir: Path, limit: int | None = None) -> list[dict]:
    """Сессии от новых к старым — для списка «Последние встречи» и для `meetscribe list --json`."""
    recordings_dir = Path(recordings_dir)
    if not recordings_dir.is_dir():
        return []
    dirs = sorted((d for d in recordings_dir.iterdir() if d.is_dir() and not d.name.startswith((".", "_"))),
                  key=lambda d: d.name, reverse=True)
    out = []
    for d in dirs[:limit] if limit else dirs:
        st = read_status(d)
        txt, mp3 = d / f"{d.name}.txt", d / f"{d.name}.mp3"
        out.append({
            "session": d.name,
            "dir": str(d),
            "app": st.get("app"),
            "state": st.get("state"),
            "message": st.get("message", ""),
            "unknown_speakers": st.get("unknown_speakers", 0),
            "low_speech_speakers": st.get("low_speech_speakers", 0),
            "txt": str(txt) if txt.exists() else None,
            "mp3": str(mp3) if mp3.exists() else None,
        })
    return out


def request_transcription(session_dir: Path) -> Path:
    """Ставит заявку «обработай эту встречу» (её подхватит демон на Маке)."""
    session_dir = Path(session_dir)
    marker = session_dir / MARKER
    marker.write_text(now_iso() + "\n", encoding="utf-8")
    write_status(session_dir, "queued", "заявка на транскрибацию")
    return marker


def pending_sessions(
    recordings_dir: Path,
    auto: bool,
    exclude: set[str] | None = None,
    settle_s: float = 15.0,
    now: float | None = None,
) -> list[Path]:
    """Сессии, которые нужно обработать: есть заявка, либо (auto) есть дорожки, но нет стенограммы."""
    exclude = exclude or set()
    now = time.time() if now is None else now
    recordings_dir = Path(recordings_dir)
    if not recordings_dir.is_dir():
        return []
    out = []
    for d in sorted(recordings_dir.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "_")) or d.name in exclude:
            continue
        raws = [d / n for n in RAW_TRACKS if (d / n).exists()]
        if not raws:
            continue
        if any(now - p.stat().st_mtime < settle_s for p in raws):
            continue  # файл ещё пишется
        state = read_status(d).get("state")
        requested = (d / MARKER).exists()
        if state in ACTIVE_STATES and not requested:
            continue
        if state == "error" and not requested:
            continue  # ошибки повторяем только по явной заявке
        if requested or (auto and not (d / f"{d.name}.txt").exists()):
            out.append(d)
    return out

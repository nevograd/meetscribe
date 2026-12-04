"""Короткие фрагменты речи спикера — чтобы послушать и понять, кто это (окно «Кто это?»)."""
from __future__ import annotations

from pathlib import Path

from . import audio
from .render import resolve_key
from .util import read_json

PAD_BEFORE_S = 0.2
PAD_AFTER_S = 0.3


class ClipError(Exception):
    pass


def _source(session_dir: Path, track: str) -> Path:
    """Сырая дорожка спикера (в ней только он и его соседи по дорожке), а если её уже удалили — общий mp3."""
    raw = session_dir / f"{track}.wav"
    if raw.exists():
        return raw
    mp3 = session_dir / f"{session_dir.name}.mp3"
    if mp3.exists():
        return mp3
    raise ClipError(f"в {session_dir.name} нет ни {raw.name}, ни {mp3.name}")


def make_clips(session_dir: Path, speaker: str, n: int = 3, max_s: float = 8.0) -> list[dict]:
    """Вырезает до n фрагментов (не длиннее max_s) из самых длинных реплик спикера.

    Возвращает [{"path", "start", "end", "text"}] в порядке времени. Файлы — <сессия>/clips/<ключ>_<i>.mp3.
    """
    session_dir = Path(session_dir)
    meeting = read_json(session_dir / f"{session_dir.name}.json")
    if not meeting:
        raise ClipError(f"нет {session_dir.name}.json — встреча ещё не транскрибирована")
    key = resolve_key(meeting["speakers"], speaker)
    if key is None:
        raise ClipError(f"не нашёл спикера «{speaker}». Есть: {', '.join(sorted(meeting['speakers']))}")
    utts = [u for u in meeting.get("utterances", []) if u["speaker"] == key]
    longest = sorted(utts, key=lambda u: u["end"] - u["start"], reverse=True)[: max(n, 0)]
    out_dir = session_dir / "clips"
    out = []
    for i, u in enumerate(sorted(longest, key=lambda u: u["start"]), 1):
        start = max(0.0, u["start"] - PAD_BEFORE_S)
        end = min(u["end"] + PAD_AFTER_S, start + max_s)
        if end - start < 0.3:
            continue
        out_dir.mkdir(exist_ok=True)
        dst = out_dir / f"{key}_{i}.mp3"
        audio.cut_mp3(_source(session_dir, u.get("track", "system")), dst, start, end - start)
        out.append({"path": str(dst), "start": round(start, 2), "end": round(end, 2), "text": u["text"]})
    return out

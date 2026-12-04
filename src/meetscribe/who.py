"""Кого на встрече нужно назвать: данные для окна «Кто это?» и для `meetscribe who`."""
from __future__ import annotations

from pathlib import Path

from .clips import ClipError, make_clips
from .render import LOW_SPEECH_S, low_speech, speaker_index
from .util import read_json
from .voices import VoiceDB


class WhoError(Exception):
    pass


def who(session_dir: Path, voices_path: Path, low_speech_s: float = LOW_SPEECH_S, n_clips: int = 3) -> dict:
    """Неопознанные и неуверенно опознанные спикеры встречи.

    У спикера с малым количеством речи стоит low_speech=true: его не предлагаем записывать в базу
    голосов (скорее всего, это не отдельный человек), но послушать и подписать в стенограмме можно.
    """
    session_dir = Path(session_dir)
    name = session_dir.name
    meeting = read_json(session_dir / f"{name}.json")
    if not meeting:
        raise WhoError(f"нет {name}.json — встреча ещё не транскрибирована")
    speakers = meeting.get("speakers", {})
    talk: dict[str, float] = {}
    for u in meeting.get("utterances", []):
        talk[u["speaker"]] = talk.get(u["speaker"], 0.0) + (u["end"] - u["start"])
    out = []
    for key in sorted(speakers):
        info = speakers[key]
        if info.get("status") not in ("unknown", "uncertain"):
            continue
        clips: list[dict] = []
        if n_clips > 0:
            try:
                clips = make_clips(session_dir, key, n_clips)
            except (ClipError, OSError, RuntimeError):
                clips = []
        speech = info.get("speech_s")
        out.append({
            "key": key,
            "label": f"Спикер {speaker_index(speakers, key) or '?'}",
            "speech_s": round(float(speech if speech is not None else talk.get(key, 0.0)), 1),
            "status": info.get("status"),
            "candidate": info.get("candidate") if info.get("status") == "uncertain" else None,
            "score": info.get("score"),
            "low_speech": low_speech(info, low_speech_s),
            "clips": clips,
        })
    out.sort(key=lambda s: (s["low_speech"], -s["speech_s"]))
    txt = session_dir / f"{name}.txt"
    return {
        "session": name,
        "dir": str(session_dir),
        "txt": str(txt) if txt.exists() else None,
        "speakers": out,
        "known_names": VoiceDB.load(voices_path).names(),
    }

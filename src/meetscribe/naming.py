"""Назначение имён спикерам и запись их отпечатков в базу голосов.

Без моделей и без сторонних пакетов: Claude в чате вызывает это из Linux-песочницы.
"""
from __future__ import annotations

from pathlib import Path

from . import minutes
from .render import LOW_SPEECH_S, render_txt, resolve_key, speaker_counts, summary
from .status import read_status, write_status
from .util import nfc, read_json, write_json_atomic, write_text_atomic
from .voices import VoiceDB


class NamingError(Exception):
    pass


def redraw(session_dir: Path, meeting: dict | None = None, min_person_speech_s: float = LOW_SPEECH_S) -> dict:
    """Перерисовывает .txt из .json и обновляет счётчики в status.json (после назначения имени или смены правил)."""
    session_dir = Path(session_dir)
    if meeting is None:
        meeting = read_json(session_dir / f"{session_dir.name}.json")
        if not meeting:
            raise NamingError(f"нет {session_dir.name}.json — встреча ещё не транскрибирована")
    write_text_atomic(session_dir / f"{session_dir.name}.txt", render_txt(meeting, min_person_speech_s))
    counts = speaker_counts(meeting, min_person_speech_s)
    if read_status(session_dir).get("state") == "done":
        write_status(session_dir, "done", summary(meeting, min_person_speech_s),
                     unknown_speakers=counts["unknown"], low_speech_speakers=counts["low_speech"])
    return counts


def name_speaker(
    session_dir: Path,
    speaker: str,
    name: str,
    voices_path: Path,
    min_speech_s: float = 15.0,
    max_samples: int = 20,
    min_person_speech_s: float = LOW_SPEECH_S,
) -> dict:
    session_dir = Path(session_dir)
    name = nfc(name.strip())
    if not name:
        raise NamingError("пустое имя")
    meeting_path = session_dir / f"{session_dir.name}.json"
    meeting = read_json(meeting_path)
    if not meeting:
        raise NamingError(f"нет {meeting_path.name} — встреча ещё не транскрибирована")
    spk_data = read_json(session_dir / "speakers.json", {})

    key = resolve_key(meeting["speakers"], speaker)
    if key is None:
        known = ", ".join(sorted(meeting["speakers"]))
        raise NamingError(f"не нашёл спикера «{speaker}». Есть: {known}")
    if meeting["speakers"][key].get("status") == "self":
        raise NamingError("это дорожка микрофона (вы) — её имя задаётся в config.toml [speakers] self_name")

    warnings = []
    emb_info = spk_data.get(key)
    samples = None
    if emb_info and emb_info.get("embedding"):
        speech_s = float(emb_info.get("speech_s", 0.0))
        if speech_s < min_person_speech_s:
            # Возможно, это вообще не отдельный человек: такой отпечаток испортил бы базу голосов.
            warnings.append(
                f"мало речи ({speech_s:.0f} с < {min_person_speech_s:.0f} с): в базу голосов не записан, "
                "имя проставлено только в стенограмме"
            )
        else:
            if speech_s < min_speech_s:
                warnings.append(
                    f"мало речи ({speech_s:.0f} с < {min_speech_s:.0f} с): отпечаток может быть ненадёжным"
                )
            db = VoiceDB.load(voices_path)
            samples = db.add_sample(
                name, emb_info["embedding"], f"{session_dir.name}:{key}", speech_s, max_samples
            )
            db.save()
    else:
        warnings.append("для этого спикера нет отпечатка: имя проставлено только в стенограмме")

    info = meeting["speakers"][key]
    old_label = minutes.label(meeting["speakers"], key)
    info.update({"name": name, "status": "named", "candidate": None, "score": None})
    write_json_atomic(meeting_path, meeting)
    redraw(session_dir, meeting, min_person_speech_s)
    # в уже написанных итогах встречи «Спикер 2» тоже становится именем
    summary_updated = minutes.rename_in_file(session_dir, old_label, name)
    return {"speaker": key, "name": name, "samples_in_db": samples, "warnings": warnings,
            "summary_updated": summary_updated}

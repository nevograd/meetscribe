"""Отрисовка текстовой стенограммы из meeting.json. Только стандартная библиотека."""
from __future__ import annotations

import re

from .util import nfc


def fmt_ts(sec: float) -> str:
    sec = int(max(sec, 0))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# Кластер диаризации, у которого речи меньше этого, не считаем отдельным человеком без проверки:
# чаще всего это обрывок чужой реплики, шум или ошибка диаризации ([speakers] min_person_speech_s).
LOW_SPEECH_S = 10.0


def low_speech(info: dict, threshold: float = LOW_SPEECH_S) -> bool:
    """Неопознанный спикер с малым количеством речи. Названный вручную или опознанный — уже проверен."""
    if info.get("status") in ("self", "matched", "named"):
        return False
    s = info.get("speech_s")
    return s is not None and float(s) < threshold


def speaker_counts(meeting: dict, low_speech_s: float = LOW_SPEECH_S) -> dict:
    """Сколько на встрече людей, сколько из них не названо и сколько кластеров с малой речью."""
    spk = meeting.get("speakers", {})
    low = sum(1 for s in spk.values() if low_speech(s, low_speech_s))
    unknown = sum(1 for s in spk.values()
                  if s.get("status") in ("unknown", "uncertain") and not low_speech(s, low_speech_s))
    return {"people": len(spk) - low, "unknown": unknown, "low_speech": low}


def summary(meeting: dict, low_speech_s: float = LOW_SPEECH_S) -> str:
    c = speaker_counts(meeting, low_speech_s)
    return (f"{len(meeting.get('utterances', []))} реплик, спикеров: {c['people']}, неопознано: {c['unknown']}"
            + (f", с малой речью: {c['low_speech']}" if c["low_speech"] else ""))


def _other_keys(speakers: dict) -> list[str]:
    return sorted(k for k, v in speakers.items() if v.get("status") != "self")


def speaker_index(speakers: dict, key: str) -> int:
    """Порядковый номер (с 1) среди не-self спикеров: SPEAKER_00 -> 1."""
    keys = _other_keys(speakers)
    return keys.index(key) + 1 if key in keys else 0


def display_name(speakers: dict, key: str, low_speech_s: float = LOW_SPEECH_S) -> str:
    info = speakers.get(key, {"status": "unknown"})
    status = info.get("status")
    if status in ("self", "matched", "named") and info.get("name"):
        return info["name"]
    if low_speech(info, low_speech_s):
        return f"Спикер {speaker_index(speakers, key) or '?'} (мало речи)"
    if status == "uncertain" and info.get("candidate"):
        return f"{info['candidate']}? ({round(info.get('score', 0) * 100)}%)"
    return f"Спикер {speaker_index(speakers, key) or '?'}"


def resolve_key(speakers: dict, token: str) -> str | None:
    """«SPEAKER_01», «Спикер 2» или «2» -> ключ спикера."""
    token = nfc(token.strip())
    if token in speakers:
        return token
    m = re.fullmatch(r"(?:спикер\s*)?(\d+)", token, flags=re.IGNORECASE)
    if m:
        keys = _other_keys(speakers)
        i = int(m.group(1)) - 1
        if 0 <= i < len(keys):
            return keys[i]
    return None


def _participants(meeting: dict, low_speech_s: float = LOW_SPEECH_S) -> list[str]:
    speakers = meeting.get("speakers", {})
    talk: dict[str, float] = {}
    for u in meeting.get("utterances", []):
        talk[u["speaker"]] = talk.get(u["speaker"], 0.0) + (u["end"] - u["start"])
    lines = []
    for key in sorted(speakers, key=lambda k: (-talk.get(k, 0.0), k)):
        info = speakers[key]
        name = display_name(speakers, key, low_speech_s).replace(" (мало речи)", "")
        status = info.get("status")
        if low_speech(info, low_speech_s):
            note = "мало речи — возможно, не отдельный человек"
        elif status == "self":
            note = "это вы"
        elif status == "matched":
            note = f"опознан по голосу, близость {round(info.get('score', 0) * 100)}%"
        elif status == "named":
            note = "имя назначено вручную"
        elif status == "uncertain":
            note = "голос похож, но не уверенно"
        else:
            note = "не опознан"
        lines.append(f"#   {name} — {fmt_ts(talk.get(key, 0.0))} речи ({note})")
    return lines


def render_txt(meeting: dict, low_speech_s: float = LOW_SPEECH_S) -> str:
    speakers = meeting.get("speakers", {})
    dur = meeting.get("duration_s") or 0
    head = [
        f"# Встреча {meeting.get('session', '')}",
        f"# Начало: {meeting.get('started_at', '?')}; длительность {fmt_ts(dur)}",
        *([f"# Приложение: {meeting['app']}"] if meeting.get("app") else []),
        "# Участники:",
        *_participants(meeting, low_speech_s),
        "",
    ]
    body = [
        f"[{fmt_ts(u['start'])}] {display_name(speakers, u['speaker'], low_speech_s)}: {u['text']}"
        for u in meeting.get("utterances", [])
    ]
    return "\n".join(head + body) + "\n"

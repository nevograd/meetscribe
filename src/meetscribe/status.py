"""Статус обработки сессии и очередь заявок. Только стандартная библиотека."""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from .util import now_iso, read_json, write_json_atomic

MARKER = ".transcribe_requested"
RAW_TRACKS = ("mic.wav", "system.wav")
ACTIVE_STATES = {"recording", "running", "done", "discarded"}
# Что записано при старте записи и должно пережить все смены статуса: приложение, в котором шла встреча.
STICKY = ("app",)
# Итоги встречи (minutes.py): файл рядом со стенограммой, заявка «напиши итоги» и состояние последней попытки.
# Состояние лежит в своём файле, а не в status.json: его пишет отдельный процесс, пока status.json могут
# переписывать другие (назначение имени в окне «Кто это?»).
SUMMARY_SUFFIX = "_итоги.md"
SUMMARY_MARKER = ".summary_requested"
SUMMARY_STATE = ".summary.json"
SUMMARY_STALE_S = 2 * 3600     # «итоги пишутся» дольше этого без единой отметки: процесс умер, не записав исход
# Звук встречи, кроме сырых дорожек: фрагменты речи для окна «Кто это?» и рабочая папка недоделанной обработки.
AUDIO_DIRS = ("clips", "_work")


def audio_paths(session_dir: Path) -> list[Path]:
    """Всё звуковое в папке встречи: сырые дорожки, общий mp3, фрагменты речи, рабочая папка обработки."""
    d = Path(session_dir)
    cands = [d / n for n in RAW_TRACKS] + [d / f"{d.name}.mp3"] + [d / n for n in AUDIO_DIRS]
    return [p for p in cands if p.exists()]


def disk_bytes(paths) -> int:
    """Сколько места занимают файлы и папки (папки — со всем содержимым)."""
    total = 0
    for p in paths:
        try:
            if p.is_dir():
                total += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            else:
                total += p.stat().st_size
        except OSError:
            pass
    return total


def write_status(session_dir: Path, state: str, message: str = "", **extra) -> None:
    session_dir = Path(session_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    old = read_status(session_dir)
    data = {"state": state, "message": message, "updated_at": now_iso(),
            **{k: old[k] for k in STICKY if old.get(k)}, **extra}
    write_json_atomic(session_dir / "status.json", data)


def read_status(session_dir: Path) -> dict:
    return read_json(Path(session_dir) / "status.json", {}) or {}


def _order(d: Path) -> tuple:
    """Порядок встреч — по времени начала из имени папки: имена старого («2026-12-08_1102») и нового
    («2026-12-08 11.02 — Тема») вида по алфавиту легли бы вперемешку."""
    from .titles import session_time                  # titles сам зависит от status
    t = session_time(d.name)
    return (t.strftime("%Y-%m-%d %H.%M") if t else d.name[:16], d.name)


def busy_reason(d: Path) -> str | None:
    """Почему встречу сейчас нельзя трогать (убрать в Корзину, переименовать); None — можно."""
    state = read_status(d).get("state")
    if state == "recording":
        return "идёт запись этой встречи"
    if state == "running":
        return "встреча сейчас обрабатывается"
    if summary_info(d)["state"] == "running":
        return "пишутся итоги этой встречи"
    return None


def sessions(recordings_dir: Path, limit: int | None = None) -> list[dict]:
    """Сессии от новых к старым — для списка «Последние встречи» и для `meetscribe list --json`."""
    recordings_dir = Path(recordings_dir)
    if not recordings_dir.is_dir():
        return []
    dirs = sorted((d for d in recordings_dir.iterdir() if d.is_dir() and not d.name.startswith((".", "_"))),
                  key=_order, reverse=True)
    out = []
    for d in dirs[:limit] if limit else dirs:
        st = read_status(d)
        txt, mp3 = d / f"{d.name}.txt", d / f"{d.name}.mp3"
        summ = summary_info(d)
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
            "audio_bytes": disk_bytes(audio_paths(d)),
            "word_questions": word_questions(d),
            "summary": summ["path"],
            "summary_state": summ["state"],
            "summary_message": summ["message"],
        })
    return out


def word_questions(session_dir: Path) -> int:
    """Сколько слов встречи ждут ответа владельца («Что это за слово?»): счётчик из <имя>.fixes.json."""
    session_dir = Path(session_dir)
    data = read_json(session_dir / f"{session_dir.name}.fixes.json", None)
    counts = data.get("counts") if isinstance(data, dict) else None
    if not isinstance(counts, dict):
        return 0
    n = counts.get("questions", counts.get("ask", 0))
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def summary_path(session_dir: Path) -> Path:
    session_dir = Path(session_dir)
    return session_dir / f"{session_dir.name}{SUMMARY_SUFFIX}"


def summary_info(session_dir: Path) -> dict:
    """Итоги встречи: путь к файлу (None — файла нет) и состояние: queued | running | done | error | skipped | None."""
    session_dir = Path(session_dir)
    md = summary_path(session_dir)
    st = read_json(session_dir / SUMMARY_STATE, {}) or {}
    state = st.get("state")
    if state == "running" and _summary_stale(st):
        # процесс убили (не хватило памяти, kill) — иначе встреча навсегда осталась бы «пишутся» без кнопки повтора
        state, st = "error", {"message": "работа над итогами прервалась"}
    if (session_dir / SUMMARY_MARKER).exists() and state != "running":
        state = "queued"
    elif state in (None, "done") and md.exists():
        state = "done"                       # файл мог написать и не движок (например, Claude в чате)
    elif state == "done":
        state = None                         # файл убрали руками
    return {"path": str(md) if md.exists() else None, "state": state,
            "message": st.get("message", "") if state in ("running", "error", "skipped") else ""}


def _summary_stale(st: dict) -> bool:
    try:
        return time.time() - datetime.fromisoformat(st.get("updated_at") or "").timestamp() > SUMMARY_STALE_S
    except (TypeError, ValueError):
        return True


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

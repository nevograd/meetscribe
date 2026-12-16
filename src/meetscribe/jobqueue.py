"""Очередь обработки встреч: что идёт, что ждёт и что отложено — и почему. Только стандартная библиотека.

Очередь не хранится отдельно: она выводится из папок встреч (заявки, статусы) и из того, что движок
выполняет сейчас. Движок кладёт её в каждую строку состояния и в `.daemon.json`; `meetscribe queue`
показывает её и без движка.
"""
from __future__ import annotations

from pathlib import Path

from . import minutes, resources, stages
from .status import SUMMARY_STATE, pending_sessions, read_status, summary_info
from .stages import DEFERRED
from .util import read_json

JOBS = {"transcript": "стенограмма", "summary": "итоги"}
STATES = {"running": "идёт", "waiting": "ждёт очереди", "deferred": "отложена"}


def _entry(sd: Path, job: str, state: str, message: str = "", reason: str | None = None) -> dict:
    return {"session": sd.name, "job": job, "state": state, "message": message, "reason": reason}


def running_entry(sd: Path, job: str) -> dict:
    """Работа, которая идёт сейчас: если она ждёт памяти или конца встречи, это видно по её статусу."""
    st = read_status(sd) if job == "transcript" else (read_json(sd / SUMMARY_STATE, {}) or {})
    msg = st.get("message") or ""
    if msg.startswith(DEFERRED):
        return _entry(sd, job, "deferred", msg, msg[len(DEFERRED):])
    return _entry(sd, job, "running", msg)


def snapshot(cfg, running: Path | None = None, running_summary: Path | None = None,
             block: str | None = None, exclude: set[str] | None = None) -> list[dict]:
    """Очередь в порядке выполнения: сначала стенограммы, потом итоги.

    У каждой записи: session, job (transcript | summary), state (running | waiting | deferred), message
    (чем занята), reason (почему отложена). block — причина, по которой движок сейчас ничего тяжёлого не
    начинает (идёт встреча); exclude — встречи, которые ещё пишутся.
    """
    rec_dir = cfg.recordings_dir
    exclude = set(exclude or ())
    out = []
    if running is not None:
        out.append(running_entry(running, "transcript"))
        exclude.add(running.name)
    if running_summary is not None:
        out.append(running_entry(running_summary, "summary"))
    for sd in pending_sessions(rec_dir, cfg.watch.auto_process, exclude):
        out.append(_entry(sd, "transcript", "deferred" if block else "waiting", reason=block))
    busy = {running_summary.name} if running_summary is not None else set()
    for sd in minutes.pending(rec_dir, exclude | busy):
        out.append(_entry(sd, "summary", "deferred" if block else "waiting", reason=block))
    return out


def describe(item: dict) -> str:
    """Строка для человека: «<встреча> — стенограмма: отложена (идёт встреча)»."""
    text = f"{item['session']} — {JOBS.get(item['job'], item['job'])}: {STATES.get(item['state'], item['state'])}"
    note = item.get("reason") or item.get("message")
    return text + (f" ({note})" if note else "")


def started_by_hand(cfg) -> list[dict]:
    """Работы, которые идут без движка (запущены командой): по статусам в папках встреч."""
    rec_dir, out = cfg.recordings_dir, []
    if not rec_dir.is_dir():
        return out
    for sd in sorted(rec_dir.iterdir()):
        if not sd.is_dir() or sd.name.startswith((".", "_")):
            continue
        if read_status(sd).get("state") == "running":
            out.append(running_entry(sd, "transcript"))
        if summary_info(sd)["state"] == "running":
            out.append(running_entry(sd, "summary"))
    return out


def report(cfg) -> dict:
    """Очередь для `meetscribe queue`: от работающего движка, а без него — по папкам встреч."""
    st = read_json(cfg.recordings_dir / stages.DAEMON_STATE, None)
    live = isinstance(st, dict) and stages._alive(st.get("pid")) and isinstance(st.get("queue"), list)
    return {"engine": bool(live),
            "meeting": st.get("meeting") if live else stages.meeting_reason(cfg.recordings_dir),
            "free_gb": resources.gb(resources.free_bytes()),
            "total_gb": resources.gb(resources.total_bytes()),
            "queue": st["queue"] if live else started_by_hand(cfg) + snapshot(cfg)}

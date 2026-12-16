"""Главный цикл демона: Watcher + очередь обработки + отчёт о состоянии для приложения.

`meetscribe watch --status-json` — режим для оболочки (Meetscribe.app): в stdout идут только строки JSON,

    {"state": "idle|recording|processing|error", "session": ..., "since": ..., "progress": ...,
     "message": ..., "paused_until": ..., "auto_record": ..., "ts": ...}

— при каждой смене состояния и раз в HEARTBEAT_S секунд. У строки-события есть ещё "event" и "data"
(recording_started, recording_stopped, mic_silent, system_silent, levels_ok, processing_started,
processing_done, processing_failed, processing_deferred, summary_started, summary_done, summary_failed,
summary_deferred, recorder_crashed, error, error_cleared, started). Пока пишутся итоги встречи, состояние тоже
«processing», а в строке есть "job": "summary". В каждой строке ещё "meeting" — причина, по которой тяжёлая
обработка сейчас ждёт (идёт встреча), или null — и "queue": что обрабатывается, что ждёт и что отложено
(jobqueue.snapshot). Журнал для людей в этом режиме пишется в stderr. Последнее состояние всегда лежит
в recordings/.daemon.json.
"""
from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from . import jobqueue, minutes, notify, retention, stages, titles
from .jobqueue import DEFERRED
from .config import Config
from .control import Control
from .jobs import JobRunner, summary_cmd
from .levels import session_levels, track_sizes
from .recorder import Recorder
from .status import (MARKER, SUMMARY_MARKER, SUMMARY_STATE, pending_sessions, read_status, summary_path,
                     word_questions, write_status)
from .util import move_to_trash, now_iso, read_json, write_json_atomic
from .watcher import Watcher
from .windows import list_windows, screen_capture_allowed

HEARTBEAT_S = 5.0
STATE_FILE = ".daemon.json"
LOCK_FILE = ".daemon.lock"
EXIT_ALREADY_RUNNING = 3
RETENTION_EVERY_S = 3600.0


class Reporter:
    """Сообщает о состоянии демона: строки JSON в stdout (json_mode) и файл .daemon.json."""

    def __init__(self, recordings_dir: Path, json_mode: bool, out=None, err=None,
                 clock: Callable[[], float] = time.monotonic):
        self.dir = Path(recordings_dir)
        self.json_mode = json_mode
        self.out = out if out is not None else sys.stdout
        self.err = err if err is not None else sys.stderr
        self.clock = clock
        self.snapshot_fn: Callable[[], dict] = lambda: {"state": "idle", "session": None, "since": None,
                                                        "progress": None, "message": ""}
        self._last: dict | None = None
        self._last_emit = float("-inf")

    def log(self, msg: str) -> None:
        print(msg, file=self.err if self.json_mode else self.out, flush=True)

    def _emit(self, obj: dict) -> None:
        if self.json_mode:
            self.out.write(json.dumps({**obj, "ts": now_iso()}, ensure_ascii=False) + "\n")
            self.out.flush()

    def _save(self, snap: dict) -> None:
        try:
            write_json_atomic(self.dir / STATE_FILE, {**snap, "pid": os.getpid(), "updated_at": now_iso()})
        except OSError as e:
            self.log(f"не удалось записать {STATE_FILE}: {e}")

    def event(self, kind: str, data: dict | None = None) -> None:
        """Событие: строка со свежим состоянием и полями event/data."""
        snap = self.snapshot_fn()
        self._last, self._last_emit = snap, self.clock()
        self._save(snap)
        self._emit({**snap, "event": kind, "data": data or {}})

    def status(self, force: bool = False) -> None:
        """Строка состояния — если оно изменилось или подошло время очередного «пульса»."""
        snap = self.snapshot_fn()
        now = self.clock()
        if force or snap != self._last or now - self._last_emit >= HEARTBEAT_S:
            self._last, self._last_emit = snap, now
            self._save(snap)
            self._emit(snap)


def _acquire_lock(recordings_dir: Path):
    """Один демон на папку записей: два одновременно писали бы одну встречу дважды."""
    fh = open(Path(recordings_dir) / LOCK_FILE, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate()
    fh.write(f"{os.getpid()}\n")
    fh.flush()
    return fh


def _is_recorder(pid: int, binary: str) -> bool:
    """Жив ли процесс pid и действительно ли это наш рекордер (pid мог достаться другому процессу)."""
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(out.strip()) and Path(out.strip()).name == Path(binary).name


def recover(rec_dir: Path, log: Callable[[str], None], is_recorder: Callable[[int], bool],
            wait_s: float = 5.0) -> list[str]:
    """Чинит сессии, оставшиеся в «recording»/«running» после аварийной остановки движка.

    Вызывается при старте, когда блокировка уже наша: значит, никто другой их сейчас не пишет и не
    обрабатывает. Осиротевший рекордер (движок убили, а рекордер в своей сессии выжил) останавливаем
    так же, как обычно, — SIGINT, чтобы он дописал файлы. Сессии возвращаются в «recorded» и попадают
    в обычную очередь обработки; сами записи не трогаем.
    """
    fixed = []
    for d in sorted(p for p in rec_dir.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
        st = read_status(d)
        if st.get("state") == "running":
            write_status(d, "recorded", "обработка была прервана остановкой движка — повторяю")
        elif st.get("state") == "recording":
            pid = st.get("recorder_pid")
            if isinstance(pid, int) and pid > 1 and is_recorder(pid):
                log(f"{d.name}: рекордер (pid {pid}) остался без движка — останавливаю")
                try:
                    os.kill(pid, signal.SIGINT)
                except OSError:
                    pass
                deadline = time.monotonic() + wait_s
                while time.monotonic() < deadline and is_recorder(pid):
                    time.sleep(0.1)
            write_status(d, "recorded", "запись была прервана остановкой движка")
        else:
            continue
        log(f"{d.name}: восстановлена после аварийной остановки (было «{st.get('state')}»)")
        fixed.append(d.name)
    return fixed


def retitle(rec_dir: Path, sd: Path, low_speech_s: float, log: Callable[[str], None]) -> Path:
    """Встреча без темы в имени папки: тема из календаря, иначе из итогов — и папка переименовывается
    (решение владельца 12.12.2026, titles.py). Возвращает папку встречи (новую или прежнюю)."""
    if titles.title_of(sd.name) or titles.session_time(sd.name) is None:
        return sd
    title, source = titles.find_title(rec_dir, sd)
    if not title:
        return sd
    try:
        new = titles.rename(rec_dir, sd.name, title, low_speech_s)
    except titles.RenameError as e:
        log(f"{sd.name}: папку не переименовал — {e}")
        return sd
    if new != sd.name:
        log(f"{sd.name}: папка переименована ({'тема из календаря' if source == 'calendar' else 'тема из итогов'}): {new}")
    return rec_dir / new


def summary_finished(sd: Path, rc: int) -> tuple[str, dict] | None:
    """Процесс `meetscribe summary` завершился: событие для оболочки или None, если писать было нечего."""
    st = read_json(sd / SUMMARY_STATE, {}) or {}
    if rc == 0 and st.get("state") == "done" and summary_path(sd).exists():
        return "summary_done", {"session": sd.name, "md": str(summary_path(sd)),
                                "backend": st.get("backend"), "model": st.get("model")}
    if rc == minutes.EXIT_NOTHING:                  # итоги уже есть или встреча пуста — не событие
        return None
    if st.get("state") != "error" or (sd / SUMMARY_MARKER).exists():
        # процесс умер, не записав исход (не хватило памяти, не прочитались настройки): заявка на месте,
        # а в файле состояния — «пишутся» или исход прошлой попытки
        st = minutes.set_state(sd, "error", f"работа над итогами прервалась (код {rc})")
    # заявку снимаем при любом сбое, иначе она запускалась бы снова и снова, раз в 10 секунд
    (sd / SUMMARY_MARKER).unlink(missing_ok=True)
    return "summary_failed", {"session": sd.name, "message": st.get("message") or f"код {rc}"}


def meeting_block(cfg: Config, watcher) -> str | None:
    """Почему тяжёлую обработку сейчас начинать нельзя: идёт встреча. None — можно."""
    if not cfg.watch.defer_processing_while_recording:
        return None
    if watcher.recording:
        return "идёт запись встречи"
    if watcher.meeting_now:
        return "идёт встреча"
    if cfg.queue.wait_for == "apps" and watcher.apps_open:
        return "открыто приложение для встреч"
    return None


def stop_for_meeting(cfg: Config, block: str | None, runners, interrupted: dict, log) -> None:
    """Встреча началась посреди тяжёлой работы ([queue] on_meeting = "interrupt"): работа останавливается и
    повторится после встречи. Готовые шаги лежат в папке встречи (.stages/) и заново не считаются.
    В interrupted запоминается, что остановили и почему: по нему исход работы — «отложена», а не «упала»."""
    if not block or cfg.queue.on_meeting != "interrupt":
        return
    for runner in runners:
        if runner.busy() and runner.current not in interrupted:
            interrupted[runner.current] = block
            log(f"{block}: останавливаю работу над {runner.current.name} — продолжу после встречи")
            runner.terminate()


def requeue_transcript(sd: Path, why: str) -> None:
    """Обработку встречи отложили: она вернётся в очередь по заявке."""
    (sd / MARKER).write_text(now_iso() + "\n", encoding="utf-8")
    write_status(sd, "queued", f"{DEFERRED}{why} — продолжу после встречи")


def requeue_summary(sd: Path, why: str) -> None:
    """Работу над итогами отложили: заявка остаётся, а состояние — не «пишутся», иначе встреча выглядела бы занятой."""
    force = minutes.requested_force(sd)
    minutes.set_state(sd, "error", f"{DEFERRED}{why} — продолжу после встречи")
    minutes.request(sd, force=force)


def run(cfg: Config, status_json: bool = False) -> int:
    rec_dir = cfg.recordings_dir
    rep = Reporter(rec_dir, status_json)
    try:
        rec_dir.mkdir(parents=True, exist_ok=True)
        lock = _acquire_lock(rec_dir)
    except OSError as e:
        msg = f"в папку записей нельзя писать: {rec_dir} ({e.strerror or e}) — выберите другую в настройках"
        rep.log(msg)
        rep._emit({"state": "error", "session": None, "since": None, "progress": None, "message": msg,
                   "event": "fatal", "data": {"code": "recordings_dir"}})
        return 1
    if lock is None:
        msg = "meetscribe watch уже запущен для этой папки записей — второй экземпляр не нужен"
        rep.log(msg)
        rep._emit({"state": "error", "session": None, "since": None, "progress": None, "message": msg,
                   "event": "fatal", "data": {"code": "already_running"}})
        return EXIT_ALREADY_RUNNING

    recover(rec_dir, rep.log, lambda pid: _is_recorder(pid, cfg.recorder.binary))
    control = Control(rec_dir)
    recorder = Recorder(cfg)
    watcher = Watcher(
        cfg, list_windows, recorder,
        notify=(lambda t, m: None) if status_json else notify.send,   # в режиме оболочки уведомляет она
        log=rep.log, event=rep.event,
        paused=lambda: not cfg.watch.auto_record or control.paused_until() is not None,
        measure_levels=session_levels, discard=move_to_trash, screen_ok=screen_capture_allowed,
        track_sizes=track_sizes, silence_levels=session_levels,
    )
    jobs = JobRunner(log=rep.log, stdout=sys.stderr if status_json else None)
    # Итоги встречи пишет свой процесс, по одному и не одновременно с обработкой: заявки — файлы в папках сессий.
    summaries = JobRunner(summary_cmd, log=rep.log, stdout=sys.stderr if status_json else None,
                          what=("итоги встречи", "работа над итогами"))

    queue: list[dict] = []                  # очередь на момент последнего обхода папки записей
    interrupted: dict[Path, str] = {}       # работы, остановленные из-за начавшейся встречи: папка -> причина

    def snapshot() -> dict:
        base = {"paused_until": control.paused_until(), "auto_record": cfg.watch.auto_record,
                "meeting": meeting_block(cfg, watcher), "queue": list(queue)}
        if watcher.recording:
            return {"state": "recording", "session": watcher.current_session, "since": watcher.started_at,
                    "progress": None, "message": "идёт запись", "app": watcher.current_app, **base}
        if jobs.current is not None:
            st = read_status(jobs.current)
            return {"state": "processing", "session": jobs.current.name, "since": jobs.started_at,
                    "progress": st.get("progress"), "message": st.get("message") or "идёт обработка", **base}
        if summaries.current is not None:
            st = read_json(summaries.current / SUMMARY_STATE, {}) or {}
            return {"state": "processing", "session": summaries.current.name, "since": summaries.started_at,
                    "progress": None, "message": st.get("message") or "пишу итоги", "job": "summary", **base}
        if watcher.problem:
            return {"state": "error", "session": None, "since": None, "progress": None,
                    "message": watcher.problem, **base}
        if not cfg.watch.auto_record:
            msg = "автозапись выключена"
        elif base["paused_until"]:
            msg = "автозапись на паузе"
        elif not cfg.active_apps:
            msg = "все приложения для встреч выключены в настройках"
        else:
            msg = "жду встречу"
        return {"state": "idle", "session": None, "since": None, "progress": None, "message": msg, **base}

    rep.snapshot_fn = snapshot
    stop = {"flag": False}

    def _sig(_signum, _frame):
        stop["flag"] = True

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    rep.log(f"meetscribe watch: записи в {rec_dir}")
    rep.event("started", {"recordings": str(rec_dir), "voices": str(cfg.voices_path), "pid": os.getpid(),
                          "screen_capture": screen_capture_allowed(),
                          "apps": [a.title for a in cfg.active_apps]})
    rep.log("приложения для встреч: " + (", ".join(f"«{a.title}»" for a in cfg.active_apps) or "ни одного включённого"))
    if cfg.output.raw_keep_days > 0:
        rep.log(f"сырые дорожки (mic.wav, system.wav) удаляются через {cfg.output.raw_keep_days} дн. после готовой стенограммы")
    parent = os.getppid()
    last_scan = float("-inf")
    last_sweep = float("-inf")
    try:
        while not stop["flag"]:
            if status_json and os.getppid() != parent:
                rep.log("приложение-оболочка исчезло — останавливаюсь, чтобы не писать без присмотра")
                break
            cmd = control.take()
            if cmd and control.target and control.target != watcher.current_session:
                rep.log(f"команда {cmd} для {control.target} пропущена: сейчас "
                        + (f"пишется {watcher.current_session}" if watcher.current_session else "записи нет"))
            elif cmd:
                rep.log(f"команда: {cmd}")
                watcher.command(cmd)
            watcher.tick()

            block = meeting_block(cfg, watcher)
            stop_for_meeting(cfg, block, (jobs, summaries), interrupted, rep.log)

            jobs.busy()
            fin = jobs.take_finished()
            if fin is not None and (fin[0] in interrupted or fin[1] == stages.EXIT_DEFERRED):
                sd, rc = fin
                why = interrupted.pop(sd, None) or "идёт встреча"
                requeue_transcript(sd, why)
                rep.event("processing_deferred", {"session": sd.name, "reason": why})
                last_scan = float("-inf")
            elif fin is not None:
                sd, rc = fin
                st = read_status(sd)
                if rc == 0 and st.get("state") == "done":
                    sd = retitle(rec_dir, sd, cfg.speakers.min_person_speech_s, rep.log)
                    rep.event("processing_done", {
                        "session": sd.name, "message": st.get("message", ""),
                        "unknown_speakers": st.get("unknown_speakers", 0),
                        "low_speech_speakers": st.get("low_speech_speakers", 0),
                        "word_questions": word_questions(sd),     # слова, о которых программа хочет спросить
                        "txt": str(sd / f"{sd.name}.txt"),
                    })
                else:
                    if st.get("state") == "running":      # процесс умер, не успев записать ошибку
                        write_status(sd, "error", f"обработка прервалась (код {rc})")
                        st = read_status(sd)
                    rep.event("processing_failed", {"session": sd.name, "message": st.get("message") or f"код {rc}"})

            summaries.busy()
            fin = summaries.take_finished()
            if fin is not None and (fin[0] in interrupted or fin[1] == stages.EXIT_DEFERRED):
                sd, rc = fin
                why = interrupted.pop(sd, None) or "идёт встреча"
                requeue_summary(sd, why)
                rep.event("summary_deferred", {"session": sd.name, "reason": why})
                last_scan = float("-inf")
            elif fin is not None:
                sd, rc = fin
                outcome = summary_finished(retitle(rec_dir, sd, cfg.speakers.min_person_speech_s, rep.log), rc)
                if outcome is not None:
                    rep.event(*outcome)

            now = time.monotonic()
            if now - last_scan >= 10.0:
                last_scan = now
                exclude = {watcher.current_session} if watcher.current_session else set()
                if not block and not jobs.busy() and not summaries.busy():
                    pend = pending_sessions(rec_dir, cfg.watch.auto_process, exclude)
                    if pend:
                        jobs.start(pend[0])
                        rep.event("processing_started", {"session": pend[0].name})
                    else:                               # сначала стенограммы, потом итоги
                        want = minutes.pending(rec_dir, exclude)
                        if want:
                            summaries.start(want[0])
                            rep.event("summary_started", {"session": want[0].name})
                fresh = jobqueue.snapshot(cfg, jobs.current, summaries.current, block, exclude)
                if fresh != queue:
                    for item in fresh:              # в журнал — только новое: что отложено и почему
                        if item["state"] == "deferred" and item not in queue:
                            rep.log("очередь: " + jobqueue.describe(item))
                    queue[:] = fresh
                # срок хранения сырых дорожек — раз в час и только в простое
                if cfg.output.raw_keep_days > 0 and now - last_sweep >= RETENTION_EVERY_S \
                        and not watcher.recording and not jobs.busy() and not summaries.busy():
                    last_sweep = now
                    try:
                        retention.sweep(rec_dir, cfg.output.raw_keep_days, log=rep.log)
                    except Exception as e:  # noqa: BLE001 - уборка не должна ронять движок
                        rep.log(f"не удалось проверить срок хранения дорожек: {e}")
            rep.status()
            nap_until = time.monotonic() + cfg.watch.poll_s      # спим кусочками: стоп по сигналу — без задержки
            while not stop["flag"] and time.monotonic() < nap_until:
                time.sleep(min(0.1, max(0.0, nap_until - time.monotonic())))
    finally:
        watcher.shutdown()
        jobs.terminate()
        summaries.terminate()            # заявка остаётся в папке сессии — итоги допишутся после перезапуска
        rep.status(force=True)
        lock.close()
    return 0

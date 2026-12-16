"""Очередь обработки и встреча: что ждёт и почему, признак идущей встречи, остановка работы при её начале."""
import os
import sys
import time

from meetscribe import daemon, jobqueue, minutes, stages
from meetscribe.jobs import JobRunner
from meetscribe.status import MARKER, read_status, summary_info, write_status
from meetscribe.util import read_json, write_json_atomic

from test_minutes import session
from test_watcher import Env, win


def old_tracks(sd):
    for n in ("mic.wav", "system.wav"):
        (sd / n).write_bytes(b"RIFF")
        os.utime(sd / n, (time.time() - 100, time.time() - 100))


def test_queue_lists_running_waiting_and_deferred(cfg):
    rec = cfg.recordings_dir
    a, b, c = rec / "2026-12-03_1000", rec / "2026-12-03_1100", rec / "2026-12-03_1200"
    for d in (a, b):
        d.mkdir(parents=True)
        old_tracks(d)
    c.mkdir()
    write_json_atomic(c / f"{c.name}.json", {"utterances": []})
    minutes.request(c)

    assert jobqueue.snapshot(cfg) == [
        {"session": a.name, "job": "transcript", "state": "waiting", "message": "", "reason": None},
        {"session": b.name, "job": "transcript", "state": "waiting", "message": "", "reason": None},
        {"session": c.name, "job": "summary", "state": "waiting", "message": "", "reason": None}]

    write_status(a, "running", "диаризация system")
    q = jobqueue.snapshot(cfg, running=a)
    assert q[0] == {"session": a.name, "job": "transcript", "state": "running", "message": "диаризация system", "reason": None}
    assert [i["session"] for i in q] == [a.name, b.name, c.name]

    write_status(a, "running", "отложено: мало свободной памяти: нужно 4,0 ГБ, свободно 2,0 ГБ")
    first = jobqueue.snapshot(cfg, running=a)[0]
    assert first["state"] == "deferred" and first["reason"].startswith("мало свободной памяти")
    assert jobqueue.describe(first).startswith(f"{a.name} — стенограмма: отложена (мало свободной памяти")

    write_status(a, "recorded", "окно встречи закрыто")
    held = jobqueue.snapshot(cfg, block="идёт встреча", exclude={b.name})           # b ещё пишется
    assert [(i["session"], i["state"], i["reason"]) for i in held] == [
        (a.name, "deferred", "идёт встреча"), (c.name, "deferred", "идёт встреча")]

    minutes.set_state(c, "running", "читаю стенограмму: часть 2 из 7")
    q = jobqueue.snapshot(cfg, running_summary=c)
    assert q[0]["job"] == "summary" and q[0]["state"] == "running" and [i["session"] for i in q].count(c.name) == 1


def test_meeting_is_seen_even_when_it_is_not_recorded(cfg):
    e = Env(cfg)
    e.w.paused = lambda: True                            # автозапись на паузе: встреча идёт, записи нет
    e.tick()
    assert not e.w.meeting_now and daemon.meeting_block(cfg, e.w) is None
    e.wins = [win("Главная", w=1200)]                    # приложение открыто, но это окно — тоже «встреча» по правилу
    e.tick()
    assert not e.w.meeting_now                           # одного опроса мало — как и для начала записи
    e.tick()
    assert e.w.meeting_now and not e.w.recording and daemon.meeting_block(cfg, e.w) == "идёт встреча"
    e.wins = []
    e.tick()
    assert not e.w.meeting_now and daemon.meeting_block(cfg, e.w) is None


def test_processing_waits_while_recording_or_app_is_open(cfg):
    e = Env(cfg)
    e.wins = [win()]
    e.tick(), e.tick()
    assert e.w.recording and daemon.meeting_block(cfg, e.w) == "идёт запись встречи"
    cfg.watch.defer_processing_while_recording = False
    assert daemon.meeting_block(cfg, e.w) is None        # владелец разрешил обрабатывать во время встреч
    cfg.watch.defer_processing_while_recording = True

    cfg.apps[0].exclude_title_regex = "^Главная$"
    e2 = Env(cfg)
    e2.wins = [win("Главная")]                           # приложение открыто, встречи нет
    e2.tick(), e2.tick(), e2.tick()
    assert e2.w.apps_open and not e2.w.meeting_now and daemon.meeting_block(cfg, e2.w) is None
    cfg.queue.wait_for = "apps"                          # строже: ждать, пока приложение вообще открыто
    assert daemon.meeting_block(cfg, e2.w) == "открыто приложение для встреч"
    e2.wins = [win(owner="Safari")]
    e2.tick()
    assert not e2.w.apps_open and daemon.meeting_block(cfg, e2.w) is None


def wait_done(runner, seconds=10.0):
    end = time.time() + seconds
    while runner.busy() and time.time() < end:
        time.sleep(0.05)
    return runner.take_finished()


def test_meeting_start_interrupts_running_job_with_its_children(cfg, tmp_path):
    sd = cfg.recordings_dir / "2026-12-03_1000"
    sd.mkdir(parents=True)
    pidfile = tmp_path / "child.pid"
    code = ("import subprocess, sys, time, pathlib\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"pathlib.Path({str(pidfile)!r}).write_text(str(p.pid))\n"
            "time.sleep(60)\n")
    runner = JobRunner(cmd_for=lambda d: [sys.executable, "-c", code], log=lambda s: None)
    runner.start(sd)
    end = time.time() + 10
    while not pidfile.exists() and time.time() < end:
        time.sleep(0.05)
    child = int(pidfile.read_text())
    interrupted, logs = {}, []

    daemon.stop_for_meeting(cfg, None, (runner,), interrupted, logs.append)          # встречи нет — работа идёт
    assert runner.busy() and not interrupted
    cfg.queue.on_meeting = "finish"
    daemon.stop_for_meeting(cfg, "идёт встреча", (runner,), interrupted, logs.append)   # «дать шагу закончить»
    assert runner.busy() and not interrupted
    cfg.queue.on_meeting = "interrupt"
    daemon.stop_for_meeting(cfg, "идёт запись встречи", (runner,), interrupted, logs.append)
    assert interrupted == {sd: "идёт запись встречи"} and "останавливаю работу" in logs[0]
    fin = wait_done(runner)
    assert fin is not None and fin[0] == sd and fin[1] != 0
    end = time.time() + 5
    while stages._alive(child) and time.time() < end:    # дочерний шаг остановлен вместе с работой
        time.sleep(0.05)
    assert not stages._alive(child), "дочерний процесс шага остался работать"

    daemon.requeue_transcript(sd, interrupted.pop(sd))
    st = read_status(sd)
    assert st["state"] == "queued" and st["message"] == "отложено: идёт запись встречи — продолжу после встречи"
    assert (sd / MARKER).exists()


def test_deferred_summary_stays_requested(cfg):
    sd = session(cfg)
    minutes.request(sd, force=True)
    minutes.set_state(sd, "running", "читаю стенограмму: часть 1 из 3")
    daemon.requeue_summary(sd, "идёт встреча")
    assert minutes.requested_force(sd) and summary_info(sd)["state"] == "queued"
    assert read_json(sd / ".summary.json")["message"].startswith("отложено: идёт встреча")

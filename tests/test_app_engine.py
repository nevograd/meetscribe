"""Поддержка приложения-оболочки в движке: управление записью, JSON-статус, уровни, фрагменты, настройки."""
import io
import json
import os
import signal
import struct
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from meetscribe import audio
from meetscribe.clips import ClipError, make_clips
from meetscribe.cli import main
from meetscribe.config_edit import ConfigEditError, parse_value, set_value, snapshot
from meetscribe.control import FOREVER, Control, end_of_day
from meetscribe.daemon import HEARTBEAT_S, STATE_FILE, Reporter, run
from meetscribe.jobs import JobRunner
from meetscribe.levels import MIC_SILENCE_DB, peak_db, session_levels
from meetscribe.status import read_status, sessions, write_status
from meetscribe.util import move_to_trash, read_json, write_json_atomic
from meetscribe.watcher import Watcher

from conftest import make_wav
from test_watcher import FakeRecorder, win


class Env:
    def __init__(self, cfg, levels=None, screen_ok=None, silence=None):
        self.t = 0.0
        self.wins = []
        self.notes = []
        self.events = []
        self.paused = False
        self.trashed = []
        self.levels = levels
        self.silence = silence                   # пики дорожек для слежения за тишиной; None — не следить
        self.tails = []                          # сколько секунд с конца просил каждый замер тишины
        self.rec = FakeRecorder(cfg)
        self.w = Watcher(
            cfg, lambda: self.wins, self.rec, clock=lambda: self.t,
            wall=lambda: datetime(2026, 12, 4, 11, 0), notify=lambda a, b: self.notes.append((a, b)),
            log=lambda s: None, event=lambda k, d: self.events.append((k, d)),
            paused=lambda: self.paused, measure_levels=(lambda sd: self.levels) if levels is not None else None,
            discard=self._discard, screen_ok=screen_ok,
            silence_levels=self._silence if silence is not None else None,
        )

    def _silence(self, sd, tail_s):
        self.tails.append(tail_s)
        return self.silence

    def _discard(self, sd):
        dst = sd.with_name(sd.name + ".trashed")
        sd.rename(dst)
        self.trashed.append(dst)
        return dst

    def tick(self, n=1, dt=2.0):
        for _ in range(n):
            self.t += dt
            self.w.tick()

    def kinds(self):
        return [k for k, _ in self.events]


# -- пауза, ручное управление ------------------------------------------------------------

def test_pause_blocks_autostart_and_resume_starts(cfg):
    e = Env(cfg)
    e.paused = True
    e.wins = [win()]
    e.tick(5)
    assert not e.w.recording and not e.rec.started
    e.paused = False
    e.tick(2)
    assert e.w.recording
    assert e.events[-1] == ("recording_started", {"session": "2026-12-04 11.00", "manual": False, "app": "Созвон"})


def test_pause_does_not_stop_running_recording(cfg):
    e = Env(cfg)
    e.wins = [win()]
    e.tick(2)
    e.paused = True
    e.tick(5)
    assert e.w.recording


def test_record_now_without_window_runs_until_stop(cfg):
    e = Env(cfg)
    e.w.command("record-now")
    e.tick()
    assert e.w.recording and e.events[-1][1]["manual"] is True
    e.tick(20)                                   # 40 c без окна встречи: ручная запись не останавливается
    assert e.w.recording
    e.w.command("stop")
    e.tick()
    assert not e.w.recording
    kind, data = e.events[-1]
    assert kind == "recording_stopped" and data["result"] == "recorded" and data["reason"] == "остановлено вручную"
    assert read_status(cfg.recordings_dir / "2026-12-04 11.00")["state"] == "recorded"


def test_record_now_works_while_paused(cfg):
    e = Env(cfg)
    e.paused = True
    e.w.command("record-now")
    e.tick()
    assert e.w.recording


def test_manual_recording_becomes_normal_when_window_appears(cfg):
    e = Env(cfg)
    e.w.command("record-now")
    e.tick()
    e.wins = [win()]
    e.tick(3)
    e.wins = []
    e.tick(6)                                    # окно закрылось на 12 c >= stop_after_s
    assert not e.w.recording and e.events[-1][1]["reason"] == "окно встречи закрыто"


def test_stop_holds_autostart_until_window_is_gone(cfg):
    e = Env(cfg)
    e.wins = [win()]
    e.tick(2)
    e.w.command("stop")
    e.tick()
    assert not e.w.recording
    e.tick(10)                                   # окно той же встречи всё ещё открыто
    assert not e.w.recording and len(e.rec.started) == 1
    e.wins = []
    e.tick(3)                                    # 6 c без окна — ещё держим (моргание окна)
    e.wins = [win()]
    e.tick(5)
    assert not e.w.recording
    e.wins = []
    e.tick(6)                                    # 12 c без окна — встреча закончилась
    e.wins = [win()]
    e.tick(2)                                    # следующая встреча записывается как обычно
    assert e.w.recording and len(e.rec.started) == 2


def test_discard_moves_session_to_trash_and_holds(cfg):
    e = Env(cfg)
    e.wins = [win()]
    e.tick(2)
    sd = cfg.recordings_dir / "2026-12-04 11.00"
    e.w.command("discard")
    e.tick()
    kind, data = e.events[-1]
    assert kind == "recording_stopped" and data["result"] == "deleted" and data["trash"].endswith(".trashed")
    assert not sd.exists() and e.trashed and not e.w.recording
    e.tick(5)
    assert not e.w.recording                     # эту встречу больше не пишем


def test_discard_without_trash_marks_discarded(cfg):
    e = Env(cfg)
    e.w.discard = None
    e.wins = [win()]
    e.tick(2)
    e.w.command("discard")
    e.tick()
    assert read_status(cfg.recordings_dir / "2026-12-04 11.00")["state"] == "discarded"
    assert e.events[-1][1]["result"] == "discarded"


def test_commands_in_idle_are_harmless(cfg):
    e = Env(cfg)
    e.w.command("stop")
    e.tick()
    e.w.command("discard")
    e.tick()
    assert not e.w.recording and e.events == []
    with pytest.raises(ValueError):
        e.w.command("format-disk")
    e.wins = [win()]
    e.tick(2)
    assert e.w.recording                         # и автозапись не «придержана»


# -- слепота без «Записи экрана» --------------------------------------------------------------

def test_empty_titles_do_not_start_recording(cfg):
    """Без «Записи экрана» заголовки пустые: главное окно Созвона нельзя принять за окно встречи."""
    cfg.apps[0].exclude_title_regex = "^Созвон$"
    e = Env(cfg)
    e.wins = [win(title=""), win(title="", w=3440, h=30)]
    e.tick(5)
    assert not e.w.recording and not e.rec.started
    assert "Запись экрана" in e.w.problem
    assert e.kinds().count("error") == 1         # сообщаем один раз
    e.wins = [win(title="Созвон"), win(title="Встреча")]
    e.tick(2)
    assert e.w.recording and e.w.problem is None and "error_cleared" in e.kinds()


def test_untitled_service_window_is_not_a_meeting(cfg):
    """Скрытое служебное окно без заголовка рядом с главным (так было 09.12.2026: 500x500, слой 0) —
    не встреча и не «слепота»: запись не начинается, ошибки нет."""
    cfg.apps[0].exclude_title_regex = "^Созвон$"
    e = Env(cfg)
    e.wins = [win(title="Созвон"), win(title="", w=500, h=500, on=False)]
    e.tick(5)
    assert not e.w.recording and not e.rec.started and e.w.problem is None


def test_screen_sharing_keeps_recording_and_service_window_does_not_hold_it(cfg):
    """Демонстрация экрана: окно звонка скрыто, но с заголовком, рядом служебные окна без заголовка — запись
    идёт. Звонок закрыт, служебное окно осталось — запись кончается, как при закрытом окне встречи."""
    cfg.apps[0].exclude_title_regex = "^Созвон$"
    e = Env(cfg)
    e.wins = [win(title="Созвон"), win(title="Встреча")]
    e.tick(2)
    assert e.w.recording
    e.wins = [win(title="Созвон"), win(title="Встреча", on=False), win(title="", w=2289, h=1186)]
    e.tick(10)
    assert e.w.recording and e.w.problem is None
    e.wins = [win(title="Созвон"), win(title="", w=500, h=500, on=False)]
    e.tick(6)                                    # stop_after_s = 10
    assert not e.w.recording and e.events[-1][0] == "recording_stopped"


def test_no_meeting_app_configured_blocks_autostart(cfg):
    """В репозитории приложений нет: пока приложение для встреч не вписано, любое окно — не встреча."""
    cfg.apps[0].owner_name = ""
    e = Env(cfg)
    e.wins = [win(), win(title="Что угодно", w=1200, h=800)]
    e.tick(5)
    assert not e.w.recording and not e.rec.started
    assert "config.local.toml" in e.w.problem and e.kinds().count("error") == 1
    cfg.apps[0].owner_name, cfg.apps[0].bundle_id = "Созвон", ""
    e.tick(5)
    assert not e.w.recording and "config.local.toml" in e.w.problem
    cfg.apps[0].bundle_id = "ru.example.calls"
    e.tick(5)
    assert e.w.recording and e.w.problem is None


def test_screen_permission_denied_blocks_start(cfg):
    allowed = {"v": False}
    e = Env(cfg, screen_ok=lambda: allowed["v"])
    e.wins = [win()]
    e.tick(5)
    assert not e.w.recording and e.w.problem
    allowed["v"] = True
    e.tick(20)                                   # перепроверяем раз в 30 c
    assert e.w.recording and e.w.problem is None


def test_recorder_start_failure_is_reported_and_cleared(cfg):
    e = Env(cfg)
    e.rec.fail_start = True
    e.wins = [win()]
    e.tick(2)
    assert "запись не началась" in e.w.problem and ("error", {"code": "recorder", "message": e.w.problem}) in e.events
    e.rec.fail_start = False
    e.tick(20)
    assert e.w.recording and e.w.problem is None


# -- уровни в начале записи ---------------------------------------------------------------

def test_silent_mic_reported_once_after_delay(cfg):
    cfg.watch.level_check_after_s = 45
    e = Env(cfg, levels={"mic": -90.3, "system": -20.0})
    e.wins = [win()]
    e.tick(2)
    e.tick(20)                                   # 40 c записи — рано
    assert "mic_silent" not in e.kinds()
    e.tick(5)
    assert e.kinds().count("mic_silent") == 1 and "system_silent" not in e.kinds()
    assert any("Микрофон вас не слышит" in m for _, m in e.notes)
    e.tick(30)
    assert e.kinds().count("mic_silent") == 1


def test_silent_system_and_ok_levels(cfg):
    cfg.watch.level_check_after_s = 4
    e = Env(cfg, levels={"mic": -30.0, "system": -85.0})
    e.wins = [win()]
    e.tick(5)
    assert "system_silent" in e.kinds() and "mic_silent" not in e.kinds()

    e2 = Env(cfg, levels={"mic": -30.0, "system": -18.0})
    e2.wins = [win()]
    e2.tick(5)
    kind, data = e2.events[-1]
    assert kind == "levels_ok" and (data["mic_db"], data["system_db"]) == (-30.0, -18.0)
    assert not e2.notes[1:]                                  # кроме «запись началась» уведомлений нет

    e3 = Env(cfg, levels={"mic": None, "system": -18.0})     # дорожки микрофона нет вовсе
    e3.wins = [win()]
    e3.tick(5)
    assert "mic_silent" in e3.kinds()


# -- тишина на обеих дорожках ----------------------------------------------------------------

QUIET = {"mic": -120.0, "system": -120.0}


def test_silence_stops_recording_held_by_a_leftover_window(cfg):
    """Встреча кончилась, а служебное окно приложения осталось и подходит под правило: без слежения за тишиной
    запись шла бы, пока её не остановят руками. После остановки по тишине то же окно новую запись не начинает."""
    e = Env(cfg, silence={"mic": -30.0, "system": -12.0})
    e.wins = [win(), win("Уведомления", w=450, h=1440, on=False)]
    e.tick(2)
    assert e.w.recording
    e.tick(300)                                  # 10 мин встречи со звуком
    e.wins = e.wins[1:]                          # окно звонка закрылось, служебное осталось
    e.silence = dict(QUIET)
    e.tick(290)                                  # 9 мин 40 с тишины — ещё пишем
    assert e.w.recording
    e.tick(15)                                   # 10 мин с последнего замера, где был звук
    assert not e.w.recording
    stopped = [d for k, d in e.events if k == "recording_stopped"][-1]
    assert stopped["result"] == "recorded" and stopped["reason"] == "тишина на обеих дорожках 10 мин"
    assert e.events[-1] == ("silence_stop", {"session": "2026-12-04 11.00", "silent_s": 600, "window_left": True})
    assert read_status(cfg.recordings_dir / "2026-12-04 11.00")["state"] == "recorded"
    assert set(e.tails) == {35.0}                # замер раз в 30 с, с перекрытием 5 с
    e.tick(60)                                   # служебное окно на месте — новая запись не начинается
    assert not e.w.recording and len(e.rec.started) == 1
    e.wins = []
    e.tick(6)
    e.wins = [win()]
    e.tick(2)                                    # следующая встреча записывается как обычно
    assert e.w.recording and len(e.rec.started) == 2


def test_sound_resets_silence_and_live_mic_or_missing_track_is_not_silence(cfg):
    e = Env(cfg, silence=dict(QUIET))
    e.wins = [win()]
    e.tick(2)
    e.tick(270)                                  # 9 мин тишины
    e.silence = {"mic": -120.0, "system": -35.0}     # кто-то заговорил — счёт заново
    e.tick(15)
    e.silence = dict(QUIET)
    e.tick(270)                                  # снова 9 мин
    assert e.w.recording
    e.silence = {"mic": -45.0, "system": -120.0}     # живой микрофон шумит громче порога
    e.tick(600)
    assert e.w.recording
    e.silence = {"mic": None, "system": -120.0}      # данных по дорожке нет — это не тишина
    e.tick(600)
    assert e.w.recording and "silence_stop" not in e.kinds()


def test_silence_stops_manual_recording_and_can_be_turned_off(cfg):
    e = Env(cfg, silence=dict(QUIET))
    e.w.command("record-now")
    e.tick(310)
    assert not e.w.recording and e.events[-1][0] == "silence_stop" and e.events[-1][1]["window_left"] is False

    cfg.watch.silence_stop_s = 0
    e2 = Env(cfg, silence=dict(QUIET))
    e2.wins = [win()]
    e2.tick(1000)
    assert e2.w.recording and not e2.tails


def _raw_wav(path, fmt_tag, bits, channels, payload, data_size=0):
    """WAV с нулевой длиной данных в заголовке — как у файла, который ещё пишется."""
    fmt = struct.pack("<HHIIHH", fmt_tag, channels, 16000, 16000 * channels * bits // 8, channels * bits // 8, bits)
    path.write_bytes(b"RIFF" + struct.pack("<I", 0) + b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
                     + b"data" + struct.pack("<I", data_size) + payload)


def test_peak_db(tmp_path):
    make_wav(tmp_path / "sine.wav", 1.0)
    make_wav(tmp_path / "silent.wav", 1.0, silent=True)
    assert -25 < peak_db(tmp_path / "sine.wav") < -10          # синус из генератора — 1/8 шкалы
    assert peak_db(tmp_path / "silent.wav") == -120.0
    assert peak_db(tmp_path / "нет.wav") is None
    (tmp_path / "junk.wav").write_bytes(b"not a wav at all")
    assert peak_db(tmp_path / "junk.wav") is None

    _raw_wav(tmp_path / "dither.wav", 1, 16, 1, struct.pack("<8h", 0, 1, -1, 0, 1, 0, -1, 0))
    assert peak_db(tmp_path / "dither.wav") <= MIC_SILENCE_DB   # 1 младший разряд = −90,3 дБ: «мёртвый» микрофон
    _raw_wav(tmp_path / "f32.wav", 3, 32, 2, struct.pack("<6f", 0.0, 0.0, 0.5, -0.5, 0.1, 0.1))
    assert peak_db(tmp_path / "f32.wav") == -6.0                # float32 стерео, как system.wav у рекордера
    _raw_wav(tmp_path / "empty.wav", 1, 16, 1, b"")
    assert peak_db(tmp_path / "empty.wav") == -120.0

    sd = tmp_path / "s"
    sd.mkdir()
    make_wav(sd / "mic.wav", 0.5, silent=True)
    assert session_levels(sd) == {"mic": -120.0, "system": None}
    # tail_s — сколько секунд с конца: громкое начало в замер последних 0,25 с не попадает
    _raw_wav(sd / "mic.wav", 1, 16, 1, struct.pack("<8000h", *[16000] * 8000) + bytes(16000))
    _raw_wav(sd / "system.wav", 3, 32, 2, bytes(16000 * 8))
    assert session_levels(sd, tail_s=0.25) == {"mic": -120.0, "system": -120.0}
    assert session_levels(sd)["mic"] > -7


# -- файлы управления -----------------------------------------------------------------------

def test_control_commands_and_priority(tmp_path):
    ctl = Control(tmp_path)
    assert ctl.take() is None
    ctl.send("record-now")
    assert (tmp_path / ".control" / "record-now").exists()
    assert ctl.take() == "record-now" and ctl.take() is None
    ctl.send("record-now"); ctl.send("stop"); ctl.send("discard")
    assert ctl.take() == "discard" and ctl.take() is None      # остальные команды тоже сняты
    with pytest.raises(ValueError):
        ctl.send("rm")


def test_control_pause(tmp_path):
    ctl = Control(tmp_path)
    now = datetime(2026, 12, 4, 15, 0).astimezone()
    assert ctl.paused_until(now) is None
    ctl.pause(now + timedelta(hours=1))
    assert ctl.paused_until(now) == (now + timedelta(hours=1)).isoformat(timespec="seconds")
    assert ctl.paused_until(now + timedelta(minutes=61)) is None        # истекла и снята
    assert not (tmp_path / ".control" / "pause").exists()
    assert ctl.pause(None) == FOREVER and ctl.paused_until(now) == FOREVER
    ctl.resume()
    assert ctl.paused_until(now) is None
    (tmp_path / ".control" / "pause").write_text("завтра\n", encoding="utf-8")
    assert ctl.paused_until(now) is None
    eod = end_of_day(now)
    assert (eod.day, eod.hour, eod.minute) == (5, 0, 0)


# -- отчёт о состоянии ------------------------------------------------------------------------

def test_reporter_json_lines_and_state_file(tmp_path):
    out, err, t = io.StringIO(), io.StringIO(), {"v": 0.0}
    rep = Reporter(tmp_path, True, out=out, err=err, clock=lambda: t["v"])
    state = {"state": "idle", "session": None, "since": None, "progress": None, "message": "жду встречу"}
    rep.snapshot_fn = lambda: dict(state)
    rep.log("для людей")
    rep.status()
    rep.status()                                   # ничего не изменилось и пульс не подошёл
    t["v"] += HEARTBEAT_S + 0.1
    rep.status()                                   # пульс
    state.update(state="recording", session="2026-12-04_1100", since="2026-12-04T11:00:00+03:00")
    rep.event("recording_started", {"session": "2026-12-04_1100", "manual": False})
    rep.status()                                   # событие уже сообщило это состояние
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [(x["state"], x.get("event")) for x in lines] == [("idle", None), ("idle", None),
                                                               ("recording", "recording_started")]
    assert set(lines[0]) == {"state", "session", "since", "progress", "message", "ts"}
    assert lines[2]["data"] == {"session": "2026-12-04_1100", "manual": False}
    assert err.getvalue() == "для людей\n"
    saved = read_json(tmp_path / STATE_FILE)
    assert saved["state"] == "recording" and saved["pid"] == os.getpid() and "event" not in saved


def test_reporter_plain_mode_prints_no_json(tmp_path):
    out = io.StringIO()
    rep = Reporter(tmp_path, False, out=out, err=io.StringIO())
    rep.log("запись началась")
    rep.event("recording_started", {})
    rep.status(force=True)
    assert out.getvalue() == "запись началась\n"
    assert read_json(tmp_path / STATE_FILE)["state"] == "idle"


def test_jobrunner_reports_finished_once(tmp_path):
    r = JobRunner(cmd_for=lambda d: [sys.executable, "-c", "import sys; sys.exit(7)"], log=lambda s: None)
    r.start(tmp_path)
    assert r.current == tmp_path and r.started_at
    for _ in range(50):
        if not r.busy():
            break
        time.sleep(0.1)
    assert r.take_finished() == (tmp_path, 7) and r.take_finished() is None and r.current is None


# -- фрагменты речи -------------------------------------------------------------------------

def _clip_session(tmp_path):
    sd = tmp_path / "2026-12-04_1100"
    sd.mkdir()
    make_wav(sd / "system.wav", 60, 500)
    write_json_atomic(sd / f"{sd.name}.json", {
        "session": sd.name,
        "speakers": {"SELF": {"name": "Матвей", "status": "self"},
                     "SPEAKER_00": {"name": None, "status": "unknown", "speech_s": 40.0}},
        "utterances": [
            {"start": 2.0, "end": 4.0, "speaker": "SPEAKER_00", "text": "Короткая.", "track": "system"},
            {"start": 10.0, "end": 30.0, "speaker": "SPEAKER_00", "text": "Самая длинная реплика.", "track": "system"},
            {"start": 31.0, "end": 33.0, "speaker": "SELF", "text": "Моя.", "track": "mic"},
            {"start": 40.0, "end": 46.0, "speaker": "SPEAKER_00", "text": "Средняя.", "track": "system"},
            {"start": 50.0, "end": 51.0, "speaker": "SPEAKER_00", "text": "Ага.", "track": "system"},
        ],
    })
    return sd


def test_make_clips(tmp_path):
    sd = _clip_session(tmp_path)
    clips = make_clips(sd, "Спикер 1", n=3)
    assert [c["text"] for c in clips] == ["Короткая.", "Самая длинная реплика.", "Средняя."]   # по времени
    assert [Path(c["path"]).name for c in clips] == ["SPEAKER_00_1.mp3", "SPEAKER_00_2.mp3", "SPEAKER_00_3.mp3"]
    durs = [audio.duration_s(Path(c["path"])) for c in clips]
    assert 2.0 < durs[0] < 3.2 and 7.5 < durs[1] < 8.6 and 6.0 < durs[2] < 7.2    # не длиннее 8 c
    assert clips[1]["start"] == 9.8 and clips[1]["end"] == 17.8
    assert len(make_clips(sd, "SPEAKER_00", n=1)) == 1
    with pytest.raises(ClipError):
        make_clips(sd, "Спикер 9")


def test_clips_fall_back_to_mp3_when_raw_deleted(tmp_path):
    sd = _clip_session(tmp_path)
    audio.mix_to_mp3([sd / "system.wav"], sd / f"{sd.name}.mp3")
    (sd / "system.wav").unlink()
    assert len(make_clips(sd, "1", n=2)) == 2
    (sd / f"{sd.name}.mp3").unlink()
    with pytest.raises(ClipError):
        make_clips(sd, "1", n=2)


# -- настройки ----------------------------------------------------------------------------------

CONFIG = '''# Конфиг
[paths]
recordings = "../recordings"          # сюда рекордер пишет сессии
voices     = "../voices/voices.json"

[apps.calls]
owner_name = "Созвон"
bundle_id = "com.example.calls"

[watch]
auto_process      = true               # сразу транскрибировать
[asr]
glossary = ["Mango", "Melon",
            "8Wave"]

[speakers]
self_name           = "Матвей"        # дорожка микрофона = вы

[output]
delete_raw    = false                  # удалять сырые дорожки
'''


def test_config_set_keeps_comments_and_other_lines(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(CONFIG, encoding="utf-8")
    set_value(p, "output.delete_raw", True)
    set_value(p, "speakers.self_name", 'Нина "Н" #1')
    rec = tmp_path / "Записи встреч"
    set_value(p, "paths.recordings", str(rec))        # путь к папке — личное: уходит в config.local.toml
    set_value(p, "watch.auto_record", False)          # ключа в файле не было — добавляется в секцию
    text = p.read_text(encoding="utf-8")
    assert 'delete_raw    = true                  # удалять сырые дорожки' in text
    assert 'recordings = "../recordings"          # сюда рекордер пишет сессии' in text
    assert f'[paths]\nrecordings = "{rec}"\n' in (tmp_path / "config.local.toml").read_text(encoding="utf-8") and rec.is_dir()
    assert '[watch]\nauto_record = false\nauto_process      = true               # сразу транскрибировать' in text
    assert 'glossary = ["Mango", "Melon",\n            "8Wave"]' in text and text.startswith("# Конфиг\n")
    snap = snapshot(p)
    v = snap["values"]
    assert v["speakers.self_name"] == 'Нина "Н" #1' and v["output.delete_raw"] is True
    assert v["watch.auto_record"] is False and v["watch.auto_process"] is True
    assert v["apps"][0]["bundle_id"] == "com.example.calls" and "apps.calls.bundle_id" not in snap["editable"]
    assert "apps.calls.enabled" in snap["editable"] and v["apps"][0]["enabled"] is True
    assert v["recordings_dir"] == str(rec.resolve()) and v["paths.recordings"] == str(rec)


def test_config_set_rejects_readonly_and_bad_values(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(CONFIG, encoding="utf-8")
    with pytest.raises(ConfigEditError):
        set_value(p, "apps.calls.bundle_id", "evil")
    with pytest.raises(ConfigEditError):
        parse_value("apps.calls.title_regex", ".*")
    with pytest.raises(ConfigEditError):
        set_value(p, "apps.nosuch.enabled", False)          # такого приложения в настройках нет
    with pytest.raises(ConfigEditError):
        parse_value("output.delete_raw", "maybe")
    with pytest.raises(ConfigEditError):
        parse_value("speakers.self_name", "   ")
    assert parse_value("watch.auto_record", "false") is False and parse_value("output.delete_raw", "Да") is True
    assert p.read_text(encoding="utf-8") == CONFIG


# -- прочее ---------------------------------------------------------------------------------------

def test_sessions_newest_first(tmp_path):
    for name, state in (("2026-12-03_1530", "done"), ("2026-12-04_1100", "recorded"), ("_test", "done")):
        write_status(tmp_path / name, state, "x", unknown_speakers=2)
    (tmp_path / ".control").mkdir()
    (tmp_path / "2026-12-03_1530" / "2026-12-03_1530.txt").write_text("т", encoding="utf-8")
    res = sessions(tmp_path)
    assert [s["session"] for s in res] == ["2026-12-04_1100", "2026-12-03_1530"]
    assert res[0]["txt"] is None and res[1]["txt"].endswith("2026-12-03_1530.txt") and res[1]["unknown_speakers"] == 2
    assert len(sessions(tmp_path, limit=1)) == 1 and sessions(tmp_path / "нет") == []


def test_move_to_trash(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".Trash").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    sd = tmp_path / "rec" / "2026-12-04_1100"
    sd.mkdir(parents=True)
    (sd / "mic.wav").write_bytes(b"x")
    dst = move_to_trash(sd)
    assert dst.parent == home / ".Trash" and (dst / "mic.wav").exists() and not sd.exists()
    assert dst.name.startswith("2026-12-04_1100 (meetscribe ")

    (home / ".Trash").rename(home / "gone")               # Корзины нет — складываем рядом
    sd.mkdir()
    dst = move_to_trash(sd)
    assert dst.parent == tmp_path / "rec" / ".trash" and not sd.exists()


def test_cli_control_list_config(cfg, capsys):
    c = ["--config", str(cfg.root / "config.toml")]
    assert main(c + ["control", "pause", "--minutes", "30"]) == 0
    assert Control(cfg.recordings_dir).paused_until() is not None
    assert main(c + ["control", "resume"]) == 0
    assert Control(cfg.recordings_dir).paused_until() is None
    assert main(c + ["control", "discard"]) == 0 and Control(cfg.recordings_dir).take() == "discard"
    write_status(cfg.recordings_dir / "2026-12-04_1100", "done", "ok")
    capsys.readouterr()
    assert main(c + ["list", "--json", "--limit", "5"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["session"] == "2026-12-04_1100"
    assert main(c + ["config", "set", "speakers.self_name", "Нина"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["values"]["speakers.self_name"] == "Нина"
    assert out["saved_to"] == str(cfg.root / "config.local.toml")          # имя — личное, в личный файл
    assert main(c + ["config", "set", "watch.auto_process", "false"]) == 0
    assert json.loads(capsys.readouterr().out)["saved_to"] == str(cfg.root / "config.toml")
    assert main(c + ["config", "set", "apps.calls.bundle_id", "x"]) == 1
    assert main(c + ["config", "get"]) == 0


def test_watch_status_json_process(cfg):
    """Настоящий `meetscribe watch --status-json` отдельным процессом: поток JSON, пауза, второй экземпляр, SIGTERM."""
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8").replace('owner_name = "Созвон"', 'owner_name = "НетТакогоПриложения"')
                    .replace("[watch]\n", "[watch]\npoll_s = 0.2\n")
                    + '[recorder]\nbinary = "definitely-missing-recorder"\n', encoding="utf-8")
    cmd = [sys.executable, "-m", "meetscribe", "--config", str(conf), "watch", "--status-json"]
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        first = json.loads(p.stdout.readline())
        assert first["event"] == "started" and first["data"]["pid"] == p.pid and first["state"] in ("idle", "error")
        assert {"state", "session", "since", "progress", "message", "paused_until", "auto_record", "ts"} <= set(first)
        assert first["queue"] == [] and first["meeting"] is None       # очередь и «идёт встреча» — в каждой строке

        second = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=20)
        assert second.returncode == 3 and json.loads(second.stdout.splitlines()[-1])["data"]["code"] == "already_running"

        Control(cfg.recordings_dir).pause(None)
        deadline, seen = time.time() + 10, None
        while time.time() < deadline:
            seen = json.loads(p.stdout.readline())
            if seen["paused_until"] == FOREVER:
                break
        assert seen and seen["paused_until"] == FOREVER
        assert read_json(cfg.recordings_dir / STATE_FILE)["pid"] == p.pid
    finally:
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=20)
    assert p.returncode == 0
    for line in out.splitlines():
        json.loads(line)                              # в stdout только JSON
    assert "meetscribe watch: записи в" in err      # журнал для людей — в stderr


# -- восстановление после аварийной остановки движка ------------------------------------------

def test_recover_requeues_interrupted_sessions(tmp_path):
    from meetscribe.daemon import _is_recorder, recover
    from meetscribe.status import pending_sessions

    def mk(name, state, **extra):
        d = tmp_path / name
        d.mkdir()
        (d / "mic.wav").write_bytes(b"x")
        old = time.time() - 100
        os.utime(d / "mic.wav", (old, old))
        if state:
            write_status(d, state, "…", **extra)
        return d

    orphan = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])   # «осиротевший рекордер»
    try:
        mk("A", "running", progress=0.35)                 # обработку убили вместе с движком
        mk("B", "recording", recorder_pid=orphan.pid)     # движок убили во время записи
        mk("C", "recording", recorder_pid=os.getpid())    # pid достался чужому процессу — не трогаем
        mk("D", "done")
        mk("E", "error")
        mk("_test", "running")
        log = []
        fixed = recover(tmp_path, log.append, lambda pid: pid == orphan.pid and orphan.poll() is None)
        assert fixed == ["A", "B", "C"]
        assert orphan.wait(timeout=5) == -signal.SIGINT   # остановлен так же, как при обычном стопе
        assert [read_status(tmp_path / n)["state"] for n in "ABCDE"] == ["recorded"] * 3 + ["done", "error"]
        assert read_status(tmp_path / "_test")["state"] == "running"
        assert [p.name for p in pending_sessions(tmp_path, auto=True)] == ["A", "B", "C"]
        assert all((tmp_path / n / "mic.wav").exists() for n in "ABC")       # записи на месте
        assert any("остался без движка" in x for x in log)
    finally:
        if orphan.poll() is None:
            orphan.kill()
    assert _is_recorder(os.getpid(), "no-such-recorder") is False
    assert _is_recorder(os.getpid(), sys.executable) in (True, False)      # имя интерпретатора зависит от окружения
    assert _is_recorder(2 ** 22 + 12345, "no-such-recorder") is False


def test_recording_status_keeps_recorder_pid(cfg):
    e = Env(cfg)
    e.rec.proc = type("P", (), {"pid": 4242})()
    e.wins = [win()]
    e.tick(2)
    assert read_status(cfg.recordings_dir / "2026-12-04 11.00")["recorder_pid"] == 4242


def test_unwritable_recordings_dir_is_rejected_and_reported(tmp_path, capsys):
    """Папку, в которую нельзя писать, настройки не принимают; а если она всё же вписана руками,
    движок не падает с трассировкой, а сообщает, что делать."""
    p = tmp_path / "config.toml"
    p.write_text(CONFIG, encoding="utf-8")
    (tmp_path / "file.txt").write_text("не папка", encoding="utf-8")
    bad = tmp_path / "file.txt" / "recordings"
    with pytest.raises(ConfigEditError, match="нельзя писать"):
        set_value(p, "paths.recordings", str(bad))
    assert p.read_text(encoding="utf-8") == CONFIG and not (tmp_path / "config.local.toml").exists()
    assert main(["--config", str(p), "config", "set", "paths.recordings", str(bad)]) != 0
    capsys.readouterr()

    (tmp_path / "config.local.toml").write_text(f'[paths]\nrecordings = "{bad}"\n', encoding="utf-8")
    from meetscribe.config import load_config

    assert run(load_config(p), status_json=True) == 1
    out = capsys.readouterr()
    last = json.loads(out.out.strip().splitlines()[-1])
    assert last["event"] == "fatal" and last["data"] == {"code": "recordings_dir"} and last["state"] == "error"
    assert "нельзя писать" in last["message"] and "Traceback" not in out.err


def test_control_command_can_target_a_session(tmp_path):
    ctl = Control(tmp_path)
    ctl.send("discard", "2026-12-04_1100")
    assert ctl.take() == "discard" and ctl.target == "2026-12-04_1100"
    ctl.send("stop")
    assert ctl.take() == "stop" and ctl.target is None
    assert ctl.take() is None and ctl.target is None


def test_cli_control_passes_session(cfg):
    c = ["--config", str(cfg.root / "config.toml")]
    assert main(c + ["control", "discard", "--session", "2026-12-04_1100"]) == 0
    ctl = Control(cfg.recordings_dir)
    assert ctl.take() == "discard" and ctl.target == "2026-12-04_1100"

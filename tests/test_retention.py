"""Срок хранения сырых дорожек: удаляем только то, что уже превратилось в mp3 и стенограмму."""
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta

import pytest

from meetscribe import retention
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.config_edit import ConfigEditError, parse_value, set_value
from meetscribe.levels import track_sizes
from meetscribe.status import write_status
from meetscribe.util import write_json_atomic

NOW = datetime(2026, 12, 20, 12, 0).astimezone()


def session(rec, name, days_ago, state="done", mp3=True, raw=("mic.wav", "system.wav"), processed=True):
    sd = rec / name
    sd.mkdir(parents=True)
    for f in raw:
        (sd / f).write_bytes(b"R" * 5000)
    if mp3:
        (sd / f"{name}.mp3").write_bytes(b"M" * 4096)
    meeting = {"version": 1, "session": name, "utterances": []}
    if processed:
        meeting["processed_at"] = (NOW - timedelta(days=days_ago)).isoformat(timespec="seconds")
    write_json_atomic(sd / f"{name}.json", meeting)
    (sd / f"{name}.txt").write_text("стенограмма", encoding="utf-8")
    write_status(sd, state, "готово")
    return sd


def test_only_processed_sessions_past_the_term_lose_raw_tracks(tmp_path):
    rec = tmp_path / "rec"
    old = session(rec, "2026-12-01_1000", 8)
    session(rec, "2026-12-14_1000", 6)                                   # срок не вышел
    session(rec, "2026-12-02_1000", 9, state="error")                    # обработка не удалась — звук единственный
    session(rec, "2026-12-03_1000", 9, state="recorded")                 # ещё не обработана
    session(rec, "2026-12-04_1000", 9, mp3=False)                        # нет mp3 — без дорожек звука не останется
    session(rec, "2026-12-05_1000", 9, processed=False)                  # неизвестно, когда обработана
    kept = session(rec, "2026-12-06_1000", 9)
    (kept / ".keep").write_text("", encoding="utf-8")                    # владелец просил оставить
    session(rec, "2026-12-07_1000", 9, raw=())                           # дорожек уже нет
    session(rec, "2026-12-08_1000", 9)
    (rec / ".control").mkdir()

    found = retention.candidates(rec, 7, NOW, exclude={"2026-12-08_1000"})
    assert [(i["session"], [f.name for f in i["files"]], i["bytes"], i["age_days"]) for i in found] == \
           [("2026-12-01_1000", ["mic.wav", "system.wav"], 10000, 8.0)]
    assert retention.candidates(rec, 0, NOW) == [] and retention.candidates(tmp_path / "нет", 7, NOW) == []
    before = sorted(str(p.relative_to(rec)) for p in rec.rglob("*") if p.is_file())

    log = []
    done = retention.sweep(rec, 7, NOW, exclude={"2026-12-08_1000"}, log=log.append)
    assert [i["session"] for i in done] == ["2026-12-01_1000"]
    after = sorted(str(p.relative_to(rec)) for p in rec.rglob("*") if p.is_file())
    assert set(before) - set(after) == {"2026-12-01_1000/mic.wav", "2026-12-01_1000/system.wav"}     # и больше ничего
    assert sorted(p.name for p in old.iterdir()) == ["2026-12-01_1000.json", "2026-12-01_1000.mp3", "2026-12-01_1000.txt", "status.json"]
    assert len(log) == 1 and "удалены mic.wav, system.wav" in log[0] and "mp3 и стенограмма на месте" in log[0]
    assert retention.sweep(rec, 7, NOW, exclude={"2026-12-08_1000"}, log=log.append) == []            # второй раз — нечего


def test_cleanup_command_only_shows_until_asked_to_delete(tmp_path, capsys):
    cfgp = tmp_path / "config.toml"
    cfgp.write_text('[paths]\nrecordings = "rec"\n[output]\nraw_keep_days = 7\n', encoding="utf-8")
    rec = tmp_path / "rec"
    long_ago = datetime.now().astimezone() - NOW                         # сдвиг: «30 дней назад» от настоящего сейчас
    sd = session(rec, "2026-11-01_1000", 30 - long_ago.days)
    c = ["--config", str(cfgp)]
    assert main(c + ["cleanup"]) == 0
    out = capsys.readouterr().out
    assert "2026-11-01_1000" in out and "пора удалить (старше 7 дн.): 1 сессий" in out and (sd / "mic.wav").exists()
    assert main(c + ["cleanup", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sessions"][0]["files"] == ["mic.wav", "system.wav"]
    assert (sd / "mic.wav").exists()
    assert main(c + ["cleanup", "--days", "4000"]) == 0 and "0 сессий" in capsys.readouterr().out
    assert main(c + ["cleanup", "--delete"]) == 0
    assert "удалено: 1 сессий" in capsys.readouterr().out
    assert not (sd / "mic.wav").exists() and not (sd / "system.wav").exists() and (sd / "2026-11-01_1000.mp3").exists()
    cfgp.write_text('[paths]\nrecordings = "rec"\n', encoding="utf-8")    # по умолчанию срок не задан
    assert main(c + ["cleanup", "--delete"]) == 0 and "не удаляются" in capsys.readouterr().out


def test_keep_days_setting_is_a_checked_integer(tmp_path, capsys):
    p = tmp_path / "config.toml"
    p.write_text('[output]\ndelete_raw = false   # сразу после обработки\n', encoding="utf-8")
    assert load_config(p).output.raw_keep_days == 0 and load_config(p).watch.hang_after_s == 15.0    # умолчания
    set_value(p, "output.raw_keep_days", 7)
    assert "raw_keep_days = 7\n" in p.read_text(encoding="utf-8") and load_config(p).output.raw_keep_days == 7
    assert parse_value("output.raw_keep_days", " 30 ") == 30
    for bad in ("неделя", "7.5", "-1", "99999"):
        with pytest.raises(ConfigEditError):
            parse_value("output.raw_keep_days", bad)
    for bad in (True, 7.0, "7", None):
        with pytest.raises(ConfigEditError):
            set_value(p, "output.raw_keep_days", bad)
    assert main(["--config", str(p), "config", "set", "output.raw_keep_days", "0"]) == 0
    assert json.loads(capsys.readouterr().out)["values"]["output.raw_keep_days"] == 0
    assert "delete_raw = false   # сразу после обработки" in p.read_text(encoding="utf-8")


def test_track_sizes_reads_growing_files(tmp_path):
    assert track_sizes(tmp_path) == {"mic": None, "system": None}
    (tmp_path / "mic.wav").write_bytes(b"x" * 10)
    assert track_sizes(tmp_path) == {"mic": 10, "system": None}


def test_engine_sweeps_expired_raw_tracks_on_start(cfg):
    """Настоящий `meetscribe watch`: просроченные дорожки удаляются сами, свежие и необработанные — нет."""
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8").replace('owner_name = "Созвон"', 'owner_name = "НетТакогоПриложения"')
                    .replace("[watch]\n", "[watch]\npoll_s = 0.2\nauto_process = false\n")
                    + '[recorder]\nbinary = "definitely-missing-audiorec"\n[output]\nraw_keep_days = 7\n', encoding="utf-8")
    rec = cfg.recordings_dir
    shift = (datetime.now().astimezone() - NOW).days          # session() считает дни от NOW, движок — от настоящего сейчас
    old = session(rec, "2026-11-01_1000", 8 - shift)
    fresh = session(rec, "2026-11-02_1000", 6 - shift)
    failed = session(rec, "2026-11-03_1000", 30 - shift, state="error")
    p = subprocess.Popen([sys.executable, "-m", "meetscribe", "--config", str(conf), "watch", "--status-json"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    try:
        deadline = time.time() + 15
        while time.time() < deadline and (old / "mic.wav").exists():
            time.sleep(0.1)
    finally:
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=20)
    assert p.returncode == 0
    assert not (old / "mic.wav").exists() and not (old / "system.wav").exists()
    assert (old / "2026-11-01_1000.mp3").exists() and (old / "2026-11-01_1000.json").exists() and (old / "2026-11-01_1000.txt").exists()
    assert (fresh / "mic.wav").exists() and (fresh / "system.wav").exists()
    assert (failed / "mic.wav").exists() and (failed / "system.wav").exists()
    assert "удаляются через 7 дн. после готовой стенограммы" in err
    assert "2026-11-01_1000: срок хранения сырых дорожек вышел" in err and "2026-11-02_1000: срок" not in err
    for line in out.splitlines():
        json.loads(line)                                      # в stdout по-прежнему только JSON

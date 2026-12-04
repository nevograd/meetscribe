import os
import sys
import time

from meetscribe.jobs import JobRunner
from meetscribe.recorder import build_command
from meetscribe.status import MARKER, pending_sessions, read_status, request_transcription, write_status


def mk(rec, name, tracks=("mic.wav", "system.wav"), age=100):
    d = rec / name
    d.mkdir(parents=True)
    for t in tracks:
        p = d / t
        p.write_bytes(b"x")
        old = time.time() - age
        os.utime(p, (old, old))
    return d


def test_build_command(cfg):
    cmd = build_command(cfg, cfg.recordings_dir, "S1", cfg.apps[0].bundle_id)
    assert cmd[:2] == ["audiorec", "record"]
    assert cmd[cmd.index("--include-app") + 1] == "ru.example.calls"
    assert cmd[cmd.index("--sample-rate") + 1] == "16000"
    assert cmd[cmd.index("--session-name") + 1] == "S1"


def test_pending_rules(tmp_path):
    rec = tmp_path
    a = mk(rec, "A")                                   # дорожки есть, статуса нет -> в очередь
    b = mk(rec, "B"); write_status(b, "done")           # уже готово
    c = mk(rec, "C"); write_status(c, "error", "x")     # ошибка -> только по заявке
    d = mk(rec, "D"); write_status(d, "error", "x"); request_transcription(d)   # заявка -> повтор
    e = mk(rec, "E", age=1)                             # ещё пишется
    f = mk(rec, "F"); write_status(f, "recording")
    mk(rec, "_test")
    g = mk(rec, "G"); write_status(g, "discarded")
    h = mk(rec, "H"); (h / "H.txt").write_text("готово")  # стенограмма есть
    names = [p.name for p in pending_sessions(rec, auto=True)]
    assert names == ["A", "D"]
    assert [p.name for p in pending_sessions(rec, auto=False)] == ["D"]
    assert [p.name for p in pending_sessions(rec, auto=True, exclude={"A"})] == ["D"]


def test_request_creates_marker(tmp_path):
    d = mk(tmp_path, "A")
    request_transcription(d)
    assert (d / MARKER).exists() and read_status(d)["state"] == "queued"


def test_jobrunner(tmp_path):
    out = []
    r = JobRunner(cmd_for=lambda d: [sys.executable, "-c", "pass"], log=out.append)
    assert not r.busy()
    r.start(tmp_path)
    for _ in range(50):
        if not r.busy():
            break
        time.sleep(0.1)
    assert not r.busy() and any("завершилась" in x for x in out)

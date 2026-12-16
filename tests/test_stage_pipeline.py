"""Конвейер и итоги на сохранённых шагах: готовое не пересчитывается, тяжёлый шаг — отдельным процессом,
отложенная работа возвращается в очередь; команды stage и queue."""
import json
import os
import sys
import time

import pytest

from meetscribe import minutes, stages
from meetscribe.cli import main
from meetscribe.pipeline import Pipeline
from meetscribe.status import MARKER, SUMMARY_MARKER, read_status, summary_info, write_status
from meetscribe.util import now_iso, read_json, write_json_atomic

from conftest import make_wav
from test_minutes import FakeBackend, session
from test_pipeline_e2e import FakeAsr, FakeDiar, setup
from test_queue import old_tracks


class CountingDiar(FakeDiar):
    def __init__(self):
        self.calls = 0

    def diarize(self, wav):
        self.calls += 1
        return super().diarize(wav)


def test_ready_stages_are_reused_on_reprocessing(cfg):
    sd = setup(cfg)
    asr, diar, logs = FakeAsr(), CountingDiar(), []
    first = Pipeline(cfg, asr=asr, diarizer=diar, log=logs.append).process(sd)
    assert asr.calls == ["mic16.wav", "system16.wav"] and diar.calls == 1
    store = stages.Store(sd)
    assert {p.name for p in store.dir.iterdir()} >= {"asr_mic.json", "asr_system.json", "diar_system.json", "log.jsonl"}
    assert [r["stage"] for r in store.records()] == ["распознавание mic", "распознавание system", "диаризация"]
    assert any("распознавание mic:" in m for m in logs)

    asr.calls.clear()
    again = Pipeline(cfg, asr=asr, diarizer=diar, log=logs.append).process(sd, force=True)
    assert asr.calls == [] and diar.calls == 1                          # всё взято из папки встречи
    assert [u["text"] for u in again["utterances"]] == [u["text"] for u in first["utterances"]]
    assert again["speakers"].keys() == first["speakers"].keys() and again["asr"] == first["asr"]
    assert [r.get("cached") for r in store.records()[-3:]] == [True, True, True]

    make_wav(sd / "mic.wav", 10, 350)                                   # дорожка микрофона другая — её шаг заново
    Pipeline(cfg, asr=asr, diarizer=diar, log=logs.append).process(sd, force=True)
    assert asr.calls == ["mic16.wav"] and diar.calls == 1

    asr.calls.clear()
    Pipeline(cfg, asr=asr, diarizer=diar, log=logs.append).process(sd, fresh=True)     # --fresh: без готовых шагов
    assert asr.calls == ["mic16.wav", "system16.wav"] and diar.calls == 2


def test_failed_run_keeps_finished_stages(cfg):
    sd = setup(cfg)

    class BrokenDiar:
        def diarize(self, wav):
            raise RuntimeError("не хватило памяти")

    asr = FakeAsr()
    with pytest.raises(RuntimeError):
        Pipeline(cfg, asr=asr, diarizer=BrokenDiar(), log=lambda s: None).process(sd)
    assert read_status(sd)["state"] == "error" and asr.calls == ["mic16.wav", "system16.wav"]
    asr.calls.clear()
    Pipeline(cfg, asr=asr, diarizer=FakeDiar(), log=lambda s: None).process(sd, force=True)
    assert asr.calls == [] and read_status(sd)["state"] == "done"      # распознавание не повторялось


def test_heavy_stage_runs_as_a_separate_process(cfg, monkeypatch):
    """Настоящая модель считается дочерним процессом `meetscribe stage`; здесь он подменён вызовом в этом же процессе."""
    sd = setup(cfg)
    asr, ran = FakeAsr(), []

    def child(cmd):
        ran.append(cmd)
        i = cmd.index("stage")
        kind, session_dir = cmd[i + 1], cmd[i + 2]
        opts = dict(zip(cmd[i + 3::2], cmd[i + 4::2]))
        Pipeline(cfg, asr=asr, diarizer=FakeDiar(), log=lambda s: None).run_stage(
            kind, session_dir, opts["--wav"], opts["--name"], opts["--key"])
        return 0

    monkeypatch.setattr(stages, "run_child", child)
    pipe = Pipeline(cfg, log=lambda s: None)
    pipe._ensure_model = lambda *a, **k: None                           # модель «скачана»
    meeting = pipe.process(sd)
    assert [c[c.index("stage") + 1] for c in ran] == ["asr", "asr", "diar"]
    assert pipe._asr is None and pipe._diarizer is None                 # в самом процессе обработки моделей не было
    assert meeting["asr"] == {"backend": "fake", "model": cfg.asr.model}
    assert len(meeting["utterances"]) == 4 and read_status(sd)["state"] == "done"
    recs = stages.Store(sd).records()
    assert all(r["isolated"] for r in recs) and all(r["peak_gb"] for r in recs)

    monkeypatch.setattr(stages, "run_child", lambda cmd: 137)           # шаг убит (не хватило памяти)
    with pytest.raises(RuntimeError, match="код 137"):
        Pipeline(cfg, log=lambda s: None).process(sd, fresh=True)
    assert read_status(sd)["state"] == "error"


def test_stage_command_line(cfg, monkeypatch, tmp_path):
    cmd = stages.child_cmd("asr", tmp_path, tmp_path / "mic16.wav", "asr_mic", "k1")
    assert cmd[:4] == [sys.executable, "-m", "meetscribe", "stage"] and cmd[4:6] == ["asr", str(tmp_path)]
    seen = {}
    monkeypatch.setattr(Pipeline, "run_stage", lambda self, *a: seen.update(args=a))
    assert main(["--config", str(cfg.root / "config.toml")] + cmd[3:]) == 0
    assert seen["args"] == ("asr", tmp_path, tmp_path / "mic16.wav", "asr_mic", "k1")
    assert stages.run_child([sys.executable, "-c", "import sys; sys.exit(3)"]) == 3


def test_process_deferred_by_meeting_returns_to_queue(cfg, monkeypatch):
    sd = setup(cfg)

    def deferred(self, *a, **k):
        raise stages.Deferred("идёт встреча")

    monkeypatch.setattr(Pipeline, "_process", deferred)
    assert main(["--config", str(cfg.root / "config.toml"), "process", sd.name]) == stages.EXIT_DEFERRED
    st = read_status(sd)
    assert st["state"] == "queued" and st["message"].startswith("отложено: идёт встреча") and (sd / MARKER).exists()


def test_summary_interrupted_midway_continues_from_ready_answers(cfg, monkeypatch):
    sd = session(cfg)
    monkeypatch.setattr(minutes, "CHUNK_CHARS", 170)
    be = FakeBackend(whole=False, max_chars=100)
    n = len(minutes.chunks(minutes.transcript_lines(read_json(sd / f"{sd.name}.json")), 170))
    assert n == 3

    def stop_on_second():
        if len(be.calls) == 2:
            raise stages.Deferred("идёт встреча")

    be.during = stop_on_second
    minutes.request(sd)
    res = minutes.run(sd, cfg, be, log=lambda m: None)
    assert res["state"] == "deferred" and (sd / SUMMARY_MARKER).exists()             # заявка осталась
    assert summary_info(sd)["state"] == "queued" and not minutes.summary_path(sd).exists()
    assert len(list(stages.Store(sd).dir.glob("llm_summary_*"))) == 1                # первый ответ сохранён

    be.during = None
    be.calls.clear()
    res = minutes.run(sd, cfg, be, log=lambda m: None)
    assert res["state"] == "done" and len(be.calls) == n                             # первая часть не запрашивалась заново
    assert not (sd / SUMMARY_MARKER).exists() and not list(stages.Store(sd).dir.glob("llm_summary_*"))

    be.calls.clear()
    assert minutes.run(sd, cfg, be, force=True, log=lambda m: None)["state"] == "done"
    assert len(be.calls) == n + 1                                                    # «ещё раз» — всё заново, без готового


def test_summary_command_reports_deferral(cfg, monkeypatch):
    sd = session(cfg)
    monkeypatch.setattr(minutes, "run", lambda *a, **k: {"state": "deferred", "message": "идёт встреча"})
    assert main(["--config", str(cfg.root / "config.toml"), "summary", sd.name]) == stages.EXIT_DEFERRED


def test_local_model_waits_for_memory_before_summary(cfg, monkeypatch):
    sd = session(cfg)
    waited = []
    monkeypatch.setattr(stages.Gate, "wait", lambda self, title, need, can_wait_meeting=True:
                        waited.append((title, need)) or {"waited_s": 30.0, "forced": False, "free_before_gb": 9.0})
    be = FakeBackend()
    be.name = "local"
    res = minutes.run(sd, cfg, be, log=lambda m: None)
    assert res["state"] == "done" and waited == [("языковая модель (итоги)", stages.need_gb("llm"))]
    rec = stages.Store(sd).records()[-1]
    assert rec["stage"] == "языковая модель (итоги)" and rec["waited_s"] == 30.0 and res["peak_gb"] == rec["peak_gb"]
    waited.clear()
    assert minutes.run(sd, cfg, FakeBackend(), force=True, log=lambda m: None)["state"] == "done" and not waited


def test_smaller_model_writes_the_summary_when_memory_is_short(cfg, monkeypatch, tmp_path):
    from dataclasses import replace

    sd = session(cfg)
    small = tmp_path / "small-model"
    small.mkdir()
    waited, logged = [], []
    monkeypatch.setattr(stages.Gate, "wait", lambda self, title, need, can_wait_meeting=True:
                        waited.append(need) or {"waited_s": 0.0, "forced": False, "free_before_gb": 5.5})

    class Local(FakeBackend):
        name = "local"
        used = None

        def use(self, path, model_id):
            self.used, self.model_id = path, model_id

    with_small = replace(cfg, summary=replace(cfg.summary, local_fallback_model=str(small)))
    monkeypatch.setenv("MEETSCRIBE_FREE_GB", "5.5")           # основной модели мало, запасной хватает
    be = Local()
    res = minutes.run(sd, with_small, be, log=logged.append)
    assert res["state"] == "done" and be.used == str(small) and res["model"] == str(small)
    assert waited == [stages.need_gb("llm_small")] and any("итоги пишет запасная модель" in m for m in logged)
    assert str(small) in (sd / f"{sd.name}_итоги.md").read_text(encoding="utf-8")     # в подписи — чем написано на деле

    for free, model, note in (("64", "", None),                # памяти хватает — основная
                              ("3", "", None),                 # не хватает и на запасную — основная ждёт памяти
                              ("5.5", "нет/такой-модели", "не скачана")):
        waited.clear(), logged.clear()
        monkeypatch.setenv("MEETSCRIBE_FREE_GB", free)
        be = Local()
        conf = replace(cfg, summary=replace(cfg.summary, local_fallback_model=model or str(small)))
        assert minutes.run(sd, conf, be, force=True, log=logged.append)["state"] == "done"
        assert be.used is None and waited == [stages.need_gb("llm")]
        assert note is None or any(note in m for m in logged)
    waited.clear()
    monkeypatch.setenv("MEETSCRIBE_FREE_GB", "5.5")
    be = Local()
    assert minutes.run(sd, cfg, be, force=True, log=logged.append)["state"] == "done" and be.used is None   # запасная не задана


def test_long_notes_are_condensed_to_fit_model_context():
    class Small(FakeBackend):
        context_chars = 500

        def generate(self, system, user, max_tokens=0):
            self.calls.append((system, user))
            return "Темы:\n- сводка"

    be = Small()
    notes = [f"Часть {i} из 6 (с 0{i}:00):\n" + "Темы:\n- " + "слово " * 30 for i in range(1, 7)]
    out = minutes.fit_notes(be, "Встреча.", notes)
    assert 1 < len(out) < 6 and sum(len(n) for n in out) <= 500
    assert all(s is minutes.REDUCE_SYSTEM for s, _ in be.calls) and out[0].startswith("Часть 1 из 6 (с 01:00) и дальше:")
    assert all(len(u) <= 500 + len("Встреча.") + 20 for _, u in be.calls)            # и сами запросы — в пределе
    be.calls.clear()
    assert minutes.fit_notes(FakeBackend(), "Встреча.", notes) == notes              # способ без предела — как было
    short = notes[:1]
    assert minutes.fit_notes(be, "Встреча.", short) == short and not be.calls


def test_queue_command(cfg, capsys):
    rec = cfg.recordings_dir
    a = rec / "2026-12-03_1000"
    a.mkdir(parents=True)
    old_tracks(a)
    conf = ["--config", str(cfg.root / "config.toml")]
    assert main(conf + ["queue", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["engine"] is False and rep["meeting"] is None and rep["free_gb"] == 64.0
    assert rep["queue"] == [{"session": a.name, "job": "transcript", "state": "waiting", "message": "", "reason": None}]

    # движок работает: очередь — та, что он записал в своё состояние
    write_json_atomic(rec / stages.DAEMON_STATE, {
        "pid": os.getpid(), "state": "idle", "updated_at": now_iso(), "meeting": "идёт встреча",
        "queue": [{"session": a.name, "job": "transcript", "state": "deferred", "message": "", "reason": "идёт встреча"}]})
    assert main(conf + ["queue"]) == 0
    out = capsys.readouterr().out
    assert "движок работает; идёт встреча — тяжёлая обработка ждёт" in out
    assert f"{a.name} — стенограмма: отложена (идёт встреча)" in out
    (rec / stages.DAEMON_STATE).unlink()
    write_status(a, "running", "диаризация system")       # обработку запустили командой, без движка
    assert main(conf + ["queue"]) == 0
    out = capsys.readouterr().out
    assert "движок не запущен" in out and f"{a.name} — стенограмма: идёт (диаризация system)" in out
    write_status(a, "done", "1 реплика")
    assert main(conf + ["queue"]) == 0 and "очередь пуста" in capsys.readouterr().out

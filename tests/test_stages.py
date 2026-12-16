"""Шаги обработки: память, сохранённые результаты, ожидание перед тяжёлым шагом, ответы языковой модели."""
import os
import time
from datetime import datetime, timedelta

import pytest

from meetscribe import resources, stages
from meetscribe.config import load_config
from meetscribe.util import now_iso, read_json, write_json_atomic

from test_minutes import FakeBackend


def test_memory_numbers(monkeypatch):
    assert resources.free_bytes() == 64 * resources.GB                 # подставлено для всех тестов
    monkeypatch.setenv("MEETSCRIBE_FREE_GB", "1.5")
    assert resources.free_bytes() == int(1.5 * resources.GB)
    monkeypatch.delenv("MEETSCRIBE_FREE_GB")
    free, total = resources.free_bytes(), resources.total_bytes()
    assert total > 0 and (free is None or 0 <= free <= total)
    peak = resources.peak_bytes()
    assert peak and peak > 10 * 1024 * 1024                            # интерпретатор с тестами — десятки мегабайт
    now = resources.footprint_bytes()
    assert now is None or now <= peak
    assert resources.gb(3 * resources.GB) == 3.0 and resources.gb(None) is None
    assert resources.fmt_gb(int(3.44 * resources.GB)) == "3,4 ГБ" and resources.fmt_gb(None) == "?"
    resources.release()                                                # без загруженных моделей — просто не падает


def test_store_keeps_result_by_input_key(tmp_path):
    store = stages.Store(tmp_path)
    key = stages.digest("asr", 1, "abc", ["Mango"])
    assert key == stages.digest("asr", 1, "abc", ["Mango"]) != stages.digest("asr", 1, "abc", ["Melon"])
    assert store.load("asr_mic", key) is None
    store.save("asr_mic", key, {"words": [[0.0, 0.5, "да", 0.9]]}, seconds=3.0, peak_gb=1.2)
    assert store.load("asr_mic", key) == {"words": [[0.0, 0.5, "да", 0.9]]}
    assert store.load("asr_mic", "другой вход") is None                # звук или настройки другие — считать заново
    assert read_json(store.path("asr_mic"))["peak_gb"] == 1.2
    store.drop("asr_mic")
    assert store.load("asr_mic", key) is None


def test_file_hash_is_remembered_until_file_changes(tmp_path, monkeypatch):
    f = tmp_path / "mic.wav"
    f.write_bytes(b"a" * 1000)
    store = stages.Store(tmp_path)
    first = store.file_hash(f)
    opened = []
    real_open = open
    monkeypatch.setattr("builtins.open", lambda p, *a, **k: (opened.append(str(p)), real_open(p, *a, **k))[1])
    assert store.file_hash(f) == first and not any(x.endswith("mic.wav") for x in opened)   # файл не перечитан
    monkeypatch.undo()
    f.write_bytes(b"b" * 1000)
    os.utime(f, (time.time() + 5, time.time() + 5))
    assert store.file_hash(f) != first


def test_stage_log_and_description(tmp_path):
    store = stages.Store(tmp_path)
    rec = store.log("диаризация", seconds=832.4, peak_gb=2.71, free_before_gb=6.5, free_after_gb=6.4, waited_s=0)
    assert stages.describe(rec) == "диаризация: 832 с, пик 2,7 ГБ; свободно до 6,5 ГБ, после 6,4 ГБ"
    waited = store.log("языковая модель (итоги)", seconds=60, peak_gb=6.0, free_before_gb=3.0, free_after_gb=3.0,
                       waited_s=1800, forced=True)
    assert stages.describe(waited).endswith("ждал 1800 с (памяти так и не хватило)")
    assert stages.describe(store.log("распознавание mic", cached=True)) == "распознавание mic: готовый результат прошлого запуска"
    assert [r["stage"] for r in store.records()] == ["диаризация", "языковая модель (итоги)", "распознавание mic"]
    assert stages.need_gb("asr:gigaam") < stages.need_gb("llm") and stages.need_gb("asr:что-то новое") > 0


class World:
    """Подставные часы, память и встреча для Gate."""

    def __init__(self, free_gb, meeting=None):
        self.t, self.free_gb, self.meeting_now = 0.0, list(free_gb), list(meeting or [])
        self.logs, self.statuses = [], []

    def free(self):
        return int((self.free_gb.pop(0) if len(self.free_gb) > 1 else self.free_gb[0]) * resources.GB)

    def meeting(self):
        return self.meeting_now.pop(0) if len(self.meeting_now) > 1 else (self.meeting_now[0] if self.meeting_now else None)

    def sleep(self, s):
        self.t += s

    def gate(self, cfg):
        return stages.Gate(cfg.queue, status=self.statuses.append, log=self.logs.append, free=self.free,
                           sleep=self.sleep, clock=lambda: self.t, meeting=self.meeting)


def test_gate_starts_at_once_when_memory_is_enough(cfg):
    w = World([8.0])
    info = w.gate(cfg).wait("диаризация", 3.0)
    assert info == {"waited_s": 0.0, "forced": False, "free_before_gb": 8.0} and not w.logs and not w.statuses


def test_gate_waits_for_memory_and_says_why(cfg):
    w = World([2.0, 2.0, 2.5, 6.0])                       # нужно 3 ГБ шагу и 0,5 ГБ запаса
    info = w.gate(cfg).wait("диаризация", 3.0)
    assert info["waited_s"] == 45.0 and not info["forced"]
    assert len(w.logs) == 3 and "мало свободной памяти: нужно 3,5 ГБ" in w.logs[0] and "свободно 2,0 ГБ" in w.logs[0]
    assert "свободно 2,5 ГБ" in w.logs[1] and w.logs[2] == "диаризация: начинаю (ждал 45 с)"
    assert len(w.statuses) == 3 and all(s.startswith("отложено: мало свободной памяти") for s in w.statuses)
    back = []
    g = World([2.0, 6.0]).gate(cfg)
    g.resumed = lambda: back.append("распознаю mic")      # после ожидания в статус возвращается настоящий шаг
    g.wait("распознавание mic", 3.0)
    assert back == ["распознаю mic"]


def test_gate_gives_up_waiting_for_memory_after_limit(cfg):
    cfg.queue.max_wait_min = 1.0
    w = World([2.0])
    info = w.gate(cfg).wait("диаризация", 3.0)
    assert info["forced"] and info["waited_s"] == 60.0 and "запускаю как есть" in w.logs[-1]
    cfg.queue.max_wait_min = 0                            # 0 — ждать сколько угодно
    w = World([2.0] * 500 + [9.0])
    assert not w.gate(cfg).wait("диаризация", 3.0)["forced"]


def test_gate_waits_for_meeting_to_end_however_long(cfg):
    cfg.queue.max_wait_min = 1.0
    w = World([9.0], ["идёт запись встречи"] * 20 + [None])
    info = w.gate(cfg).wait("распознавание mic", 2.0)
    assert info["waited_s"] == 300.0 and not info["forced"]          # встречу ждём дольше предела для памяти
    assert w.logs == ["распознавание mic: отложено — идёт запись встречи", "распознавание mic: начинаю (ждал 300 с)"]
    assert w.statuses[0] == "отложено: идёт запись встречи"


def test_gate_defers_when_model_is_already_loaded(cfg):
    w = World([9.0], ["идёт встреча"])
    with pytest.raises(stages.Deferred, match="идёт встреча"):
        w.gate(cfg).wait("языковая модель", 7.0, can_wait_meeting=False)
    with pytest.raises(stages.Deferred):
        w.gate(cfg).check_meeting()
    World([9.0]).gate(cfg).check_meeting()                           # встречи нет — ничего
    assert not issubclass(stages.Deferred, Exception)                # «оставить текст как есть» её не ловит


def test_meeting_is_read_from_live_engine_state(tmp_path):
    state = tmp_path / stages.DAEMON_STATE
    assert stages.meeting_reason(tmp_path) is None                     # движка нет
    write_json_atomic(state, {"pid": os.getpid(), "state": "recording", "updated_at": now_iso()})
    assert stages.meeting_reason(tmp_path) == "идёт запись встречи"
    write_json_atomic(state, {"pid": os.getpid(), "state": "idle", "meeting": "идёт встреча", "updated_at": now_iso()})
    assert stages.meeting_reason(tmp_path) == "идёт встреча"
    write_json_atomic(state, {"pid": os.getpid(), "state": "idle", "meeting": None, "updated_at": now_iso()})
    assert stages.meeting_reason(tmp_path) is None
    old = (datetime.now().astimezone() - timedelta(minutes=5)).isoformat(timespec="seconds")
    write_json_atomic(state, {"pid": os.getpid(), "state": "recording", "updated_at": old})
    assert stages.meeting_reason(tmp_path) is None                     # движок давно молчит — не ждать вечно
    write_json_atomic(state, {"pid": 2 ** 22 + 12345, "state": "recording", "updated_at": now_iso()})
    assert stages.meeting_reason(tmp_path) is None                     # движок убит, файл остался


def test_llm_answers_are_kept_and_not_asked_twice(tmp_path):
    store = stages.Store(tmp_path)
    be, seen = FakeBackend(answer="ответ"), []
    llm = stages.CachedLLM(be, store, "summary", before=seen.append)
    assert llm.generate("система", "вопрос", 100) == "ответ" and llm.generate("система", "другой", 100) == "ответ"
    assert seen == [0, 1] and llm.calls == 2 and llm.name == "fake" and llm.whole is True
    again = FakeBackend(answer="новый ответ")
    llm2 = stages.CachedLLM(again, store, "summary", before=seen.append)
    assert llm2.generate("система", "вопрос", 100) == "ответ" and not again.calls and llm2.hits == 1
    assert llm2.generate("система", "третий", 100) == "новый ответ" and seen == [0, 1, 0]
    other = FakeBackend(answer="иначе")
    other.model_id = "fake-2"                                           # другая модель — свой ответ
    assert stages.CachedLLM(other, store, "summary").generate("система", "вопрос", 100) == "иначе"
    stages.clear_llm_cache(store, "summary")
    assert not list(store.dir.glob("llm_summary_*"))
    plain = stages.CachedLLM(FakeBackend(answer="x"), None, "fix", before=seen.append)   # без хранилища — только before
    assert plain.generate("s", "u") == "x" and plain.generate("s", "u") == "x" and plain.calls == 2


def test_llm_guard_releases_memory_then_watches_for_meeting(cfg):
    w, info, released = World([9.0], [None, None, "идёт встреча"]), {}, []
    before = stages.llm_guard(w.gate(cfg), "языковая модель (термины)", info, release=lambda: released.append(1))
    before(0)
    assert released == [1] and info["free_before_gb"] == 9.0 and "t0" in info
    before(1)                                                           # встречи нет
    with pytest.raises(stages.Deferred):
        before(2)
    info = {}
    stages.llm_guard(None, "языковая модель", info)(0)                  # без ожидания: только отметка времени
    assert "t0" in info


def test_queue_settings(tmp_path, cfg):
    assert (cfg.queue.wait_for, cfg.queue.on_meeting, cfg.queue.reserve_gb, cfg.queue.max_wait_min, cfg.queue.isolate) \
        == ("meeting", "interrupt", 0.5, 30.0, True)
    conf = cfg.root / "config.toml"
    base = conf.read_text(encoding="utf-8")
    conf.write_text(base + '[queue]\nwait_for = "apps"\non_meeting = "finish"\nreserve_gb = 2.5\n', encoding="utf-8")
    q = load_config(conf).queue
    assert (q.wait_for, q.on_meeting, q.reserve_gb) == ("apps", "finish", 2.5)
    conf.write_text(base + '[queue]\non_meeting = "как-нибудь"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="on_meeting"):
        load_config(conf)


def test_engine_started_before_the_update_is_not_asked_to_repeat(tmp_path):
    """Код программы обновили, а движок работает прежний: отложенное он примет за сбой и снимет заявку на итоги.
    При нём начатая работа доделывается, как раньше."""
    cfg = load_config(None)
    state = {"pid": os.getpid(), "state": "recording", "updated_at": now_iso()}
    write_json_atomic(tmp_path / stages.DAEMON_STATE, state)
    gate = stages.Gate(cfg.queue, tmp_path, log=lambda m: None, free=lambda: None)
    assert not stages.engine_repeats(tmp_path)
    gate.check_meeting()
    assert gate.wait("шаг", 1.0, can_wait_meeting=False)["forced"] is False
    write_json_atomic(tmp_path / stages.DAEMON_STATE, {**state, "queue": []})
    with pytest.raises(stages.Deferred):
        gate.check_meeting()
    with pytest.raises(stages.Deferred):
        gate.wait("шаг", 1.0, can_wait_meeting=False)
    assert stages.engine_repeats(tmp_path / "нет такой")                    # запуск руками, без движка

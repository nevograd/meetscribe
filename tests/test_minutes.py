"""Итоги встречи отдельным файлом: что отдаётся модели, как пишется файл, очередь в движке, оба способа."""
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from meetscribe import minutes, modelstore
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.config_edit import LOCAL_KEYS, SUMMARY_BACKENDS, ConfigEditError, parse_value, set_value, snapshot
from meetscribe.naming import name_speaker
from meetscribe.pipeline import Pipeline
from meetscribe.status import SUMMARY_MARKER, SUMMARY_STATE, sessions, summary_info, summary_path, write_status
from meetscribe.util import read_json, write_json_atomic

from test_pipeline_e2e import FakeAsr, FakeDiar, setup

NAME = "2026-12-03_1530"

ANSWER = """Вот итоги встречи.

## Кратко
Обсудили поставку апельсинов. Спикер 2 обещал прислать расчёт.

## Что обсуждали
### Поставка
- Иван предложил возить из Нью-Йорка; у Спикера 2 были сомнения.

## Решения
- Берём две тонны.

## Открытые вопросы
- Не зафиксировано

## Задачи
| Кто | Что | Срок |
|---|---|---|
| Спикер 2 | прислать расчёт | пятница |
| Спикер 12 | не назван | — |"""


def meeting(words_per_line: int = 12) -> dict:
    filler = " ".join(["апельсин"] * words_per_line)
    return {
        "version": 2, "session": NAME, "app": "Созвон", "started_at": "2026-12-03T15:30:00+03:00", "duration_s": 4140,
        "speakers": {
            "SELF": {"name": "Матвей", "status": "self"},
            "SPEAKER_00": {"name": "Иван", "status": "matched", "score": 0.82, "candidate": "Иван", "speech_s": 300},
            "SPEAKER_01": {"name": None, "status": "uncertain", "score": 0.58, "candidate": "Пётр", "speech_s": 200},
            "SPEAKER_02": {"name": None, "status": "unknown", "score": 0.1, "candidate": None, "speech_s": 3},
        },
        "utterances": [
            {"start": 5, "end": 8, "speaker": "SELF", "text": f"Привет. {filler}", "track": "mic"},
            {"start": 9, "end": 40, "speaker": "SPEAKER_00", "text": f"Давайте про поставку. {filler}", "track": "system"},
            {"start": 41, "end": 60, "speaker": "SPEAKER_01", "text": f"Пришлю расчёт. {filler}", "track": "system"},
            {"start": 3700, "end": 3702, "speaker": "SPEAKER_02", "text": "Угу", "track": "system"},
        ],
    }


class FakeBackend:
    name = "fake"
    model_id = "fake-1"

    def __init__(self, answer=ANSWER, whole=True, max_chars=0, during=None):
        self.answer, self.whole, self.max_chars, self.during = answer, whole, max_chars, during
        self.calls = []

    def generate(self, system, user, max_tokens=0):
        self.calls.append((system, user))
        if self.during:
            self.during()
        if system is minutes.MAP_SYSTEM:
            return f"Темы:\n- часть {len(self.calls)}\nРешения:\n- нет"
        return self.answer


def session(cfg, data=None) -> Path:
    sd = cfg.recordings_dir / NAME
    sd.mkdir(parents=True)
    write_json_atomic(sd / f"{NAME}.json", data or meeting())
    write_status(sd, "done", "4 реплик")
    return sd


# -- что отдаётся модели ------------------------------------------------------------------------------

def test_labels_participants_and_header():
    m = meeting()
    # «похожего» по имени не называем, «мало речи» в участники не идёт; порядок — по времени речи
    assert minutes.labels(m) == {"SELF": "Матвей", "SPEAKER_00": "Иван", "SPEAKER_01": "Спикер 2", "SPEAKER_02": "Спикер 3"}
    assert minutes.participants(m) == ["Иван", "Спикер 2", "Матвей"]
    assert minutes.header(m) == "# Итоги встречи 03.12.2026, 15:30 (Созвон, 1 ч 09 мин)\n\nУчастники: Иван, Спикер 2, Матвей.\n"
    assert minutes.duration_text(125) == "2 мин" and minutes.duration_text(3600) == "1 ч 00 мин" and minutes.duration_text(0) == "1 мин"
    assert minutes.transcript_lines(m)[1].startswith("[00:09] Иван: Давайте про поставку.")
    old = {**m, "app": None, "started_at": "когда-то"}                  # встреча версии 1: приложения нет
    assert minutes.header(old).startswith(f"# Итоги встречи {NAME} (1 ч 09 мин)")


def test_summary_is_written_from_the_whole_transcript(cfg):
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8")
                    + '[asr]\nglossary = ["Pelican"]\nreplacements = [{ to = "8Wave", from = ["эйтвэйв"] }]\n', encoding="utf-8")
    cfg = load_config(conf)
    sd = session(cfg)
    be = FakeBackend("```markdown\n" + ANSWER + "\n```")
    seen = []
    res = minutes.write(sd, cfg, be, progress=seen.append)

    (system, user), = be.calls
    assert system is minutes.SYSTEM and seen == ["пишу итоги"]
    assert "Участники (как подписаны в стенограмме): Иван, Спикер 2, Матвей." in user
    assert "правильное написание): Pelican, 8Wave." in user
    assert "[00:41] Спикер 2: Пришлю расчёт." in user and "Пётр" not in user and "приложение: Созвон" in user

    text = summary_path(sd).read_text(encoding="utf-8")
    assert text.startswith("# Итоги встречи 03.12.2026, 15:30 (Созвон, 1 ч 09 мин)\n\nУчастники: Иван, Спикер 2, Матвей.\n\n## Кратко\n")
    assert "Вот итоги встречи" not in text and "```" not in text            # вступление и обёртка убраны
    assert "| Спикер 2 | прислать расчёт | пятница |" in text
    assert f"_Написано автоматически (моделью на этом Mac: fake-1) по стенограмме {NAME}.txt" in text
    assert res["path"] == str(summary_path(sd)) and res["backend"] == "fake" and res["words"] == 43
    assert summary_path(sd).name == f"{NAME}_итоги.md"


GLOSSARY = """\
terms:
  - canonical: 8Wave
    aliases: [эйтвэйв]
  - canonical: Mango
people: [Мария]
"""


def test_summary_model_gets_terms_and_names_from_the_glossary(cfg, program, tmp_path, capsys):
    """Модель на этом Mac получает термины и имена из glossary.yaml. Внешний способ — прежние ключи [asr], пока
    владелец не разрешил отдавать ему глоссарий ([summary] share_glossary): там настоящие рабочие названия."""
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + '[asr]\nglossary = ["Pelican"]\n', encoding="utf-8")
    cfg = load_config(conf)
    assert minutes.terms(cfg, "local") == ["Pelican"]                 # файла глоссария нет — как раньше
    cfg.glossary_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.glossary_path.write_text(GLOSSARY, encoding="utf-8")
    assert minutes.terms(cfg, "local") == ["8Wave", "Mango", "Мария"]
    assert minutes.terms(cfg, "claude") == minutes.terms(cfg, "openai") == ["Pelican"]

    sd = session(cfg)
    be = FakeBackend()
    minutes.write(sd, cfg, be)
    assert "правильное написание): 8Wave, Mango, Мария." in be.calls[0][1]

    ext = _with_program(cfg, program)                                 # внешняя программа: глоссарий не уходит
    minutes.write(sd, ext, force=True)
    stdin = read_json(tmp_path / "program.json")["stdin"]
    assert "правильное написание): Pelican." in stdin and "8Wave" not in stdin and "Мария" not in stdin.split("Стенограмма")[0]
    assert main(["--config", str(conf), "summary-backend", "terms", "claude", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["terms"] == ["Pelican"] and shown["external"] and "share_glossary = false" in shown["source"]

    conf.write_text(conf.read_text(encoding="utf-8").replace("[summary]\n", "[summary]\nshare_glossary = true\n"),
                    encoding="utf-8")
    allowed = load_config(conf)
    minutes.write(sd, allowed, force=True)
    assert "правильное написание): 8Wave, Mango, Мария." in read_json(tmp_path / "program.json")["stdin"]
    assert minutes.terms(allowed, "claude") == ["8Wave", "Mango", "Мария"]

    cfg.glossary_path.write_text("terms:\n" + "".join(f"  - canonical: Term{i}\n" for i in range(150)), encoding="utf-8")
    assert len(minutes.terms(cfg, "local")) == minutes.MAX_TERMS
    cfg.glossary_path.write_text("terms: [", encoding="utf-8")       # файл с ошибкой — итоги пишутся без него
    assert minutes.terms(cfg, "local") == ["Pelican"]


def test_existing_summary_is_kept_unless_forced(cfg):
    sd = session(cfg)
    summary_path(sd).write_text("правил руками\n", encoding="utf-8")
    with pytest.raises(minutes.Exists):
        minutes.write(sd, cfg, FakeBackend())
    assert summary_path(sd).read_text(encoding="utf-8") == "правил руками\n"
    minutes.write(sd, cfg, FakeBackend(), force=True)
    assert "## Кратко" in summary_path(sd).read_text(encoding="utf-8")
    assert (sd / f"{NAME}_итоги.md.bak").read_text(encoding="utf-8") == "правил руками\n"


def test_short_or_missing_transcript_and_bad_answer(cfg):
    sd = session(cfg, meeting(words_per_line=1))
    be = FakeBackend()
    with pytest.raises(minutes.Skipped, match="10 слов"):
        minutes.write(sd, cfg, be)
    assert be.calls == [] and not summary_path(sd).exists()                # модель даже не звали
    write_json_atomic(sd / f"{NAME}.json", meeting())
    with pytest.raises(minutes.MinutesError, match="не по форме"):
        minutes.write(sd, cfg, FakeBackend("Извините, не могу."))
    assert not summary_path(sd).exists()
    (sd / f"{NAME}.json").unlink()
    with pytest.raises(minutes.MinutesError, match="ещё не транскрибирована"):
        minutes.write(sd, cfg, FakeBackend())
    assert minutes.clean("<think>думаю\n## не то</think>\n## Кратко\nтекст") == "## Кратко\nтекст"


def test_long_transcript_goes_through_notes_when_model_cannot_read_it_whole(cfg, monkeypatch):
    sd = session(cfg)
    monkeypatch.setattr(minutes, "CHUNK_CHARS", 170)
    be = FakeBackend(whole=False, max_chars=100)
    seen = []
    minutes.write(sd, cfg, be, progress=seen.append)
    systems = [s for s, _ in be.calls]
    assert systems == [minutes.MAP_SYSTEM] * 3 + [minutes.SYSTEM]          # по реплике на часть, последние две — вместе
    assert seen == ["читаю стенограмму: часть 1 из 3", "читаю стенограмму: часть 2 из 3",
                    "читаю стенограмму: часть 3 из 3", "пишу итоги"]
    assert "Часть 2 из 3:\n[00:09] Иван:" in be.calls[1][1]
    last = be.calls[-1][1]
    assert "конспекты её частей" in last and "Часть 1 из 3 (с 00:05):" in last and "[00:09]" not in last
    # та же модель короткую стенограмму читает целиком
    whole = FakeBackend(whole=False, max_chars=10_000)
    minutes.write(sd, cfg, whole, force=True)
    assert [s for s, _ in whole.calls] == [minutes.SYSTEM]


# -- имена спикеров -----------------------------------------------------------------------------------

def test_relabel_handles_cases_and_leaves_other_numbers():
    text = "Спикер 2 сказал. У Спикера 2 вопрос. Спикеру 2 ответили. Спикер 2 (мало речи) молчал. Спикер 12 и Спикер 21."
    assert minutes.relabel(text, {"Спикер 2": "Мария"}) == \
        "Мария сказал. У Мария вопрос. Мария ответили. Мария молчал. Спикер 12 и Спикер 21."
    assert minutes.relabel("Иван и Иванов, Иван.", {"Иван": "Пётр"}) == "Пётр и Иванов, Пётр."
    assert minutes.relabel("Спикер 1", {"Спикер 1": r"А\1"}) == r"А\1"       # имя — не шаблон замены


def test_naming_a_speaker_updates_the_written_summary(cfg):
    sd = session(cfg)
    (sd / "speakers.json").write_text(json.dumps({"SPEAKER_01": {"embedding": [1.0, 0.0], "speech_s": 200}}), encoding="utf-8")
    minutes.write(sd, cfg, FakeBackend())
    res = name_speaker(sd, "Спикер 2", "Мария", cfg.voices_path)
    text = summary_path(sd).read_text(encoding="utf-8")
    assert res["summary_updated"] is True
    assert "Участники: Иван, Мария, Матвей." in text and "| Мария | прислать расчёт | пятница |" in text
    assert "у Мария были сомнения" in text and "Спикер 2" not in text and "| Спикер 12 |" in text
    # без файла итогов назначение имени работает как раньше
    summary_path(sd).unlink()
    assert name_speaker(sd, "Спикер 2", "Мария Петрова", cfg.voices_path)["summary_updated"] is False


def test_names_given_while_the_model_was_writing_are_applied(cfg):
    sd = session(cfg)

    def rename():
        m = read_json(sd / f"{NAME}.json")
        m["speakers"]["SPEAKER_01"].update(name="Мария", status="named")
        write_json_atomic(sd / f"{NAME}.json", m)

    minutes.write(sd, cfg, FakeBackend(during=rename))
    text = summary_path(sd).read_text(encoding="utf-8")
    assert "Участники: Иван, Мария, Матвей." in text and "| Мария | прислать расчёт |" in text and "Спикер 2" not in text


# -- заявка, состояние, список встреч ------------------------------------------------------------------

def test_request_state_and_session_list(cfg):
    sd = session(cfg)
    assert summary_info(sd) == {"path": None, "state": None, "message": ""}
    assert minutes.pending(cfg.recordings_dir) == []
    minutes.request(sd)
    assert minutes.pending(cfg.recordings_dir) == [sd] and minutes.pending(cfg.recordings_dir, {NAME}) == []
    assert not minutes.requested_force(sd) and sessions(cfg.recordings_dir)[0]["summary_state"] == "queued"

    st = minutes.run(sd, cfg, FakeBackend(), log=lambda m: None)
    assert st["state"] == "done" and st["backend"] == "fake" and not (sd / SUMMARY_MARKER).exists()
    row = sessions(cfg.recordings_dir)[0]
    assert row["summary"] == str(summary_path(sd)) and row["summary_state"] == "done" and row["summary_message"] == ""

    # повторная заявка без «заново» готовые итоги не трогает и состояние не портит
    minutes.request(sd)
    before = summary_path(sd).read_text(encoding="utf-8")
    assert minutes.run(sd, cfg, FakeBackend("## Другое\nтекст"), log=lambda m: None)["state"] == "exists"
    assert summary_path(sd).read_text(encoding="utf-8") == before and summary_info(sd)["state"] == "done"
    minutes.request(sd, force=True)
    assert minutes.requested_force(sd)
    assert minutes.run(sd, cfg, FakeBackend("## Другое\nтекст"), log=lambda m: None)["state"] == "done"
    assert "## Другое" in summary_path(sd).read_text(encoding="utf-8")

    # сбой модели: состояние «ошибка» с причиной, заявка снята, прежний файл цел
    minutes.request(sd, force=True)
    st = minutes.run(sd, cfg, FakeBackend("пусто"), log=lambda m: None)
    assert st["state"] == "error" and "не по форме" in st["message"] and not (sd / SUMMARY_MARKER).exists()
    row = sessions(cfg.recordings_dir)[0]
    assert row["summary_state"] == "error" and "не по форме" in row["summary_message"] and row["summary"]

    # файл итогов, который написал не движок (состояния нет), — тоже «есть»; убранный руками — «нет»
    (sd / SUMMARY_STATE).unlink()
    assert summary_info(sd)["state"] == "done"
    minutes.set_state(sd, "done")
    summary_path(sd).unlink()
    assert summary_info(sd) == {"path": None, "state": None, "message": ""}


def test_interrupted_or_killed_summary_is_not_stuck_in_running(cfg):
    """Прерванная работа не оставляет встречу «итоги пишутся» навсегда: иначе в меню не было бы кнопки повтора."""
    sd = session(cfg)

    class Interrupted:
        name, whole, model_id = "fake", True, "m"

        def generate(self, system, user, max_tokens=0):
            raise KeyboardInterrupt

    minutes.request(sd)
    with pytest.raises(KeyboardInterrupt):
        minutes.run(sd, cfg, Interrupted(), log=lambda m: None)
    info = summary_info(sd)
    assert info["state"] == "error" and "прервана" in info["message"] and not (sd / SUMMARY_MARKER).exists()

    # процесс убит (kill, нехватка памяти): в файле осталось «пишутся» — через два часа это уже ошибка
    minutes.set_state(sd, "running", "пишу итоги")
    assert summary_info(sd)["state"] == "running"
    st = read_json(sd / SUMMARY_STATE)
    st["updated_at"] = "2026-12-01T10:00:00+03:00"
    write_json_atomic(sd / SUMMARY_STATE, st)
    info = summary_info(sd)
    assert info["state"] == "error" and info["message"] == "работа над итогами прервалась"
    minutes.request(sd)                                       # а с заявкой (движок остановили посреди работы) — в очереди
    assert summary_info(sd)["state"] == "queued"


def test_engine_reports_each_outcome_once_and_never_loops_on_a_dead_process(cfg):
    """Исход процесса итогов глазами движка: при любом сбое заявка снимается — иначе запуск повторялся бы вечно."""
    from meetscribe.daemon import summary_finished

    sd = session(cfg)
    summary_path(sd).write_text("# Итоги\n", encoding="utf-8")
    minutes.set_state(sd, "done", "", backend="local", model="m-1")
    assert summary_finished(sd, 0) == ("summary_done", {"session": NAME, "md": str(summary_path(sd)),
                                                       "backend": "local", "model": "m-1"})
    assert summary_finished(sd, minutes.EXIT_NOTHING) is None                  # итоги уже есть — молчим

    # обычный сбой: процесс сам записал причину и снял заявку
    minutes.set_state(sd, "error", "модель не скачана")
    assert summary_finished(sd, 1) == ("summary_failed", {"session": NAME, "message": "модель не скачана"})

    # новая заявка, а процесс упал, не дойдя до работы (в файле — причина прошлой попытки): не зацикливаемся
    minutes.request(sd, force=True)
    event, data = summary_finished(sd, 1)
    assert event == "summary_failed" and data["message"] == "работа над итогами прервалась (код 1)"
    assert not (sd / SUMMARY_MARKER).exists() and minutes.pending(cfg.recordings_dir) == []

    # процесс убит посреди работы
    minutes.request(sd)
    minutes.set_state(sd, "running", "пишу итоги")
    assert summary_finished(sd, -9)[1]["message"] == "работа над итогами прервалась (код -9)"
    assert summary_info(sd)["state"] == "error" and not (sd / SUMMARY_MARKER).exists()


def test_short_meeting_is_skipped_quietly(cfg):
    sd = session(cfg, meeting(words_per_line=1))
    minutes.request(sd)
    st = minutes.run(sd, cfg, FakeBackend(), log=lambda m: None)
    assert st["state"] == "skipped" and "10 слов" in st["message"] and not summary_path(sd).exists()
    assert summary_info(sd)["state"] == "skipped" and not (sd / SUMMARY_MARKER).exists()


def test_pipeline_leaves_a_request_only_when_summaries_are_on(cfg):
    sd = setup(cfg)
    Pipeline(cfg, asr=FakeAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert not (sd / SUMMARY_MARKER).exists()                               # по умолчанию итоги выключены
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + "[summary]\nenabled = true\n", encoding="utf-8")
    Pipeline(load_config(conf), asr=FakeAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd, force=True)
    assert (sd / SUMMARY_MARKER).exists() and minutes.pending(cfg.recordings_dir) == [sd]


# -- настройки ------------------------------------------------------------------------------------------

def test_summary_settings_are_personal_and_validated(tmp_path):
    conf = tmp_path / "config.toml"
    conf.write_text('[paths]\nrecordings = "rec"\n\n[summary]\nenabled = false\nbackend = "local"\n', encoding="utf-8")
    cfg = load_config(conf)
    assert cfg.summary.enabled is False and cfg.summary.backend == "local" and cfg.summary.claude_binary == "claude"
    assert SUMMARY_BACKENDS == minutes.BACKENDS and {"summary.enabled", "summary.backend"} <= LOCAL_KEYS

    set_value(conf, "summary.enabled", parse_value("summary.enabled", "true"))
    set_value(conf, "summary.backend", parse_value("summary.backend", "claude"))
    assert "enabled = false" in conf.read_text(encoding="utf-8")            # общий файл (он в git) не тронут
    local = (tmp_path / "config.local.toml").read_text(encoding="utf-8")
    assert "[summary]" in local and "enabled = true" in local and 'backend = "claude"' in local
    cfg = load_config(conf)
    assert cfg.summary.enabled is True and cfg.summary.backend == "claude"
    snap = snapshot(conf)
    assert snap["values"]["summary.enabled"] is True and snap["values"]["summary.backend"] == "claude"
    with pytest.raises(ConfigEditError, match="неизвестный способ"):
        parse_value("summary.backend", "облако")
    with pytest.raises(ConfigEditError):
        parse_value("summary.claude_binary", "/bin/sh")                     # какую программу запускать — только руками
    conf.write_text('[summary]\nenable = true\n', encoding="utf-8")
    with pytest.raises(ValueError, match="неизвестные ключи"):
        load_config(conf)


def test_summary_model_is_not_an_asr_model(cfg, capsys, monkeypatch, tmp_path):
    spec = modelstore.get_spec("summary_local")
    assert spec is modelstore.SUMMARY_MODEL and spec.id not in modelstore.model_ids() and spec.package == "mlx_lm"
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    assert modelstore.local_snapshot(spec.repo) is None
    assert main(["--config", str(cfg.root / "config.toml"), "models", "list", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [m["id"] for m in out["models"]] == [m.id for m in modelstore.MODELS if m.selectable]
    s = out["summary"]
    assert s["enabled"] is False and s["backend"] == "local" and [b["id"] for b in s["backends"]] == list(minutes.BACKENDS)
    local = s["backends"][-1]
    assert local["selected"] and not local["ready"] and local["model"]["id"] == "summary_local"
    assert local["model"]["downloaded"] is False and local["model"]["expected_bytes"] > 1_000_000_000
    assert "уходит" in s["backends"][0]["note"] or "отправляется" in s["backends"][0]["note"]


def test_local_backend_needs_the_downloaded_model(monkeypatch, tmp_path):
    from meetscribe.minutes_local import LocalBackend
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    with pytest.raises(minutes.MinutesError, match="не скачана|не установлен пакет"):
        LocalBackend().generate("система", "текст")


# -- способ «claude»: внешняя программа --------------------------------------------------------------------

FAKE_PROGRAM = r'''#!/usr/bin/env python3
import json, os, sys, time
args, text = sys.argv[1:], sys.stdin.read()
log = os.environ.get("FAKE_LOG")
if log:
    with open(log, "w", encoding="utf-8") as f:
        json.dump({"args": args, "stdin": text, "cwd": os.getcwd(), "files": os.listdir(".")}, f, ensure_ascii=False)
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "sleep":
    time.sleep(30)
if mode == "garbage":
    print("что-то пошло не так", file=sys.stderr)
    sys.exit(2)
if mode == "login":
    print(json.dumps({"type": "result", "is_error": True, "result": "Нужно войти"}))
    sys.exit(1)
answer = "" if mode == "empty" else os.environ.get("FAKE_ANSWER", "## Кратко\nОбсудили апельсины.\n\n## Задачи\nНе зафиксировано")
print("служебная строка")
print(json.dumps({"type": "result", "is_error": False, "result": answer, "modelUsage": {"model-x-1": {}}}, ensure_ascii=False))
'''


@pytest.fixture
def program(tmp_path, monkeypatch):
    path = tmp_path / "bin" / "fakeclaude"
    path.parent.mkdir()
    path.write_text(FAKE_PROGRAM.replace("#!/usr/bin/env python3", f"#!{sys.executable}"), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "program.json"))
    monkeypatch.delenv("FAKE_MODE", raising=False)
    return path


def _with_program(cfg, program, extra=""):
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8")
                    + f'[summary]\nbackend = "claude"\nclaude_binary = "{program}"\n{extra}', encoding="utf-8")
    return load_config(conf)


def test_external_program_gets_no_tools_and_the_text_only_through_stdin(cfg, program, tmp_path):
    cfg = _with_program(cfg, program)
    sd = session(cfg)
    res = minutes.write(sd, cfg)
    seen = read_json(tmp_path / "program.json")
    args = seen["args"]
    assert args[:1] == ["-p"] and args[args.index("--tools") + 1] == "" and args[args.index("--model") + 1] == "sonnet"
    assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"} <= set(args)
    assert args[args.index("--system-prompt") + 1] == minutes.SYSTEM and args[args.index("--output-format") + 1] == "json"
    assert "Пришлю расчёт" in seen["stdin"] and not any("Пришлю расчёт" in a for a in args)   # текст встречи — не в аргументах
    assert seen["files"] == [] and Path(seen["cwd"]).name.startswith("meetscribe-summary-") and not Path(seen["cwd"]).exists()
    assert res["backend"] == "claude" and res["model"] == "model-x-1"
    text = summary_path(sd).read_text(encoding="utf-8")
    assert "Обсудили апельсины." in text and "(программой claude: model-x-1)" in text


def test_external_program_failures_are_explained(cfg, program, monkeypatch):
    sd = session(cfg)
    for mode, extra, expect in [("login", "", "вернула ошибку: Нужно войти"), ("garbage", "", "с кодом 2: что-то пошло не так"),
                                ("empty", "", "пустой ответ"), ("sleep", "timeout_s = 0.5\n", "не ответила за")]:
        monkeypatch.setenv("FAKE_MODE", mode)
        conf = cfg.root / "config.toml"
        base = conf.read_text(encoding="utf-8").split("[summary]")[0]
        conf.write_text(base, encoding="utf-8")
        c = _with_program(load_config(conf), program, extra)
        with pytest.raises(minutes.MinutesError, match=expect):
            minutes.write(sd, c)
        assert not summary_path(sd).exists()
    conf.write_text(base + '[summary]\nbackend = "claude"\nclaude_binary = "нет-такой-программы"\n', encoding="utf-8")
    with pytest.raises(minutes.MinutesError, match="не найдена"):
        minutes.write(sd, load_config(conf))
    assert minutes.program_status(load_config(conf)) == {"found": False, "path": None, "binary": "нет-такой-программы",
                                                         "model": "sonnet"}


def test_cli_summary(cfg, program, capsys):
    cfg = _with_program(cfg, program)
    sd = session(cfg)
    conf = str(cfg.root / "config.toml")
    assert main(["--config", conf, "summary", NAME, "--request"]) == 0
    assert (sd / SUMMARY_MARKER).exists() and capsys.readouterr().out.strip() == str(sd / SUMMARY_MARKER)
    assert main(["--config", conf, "summary", NAME]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "done" and out["path"] == str(summary_path(sd)) and not (sd / SUMMARY_MARKER).exists()
    assert main(["--config", conf, "summary", NAME]) == minutes.EXIT_NOTHING  # уже есть — не ошибка и не перезапись
    assert json.loads(capsys.readouterr().out)["state"] == "exists"
    assert main(["--config", conf, "list"]) == 0
    assert "итоги: есть" in capsys.readouterr().out
    (sd / f"{NAME}.json").unlink()
    assert main(["--config", conf, "summary", NAME, "--request"]) == 1       # заявка без стенограммы не ставится
    assert main(["--config", conf, "summary", NAME, "--force"]) == 1
    assert json.loads(capsys.readouterr().out)["state"] == "error"


def _watch(cfg, env_extra):
    conf = cfg.root / "config.toml"
    text = conf.read_text(encoding="utf-8")
    if "poll_s" not in text:                                                # второй запуск на том же конфиге
        conf.write_text(text.replace('owner_name = "Созвон"', 'owner_name = "НетТакогоПриложения"')
                        .replace("[watch]\n", "[watch]\npoll_s = 0.2\n"), encoding="utf-8")
    cmd = [sys.executable, "-m", "meetscribe", "--config", str(conf), "watch", "--status-json"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**os.environ, "PYTHONUNBUFFERED": "1", **env_extra})


def _until(p, event, timeout=40.0):
    seen = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = p.stdout.readline()
        if not line:
            break
        row = json.loads(line)
        seen.append(row)
        if row.get("event") == event:
            return row, seen
    raise AssertionError(f"не дождался {event}: {[r.get('event') for r in seen if r.get('event')]}")


def test_engine_writes_requested_summary_and_reports(cfg, program):
    """Настоящий `meetscribe watch --status-json`: заявка в папке сессии -> отдельный процесс -> событие и файл."""
    cfg = _with_program(cfg, program)
    sd = session(cfg)
    minutes.request(sd)
    p = _watch(cfg, {})
    try:
        started, _ = _until(p, "summary_started")
        assert started["data"] == {"session": NAME}
        assert started["state"] == "processing" and started["job"] == "summary" and started["session"] == NAME
        done, seen = _until(p, "summary_done")
        assert done["data"] == {"session": NAME, "md": str(summary_path(sd)), "backend": "claude", "model": "model-x-1"}
        assert all(r.get("job") == "summary" for r in seen if r["state"] == "processing")
        assert "Обсудили апельсины." in summary_path(sd).read_text(encoding="utf-8") and not (sd / SUMMARY_MARKER).exists()
    finally:
        p.send_signal(signal.SIGTERM)
        _, err = p.communicate(timeout=20)
    assert p.returncode == 0 and "запускаю итоги встречи" in err and "Обсудили" not in err   # текста встречи в журнале нет

    # вторая заявка, а программа теперь отвечает ошибкой: событие с причиной, прежние итоги на месте
    minutes.request(sd, force=True)
    p = _watch(cfg, {"FAKE_MODE": "login"})
    try:
        failed, _ = _until(p, "summary_failed")
        assert failed["data"]["session"] == NAME and "Нужно войти" in failed["data"]["message"]
    finally:
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=20)
    assert "Обсудили апельсины." in summary_path(sd).read_text(encoding="utf-8")
    assert summary_info(sd)["state"] == "error" and not (sd / SUMMARY_MARKER).exists()

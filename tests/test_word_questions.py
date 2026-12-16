"""Слова, в которых программа не уверена: вопросы владельцу и его ответы (`meetscribe words list|answer`).
Все слова выдуманы: рабочих терминов в тестах нет."""
import json

import pytest

from meetscribe import glossary as gloss
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.models import Word
from meetscribe.pipeline import Pipeline
from meetscribe.postprocess import questions as q
from meetscribe.status import sessions, write_status
from meetscribe.util import read_json

from test_glossary import YAML
from test_pipeline_e2e import FakeAsr, FakeDiar, setup


class UnsureAsr(FakeAsr):
    """Одно и то же непонятное слово в двух падежах у двух спикеров и обычное слово, похожее на термин."""

    def transcribe(self, wav, glossary, language):
        if "mic" in wav.name:
            return [Word(0.5, 1.0, "Спросим"), Word(1.1, 1.6, "у"), Word(1.7, 2.1, "волната.")]
        return [Word(2.0, 2.4, "Волнату"), Word(2.5, 3.0, "пишем"), Word(5.0, 5.3, "в"), Word(5.4, 5.8, "волнении"),
                Word(5.9, 6.3, "ответ.")]


@pytest.fixture
def ready(cfg, tmp_path):
    """Обработанная встреча с двумя вопросами; возвращает (настройки, папка встречи, ключи командной строки)."""
    conf = tmp_path / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + "[postprocess]\nfuzzy_threshold = 0.95\nask_threshold = 0.6\n",
                    encoding="utf-8")
    cfg = load_config(conf)
    cfg.glossary_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.glossary_path.write_text(YAML, encoding="utf-8")
    sd = setup(cfg)
    Pipeline(cfg, asr=UnsureAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    return cfg, sd, ["--config", str(conf)]


def texts(sd):
    return [u["text"] for u in read_json(sd / f"{sd.name}.json")["utterances"]]


def test_questions_group_one_word_and_come_with_sound(ready):
    cfg, sd, _ = ready
    assert texts(sd) == ["Спросим у волната.", "Волнату пишем", "в волнении ответ."]
    data = read_json(sd / f"{sd.name}.fixes.json")
    assert data["counts"] == {"applied": 0, "ask": 3, "rejected": 0, "questions": 2}
    assert sessions(cfg.recordings_dir)[0]["word_questions"] == 2
    res = q.questions(sd, cfg)
    assert res["session"] == sd.name and res["glossary"] == str(cfg.glossary_path) and res["glossary_ok"] is True
    assert "walnut" in res["terms"] and "Матвей" in res["terms"]
    first, second = res["questions"]
    assert (first["id"], first["word"], first["forms"], first["count"]) == ("волнат", "волната", ["волната", "Волнату"], 2)
    assert first["suggestions"][0]["term"] == "walnut" and 0.6 <= first["suggestions"][0]["score"] < 0.95
    assert [(p["utterance"], p["speaker"], p["text"], p["heard"]) for p in first["places"]] == [
        (1, "Матвей", "Спросим у волната.", "волната"), (2, "Спикер 1", "Волнату пишем", "Волнату")]
    for place in first["places"]:                             # фрагмент со словом и фразой вокруг — настоящий mp3
        clip = sd / "clips" / place["clip"].rsplit("/", 1)[1]
        assert str(clip) == place["clip"] and clip.stat().st_size > 1000
    assert first["places"][0]["time"] == 1.7                  # время самого слова, а не реплики
    assert (second["id"], second["count"]) == ("волнении", 1)
    assert q.questions(sd, cfg, clips=False)["questions"][0]["places"][0]["clip"] is None


def test_sound_comes_from_the_mp3_when_raw_tracks_are_gone(ready):
    cfg, sd, _ = ready
    (sd / "mic.wav").unlink()
    (sd / "system.wav").unlink()
    place = q.questions(sd, cfg)["questions"][0]["places"][0]
    assert place["clip"] and (sd / "clips" / "word_1_1.mp3").stat().st_size > 1000
    (sd / f"{sd.name}.mp3").unlink()
    assert q.questions(sd, cfg)["questions"][0]["places"][0]["clip"] is None      # звука нет — вопрос остаётся, без звука


def test_answer_fixes_every_place_and_teaches_the_glossary(ready):
    cfg, sd, _ = ready
    out = q.answer(sd, cfg, "волнат", to="Walnut")           # регистр — как в глоссарии
    assert (out["action"], out["to"], out["changed"], out["learned"], out["left"]) == ("fixed", "walnut", 2, "волнат", 1)
    assert texts(sd) == ["Спросим у walnut.", "Walnut пишем", "в волнении ответ."]
    txt = (sd / f"{sd.name}.txt").read_text(encoding="utf-8")
    assert "Спросим у walnut." in txt and "волнат" not in txt.lower()
    walnut = next(t for t in gloss.read(cfg.glossary_path).terms if t.canonical == "walnut")
    assert walnut.aliases == ("волнат",)
    assert "# свой комментарий" in cfg.glossary_path.read_text(encoding="utf-8")       # файл владельца не переписан
    data = read_json(sd / f"{sd.name}.fixes.json")
    assert data["counts"] == {"applied": 2, "ask": 1, "rejected": 0, "questions": 1}
    done = [f for f in data["fixes"] if f["reason"] == "answer"]
    assert [(f["from"], f["to"], f["term"], f["status"]) for f in done] == [
        ("волната", "walnut", "walnut", "applied"), ("Волнату", "Walnut", "walnut", "applied")]
    assert sessions(cfg.recordings_dir)[0]["word_questions"] == 1
    assert [x["id"] for x in q.questions(sd, cfg, clips=False)["questions"]] == ["волнении"]
    with pytest.raises(q.QuestionError, match="вопроса о слове"):
        q.answer(sd, cfg, "волнат", to="walnut")              # второй раз отвечать не на что
    # тот же разговор заново: слово теперь исправляется само, без вопроса
    again = Pipeline(cfg, asr=UnsureAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd, force=True)
    assert [u["text"] for u in again["utterances"]][:2] == ["Спросим у walnut.", "Walnut пишем"]


def test_new_term_and_russian_ending(ready):
    cfg, sd, _ = ready
    out = q.answer(sd, cfg, "Волнату", to="волнот")          # отвечать можно любой формой слова; термин новый
    assert (out["to"], out["changed"], out["learned"]) == ("волнот", 2, "волнат")
    assert texts(sd)[:2] == ["Спросим у волнота.", "Волноту пишем"]               # падеж и заглавная остались
    assert gloss.read(cfg.glossary_path).terms[-1] == gloss.Term("волнот", ("волнат",))


def test_person_name_fixes_the_text_but_not_the_glossary(ready):
    cfg, sd, _ = ready
    before = cfg.glossary_path.read_text(encoding="utf-8")
    out = q.answer(sd, cfg, "волнат", to="мария")
    assert (out["to"], out["changed"], out["learned"]) == ("Мария", 2, None)
    assert texts(sd)[0] == "Спросим у Мария." and cfg.glossary_path.read_text(encoding="utf-8") == before


def test_ordinary_word_goes_to_exceptions(ready):
    cfg, sd, _ = ready
    out = q.answer(sd, cfg, "волнении", keep=True)
    assert (out["action"], out["changed"], out["learned"], out["left"]) == ("kept", 0, "волнении", 1)
    assert texts(sd)[2] == "в волнении ответ."
    assert gloss.read(cfg.glossary_path).exceptions == ["манго", "волнении"]
    again = Pipeline(cfg, asr=UnsureAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd, force=True)
    asks = [f["from"] for f in read_json(sd / f"{sd.name}.fixes.json")["fixes"] if f["status"] == "ask"]
    assert asks == ["волната", "Волнату"] and again["utterances"][2]["text"] == "в волнении ответ."


def test_skip_and_no_glossary_leave_the_glossary_alone(ready):
    cfg, sd, _ = ready
    before = cfg.glossary_path.read_text(encoding="utf-8")
    out = q.answer(sd, cfg, "волнении", skip=True)
    assert (out["action"], out["learned"], out["left"]) == ("skipped", None, 1)
    out = q.answer(sd, cfg, "волнат", to="walnut", learn=False)
    assert (out["changed"], out["learned"], out["left"]) == (2, None, 0)
    assert cfg.glossary_path.read_text(encoding="utf-8") == before
    assert sessions(cfg.recordings_dir)[0]["word_questions"] == 0
    statuses = [f["status"] for f in read_json(sd / f"{sd.name}.fixes.json")["fixes"]]
    assert sorted(statuses) == ["applied", "applied", "skipped"]


def test_answer_is_refused_while_the_meeting_is_busy_or_the_answer_is_odd(ready):
    cfg, sd, _ = ready
    with pytest.raises(q.QuestionError, match="один ответ"):
        q.answer(sd, cfg, "волнат", to="walnut", keep=True)
    with pytest.raises(q.QuestionError, match="от 1 до"):
        q.answer(sd, cfg, "волнат", to="  ")
    write_status(sd, "running", "идёт обработка")
    with pytest.raises(q.QuestionError, match="обрабатывается"):
        q.answer(sd, cfg, "волнат", to="walnut")
    assert texts(sd)[0] == "Спросим у волната."


def test_first_answer_does_not_lose_terms_from_old_settings(ready, tmp_path):
    cfg, sd, c = ready
    cfg.glossary_path.unlink()                                # глоссарий ещё в настройках, файла нет
    conf = tmp_path / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + '[asr]\nglossary = ["Mango", "walnut"]\n', encoding="utf-8")
    out = q.answer(sd, load_config(conf), "волнат", to="walnut")
    assert out["learned"] == "волнат" and out["glossary_error"] is None
    assert gloss.read(cfg.glossary_path).terms == [gloss.Term("Mango"), gloss.Term("walnut", ("волнат",))]


def test_words_commands(ready, capsys):
    cfg, sd, c = ready
    assert main(c + ["words", "list", sd.name, "--no-clips"]) == 0
    line = capsys.readouterr().out
    assert "вопросов о словах — 2" in line and "волнат" not in line.lower()       # слова встречи — только в JSON
    assert main(c + ["words", "list", sd.name, "--json", "--no-clips"]) == 0
    assert [x["id"] for x in json.loads(capsys.readouterr().out)["questions"]] == ["волнат", "волнении"]
    assert main(c + ["words", "answer", sd.name, "волнат", "--to", "walnut"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"] == 2
    assert main(c + ["words", "answer", sd.name, "волнении", "--keep"]) == 0
    assert json.loads(capsys.readouterr().out)["left"] == 0
    assert main(c + ["words", "answer", sd.name, "волнении", "--skip"]) == 1 and "вопроса о слове" in capsys.readouterr().err
    assert main(c + ["words", "answer", sd.name]) == 2


def test_quality_report_follows_the_transcript(ready, capsys):
    """Отчёт о качестве появляется вместе со стенограммой, обновляется после ответа о слове и переезжает
    вместе со встречей при переименовании."""
    from dataclasses import replace

    from meetscribe import quality, titles

    cfg, sd, conf = ready
    first = quality.load(sd)
    assert first and first["session"] == sd.name and first["counts"]["term_candidate"] >= 2
    asked = {n for n, flags in quality.doubtful(first).items() if "term_candidate" in flags}
    assert main(conf + ["words", "answer", sd.name, "волнат", "--to=walnut"]) == 0
    capsys.readouterr()
    after = quality.load(sd)
    left = {n for n, flags in quality.doubtful(after).items() if "term_candidate" in flags}
    assert left < asked                                                     # исправленное слово больше не под вопросом
    assert main(conf + ["quality", sd.name, "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["counts"] == quality.load(sd)["counts"] and shown["path"].endswith(".quality.json")
    assert main(conf + ["quality", sd.name]) == 0
    line = capsys.readouterr().out
    assert "качество: сомнительных реплик" in line and "волн" not in line.replace(sd.name, "")   # слов встречи на экране нет
    new = titles.rename(cfg.recordings_dir, sd.name, "Планёрка")
    moved = cfg.recordings_dir / new
    assert (moved / f"{new}.quality.json").exists() and quality.load(moved)["session"] == new
    off = replace(cfg, output=replace(cfg.output, quality_report=False))
    assert quality.refresh_quietly(moved, off) is None

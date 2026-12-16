"""Отчёт о качестве стенограммы (<имя>.quality.json): неуверенные голоса, слова-кандидаты, незнакомые слова."""
import pytest

from meetscribe import glossary as gloss
from meetscribe import quality
from meetscribe.util import read_json, write_json_atomic

NAME = "2026-12-03_1530"


class Lexicon:
    """Подставной словарь: знает перечисленные слова; о латинице и цифрах не судит."""

    def __init__(self, words: str = "", there: bool = True):
        self.words, self.there = set(words.split()), there

    def available(self):
        return self.there

    def known(self, word):
        low = word.lower()
        if not self.there or not all("а" <= ch <= "я" or ch in "ё-" for ch in low):
            return None
        return low in self.words


RUSSIAN = ("привет коллеги давайте обсудим поставку апельсинов посмотрим отчёт пришлю расчёт сегодня вечером "
           "хорошо согласен тогда решили берём тонны")


def meeting() -> dict:
    return {
        "version": 2, "session": NAME, "started_at": "2026-12-03T15:30:00+03:00", "duration_s": 600,
        "speakers": {
            "SELF": {"name": "Матвей", "status": "self", "score": None},
            "SPEAKER_00": {"name": "Иван", "status": "matched", "score": 0.82, "candidate": "Иван", "speech_s": 300},
            "SPEAKER_01": {"name": "Мария", "status": "matched", "score": 0.66, "candidate": "Мария", "speech_s": 120},
            "SPEAKER_02": {"name": None, "status": "uncertain", "score": 0.58, "candidate": "Пётр", "speech_s": 90},
            "SPEAKER_03": {"name": None, "status": "unknown", "score": 0.2, "candidate": None, "speech_s": 3},
            "SPEAKER_04": {"name": "Гордей", "status": "named", "score": None, "speech_s": 40},
        },
        "utterances": [
            {"start": 0, "end": 4, "speaker": "SELF", "text": "Привет, коллеги, давайте обсудим поставку."},
            {"start": 5, "end": 9, "speaker": "SPEAKER_00", "text": "Посмотрим пеликен и отчёт Ивану."},
            {"start": 10, "end": 14, "speaker": "SPEAKER_01", "text": "Пришлю расчёт в Mango сегодня вечером."},
            {"start": 15, "end": 19, "speaker": "SPEAKER_02", "text": "Хорошо, тогда волнат берём, кракозябру тоже."},
            {"start": 20, "end": 21, "speaker": "SPEAKER_03", "text": "Угу"},
            {"start": 22, "end": 25, "speaker": "SPEAKER_04", "text": "Согласен, решили: берём апельсинов две тонны."},
        ],
    }


FIXES = [
    {"utterance": 2, "from": "пеликен", "status": "ask", "reason": "fuzzy",
     "suggestions": [{"term": "Pelican", "score": 0.78}, {"term": "Mango", "score": 0.4}]},
    {"utterance": 3, "from": "манго", "to": "Mango", "term": "Mango", "status": "applied", "reason": "alias", "score": 1.0},
    {"utterance": 4, "from": "волнат", "term": "walnut", "score": 0.74, "status": "skipped", "reason": "fuzzy"},
    {"utterance": 6, "from": "тонны", "term": "Tonic", "score": 0.72, "status": "kept", "reason": "fuzzy"},
]

GLOSSARY = gloss.loads("terms:\n  - canonical: Pelican\n    aliases: [пеликен]\n  - canonical: walnut\n"
                       "people: [Пётр]\nexceptions: [кракозябра]\n")


def test_report_marks_weak_voices_candidates_and_unknown_words(cfg):
    rep = quality.build(meeting(), cfg, FIXES, GLOSSARY, Lexicon(RUSSIAN + " две тоже"))
    assert rep["version"] == 1 and rep["session"] == NAME and rep["dictionary"] is True
    assert rep["thresholds"] == {"weak_voice": 0.70, "voice_match": cfg.speakers.match_threshold,
                                 "term_fix": cfg.postprocess.fuzzy_threshold, "term_ask": cfg.postprocess.ask_threshold}
    sp = rep["speakers"]
    assert (sp["SELF"]["voice_score"], sp["SELF"]["weak_voice"]) == (None, False)             # своя дорожка
    assert (sp["SPEAKER_00"]["voice_score"], sp["SPEAKER_00"]["weak_voice"]) == (0.82, False)
    assert (sp["SPEAKER_01"]["voice_score"], sp["SPEAKER_01"]["weak_voice"]) == (0.66, True)  # опознана, но ниже 70%
    assert sp["SPEAKER_02"]["weak_voice"] and sp["SPEAKER_02"]["status"] == "uncertain"       # программа только предполагает
    assert (sp["SPEAKER_04"]["voice_score"], sp["SPEAKER_04"]["weak_voice"]) == (None, False) # имя дал владелец
    assert sp["SPEAKER_01"]["label"] == "Мария" and sp["SPEAKER_01"]["utterances"] == 1
    rows = {r["n"]: r for r in rep["utterances"]}
    assert len(rows) == 6 and rows[1]["flags"] == [] and rows[1]["time"] == 0.0
    assert rows[2]["flags"] == ["term_candidate"]                                              # «пеликен» есть в глоссарии
    assert rows[2]["term_candidates"] == [{"word": "пеликен", "term": "Pelican", "score": 0.78}]
    assert "unknown_words" not in rows[2]                                                      # «Ивану» — имя участника
    assert rows[3]["flags"] == ["weak_voice"] and rows[3]["voice_score"] == 0.66               # Mango — латиница, не судим
    assert rows[4]["flags"] == ["weak_voice", "term_candidate", "unknown_word"]               # пропущенный вопрос — всё ещё вопрос
    assert rows[4]["unknown_words"] == ["волнат"]                                              # «кракозябру» — исключение из глоссария
    assert rows[5]["flags"] == ["low_speech"]                                                  # «Угу» короче четырёх букв
    assert rows[6]["flags"] == []                                                              # «обычное слово» — ответ владельца
    assert rep["counts"] == {"utterances": 6, "doubtful": 2, "weak_voice": 2, "low_speech": 1,
                             "term_candidate": 2, "unknown_word": 1}
    assert quality.doubtful(rep) == {2: ["term_candidate"], 4: ["term_candidate", "unknown_word"]}
    assert quality.weak_speakers(rep).keys() >= {"Мария"}
    assert "сомнительных реплик 2 из 6" in quality.summary_line(rep) and "неуверенно — 2" in quality.summary_line(rep)


def test_unknown_words_need_dictionary_and_respect_glossary(cfg):
    m = meeting()
    rep = quality.build(m, cfg, [], gloss.loads("terms:\n  - canonical: Mango\n"), Lexicon(RUSSIAN + " две тоже"))
    rows = {r["n"]: r for r in rep["utterances"]}
    assert rows[2]["unknown_words"] == ["пеликен"] and rows[2]["flags"] == ["unknown_word"]
    assert rows[4]["unknown_words"] == ["волнат", "кракозябру"]
    assert rep["counts"]["unknown_word"] == 2 and rep["counts"]["doubtful"] == 2
    # порог слабого голоса — настройка
    cfg.speakers.weak_voice_threshold = 0.6
    assert not quality.build(m, cfg, [], None, Lexicon(RUSSIAN))["speakers"]["SPEAKER_01"]["weak_voice"]
    # без словаря незнакомые слова не ищутся, остальное работает
    cfg.speakers.weak_voice_threshold = 0.7
    rep = quality.build(m, cfg, FIXES, GLOSSARY, Lexicon(there=False))
    assert rep["dictionary"] is False and rep["counts"]["unknown_word"] == 0 and rep["counts"]["term_candidate"] == 2
    assert "словаря русского языка нет" in quality.summary_line(rep)


def test_refresh_writes_file_next_to_transcript(cfg, tmp_path):
    sd = tmp_path / NAME
    sd.mkdir()
    assert quality.refresh(sd, cfg, lexicon=Lexicon(RUSSIAN)) is None and quality.load(sd) is None   # стенограммы ещё нет
    write_json_atomic(sd / f"{NAME}.json", meeting())
    write_json_atomic(sd / f"{NAME}.fixes.json", {"version": 1, "fixes": FIXES})
    rep = quality.refresh(sd, cfg, GLOSSARY, Lexicon(RUSSIAN + " две тоже"))
    assert quality.path(sd).name == f"{NAME}.quality.json" and read_json(quality.path(sd))["counts"] == rep["counts"]
    assert quality.load(sd)["counts"]["term_candidate"] == 2
    text = quality.path(sd).read_text(encoding="utf-8")
    assert "давайте обсудим" not in text and "расчёт" not in text                               # текста реплик в файле нет


def test_quality_and_summary_mode_settings_are_personal_and_validated(tmp_path):
    from meetscribe.config import load_config
    from meetscribe.config_edit import LOCAL_KEYS, ConfigEditError, parse_value, set_value, snapshot

    conf = tmp_path / "config.toml"
    conf.write_text('[paths]\nrecordings = "rec"\n\n[summary]\nmode = "classic"\n\n[postprocess]\nglossary_v2 = false\n',
                    encoding="utf-8")
    cfg = load_config(conf)
    assert cfg.summary.mode == "classic" and cfg.speakers.weak_voice_threshold == 0.70 and not cfg.postprocess.glossary_v2
    keys = ("summary.mode", "summary.continuity", "summary.local_fallback_model", "speakers.weak_voice_threshold",
            "postprocess.glossary_v2")
    assert set(keys) <= LOCAL_KEYS
    for key, text in zip(keys, ("v2", "true", "org/model-4bit", "0,65", "true")):
        set_value(conf, key, parse_value(key, text))
    assert 'mode = "classic"' in conf.read_text(encoding="utf-8")           # общий файл (он в git) не тронут
    cfg = load_config(conf)
    assert (cfg.summary.mode, cfg.summary.continuity, cfg.summary.local_fallback_model) == ("v2", True, "org/model-4bit")
    assert cfg.speakers.weak_voice_threshold == 0.65 and cfg.postprocess.glossary_v2 is True
    assert snapshot(conf)["values"]["summary.mode"] == "v2"
    set_value(conf, "summary.local_fallback_model", parse_value("summary.local_fallback_model", ""))
    assert load_config(conf).summary.local_fallback_model == ""             # пусто — запасной модели нет
    for key, text in (("summary.mode", "v3"), ("speakers.weak_voice_threshold", "70"),
                      ("speakers.weak_voice_threshold", "много"), ("summary.continuity", "иногда")):
        with pytest.raises(ConfigEditError):
            parse_value(key, text)

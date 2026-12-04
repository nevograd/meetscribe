"""Спикеры с малым количеством речи: не считаем отдельными людьми и не пишем в базу голосов."""
from meetscribe.diarize import DiarizationResult
from meetscribe.models import Turn, Word
from meetscribe.naming import name_speaker
from meetscribe.pipeline import Pipeline
from meetscribe.render import display_name, low_speech, render_txt
from meetscribe.status import read_status
from meetscribe.util import read_json, write_json_atomic
from meetscribe.voices import VoiceDB
from meetscribe.who import who

from test_pipeline_e2e import FakeAsr, setup


def meeting():
    return {
        "session": "2026-12-04_1426", "started_at": "2026-12-04T14:26:00+03:00", "duration_s": 294,
        "speakers": {
            "SELF": {"name": "Андрей", "status": "self"},
            "SPEAKER_00": {"name": None, "status": "unknown", "score": 0.0, "candidate": None, "speech_s": 81.3},
            "SPEAKER_01": {"name": None, "status": "unknown", "score": 0.0, "candidate": None, "speech_s": 3.8},
            "SPEAKER_02": {"name": None, "status": "uncertain", "score": 0.58, "candidate": "Пётр", "speech_s": 6.0},
            "SPEAKER_03": {"name": "Иван", "status": "matched", "score": 0.8, "candidate": "Иван", "speech_s": 4.0},
        },
        "utterances": [
            {"start": 1, "end": 9, "speaker": "SELF", "text": "Привет", "track": "mic"},
            {"start": 10, "end": 40, "speaker": "SPEAKER_00", "text": "Добрый день", "track": "system"},
            {"start": 41, "end": 43, "speaker": "SPEAKER_01", "text": "Угу", "track": "system"},
            {"start": 44, "end": 47, "speaker": "SPEAKER_02", "text": "Да-да", "track": "system"},
            {"start": 48, "end": 51, "speaker": "SPEAKER_03", "text": "Согласен", "track": "system"},
        ],
    }


def test_low_speech_rule():
    sp = meeting()["speakers"]
    assert not low_speech(sp["SELF"]) and not low_speech(sp["SPEAKER_00"])
    assert low_speech(sp["SPEAKER_01"]) and low_speech(sp["SPEAKER_02"])
    assert not low_speech(sp["SPEAKER_03"])                 # опознан по голосу — уже проверен
    assert not low_speech(sp["SPEAKER_01"], threshold=3.0)  # порог настраивается
    assert not low_speech({"status": "unknown"})            # нет данных о речи — не гадаем


def test_render_marks_low_speech():
    m = meeting()
    sp = m["speakers"]
    assert display_name(sp, "SPEAKER_00") == "Спикер 1"
    assert display_name(sp, "SPEAKER_01") == "Спикер 2 (мало речи)"
    assert display_name(sp, "SPEAKER_02") == "Спикер 3 (мало речи)"     # кандидату по 6 секундам не верим
    txt = render_txt(m)
    assert "#   Спикер 2 — 00:02 речи (мало речи — возможно, не отдельный человек)" in txt
    assert "[00:41] Спикер 2 (мало речи): Угу" in txt
    assert "Пётр?" not in txt
    assert "[00:48] Иван: Согласен" in txt
    assert "Спикер 2 (мало речи)" not in render_txt(m, low_speech_s=3.0)


class LowDiar:
    def diarize(self, wav):
        return DiarizationResult(
            turns=[Turn(1.9, 3.1, "SPEAKER_00"), Turn(4.9, 6.6, "SPEAKER_01")],
            embeddings={"SPEAKER_00": [1.0, 0.0, 0.0], "SPEAKER_01": [0.0, 1.0, 0.0]},
            speech_s={"SPEAKER_00": 88.0, "SPEAKER_01": 3.8},
        )


def test_pipeline_does_not_count_low_speech_as_person(cfg):
    sd = setup(cfg)
    Pipeline(cfg, asr=FakeAsr(), diarizer=LowDiar(), log=lambda s: None).process(sd)
    st = read_status(sd)
    assert st["unknown_speakers"] == 1 and st["low_speech_speakers"] == 1
    assert "спикеров: 2, неопознано: 1, с малой речью: 1" in st["message"]
    txt = (sd / f"{sd.name}.txt").read_text(encoding="utf-8")
    assert "Спикер 2 (мало речи): Давайте дедлайн обсудим" in txt
    # формат meeting.json не менялся: пометка выводится из speech_s
    sp = read_json(sd / f"{sd.name}.json")["speakers"]["SPEAKER_01"]
    assert set(sp) == {"name", "score", "status", "candidate", "speech_s"} and sp["status"] == "unknown"


def test_pipeline_threshold_from_config(cfg):
    cfg.speakers.min_person_speech_s = 3.0
    sd = setup(cfg)
    Pipeline(cfg, asr=FakeAsr(), diarizer=LowDiar(), log=lambda s: None).process(sd)
    st = read_status(sd)
    assert st["unknown_speakers"] == 2 and st["low_speech_speakers"] == 0


def _session(tmp_path):
    sd = tmp_path / "rec" / "2026-12-04_1426"
    write_json_atomic(sd / f"{sd.name}.json", meeting())
    write_json_atomic(sd / "speakers.json", {
        "SPEAKER_00": {"embedding": [1, 0, 0], "speech_s": 81.3},
        "SPEAKER_01": {"embedding": [0, 1, 0], "speech_s": 3.8},
    })
    return sd


def test_naming_low_speech_speaker_skips_voice_db(tmp_path):
    sd, vp = _session(tmp_path), tmp_path / "voices.json"
    res = name_speaker(sd, "Спикер 2", "Мария", vp)
    assert res["samples_in_db"] is None
    assert any("в базу голосов не записан" in w for w in res["warnings"])
    assert VoiceDB.load(vp).names() == []
    assert "[00:41] Мария: Угу" in (sd / f"{sd.name}.txt").read_text(encoding="utf-8")
    # обычный спикер по-прежнему попадает в базу
    assert name_speaker(sd, "Спикер 1", "Олег", vp)["samples_in_db"] == 1
    assert VoiceDB.load(vp).names() == ["Олег"]


def test_who_lists_unknown_and_flags_low_speech(tmp_path):
    sd, vp = _session(tmp_path), tmp_path / "voices.json"
    db = VoiceDB(vp)
    db.add_sample("Пётр", [0.0, 0.0, 1.0], "old", 60)
    db.save()
    res = who(sd, vp, n_clips=0)
    assert [(s["key"], s["label"], s["low_speech"]) for s in res["speakers"]] == [
        ("SPEAKER_00", "Спикер 1", False), ("SPEAKER_02", "Спикер 3", True), ("SPEAKER_01", "Спикер 2", True)]
    assert res["speakers"][1]["candidate"] == "Пётр" and res["speakers"][0]["candidate"] is None
    assert res["known_names"] == ["Пётр"] and res["session"] == sd.name


def test_naming_refreshes_status_counters(cfg):
    """После назначения имени «неопознанных» в status.json становится меньше — по нему меню решает, звать ли «Кто это?»."""
    sd = setup(cfg)
    Pipeline(cfg, asr=FakeAsr(), diarizer=LowDiar(), log=lambda s: None).process(sd)
    assert read_status(sd)["unknown_speakers"] == 1
    name_speaker(sd, "Спикер 1", "Олег", cfg.voices_path)
    st = read_status(sd)
    assert st["state"] == "done" and st["unknown_speakers"] == 0 and st["low_speech_speakers"] == 1
    assert "неопознано: 0, с малой речью: 1" in st["message"]


def test_render_command_redraws_txt(cfg, capsys):
    import json

    from meetscribe.cli import main
    sd = setup(cfg)
    Pipeline(cfg, asr=FakeAsr(), diarizer=LowDiar(), log=lambda s: None).process(sd)
    txt = sd / f"{sd.name}.txt"
    txt.write_text("старая отрисовка", encoding="utf-8")
    capsys.readouterr()
    assert main(["--config", str(cfg.root / "config.toml"), "render", sd.name]) == 0
    assert json.loads(capsys.readouterr().out) == {"people": 2, "unknown": 1, "low_speech": 1}
    assert "Спикер 2 (мало речи)" in txt.read_text(encoding="utf-8")


# ---- обрывки кластера с малой речью возвращаются соседним репликам -------------------------------------------

def _labeled(*items):
    """(начало, конец, текст, спикер) -> слова с метками, как после assign_words_to_speakers."""
    return [(Word(a, b, text), spk) for a, b, text, spk in items]


def _lines(labeled, low=frozenset({"LOW"}), near_s=1.0):
    from meetscribe.merge import absorb_low_speech, build_utterances
    out, moved = absorb_low_speech(labeled, set(low), near_s)
    return [f"{u.speaker}: {u.text}" for u in build_utterances(out, "system")], moved


def test_fragment_next_to_another_speakers_utterance_joins_it():
    # одно слово посреди фразы диаризация отдала ложному кластеру (паузы и длительности — как на настоящей записи)
    torn = _labeled((97.3, 100.06, "сначала одно", "A"), (100.06, 100.3, "потом", "LOW"), (101.4, 103.0, "Ну, а дальше другое", "A"),
                    (195.4, 195.6, "Вот,", "A"), (195.63, 196.0, "значит", "LOW"), (196.9, 198.0, "Да, и на этом всё", "A"))
    assert _lines(torn) == (["A: сначала одно потом Ну, а дальше другое", "A: Вот, значит Да, и на этом всё"], 2)
    # вплотную с обеих сторон к разным людям — достаётся ближнему
    between = _labeled((0.0, 2.0, "раз", "A"), (2.9, 3.2, "вот именно", "LOW"), (3.3, 5.0, "два", "B"))
    assert _lines(between) == (["A: раз", "B: вот именно два"], 1)
    # пауза больше секунды и это не поддакивание — остаётся отдельным фрагментом с малой речью
    apart = _labeled((0.0, 2.0, "раз", "A"), (3.5, 4.0, "я против", "LOW"), (6.0, 7.0, "два", "A"))
    assert _lines(apart) == (["A: раз", "LOW: я против", "A: два"], 0)
    assert _lines(apart, near_s=2.0) == (["A: раз я против два"], 1)                 # порог берётся из настройки
    assert _lines(apart, near_s=0)[1] == 0 and _lines(torn, low=())[1] == 0          # выключено / некого отдавать


def test_lone_filler_goes_to_the_person_speaking_around_it():
    talk = _labeled((60.0, 69.9, "раз два", "A"), (71.66, 72.06, "Ну да.", "LOW"), (97.2, 100.0, "три четыре", "A"),
                    (137.7, 138.0, "Угу.", "LOW"), (195.0, 199.0, "пять шесть", "A"), (275.5, 275.8, "М-м, угу.", "LOW"))
    lines, moved = _lines(talk)
    assert moved == 3 and all(line.startswith("A: ") for line in lines)                 # последнее — на краю дорожки, сосед один
    assert "A: раз два Ну да." in lines and "A: Угу." in lines
    # между репликами разных людей поддакивание ничьё: остаётся как есть
    two = _labeled((0.0, 5.0, "раз", "A"), (8.0, 8.3, "Угу.", "LOW"), (12.0, 15.0, "два", "B"))
    assert _lines(two) == (["A: раз", "LOW: Угу.", "B: два"], 0)
    # не поддакивание, а ответ по делу — не трогаем, даже если вокруг один человек
    answer = _labeled((0.0, 5.0, "раз", "A"), (8.0, 8.6, "Нет, завтра.", "LOW"), (12.0, 15.0, "два", "A"))
    assert _lines(answer)[1] == 0
    # соседом считается только спикер с достаточной речью: другой обрывок между ними не мешает
    chain = _labeled((0.0, 5.0, "раз", "A"), (8.0, 8.3, "Угу.", "LOW"), (11.0, 11.3, "Ага.", "LOW2"), (15.0, 18.0, "два", "A"))
    assert _lines(chain, low={"LOW", "LOW2"}) == (["A: раз", "A: Угу.", "A: Ага.", "A: два"], 2)


class TornAsr(FakeAsr):
    def transcribe(self, wav, glossary, language):
        if "mic" in wav.name:
            return [Word(0.5, 1.0, "Привет.")]
        return [Word(2.0, 2.4, "Вот"), Word(2.5, 3.0, "тогда"), Word(3.0, 3.2, "это"), Word(3.9, 4.4, "с"),
                Word(4.5, 5.0, "краю."), Word(8.0, 8.2, "Угу.")]


class TornDiar:
    speech = {"SPEAKER_00": 88.0, "SPEAKER_01": 0.4}

    def diarize(self, wav):
        return DiarizationResult(
            turns=[Turn(1.9, 3.0, "SPEAKER_00"), Turn(3.0, 3.25, "SPEAKER_01"), Turn(3.8, 5.1, "SPEAKER_00"),
                   Turn(7.9, 8.3, "SPEAKER_01")],
            embeddings={"SPEAKER_00": [1.0, 0.0, 0.0], "SPEAKER_01": [0.0, 1.0, 0.0]},
            speech_s=dict(self.speech),
        )


def test_pipeline_returns_torn_fragments_to_the_speaker(cfg):
    sd = setup(cfg)
    meeting = Pipeline(cfg, asr=TornAsr(), diarizer=TornDiar(), log=lambda s: None).process(sd)
    assert [(u["speaker"], u["text"]) for u in meeting["utterances"] if u["track"] == "system"] == \
           [("SPEAKER_00", "Вот тогда это с краю."), ("SPEAKER_00", "Угу.")]
    assert set(meeting["speakers"]) == {"SELF", "SPEAKER_00"}                      # ложного «Спикера 2» больше нет
    assert meeting["notes"] == ["обрывки спикеров с малой речью отданы соседним репликам: 2"]
    assert set(read_json(sd / "speakers.json")) == {"SPEAKER_00"}
    st = read_status(sd)
    assert st["low_speech_speakers"] == 0 and "с малой речью" not in st["message"]
    assert "мало речи" not in (sd / f"{sd.name}.txt").read_text(encoding="utf-8")


def test_pipeline_keeps_fragments_of_real_or_known_speakers(cfg):
    sd = setup(cfg)

    class Enough(TornDiar):
        speech = {"SPEAKER_00": 88.0, "SPEAKER_01": 12.0}                          # речи хватает — это человек

    meeting = Pipeline(cfg, asr=TornAsr(), diarizer=Enough(), log=lambda s: None).process(sd)
    assert [u["speaker"] for u in meeting["utterances"] if u["track"] == "system"] == \
           ["SPEAKER_00", "SPEAKER_01", "SPEAKER_00", "SPEAKER_01"] and meeting["notes"] == []

    db = VoiceDB(cfg.voices_path)
    db.add_sample("Иван", [0.0, 1.0, 0.0], "old", 60)                              # голос известен — тоже не обрывок
    db.save()
    meeting = Pipeline(cfg, asr=TornAsr(), diarizer=TornDiar(), log=lambda s: None).process(sd, force=True)
    assert meeting["speakers"]["SPEAKER_01"]["status"] == "matched" and meeting["notes"] == []
    assert [u["speaker"] for u in meeting["utterances"] if u["track"] == "system"][1] == "SPEAKER_01"

    cfg.speakers.glue_low_speech_s = 0                                             # выключено в настройках
    cfg.voices_path.unlink()
    meeting = Pipeline(cfg, asr=TornAsr(), diarizer=TornDiar(), log=lambda s: None).process(sd, force=True)
    assert "SPEAKER_01" in meeting["speakers"] and meeting["notes"] == []


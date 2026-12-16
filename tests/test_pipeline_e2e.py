"""Сквозной прогон с подставными ASR и диаризацией на синтетических WAV."""
from meetscribe.models import Turn, Word
from meetscribe.diarize import DiarizationResult
from meetscribe.pipeline import Pipeline
from meetscribe.status import read_status
from meetscribe.util import read_json
from meetscribe.voices import VoiceDB

from conftest import make_wav


class FakeAsr:
    name = "fake"

    def __init__(self):
        self.calls = []

    def transcribe(self, wav, glossary, language):
        self.calls.append(wav.name)
        if "mic" in wav.name:
            return [Word(0.5, 1.0, "Привет"), Word(1.1, 1.6, "всем."), Word(8.0, 8.5, "Согласен.")]
        return [Word(2.0, 2.4, "Здравствуйте."), Word(2.5, 3.0, "Начнём"), Word(5.0, 5.5, "Давайте"),
                Word(5.6, 6.0, "дедлайн"), Word(6.1, 6.5, "обсудим")]


class FakeDiar:
    def diarize(self, wav):
        return DiarizationResult(
            turns=[Turn(1.9, 3.1, "SPEAKER_00"), Turn(4.9, 6.6, "SPEAKER_01")],
            embeddings={"SPEAKER_00": [1.0, 0.0, 0.0], "SPEAKER_01": [0.0, 1.0, 0.0]},
            speech_s={"SPEAKER_00": 21.0, "SPEAKER_01": 37.0},   # меньше 10 с — это уже «мало речи»
        )


def setup(cfg):
    sd = cfg.recordings_dir / "2026-12-03_1530"
    sd.mkdir(parents=True)
    make_wav(sd / "mic.wav", 10, 300)
    make_wav(sd / "system.wav", 10, 600)
    return sd


def test_full_run_and_naming(cfg):
    sd = setup(cfg)
    db = VoiceDB(cfg.voices_path)
    db.add_sample("Иван", [0.0, 1.0, 0.0], "old", 60)       # SPEAKER_01 должен опознаться как Иван
    db.save()

    asr = FakeAsr()
    meeting = Pipeline(cfg, asr=asr, diarizer=FakeDiar(), log=lambda s: None).process(sd)

    assert (sd / "2026-12-03_1530.mp3").stat().st_size > 1000
    txt = (sd / "2026-12-03_1530.txt").read_text(encoding="utf-8")
    assert "[00:00] Матвей: Привет всем." in txt
    assert "Спикер 1: Здравствуйте. Начнём" in txt
    assert "Иван: Давайте дедлайн обсудим" in txt
    assert meeting["speakers"]["SPEAKER_01"]["status"] == "matched"
    assert meeting["speakers"]["SPEAKER_00"]["status"] == "unknown"
    assert [u["text"] for u in meeting["utterances"]][0] == "Привет всем."
    assert read_status(sd)["state"] == "done" and read_status(sd)["unknown_speakers"] == 1
    assert read_json(sd / "speakers.json")["SPEAKER_00"]["embedding"] == [1.0, 0.0, 0.0]
    assert not (sd / "_work").exists()
    assert asr.calls == ["mic16.wav", "system16.wav"]

    # повторный запуск без --force ничего не делает
    asr.calls.clear()
    Pipeline(cfg, asr=asr, diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert asr.calls == []

    # называем неопознанного: имя в стенограмме + отпечаток в базе
    from meetscribe.naming import name_speaker
    name_speaker(sd, "Спикер 1", "Мария", cfg.voices_path, min_speech_s=1)
    assert "Мария: Здравствуйте." in (sd / "2026-12-03_1530.txt").read_text(encoding="utf-8")
    assert VoiceDB.load(cfg.voices_path).names() == ["Иван", "Мария"]


def test_silent_system_track_is_skipped(cfg):
    sd = cfg.recordings_dir / "2026-12-03_1600"
    sd.mkdir(parents=True)
    make_wav(sd / "mic.wav", 5, 300)
    make_wav(sd / "system.wav", 5, silent=True)
    asr = FakeAsr()
    m = Pipeline(cfg, asr=asr, diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert asr.calls == ["mic16.wav"]
    assert any("system пуста" in n for n in m["notes"])
    assert list(m["speakers"]) == ["SELF"]


def test_error_status_and_no_raw_deletion(cfg):
    sd = cfg.recordings_dir / "2026-12-03_1700"
    sd.mkdir(parents=True)
    make_wav(sd / "mic.wav", 3, 300)

    class Boom(FakeAsr):
        def transcribe(self, *a, **k):
            raise RuntimeError("модель не загрузилась")

    import pytest
    with pytest.raises(RuntimeError):
        Pipeline(cfg, asr=Boom(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    st = read_status(sd)
    assert st["state"] == "error" and "модель" in st["message"]
    assert (sd / "mic.wav").exists() and not (sd / "_work").exists()


def test_delete_raw_after_success(cfg):
    cfg.output.delete_raw = True
    sd = setup(cfg)
    Pipeline(cfg, asr=FakeAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert not (sd / "mic.wav").exists() and (sd / "2026-12-03_1530.mp3").exists()


def test_missing_tracks(cfg):
    import pytest
    sd = cfg.recordings_dir / "2026-12-03_1800"
    sd.mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        Pipeline(cfg, asr=FakeAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)


class RecordingDiar(FakeDiar):
    def __init__(self):
        self.calls = []

    def diarize(self, wav):
        self.calls.append(wav.name)
        return super().diarize(wav)


def test_loudness_is_levelled_only_in_the_copy_for_recognition(cfg, monkeypatch):
    from dataclasses import replace

    from meetscribe import audio

    sd = setup(cfg)
    before = {t: (sd / f"{t}.wav").read_bytes() for t in ("mic", "system")}
    on = replace(cfg, asr=replace(cfg.asr, normalize="dynaudnorm"))
    asr, diar = FakeAsr(), RecordingDiar()
    meeting = Pipeline(on, asr=asr, diarizer=diar, log=lambda s: None).process(sd)
    assert asr.calls == ["mic16.dynaudnorm.wav", "system16.dynaudnorm.wav"]     # распознаётся выровненная копия
    assert diar.calls == ["system16.wav"]                 # голоса — по обычному звуку, как образцы в базе голосов
    assert "распознавание шло по копии звука с выровненной громкостью (dynaudnorm)" in meeting["notes"]
    assert {t: (sd / f"{t}.wav").read_bytes() for t in ("mic", "system")} == before     # сами записи не тронуты
    assert [u["text"] for u in meeting["utterances"]][0] == "Привет всем."

    # выровнять не получилось — встреча распознаётся как раньше
    real = audio.to_asr_wav

    def broken(src, dst, normalize="off", **kw):
        if normalize != "off":
            raise audio.AudioError("конвертер не знает такого фильтра")
        return real(src, dst, normalize, **kw)

    monkeypatch.setattr(audio, "to_asr_wav", broken)
    asr2 = FakeAsr()
    again = Pipeline(on, asr=asr2, diarizer=RecordingDiar(), log=lambda s: None).process(sd, force=True)
    assert asr2.calls == ["mic16.wav", "system16.wav"]
    assert sum("выровнять не удалось" in n for n in again["notes"]) == 2
    assert not any("выровненной" in n for n in again["notes"])
    assert [u["text"] for u in again["utterances"]][0] == "Привет всем."

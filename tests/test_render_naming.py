import json

import pytest

from meetscribe.naming import NamingError, name_speaker
from meetscribe.render import display_name, fmt_ts, render_txt, resolve_key
from meetscribe.util import read_json, write_json_atomic
from meetscribe.voices import VoiceDB


def meeting():
    return {
        "session": "2026-12-03_1530", "started_at": "2026-12-03T15:30:00+01:00", "duration_s": 125,
        "speakers": {
            "SELF": {"name": "Андрей", "status": "self"},
            "SPEAKER_00": {"name": "Иван", "status": "matched", "score": 0.82, "candidate": "Иван"},
            "SPEAKER_01": {"name": None, "status": "uncertain", "score": 0.58, "candidate": "Пётр"},
            "SPEAKER_02": {"name": None, "status": "unknown", "score": 0.1, "candidate": None},
        },
        "utterances": [
            {"start": 5, "end": 8, "speaker": "SELF", "text": "Привет", "track": "mic"},
            {"start": 9, "end": 12, "speaker": "SPEAKER_00", "text": "Здравствуйте", "track": "system"},
            {"start": 13, "end": 15, "speaker": "SPEAKER_01", "text": "Добрый день", "track": "system"},
            {"start": 3700, "end": 3705, "speaker": "SPEAKER_02", "text": "Пока", "track": "system"},
        ],
    }


def test_fmt_ts():
    assert fmt_ts(5) == "00:05" and fmt_ts(125) == "02:05" and fmt_ts(3725) == "1:02:05"


def test_display_names():
    sp = meeting()["speakers"]
    assert display_name(sp, "SELF") == "Андрей"
    assert display_name(sp, "SPEAKER_00") == "Иван"
    assert display_name(sp, "SPEAKER_01") == "Пётр? (58%)"
    assert display_name(sp, "SPEAKER_02") == "Спикер 3"


def test_render_txt():
    txt = render_txt(meeting())
    assert "[00:05] Андрей: Привет" in txt
    assert "[00:13] Пётр? (58%): Добрый день" in txt
    assert "[1:01:40] Спикер 3: Пока" in txt
    assert "близость 82%" in txt


def test_resolve_key():
    sp = meeting()["speakers"]
    assert resolve_key(sp, "SPEAKER_02") == "SPEAKER_02"
    assert resolve_key(sp, "Спикер 3") == "SPEAKER_02"
    assert resolve_key(sp, "1") == "SPEAKER_00"
    assert resolve_key(sp, "спикер 9") is None


def _setup(tmp_path, speech=40.0):
    sd = tmp_path / "rec" / "2026-12-03_1530"
    write_json_atomic(sd / "2026-12-03_1530.json", meeting())
    write_json_atomic(sd / "speakers.json", {"SPEAKER_02": {"embedding": [1, 0, 0], "speech_s": speech}})
    return sd


def test_name_speaker_updates_everything(tmp_path):
    sd = _setup(tmp_path)
    vp = tmp_path / "voices" / "voices.json"
    res = name_speaker(sd, "Спикер 3", "Мария", vp)
    assert res["warnings"] == [] and res["samples_in_db"] == 1
    assert VoiceDB.load(vp).names() == ["Мария"]
    m = read_json(sd / "2026-12-03_1530.json")
    assert m["speakers"]["SPEAKER_02"]["name"] == "Мария"
    assert "[1:01:40] Мария: Пока" in (sd / "2026-12-03_1530.txt").read_text(encoding="utf-8")


def test_name_speaker_short_speech_warns(tmp_path):
    sd = _setup(tmp_path, speech=5.0)
    res = name_speaker(sd, "SPEAKER_02", "Мария", tmp_path / "v.json", min_speech_s=15)
    assert any("мало речи" in w for w in res["warnings"])


def test_name_speaker_errors(tmp_path):
    sd = _setup(tmp_path)
    with pytest.raises(NamingError):
        name_speaker(sd, "SPEAKER_99", "X", tmp_path / "v.json")
    with pytest.raises(NamingError):
        name_speaker(sd, "SELF", "X", tmp_path / "v.json")
    with pytest.raises(NamingError):
        name_speaker(sd, "SPEAKER_02", "  ", tmp_path / "v.json")
    with pytest.raises(NamingError):
        name_speaker(tmp_path / "rec" / "нет", "SPEAKER_02", "X", tmp_path / "v.json")


def test_name_speaker_without_embedding(tmp_path):
    sd = _setup(tmp_path)
    (sd / "speakers.json").write_text("{}", encoding="utf-8")
    res = name_speaker(sd, "SPEAKER_02", "Мария", tmp_path / "v.json")
    assert res["samples_in_db"] is None and res["warnings"]

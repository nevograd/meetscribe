"""Разбор результата Whisper и отбраковка негодных отпечатков — без моделей."""
import math

from meetscribe.asr.whisper_mlx import words_from_result
from meetscribe.cli import main
from meetscribe.diarize import usable_embedding


def _res(*words):
    return {"segments": [{"words": [{"word": w, "start": s, "end": e, "probability": 0.9} for w, s, e in words]}]}


def test_hyphen_tail_is_glued_back():
    # так приходит от mlx-whisper 0.4.3: «Нью» + «-Йорком»
    words = words_from_result(_res((" Нью", 1.0, 1.4), (" -Йорком,", 1.4, 2.0), (" сроки", 2.1, 2.5)))
    assert [w.text for w in words] == ["Нью-Йорком,", "сроки"]
    assert (words[0].start, words[0].end) == (1.0, 2.0)


def test_decimal_and_percent_tails_are_glued_back():
    words = words_from_result(_res((" 3", 0.0, 0.2), (" ,5", 0.2, 0.5), (" секунды", 0.6, 1.0),
                                   (" для", 1.1, 1.2), (" 95", 1.3, 1.6), (" %", 1.6, 1.8), (" запросов.", 1.9, 2.4)))
    assert [w.text for w in words] == ["3,5", "секунды", "для", "95%", "запросов."]


def test_punctuation_after_word_is_not_glued():
    # «.5» и «%» после обычного слова — не хвост числа
    words = words_from_result(_res((" этап", 0.0, 0.3), (" .5", 0.4, 0.6), (" рост", 0.7, 0.9), (" %", 1.0, 1.1)))
    assert [w.text for w in words] == ["этап", ".5", "рост", "%"]


def test_dash_as_punctuation_is_kept():
    words = words_from_result(_res((" UFO", 0.0, 0.5), (" - это", 0.6, 1.0), (" -", 1.1, 1.2), (" срок", 1.3, 1.6)))
    assert [w.text for w in words] == ["UFO", "- это", "-", "срок"]


def test_empty_words_and_segments_without_words():
    assert words_from_result({"segments": [{"words": None}, {}]}) == []
    assert words_from_result({}) == []
    assert [w.text for w in words_from_result(_res(("  ", 0.0, 0.1), (" -то", 0.2, 0.3)))] == ["-то"]


def test_usable_embedding():
    assert usable_embedding([0.1, -0.2, 0.0])
    assert not usable_embedding([])
    assert not usable_embedding([0.0, 0.0, 0.0])          # библиотека диаризации дополняет нулями «лишних» спикеров
    assert not usable_embedding([0.1, math.nan, 0.2])
    assert not usable_embedding([0.1, math.inf, 0.2])


def test_doctor_optional_module_does_not_fail(cfg, monkeypatch, capsys):
    """Отсутствие необязательного parakeet_mlx не должно делать doctor «красным»."""
    import importlib.util
    import shutil

    import meetscribe.diarize as diarize

    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "parakeet_mlx" else (real_find_spec("json")))
    monkeypatch.setattr(diarize, "model_token", lambda: "x")

    class _Mps:
        @staticmethod
        def is_available():
            return True

    class _Torch:
        class backends:
            mps = _Mps

    import sys
    monkeypatch.setitem(sys.modules, "torch", _Torch)
    rc = main(["--config", str(cfg.root / "config.toml"), "doctor"])
    out = capsys.readouterr().out
    assert "[--] python-модуль parakeet_mlx" in out
    assert "[НЕТ]" not in out
    assert rc == 0

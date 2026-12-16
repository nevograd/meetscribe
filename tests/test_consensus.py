"""Оценка систем распознавания без эталона: нормализация, расстояния, решение для трёх и более систем, окна."""
import csv
import random

import pytest

from meetscribe import asrbench, bench, consensus
from meetscribe import glossary as gloss
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.glossary import Glossary, Term
from meetscribe.models import Word
from meetscribe.util import read_json

from conftest import make_wav


def test_normalization_drops_noise_and_canonicalizes_terms():
    table = consensus.canonical(Glossary([Term("Pelican", ("пеликен", "пиликан")), Term("8Wave", ("эйт вейв",)),
                                          Term("апельсин", ("апельсын",))]))
    assert consensus.normalize("Ну, вот — Пеликен ещё, э-э, не готов!", table) == ["pelican", "еще", "не", "готов"]
    assert consensus.normalize("в пеликене и в пиликана", table) == ["в", "pelican", "и", "в", "pelican"]
    assert consensus.normalize("Эйт-вейв как бы работает", table) == ["8wave", "работает"]
    assert consensus.normalize("апельсыну, так сказать, рады", table) == ["апельсин", "рады"]
    assert consensus.normalize("Pelican готов") == ["pelican", "готов"]                 # без глоссария — только слова
    assert consensus.normalize("") == [] and consensus.canonical(None) == {}


def test_distance_is_symmetric_share_of_edits():
    a, b = "раз два три четыре".split(), "раз два пять четыре".split()
    assert consensus.edits(a, b) == 1 and consensus.distance(a, b) == consensus.distance(b, a) == 0.25
    assert consensus.distance(a, a) == 0.0 and consensus.distance([], []) == 0.0
    assert consensus.distance(a, []) == 2.0                                            # 4 правки на среднюю длину 2


def test_three_systems_closed_form():
    d = {("gigaam", "parakeet"): 0.30, ("gigaam", "whisper"): 0.34, ("parakeet", "whisper"): 0.40}
    e = consensus.estimate(d)
    assert e["gigaam"] == pytest.approx((0.30 + 0.34 - 0.40) / 2)
    assert e["parakeet"] == pytest.approx((0.30 + 0.40 - 0.34) / 2)
    assert e["whisper"] == pytest.approx((0.34 + 0.40 - 0.30) / 2)
    for (x, y), v in d.items():
        assert e[x] + e[y] == pytest.approx(v)                                          # три уравнения — решение точное
    with pytest.raises(ValueError, match="не меньше трёх"):
        consensus.estimate({("a", "b"): 0.1})
    with pytest.raises(ValueError, match="нет расстояния"):
        consensus.estimate({("a", "b"): 0.1, ("b", "c"): 0.1, ("c", "d"): 0.1})


def test_four_systems_least_squares_recovers_errors():
    true = {"a": 0.05, "b": 0.12, "c": 0.20, "d": 0.08}
    names = sorted(true)
    exact = {(x, y): true[x] + true[y] for i, x in enumerate(names) for y in names[i + 1:]}
    e = consensus.estimate(exact)
    assert all(e[n] == pytest.approx(true[n]) for n in names)
    noisy = dict(exact)
    noisy[("a", "b")] += 0.02                                                           # шесть уравнений на четыре неизвестных
    e = consensus.estimate(noisy)
    assert all(abs(e[n] - true[n]) < 0.02 for n in names)
    residual = sum((e[x] + e[y] - v) ** 2 for (x, y), v in noisy.items())
    for n in names:                                                                     # это минимум: сдвиг любой оценки хуже
        for step in (-0.003, 0.003):
            moved = {**e, n: e[n] + step}
            assert sum((moved[x] + moved[y] - v) ** 2 for (x, y), v in noisy.items()) > residual


def test_estimate_on_simulated_independent_errors():
    """Три «системы» портят один текст независимо с известной долей ошибок — оценка её находит."""
    rnd = random.Random(7)
    truth = [f"слово{rnd.randrange(400)}" for _ in range(3000)]

    def corrupt(rate):
        return [f"ошибка{rnd.randrange(10 ** 6)}" if rnd.random() < rate else w for w in truth]

    rates = {"gigaam": 0.05, "parakeet": 0.15, "whisper": 0.10}
    res = consensus.evaluate({name: corrupt(rate) for name, rate in rates.items()})
    assert res["base"] == ["gigaam", "parakeet", "whisper"] and len(res["distance"]) == 3
    for name, rate in rates.items():
        assert abs(res["error"][name] - rate) < 0.02


def test_variant_is_scored_in_place_of_its_model():
    rnd = random.Random(3)
    truth = [f"слово{rnd.randrange(300)}" for _ in range(2000)]

    def corrupt(src, rate):
        return [f"ошибка{rnd.randrange(10 ** 6)}" if rnd.random() < rate else w for w in src]

    gigaam = corrupt(truth, 0.10)
    fixed = [t if g != t and rnd.random() < 0.5 else g for g, t in zip(gigaam, truth)]   # вариант исправил половину ошибок
    texts = {"gigaam": gigaam, "gigaam+glossary": fixed, "parakeet": corrupt(truth, 0.12), "whisper": corrupt(truth, 0.12)}
    res = consensus.evaluate(texts, {"gigaam+glossary": "gigaam"})
    assert res["base"] == ["gigaam", "parakeet", "whisper"]                             # вариант в уравнения не входит
    assert "gigaam+glossary|parakeet" in res["distance"] and "gigaam+glossary|gigaam" not in res["distance"]
    assert res["error"]["gigaam+glossary"] < res["error"]["gigaam"] - 0.03
    two = consensus.evaluate({"gigaam": gigaam, "parakeet": texts["parakeet"]})
    assert two["error"] == {} and len(two["distance"]) == 1                             # двух систем мало — только расстояние


def test_windows_cover_meeting_evenly():
    w = consensus.windows(3960, 4, 300)                                                 # 66 минут, четыре окна по 5 минут
    assert len(w) == 4 and all(b - a == 300 for a, b in w) and w[0][0] >= 30 and w[-1][1] <= 3930
    gaps = [w[i + 1][0] - w[i][1] for i in range(3)]
    assert max(gaps) - min(gaps) < 1 and min(gaps) > 0
    assert consensus.windows(700, 4, 300) == [(40.0, 340.0), (360.0, 660.0)]            # на четыре окна встречи не хватает
    assert consensus.windows(200, 4, 300) == [(0.0, 200)] and consensus.windows(0, 4, 300) == []


def test_spread_over_windows():
    s = consensus.spread([0.10, 0.14, 0.12, None])
    assert s["n"] == 3 and s["mean"] == pytest.approx(0.12) and s["std"] == pytest.approx(0.02)
    assert (s["min"], s["max"]) == (0.10, 0.14)
    assert consensus.spread([0.2])["std"] == 0.0 and consensus.spread([])["mean"] is None
    assert consensus.LIMITS[0].startswith("Ограничения") and len(consensus.LIMITS) >= 5


# ---- бенчмарк без эталона на подставных моделях ------------------------------------------------------------

BASE = "сегодня смотрим пеликен и волнат потом сводим таблицу сортов и пишем отчёт для всех".split()


class WindowAsr:
    """Подставная модель: у каждой свои ошибки в одном и том же тексте; на выровненном звуке — на одну меньше."""
    wrong = {"gigaam": {1: "смотри", 9: "пишут"}, "parakeet": {5: "патом"}, "whisper_mlx": {2: "пеликан", 7: "сартов", 12: "вас"}}

    def __init__(self, backend, seen):
        self.backend, self.seen = backend, seen

    def transcribe(self, wav, hints, language):
        self.seen.append((self.backend, wav.name))
        words = list(BASE)
        for i, bad in self.wrong[self.backend].items():
            words[i] = bad
        return [Word(0.5 + i, 0.9 + i, w) for i, w in enumerate(words)]


@pytest.fixture
def talk(tmp_path):
    (tmp_path / "config.toml").write_text('[paths]\nrecordings = "rec"\nvoices = "voices/voices.json"\n', encoding="utf-8")
    sd = tmp_path / "rec" / "2026-12-03_1530"
    sd.mkdir(parents=True)
    make_wav(sd / "system.wav", 100)
    make_wav(sd / "mic.wav", 100, silent=True)                  # мёртвый микрофон: дорожка пропускается, как в конвейере
    return load_config(tmp_path / "config.toml"), sd


def test_systems_are_scored_without_a_reference_on_several_windows(talk):
    cfg, sd = talk
    g = gloss.loads("terms:\n  - canonical: Pelican\n    aliases: [пеликен]\n  - canonical: walnut\n    aliases: [волнат]\n")
    seen, loaded = [], []

    def backend_for(asr_cfg):
        loaded.append(asr_cfg.backend)
        return WindowAsr(asr_cfg.backend, seen)

    res = asrbench.run(cfg, asrbench.even_plan(sd, 2, 18.0), g,
                       ["gigaam", "gigaam+glossary", "gigaam+norm", "parakeet", "whisper"], cfg.root / "out",
                       log=lambda m: None, backend_for=backend_for)
    assert loaded == ["gigaam", "gigaam", "parakeet", "whisper_mlx"]         # модель грузится на каждый свой прогон один раз
    assert len(res["windows"]) == 2 and res["windows"][0]["from"] >= 30 and res["enough_models"]
    assert {b for b, _ in seen} == {"gigaam", "parakeet", "whisper_mlx"} and all(n.startswith("system_") for _, n in seen)
    est = {name: r["estimate"]["mean"] for name, r in res["systems"].items()}
    # ошибки независимы и известны: 2, 1 и 3 слова из 14 — оценка их восстанавливает
    assert est["gigaam"] == pytest.approx(2 / 14, abs=0.001) and est["parakeet"] == pytest.approx(1 / 14, abs=0.001)
    assert est["whisper"] == pytest.approx(3 / 14, abs=0.001)
    assert est["gigaam+glossary"] == est["gigaam"] and est["gigaam+norm"] == est["gigaam"]   # те же слова на месте модели
    assert res["systems"]["gigaam"]["windows"] == [est["gigaam"]] * 2 and res["systems"]["gigaam"]["estimate"]["std"] == 0
    assert res["systems"]["gigaam+glossary"]["model"] == "gigaam" and res["normalize"] == "dynaudnorm"
    assert res["distances"]["gigaam|parakeet"]["mean"] == pytest.approx(3 / 14, abs=0.001)
    out = cfg.root / "out"
    assert "Pelican и walnut" in (out / "hyp_gigaam_glossary_w1.txt").read_text(encoding="utf-8")
    assert "пеликен" in (out / "hyp_gigaam_w2.txt").read_text(encoding="utf-8")
    rows = list(csv.reader(open(out / "bench_consensus.csv", encoding="utf-8")))
    assert rows[0][:3] == ["system", "model", "error_mean"] and len(rows) == 6 and (out / "bench_distances.csv").exists()
    text = asrbench.report(res)
    assert "оценка ошибки" in text and "14.3%" in text and consensus.LIMITS[0] in text and "gigaam ↔ parakeet" in text
    assert read_json(out / "bench_consensus.json")["limits"] == list(consensus.LIMITS)


def test_two_models_give_only_distances_and_a_failed_model_is_reported(talk):
    cfg, sd = talk
    g = gloss.loads("")

    def backend_for(asr_cfg):
        if asr_cfg.backend == "parakeet":
            raise RuntimeError("модель не скачана")
        return WindowAsr(asr_cfg.backend, [])

    res = asrbench.run(cfg, asrbench.even_plan(sd, 1, 20.0), g, ["gigaam", "parakeet", "whisper"], cfg.root / "out",
                       log=lambda m: None, backend_for=backend_for)
    assert "модель не скачана" in res["systems"]["parakeet"]["error"] and not res["enough_models"]
    assert res["systems"]["gigaam"]["estimate"]["mean"] is None              # двух моделей для оценки мало
    assert res["distances"]["gigaam|whisper"]["mean"] == pytest.approx(5 / 14, abs=0.001)
    text = asrbench.report(res)
    assert "нужны тексты трёх разных моделей" in text and "ошибка: RuntimeError" in text
    with pytest.raises(bench.BenchError, match="неизвестная система"):
        asrbench.run(cfg, asrbench.even_plan(sd, 1, 20.0), g, ["whisper_prompt"], cfg.root / "out")


def test_bench_command_without_reference(talk, capsys, monkeypatch):
    cfg, sd = talk
    from meetscribe import asr
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + "[queue]\nisolate = false\n", encoding="utf-8")
    monkeypatch.setattr(asr, "get_backend", lambda asr_cfg: WindowAsr(asr_cfg.backend, []))
    code = main(["--config", str(cfg.root / "config.toml"), "bench", "--audio", str(sd), "--systems",
                 "gigaam,parakeet,whisper", "--windows", "2", "--window-min", "0.3", "--out", str(cfg.root / "o")])
    out = capsys.readouterr().out
    assert code == 0 and "оценка ошибки" in out and "Ограничения оценки без эталона" in out and "bench_consensus.csv" in out
    assert main(["--config", str(cfg.root / "config.toml"), "bench", "--systems", "gigaam"]) == 1      # нет ни записи, ни эталона

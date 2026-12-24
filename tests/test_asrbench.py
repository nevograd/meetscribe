"""Сравнение моделей распознавания: протокол окон, кандидаты в своём окружении, термины, прямое сравнение. Без моделей."""
import csv
import json
import os
import sys
from collections import Counter

import pytest

from meetscribe import asrbench, trial
from meetscribe import glossary as gloss
from meetscribe.bench import BenchError
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.models import Word
from meetscribe.util import read_json

from test_pipeline_e2e import make_wav

GLOSSARY = "terms:\n  - canonical: Pelican\n    aliases: [пеликен]\n  - canonical: walnut\n    aliases: [волнат]\n"
TRUTH = "сегодня смотрим Pelican и walnut потом сводим таблицу сортов и пишем отчёт для всех".split()


class Asr:
    """Модель приложения пишет термины на слух и обрывает конец фразы; кандидат пишет их латиницей."""

    def __init__(self, backend):
        self.backend = backend

    def words(self):
        w = list(TRUTH)
        if self.backend == "gigaam":
            w[2], w[4] = "пеликен", "волнат"
            w = w[:10]
        elif self.backend == "parakeet":
            w[2] = "пеликен"
        elif self.backend == "whisper_mlx":
            w[7] = "табличку"
        return w

    def transcribe(self, wav, hints, language):
        return [Word(0.5 + i * 0.5, 0.9 + i * 0.5, w) for i, w in enumerate(self.words())]


@pytest.fixture
def talk(tmp_path, monkeypatch):
    monkeypatch.setenv("MEETSCRIBE_TRIAL", str(tmp_path / "trial"))
    (tmp_path / "config.toml").write_text('[paths]\nrecordings = "rec"\nvoices = "voices/voices.json"\n', encoding="utf-8")
    sd = tmp_path / "rec" / "2026-12-03_1530"
    sd.mkdir(parents=True)
    make_wav(sd / "system.wav", 60)
    make_wav(sd / "mic.wav", 60, silent=True)
    return load_config(tmp_path / "config.toml"), sd


def test_system_names():
    assert asrbench.parse_system("gigaam_v4_ctc_raw") == ("gigaam_v4_ctc_raw", False, False, None)
    assert asrbench.parse_system("gigaam_v4_rnnt+glossary+norm") == ("gigaam_v4_rnnt", True, True, None)
    assert asrbench.parse_system("gigaam+bias+glossary") == ("gigaam", True, False, (None, None))
    assert asrbench.parse_system("gigaam+bias-aliases@6") == ("gigaam", False, False, ("aliases", 6.0))
    for bad in ("gigaam+llm", "gigaam+norm+norm", "gigaam_v5", "gigaam+bias+bias@2", "gigaam+bias-all"):
        with pytest.raises(BenchError, match="неизвестная система"):
            asrbench.parse_system(bad)
    assert asrbench.parse_system("parakeet+bias@4") == ("parakeet", False, False, (None, 4.0))
    with pytest.raises(BenchError, match="только у"):
        asrbench.parse_system("whisper+bias")


def test_protocol_lists_recordings_and_windows(tmp_path):
    p = tmp_path / "protocol.yaml"
    p.write_text("recordings:\n  - audio: первая\n    windows: ['10:00-14:00', 1500-1740]\n"
                 "  - audio: вторая\n    decide: false\n    windows: [[0, 1080]]\n", encoding="utf-8")
    plan = asrbench.load_protocol(p, lambda name: tmp_path / name)
    assert plan[0] == {"audio": tmp_path / "первая", "windows": [(600.0, 840.0), (1500.0, 1740.0)], "decide": True}
    assert plan[1]["windows"] == [(0.0, 1080.0)] and plan[1]["decide"] is False
    for text, why in (("recordings: []", "список recordings"), ("recordings:\n  - audio: а", "нужны audio и windows"),
                      ("recordings:\n  - audio: а\n    windows: ['20-10']", "позже начала")):
        p.write_text(text, encoding="utf-8")
        with pytest.raises(BenchError, match=why):
            asrbench.load_protocol(p, lambda name: tmp_path / name)


def test_candidate_is_compared_with_the_current_model(talk):
    cfg, sd = talk
    plan = [{"audio": sd, "windows": [(0, 20), (20, 40)], "decide": True}, {"audio": sd, "windows": [(40, 60)], "decide": False}]
    seen = []
    res = asrbench.run(cfg, plan, gloss.loads(GLOSSARY), ["gigaam", "gigaam_v4_rnnt", "parakeet", "whisper"], cfg.root / "out",
                       log=lambda m: None, backend_for=lambda c: seen.append(c.backend) or Asr(c.backend))
    v3, v4 = res["systems"]["gigaam"], res["systems"]["gigaam_v4_rnnt"]
    assert v4["estimate"]["mean"] < v3["estimate"]["mean"] and v4["model"] == "gigaam_v4"
    # термины: каждый слышат все — по одному разу в окне, всего 6; модель приложения сама латиницей не пишет ни одного
    assert v3["terms"]["pool"] == 6 and v3["terms"]["found_before"] == 0 and v3["terms"]["found_after"] == 6
    assert v3["terms"]["latin_share"] == 0 and v4["terms"]["latin_share"] == 1.0 and v4["terms"]["recall_before"] == 1.0
    assert v3["terms"]["fixes"] == 6 and v3["terms"]["unconfirmed"] == 0
    against = res["against"][0]
    assert against["judges"] == ["parakeet", "whisper"] and against["third"] == "parakeet"
    assert (against["wins"], against["of"]) == (2, 2)                       # третье окно в счёт не идёт
    assert against["checks"]["windows"] and against["checks"]["terms"] and against["rule_met"] == against["checks"]["memory"]
    assert res["samples"]["current_alone"] == 3                             # оборванная фраза видна в каждом окне
    text = (cfg.root / "out" / "samples.md").read_text(encoding="utf-8")
    assert "один против двух" in text and "пишем отчет для всех" in text.replace("ё", "е")
    shown = asrbench.report(res)
    assert "gigaam_v4_rnnt против gigaam" in shown and "2 из 2 окон" in shown and "модели GigaAM одной линии" in shown
    assert "латиницей сразу" in shown and "отчёт" not in shown              # текста встречи в отчёте для экрана нет
    rows = list(csv.DictReader(open(cfg.root / "out" / "bench_consensus.csv", encoding="utf-8")))
    assert [r["system"] for r in rows] == ["gigaam", "gigaam_v4_rnnt", "parakeet", "whisper"] and rows[1]["terms_latin_share"] == "1.0"
    # повторный прогон берёт готовое, --fresh распознаёт заново
    seen.clear()
    asrbench.run(cfg, plan, gloss.loads(GLOSSARY), ["gigaam", "parakeet"], cfg.root / "out", log=lambda m: None,
                 backend_for=lambda c: seen.append(c.backend) or Asr(c.backend))
    assert seen == []
    asrbench.run(cfg, plan, gloss.loads(GLOSSARY), ["gigaam"], cfg.root / "out", log=lambda m: None, fresh=True,
                 backend_for=lambda c: seen.append(c.backend) or Asr(c.backend))
    assert seen == ["gigaam"]


def test_pool_needs_two_models_and_lonely_fix_is_listed():
    assert asrbench.pool_terms({"a": Counter(x=3), "b": Counter(x=1, y=2), "c": Counter()}) == Counter(x=1)
    utts = [{"track": "system", "start": 1.0}, {"track": "mic", "start": 5.0}, {"track": "mic", "start": 0.5}]
    assert asrbench.in_order(utts) == [2, 1, 0]                             # дорожка за дорожкой, внутри — по времени
    assert asrbench.duel({"a": ["раз", "два"], "b": ["раз", "три"], "j": ["раз", "два"]}, "a", "b", ["j"]) == 0.5


STUB = '''
import os, sys
import numpy as np
class _Vad:
    def segment_batch(self, waveforms, lens, rate, **kw):
        assert kw["max_speech_duration_s"] == 20.0
        return iter([iter([(0, rate), (2 * rate, 5 * rate)])])
def load_vad(name, providers=None):
    return _Vad()
class _Res:
    def __init__(self, text):
        self.text, self.tokens = text, [" " + w for w in text.split()]
        self.timestamps, self.logprobs = [0.1 * (i + 1) for i in range(len(self.tokens))], [0.0] * len(self.tokens)
class _Asr:
    def __init__(self, name):
        self.name = name
    def with_timestamps(self):
        return self
    def recognize(self, sounds, sample_rate):
        assert sample_rate == 16000 and [len(s) for s in sounds] == [16000, 48000]
        return [_Res("смотрим Pelican"), _Res("и walnut потом" if "e2e" in self.name else "и волнат потом")]
def load_model(name, path, providers=None):
    assert os.environ["HF_HUB_OFFLINE"] == "1" and os.path.isfile(os.path.join(path, "config.json"))
    return _Asr(name)
'''


def test_candidate_runs_in_its_own_environment(talk, monkeypatch):
    """Кандидат идёт отдельным процессом своим Python, без сети, по кускам речи, нарезанным как в приложении."""
    pytest.importorskip("numpy")
    cfg, sd = talk
    stub = cfg.root / "stub"
    stub.mkdir()
    (stub / "onnx_asr.py").write_text(STUB, encoding="utf-8")
    py = trial.python()
    py.parent.mkdir(parents=True)
    src = os.path.join(os.path.dirname(os.path.dirname(asrbench.__file__)))
    py.write_text(f'#!/bin/sh\nPYTHONPATH="{stub}:{src}" exec "{sys.executable}" "$@"\n', encoding="utf-8")
    py.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(py))                         # и нарезка — с подставным пакетом
    plan = [{"audio": sd, "windows": [(0, 20)], "decide": True}]
    run = lambda *s: asrbench.run(cfg, plan, gloss.loads(GLOSSARY), list(s), cfg.root / "out", log=lambda m: None)  # noqa: E731
    assert "не скачана" in run("gigaam_v4_rnnt")["systems"]["gigaam_v4_rnnt"]["error"]
    c = trial.get("gigaam_v4_rnnt")
    folder = trial.hub() / "models--istupakov--gigaam-v4-onnx" / "snapshots" / c.revision
    folder.mkdir(parents=True)
    for f in c.files:
        (folder / f).touch()
    assert trial.snapshot("gigaam_v4_rnnt") == folder and trial.snapshot("gigaam_v4_ctc") is None
    monkeypatch.setenv("MEETSCRIBE_CONFIG", str(cfg.root / "config.toml"))
    res = run("gigaam_v4_rnnt", "gigaam_v4_rnnt_raw", "gigaam_v4_ctc")
    e2e, raw = res["systems"]["gigaam_v4_rnnt"], res["systems"]["gigaam_v4_rnnt_raw"]
    assert "error" not in e2e, e2e.get("error")
    assert (e2e["terms"]["latin_written"], raw["terms"]["latin_written"]) == (2, 1) and e2e["run"]["peak_gb"] is not None
    assert "не скачана" in res["systems"]["gigaam_v4_ctc"]["error"]         # одна модель не срывает остальные
    saved = next((cfg.root / "out" / "cache").glob("gigaam_v4_rnnt_off_*.json"))
    first = read_json(saved)["windows"][0]
    assert first[0]["text"].startswith("смотрим Pelican") and first[-1]["start"] >= 0


def test_trial_lists_downloads_and_downloads_only_by_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MEETSCRIBE_TRIAL", str(tmp_path / "trial"))
    (tmp_path / "config.toml").write_text("", encoding="utf-8")
    conf = ["--config", str(tmp_path / "config.toml")]
    assert main(conf + ["trial"]) == 0
    text = capsys.readouterr().out
    for c in trial.CANDIDATES:
        assert c.id in text and c.repo in text and len(c.revision) == 40
    assert "не скачана" in text and "trial download" in text and not (tmp_path / "trial").exists()
    assert main(conf + ["trial", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["environment_ready"] is False
    calls = []

    class Done:
        returncode = 0

    def run(cmd, env=None):
        calls.append((cmd, env))
        if cmd[1] == "venv":
            trial.python().parent.mkdir(parents=True)
            trial.python().touch()
        elif env is not None:
            d = trial.hub() / ("models--" + cmd[3].replace("/", "--")) / "snapshots" / cmd[4]
            d.mkdir(parents=True, exist_ok=True)
            for f in cmd[6:]:
                (d / f).touch()
        return Done()

    monkeypatch.setattr(trial.shutil, "which", lambda name: "/bin/uv")
    trial.download(["gigaam_v4_ctc"], log=lambda m: None, run=run)
    assert [c[0][1] for c in calls[:2]] == ["venv", "pip"] and len(calls) == 3
    assert calls[2][0][4] == trial.get("gigaam_v4_ctc").revision and calls[2][1]["HF_HUB_CACHE"] == str(trial.hub())
    assert trial.snapshot("gigaam_v4_ctc") and trial.snapshot("gigaam_v4_rnnt") is None
    trial.download(["gigaam_v4_ctc"], log=lambda m: None, run=run)          # второй раз качать нечего
    assert len(calls) == 3
    with pytest.raises(trial.TrialError, match="неизвестная модель"):
        trial.download(["другая"], run=run)
    with pytest.raises(trial.TrialError, match="не названо"):
        trial.download([], run=run)


def test_words_of_a_segment_are_spread_over_its_time():
    from meetscribe.asr.qwen3 import spread_words

    w = spread_words("раз дваа", 10.0, 19.0)
    assert [x.text for x in w] == ["раз", "дваа"] and w[0].start == 10.0 and w[1].start == 14.0 and w[1].end == 19.0
    assert spread_words("", 0, 5) == []


class BiasedAsr(Asr):
    """GigaAM с подсветкой: правильное написание пишет сразу, но в одном окне вставляет термин лишний раз."""

    def __init__(self, backend):
        super().__init__(backend)
        self.bias, self.calls = None, 0

    def set_bias(self, phrases, weight):
        self.bias = (list(phrases), weight)
        return {"phrases": len(phrases), "weight": weight}

    def words(self):
        w = super().words()
        if self.bias and self.backend == "gigaam":
            w[2], w[4] = "Pelican", "walnut"
            self.calls += 1
            if self.calls == 1:
                w[7] = "walnut"                                    # лишний термин вместо обычного слова
        return w


def test_bias_is_measured_against_the_same_model_with_glossary(talk):
    cfg, sd = talk
    plan = [{"audio": sd, "windows": [(0, 20), (20, 40)], "decide": True}]
    made = []

    def backend_for(c):
        made.append(BiasedAsr(c.backend))
        return made[-1]

    systems = ["gigaam", "gigaam+glossary", "gigaam+bias-canonical@4+glossary", "parakeet", "whisper"]
    res = asrbench.run(cfg, plan, gloss.loads(GLOSSARY), systems, cfg.root / "out", log=lambda m: None,
                       backend_for=backend_for)
    assert [m.backend for m in made] == ["gigaam", "gigaam", "parakeet", "whisper_mlx"]   # два прогона GigaAM
    assert made[1].bias == (["Pelican", "walnut"], 4.0)
    biased = res["systems"]["gigaam+bias-canonical@4+glossary"]
    assert biased["bias"] == {"mode": "canonical", "phrases": 2, "weight": 4.0}
    assert biased["terms"]["recall_before"] == 1.0 and biased["terms"]["extra"] == 1
    assert res["systems"]["gigaam+glossary"]["terms"]["extra"] == 0
    c, = res["bias"]
    assert c["reference"] == "gigaam+glossary" and (c["wins"], c["losses"], c["of"]) == (0, 0, 2)
    assert c["outside"][0] > c["outside"][1]                       # вставка испортила обычный текст
    assert c["checks"] == {"windows": False, "outside": False, "extra": True} and not c["rule_met"]
    shown = asrbench.report(res)
    assert "против gigaam+glossary" in shown and "подсказку не включать" in shown and "вес 4, записей 2" in shown
    rows = list(csv.DictReader(open(cfg.root / "out" / "bench_consensus.csv", encoding="utf-8")))
    assert rows[2]["bias"] == "canonical@4:2" and rows[2]["terms_extra"] == "1"


class LoneTermAsr(BiasedAsr):
    """Whisper один пишет лишний термин — его «лишний» должен остаться лишним, кто бы ещё ни сыпал терминами."""

    def words(self):
        w = super().words()
        return w + ["Pelican"] if self.backend == "whisper_mlx" else w


class ChattyAsr(LoneTermAsr):
    """Подсказка, которую модель переписывает в ответ: термины сыплются и там, где их не говорили."""

    def words(self):
        w = super().words()
        return w + ["Pelican", "walnut"] * 4 if self.bias else w


def test_hint_that_pours_terms_is_not_a_judge_and_fails_the_rule(talk):
    cfg, sd = talk
    plan = [{"audio": sd, "windows": [(0, 20), (20, 40)], "decide": True}]
    systems = ["gigaam", "gigaam+bias-canonical@4", "parakeet", "whisper"]
    alone = asrbench.run(cfg, plan, gloss.loads(GLOSSARY), ["gigaam", "parakeet", "whisper"], cfg.root / "a",
                         log=lambda m: None, backend_for=lambda c: LoneTermAsr(c.backend))
    res = asrbench.run(cfg, plan, gloss.loads(GLOSSARY), systems, cfg.root / "b", log=lambda m: None,
                       backend_for=lambda c: ChattyAsr(c.backend))
    assert alone["systems"]["whisper"]["terms"]["extra"] >= 1
    for s in ("gigaam", "parakeet", "whisper"):                    # чужие «лишние» и «неподтверждённые» — как без неё
        for k in ("extra", "unconfirmed"):
            assert res["systems"][s]["terms"][k] == alone["systems"][s]["terms"][k], (s, k)
    c, = res["bias"]
    assert c["extra"][0] >= 10 and c["checks"]["extra"] is False and not c["rule_met"]
    assert "лишних терминов не вдвое больше — нет" in asrbench.report(res)


def test_window_past_the_end_of_the_recording_is_left_out(talk):
    cfg, sd = talk
    plan = [{"audio": sd, "windows": [(0, 20), (20, 40), (70, 90)], "decide": False}]
    said = []
    res = asrbench.run(cfg, plan, gloss.loads(GLOSSARY), ["gigaam", "parakeet", "whisper"], cfg.root / "out",
                       log=said.append, backend_for=lambda c: Asr(c.backend))
    assert res["empty_windows"] == [3] and res["systems"]["gigaam"]["windows"][2] is None
    assert res["systems"]["gigaam"]["estimate"]["n"] == 2                  # среднее — только по окнам с речью
    assert any("окно 3: ни одна система ничего не распознала" in m for m in said)
    shown = asrbench.report(res)
    assert "из них пустых (в оценку не идут): 3" in shown and "своих слов" in shown
    assert res["systems"]["gigaam"]["own_words"]["share"] is not None


def test_qwen_gets_glossary_terms_in_its_request(tmp_path, monkeypatch):
    """У Qwen3-ASR «+bias» — правильные написания терминов в запросе модели, без способа и веса."""
    assert asrbench.parse_system("qwen3_asr_0.6b+bias+glossary") == ("qwen3_asr_0.6b", True, False, ("context", None))
    for bad in ("qwen3_asr_0.6b+bias@3", "qwen3_asr_0.6b+bias-aliases", "whisper+bias", "gigaam_multilingual_v2+bias",
                "fluid_speech_pro+bias"):
        with pytest.raises(asrbench.BenchError):
            asrbench.parse_system(bad)
    g = gloss.loads(GLOSSARY + "  - canonical: Mango\nexceptions: [mango]\n")
    b = asrbench.bias_setup(None, g, ("context", None))
    assert b["mode"] == "context" and b["phrases"] == ["Pelican", "walnut"]             # исключения не идут
    assert asrbench._bias_label(b) == "context"

    from meetscribe.asr import qwen3

    asked = []

    class Session:
        def transcribe(self, sound, language=None, context=""):
            asked.append(context)
            return type("R", (), {"text": "смотрим Pelican", "truncated": False})()

    model = qwen3.Qwen3Asr(type("C", (), {"language": "ru"})())
    model._session = Session()
    monkeypatch.setattr(qwen3, "read_wav16", lambda wav: [0.0] * 16000 * 3)
    assert model.set_bias(b["phrases"], 0) == {"phrases": 2, "weight": 0.0, "chars": len("Pelican walnut")}
    words = model.transcribe_segments(tmp_path / "x.wav", [(0.0, 2.0)])
    assert asked == ["Pelican walnut"] and [w.text for w in words] == ["смотрим", "Pelican"]
    model.set_bias([], 0)
    model.transcribe_segments(tmp_path / "x.wav", [(0.0, 2.0)])
    assert asked[-1] == ""                                                    # подсказку можно снять


def test_words_nobody_else_wrote_are_counted():
    mine = "mango pelican walnut апельсин матвей созвон".split()
    others = ["mango pelican апельсин матвей".split(), "mango walnut апельсин".split()]
    assert asrbench.own_words(mine, others) == 1                              # «созвон» не написал никто
    assert asrbench.own_words(mine, []) == 0 and asrbench.own_words([], others) == 0


def test_new_candidates_are_described_and_not_downloaded(tmp_path, monkeypatch):
    from meetscribe.asr import get_backend
    from meetscribe.config import AsrCfg

    monkeypatch.setenv("MEETSCRIBE_TRIAL", str(tmp_path / "trial"))
    files = {"gigaam_multilingual_v2": "multilingual_v2_rnnt_encoder.onnx.data", "gigaam_dev": "encoder.int8.onnx",
             "fluid_speech_pro": "encoder-model.int8.onnx.data"}
    for name, weights in files.items():
        c = trial.get(name)
        assert trial.is_candidate(name) and len(c.revision) == 40 and weights in c.files
        assert not any(f.endswith(".py") for f in c.files)                  # код из репозитория модели не берём
        assert asrbench.parse_system(name + "+glossary") == (name, True, False, None)
        asr = get_backend(AsrCfg(backend=name))
        assert asr.name == name
        with pytest.raises(RuntimeError, match="не скачана"):
            asr._load_asr()
    from meetscribe import stages

    assert stages.need_gb("asr:" + asrbench._need("gigaam_multilingual_v2")) == 4.5       # полные веса: ждём больше памяти
    assert asrbench._need("gigaam_dev") == asrbench._need("gigaam_v4_rnnt") == "gigaam"
    # дообученные модели не должны «подтверждать» свою основу
    assert asrbench.BASES["gigaam_dev"][1] == asrbench.BASES["gigaam_v4_rnnt"][1]
    assert asrbench.BASES["fluid_speech_pro"][1] == asrbench.BASES["parakeet"][1]


def test_renamed_view_links_files_under_expected_names(tmp_path):
    from meetscribe.asr.gigaam import DEV_NAMES, renamed_view

    source = tmp_path / "model"
    source.mkdir()
    for old in DEV_NAMES.values():
        (source / old).write_text(old, encoding="utf-8")
    for _ in range(2):                                                      # повторный запуск не падает
        view = renamed_view(source, DEV_NAMES, tmp_path / "views" / "dev")
    assert {p.name for p in view.iterdir()} == set(DEV_NAMES)
    assert (view / "v4_rnnt_encoder.onnx").read_text(encoding="utf-8") == "encoder.int8.onnx"
    assert set(DEV_NAMES.values()) <= set(trial.get("gigaam_dev").files)


def test_parakeet_hint_boosts_listed_words_only():
    from meetscribe.asr.parakeet import Parakeet, plain_chars
    from meetscribe.config import AsrCfg

    assert plain_chars(" Ёж Pelican") == " еж pelican"                      # пробел остаётся: по нему граница слова
    model = Parakeet(AsrCfg(backend="parakeet"))
    assert model.set_bias([], 3.0) == {"phrases": 0, "weight": 3.0} and model._decoding is None
    assert model.set_bias(["Pelican"], 0.0)["phrases"] == 0 and model._decoding is None
    boost = pytest.importorskip("parakeet_mlx").boost
    model._model = type("M", (), {"vocabulary": ["▁Pel", "ican", "▁па", "м", "▁Ман", "го"]})()
    assert model.set_bias(["Pelican", "Манго"], 3.0) == {"phrases": 2, "weight": 3.0}
    machine = model._decoding.decoding.booster

    def gain(tokens):
        state, total = machine.start, 0.0
        for k in tokens:
            state, delta = boost.advance(machine, state, k)
            total += delta
        return round(total + boost.settle(machine, state), 3)

    assert gain([0, 1]) == 3.0 and gain([4, 5]) == 3.0 and gain([2, 3]) == 0.0

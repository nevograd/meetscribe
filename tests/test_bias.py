"""Подсветка терминов при распознавании GigaAM (asr/bias.py) — на игрушечном декодере с выдуманным словарём."""
from dataclasses import replace

import numpy as np
import pytest

from meetscribe import glossary as gloss
from meetscribe.asr import bias
from meetscribe.pipeline import Pipeline

from test_pipeline_e2e import FakeAsr, FakeDiar, setup

VOCAB = {0: " Pe", 1: "lican", 2: " Пе", 3: "ликан", 4: " и", 5: " манго", 6: ",", 7: "<blk>"}
BLANK = 7


class ToyModel:
    """Декодер с оценками из таблицы: {(кадр, сколько токенов этот путь уже написал на кадре): {токен: оценка}};
    остальное — «пусто». Счёт токенов на кадре живёт в состоянии — как у настоящей модели, оно своё у каждого пути."""
    _vocab = VOCAB
    _blank_idx = BLANK
    _max_tokens_per_step = 3

    def __init__(self, table):
        self.table = table

    def _create_state(self):
        return [-1, 0]

    def _decode(self, tokens, state, enc):
        frame = int(enc[0])
        k = state[1] if state[0] == frame else 0
        logits = np.full(len(VOCAB), -8.0)
        logits[BLANK] = 0.0
        for tok, value in self.table.get((frame, k), {}).items():
            logits[tok] = value
        return logits, -1, [frame, k + 1]

    def _decoding(self, *a, **kw):                 # цикл «пакета»: его подмена и проверяется
        raise AssertionError("должен работать цикл с подсветкой")


def run(model, frames: int) -> str:
    enc = np.arange(frames, dtype=np.float32)[None, :, None]
    (tokens, times, lps), = list(model._decoding(enc, np.array([frames]), need_logprobs=True))
    assert len(times) == len(tokens) == len(lps)
    return "".join(VOCAB[t] for t in tokens)


# кадр 0: модель слышит «Пеликан» увереннее, чем «Pelican»
HEARD = {(0, 0): {2: 3.0, 0: 2.0}, (0, 1): {3: 3.0, 1: 2.0}}


def plain(table, frames=3) -> str:
    m = ToyModel(table)
    m._decoding = bias.decoding(m, bias.build(VOCAB, BLANK, [], 3.0))       # без терминов — как цикл пакета
    return run(m, frames)


def biased(table, items, weight=3.0, frames=3) -> str:
    m = ToyModel(table)
    info = bias.attach(m, items, weight)
    assert info["phrases"] == len([x for x in items if "_" not in x])
    return run(m, frames)


def test_term_is_preferred_over_a_similar_spelling():
    assert plain(HEARD) == " Пеликан"
    assert biased(HEARD, ["Pelican"]) == " Pelican"
    assert biased(HEARD, ["Pelican"], weight=0.5) == " Пеликан"            # слабая подсветка не перебивает уверенность


def test_pause_does_not_become_a_term_and_unfinished_term_is_not_taken():
    quiet = {(0, 0): {0: -0.5}}                                           # «пусто» лучше: модель ничего не слышит
    assert plain(quiet) == "" and biased(quiet, ["Pelican"], weight=5) == ""
    other = {(0, 0): {2: 3.0, 0: 2.5}, (0, 1): {3: 3.0}}                  # после «Pe» продолжения термина не слышно
    assert biased(other, ["Pelican"], weight=10) == " Пеликан"


def test_started_term_is_finished_and_then_text_goes_on():
    cut = {(0, 0): {0: 3.0}, (0, 1): {1: -1.0}, (1, 0): {4: 2.0}, (1, 1): {5: 2.0}}
    assert plain(cut, 2) == " Pe и манго"                                 # без подсветки термин оборвался
    assert biased(cut, ["Pelican"], frames=2) == " Pelican и манго"
    assert biased({(0, 0): {0: 3.0}, (0, 1): {1: 3.0}, (0, 2): {6: 3.0}}, ["Pelican"], frames=1) == " Pelican,"


class CachingModel(ToyModel):
    """Как настоящая модель: выход декодера для последнего токена кладётся в сам список состояния и потом берётся
    оттуда. Оценки зависят от последнего токена: {(кадр, последний токен): {токен: оценка}}."""

    def _create_state(self):
        return [0, 0]

    def _decode(self, tokens, state, enc):
        if len(state) == 2:
            state[:] = (tokens[-1] if tokens else None, *state)
        logits = np.full(len(VOCAB), -8.0)
        logits[BLANK] = 0.0
        for tok, value in self.table.get((int(enc[0]), state[0]), {}).items():
            logits[tok] = value
        return logits, -1, [0, 0]


def test_tried_term_does_not_leak_into_the_plain_path():
    m = CachingModel({(0, None): {2: 3.0, 0: 2.0}, (0, 2): {3: 3.0}, (0, 0): {1: -0.5}})
    bias.attach(m, ["Pelican"], 1.0)                                      # термин пробуют, но он проигрывает
    assert run(m, 2) == " Пеликан" and m._bias_stats == {"tried": 1, "finished": 1, "taken": 0}


def test_attach_needs_a_transducer_and_can_be_switched_off():
    with pytest.raises(ValueError):
        bias.attach(object(), ["Pelican"], 3.0)
    m = ToyModel(HEARD)
    bias.attach(m, ["Pelican"], 3.0)
    assert "_decoding" in m.__dict__
    assert bias.attach(m, [], 3.0) == {"phrases": 0, "weight": 0.0} and "_decoding" not in m.__dict__
    assert bias.attach(ToyModel(HEARD), ["bonus_track"], 3.0)["phrases"] == 0      # «_» модель не пишет


def test_what_is_highlighted():
    g = gloss.loads("""\
terms:
  - canonical: Pelican
    aliases: [пеликен, пелик]
  - canonical: UFO
    aliases: [уфо]
  - canonical: 8Wave
    aliases: [эйт вейв, апельсин вейв]
  - canonical: Mango
    aliases: [манго]
people: [Матвей]
exceptions: [пеликен]
""")
    common = {"апельсин", "манго"}.__contains__
    assert bias.phrases(g, "canonical", common) == ["Pelican", "8Wave", "Mango"]         # UFO короче 4 знаков
    assert bias.phrases(g, "aliases", common) == ["пелик", "эйт вейв"]   # исключение, обычные слова и их начало — нет
    assert bias.phrases(g, "both", common) == ["Pelican", "пелик", "8Wave", "эйт вейв", "Mango"]
    assert bias.phrases(g, "off", common) == [] and "Матвей" not in bias.phrases(g, "both", common)
    with pytest.raises(ValueError):
        bias.phrases(g, "всё", common)


class BiasAsr(FakeAsr):
    name = "gigaam"

    def __init__(self, fail=False):
        super().__init__()
        self.fail, self.given = fail, []

    def set_bias(self, items, weight):
        if self.fail and items:
            raise RuntimeError("словарь модели не прочитался")
        self.given.append((list(items), weight))
        return {"phrases": len(items), "weight": weight}


def test_pipeline_turns_highlighting_on_and_falls_back_when_it_breaks(cfg):
    sd = setup(cfg)
    cfg.glossary_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.glossary_path.write_text("terms:\n  - canonical: Pelican\n  - canonical: Mango\n", encoding="utf-8")
    on = replace(cfg, asr=replace(cfg.asr, backend="gigaam", bias="canonical", bias_weight=2.5))
    asr = BiasAsr()
    meeting = Pipeline(on, asr=asr, diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert asr.given == [(["Pelican", "Mango"], 2.5)]                     # один раз на обе дорожки
    assert "распознавание с подсветкой терминов: 2 записей глоссария (canonical, вес 2.5)" in meeting["notes"]

    broken = BiasAsr(fail=True)
    on = replace(on, asr=replace(on.asr, bias_weight=2.0))               # другой вес — другой ключ шага: не из кэша
    again = Pipeline(on, asr=broken, diarizer=FakeDiar(), log=lambda s: None).process(sd, force=True)
    assert any(n.startswith("подсветка терминов не включилась (RuntimeError: словарь модели") for n in again["notes"])
    assert [u["text"] for u in again["utterances"]] == [u["text"] for u in meeting["utterances"]]   # текст есть

    off = Pipeline(cfg, asr=BiasAsr(), diarizer=FakeDiar(), log=lambda s: None)
    off.process(sd, force=True)
    assert off.asr.given == [] and off.bias_key() is None
    assert Pipeline(on, log=lambda s: None).bias_key() != Pipeline(
        replace(on, asr=replace(on.asr, bias_weight=4.0)), log=lambda s: None).bias_key()


def test_setting_accepts_the_switch_and_modes(cfg):
    from meetscribe.config import load_config
    from meetscribe.config_edit import ConfigEditError, set_value

    path = cfg.root / "config.toml"
    for value, want in (("true", "canonical"), ("aliases", "aliases"), ("false", "off")):   # «true» шлёт окно
        set_value(path, "asr.bias", value)
        assert load_config(path).asr.bias == want
    set_value(path, "asr.bias_weight", "4")
    assert load_config(path).asr.bias_weight == 4.0
    assert "bias" in (cfg.root / "config.local.toml").read_text(encoding="utf-8")         # личный файл, не общий
    for key, bad in (("asr.bias", "всё"), ("asr.bias_weight", "50")):
        with pytest.raises(ConfigEditError):
            set_value(path, key, bad)

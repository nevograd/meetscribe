"""GigaAM v3 e2e (Сбер) через onnx-asr: русская модель, текст сразу с пунктуацией и заглавными буквами.

Берём ONNX-версию (`istupakov/gigaam-v3-onnx`, вариант e2e_rnnt): ей не нужны ни torch, ни код из
репозитория модели — только onnxruntime. Считается на процессоре.

GigaAM обучена на коротких фразах, поэтому длинную запись режем по паузам (Silero VAD, куски до 20 с)
и распознаём по кускам. Модель отдаёт подслова и время, когда каждое из них «выпало» из декодера;
слова собирает words_from_tokens(). Глоссарий не используется. Язык — только русский.
"""
from __future__ import annotations

import math
from pathlib import Path

from ..config import AsrCfg
from ..models import Word

MODEL = "gigaam-v3-e2e-rnnt"                # имя модели в onnx-asr
MODEL_ID = "istupakov/gigaam-v3-onnx (v3_e2e_rnnt)"
MAX_SEGMENT_S = 20.0
TAIL_S = 0.24                               # сколько длится слово после своего последнего подслова
MIN_WORD_S = 0.02
PROVIDERS = ["CPUExecutionProvider"]
# знаки, которые модель иногда отдаёт отдельным «словом», а пишутся они слитно с предыдущим
_CLOSING = frozenset(".,?!:;…»)%\"'")


def words_from_tokens(tokens: list[str], timestamps: list[float], logprobs: list[float] | None = None,
                      offset: float = 0.0, end: float | None = None) -> list[Word]:
    """Слова с таймкодами из подслов модели.

    tokens — подслова, пробел в начале подслова означает начало нового слова («ра», «бо», «та», « идёт»).
    timestamps — время каждого подслова от начала куска, offset — начало куска в записи, end — его конец.
    Конца слова модель не сообщает: считаем, что слово длится до следующего, но не дольше TAIL_S после
    своего последнего подслова.
    """
    raw: list[dict] = []
    for i, tok in enumerate(tokens):
        if tok.startswith("<") and tok.endswith(">"):          # <unk>, <blk> и прочие служебные
            continue
        ts = offset + float(timestamps[i])
        for j, part in enumerate(tok.split(" ")):
            if j > 0 or not raw:
                raw.append({"text": "", "start": ts, "last": ts, "lp": []})
            if not part:
                continue
            cur = raw[-1]
            if not cur["text"]:
                cur["start"] = cur["last"] = ts
            cur["text"] += part
            if any(c.isalnum() for c in part):                  # знак препинания «выпадает» уже в паузе
                cur["last"] = ts
            if logprobs is not None:
                cur["lp"].append(float(logprobs[i]))
    merged: list[dict] = []
    for w in raw:
        if not w["text"]:
            continue
        if merged and all(c in _CLOSING for c in w["text"]):
            merged[-1]["text"] += w["text"]
            merged[-1]["lp"] += w["lp"]
        else:
            merged.append(w)
    words: list[Word] = []
    for i, w in enumerate(merged):
        stop = w["last"] + TAIL_S
        if i + 1 < len(merged):
            stop = min(stop, merged[i + 1]["start"])
        if end is not None:
            stop = min(stop, end)
        stop = max(stop, w["start"] + MIN_WORD_S)
        prob = round(math.exp(sum(w["lp"]) / len(w["lp"])), 3) if w["lp"] else None
        words.append(Word(round(w["start"], 2), round(stop, 2), w["text"], prob))
    return words


class GigaAM:
    name = "gigaam"
    model_id = MODEL_ID

    def __init__(self, cfg: AsrCfg):
        self.cfg = cfg
        self._model = None

    def _load(self):
        if self._model is None:
            import onnx_asr  # type: ignore

            # onnx-asr сначала ищет файлы в кэше Hugging Face и в сеть идёт, только если их там нет.
            asr = onnx_asr.load_model(MODEL, providers=PROVIDERS)
            vad = onnx_asr.load_vad("silero", providers=PROVIDERS)
            self._model = asr.with_vad(vad, max_speech_duration_s=MAX_SEGMENT_S).with_timestamps()
        return self._model

    def transcribe(self, wav: Path, glossary: list[str], language: str) -> list[Word]:
        words: list[Word] = []
        for seg in self._load().recognize(str(wav)):
            if not seg.tokens or seg.timestamps is None:
                continue
            words += words_from_tokens(seg.tokens, seg.timestamps, seg.logprobs, offset=seg.start, end=seg.end)
        return words

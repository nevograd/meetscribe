"""Parakeet TDT v3 через parakeet-mlx. 25 европейских языков, русский среди них.

Приложение глоссарий здесь не использует; подсказка терминами (set_bias) есть только в бенчмарке. Токены у
Parakeet — подслова: слово начинается с токена, у которого текст начинается с пробела (words_from_sentences).
"""
from __future__ import annotations

from pathlib import Path

from ..config import AsrCfg
from ..models import Word

DEFAULT_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
CHUNK_S = 120.0
OVERLAP_S = 15.0


def words_from_sentences(sentences) -> list[Word]:
    """Слова с таймкодами из result.sentences[].tokens[] (у токена: text, start, end, confidence)."""
    words: list[Word] = []
    text, start, end, conf = "", 0.0, 0.0, []

    def flush() -> None:
        nonlocal text, conf
        if text.strip():
            prob = round(sum(conf) / len(conf), 3) if conf else None
            words.append(Word(round(start, 2), round(max(end, start), 2), text.strip(), prob))
        text, conf = "", []

    for sent in sentences:
        for tok in sent.tokens:
            t = tok.text
            if t.startswith(" ") and text.strip():
                flush()
            if not text.strip():
                start = float(tok.start)
            text += t
            end = float(tok.end)
            c = getattr(tok, "confidence", None)
            if c is not None:
                conf.append(float(c))
    flush()
    return words


def plain_chars(text: str) -> str:
    """Для сравнения при подсказке: без регистра, «ё» = «е». Пробелы не трогаются — по ним видна граница слова."""
    return text.lower().replace("ё", "е")


class Parakeet:
    name = "parakeet"

    def __init__(self, cfg: AsrCfg):
        self.cfg = cfg
        # [asr] model в конфиге — это модель Whisper; свою Parakeet берёт оттуда, только если там parakeet
        self.model_id = cfg.model if "parakeet" in cfg.model else DEFAULT_MODEL
        self._model = None
        self._decoding = None                                  # настройки декодера с подсказкой, None — обычные

    def load(self) -> None:
        """Загрузить модель заранее — чтобы замер времени распознавания не включал загрузку."""
        self._load()

    def set_bias(self, items: list[str], weight: float) -> dict:
        """Подсказка терминами: beam-декодер parakeet-mlx добавляет вес словам из списка; пустой список или вес 0 —
        выключить. Подсказка не переносится между кусками записи. Ответ: {"phrases", "weight"}."""
        words = {plain_chars(" ".join(x.split())): float(weight) for x in items if x.strip()} if weight > 0 else {}
        if not words:
            self._decoding = None
        else:
            from parakeet_mlx import Beam, DecodingConfig, boost  # type: ignore

            machine = boost.prebind(plain_chars, boost.words(words))
            self._decoding = DecodingConfig(decoding=Beam(booster=boost.lift(machine, self._load().vocabulary)))
        return {"phrases": len(words), "weight": weight}

    def _load(self):
        if self._model is None:
            from parakeet_mlx import from_pretrained  # type: ignore

            from ..modelstore import local_snapshot

            # Если модель уже в кэше, отдаём папку: тогда parakeet-mlx не ходит в сеть вообще.
            local = local_snapshot(self.model_id)
            self._model = from_pretrained(str(local) if local else self.model_id)
        return self._model

    def transcribe(self, wav: Path, glossary: list[str], language: str) -> list[Word]:
        extra = {} if self._decoding is None else {"decoding_config": self._decoding}
        result = self._load().transcribe(str(wav), chunk_duration=CHUNK_S, overlap_duration=OVERLAP_S, **extra)
        return words_from_sentences(result.sentences)

"""Parakeet TDT v3 (NVIDIA) через parakeet-mlx. 25 европейских языков, русский среди них.

Глоссарий не используется. Токены у Parakeet — подслова: слово начинается с токена, у которого текст
начинается с пробела (words_from_sentences).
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


class Parakeet:
    name = "parakeet"

    def __init__(self, cfg: AsrCfg):
        self.cfg = cfg
        # [asr] model в конфиге — это модель Whisper; свою Parakeet берёт оттуда, только если там parakeet
        self.model_id = cfg.model if "parakeet" in cfg.model else DEFAULT_MODEL
        self._model = None

    def _load(self):
        if self._model is None:
            from parakeet_mlx import from_pretrained  # type: ignore

            from ..modelstore import local_snapshot

            # Если модель уже в кэше, отдаём папку: тогда parakeet-mlx не ходит в сеть вообще.
            local = local_snapshot(self.model_id)
            self._model = from_pretrained(str(local) if local else self.model_id)
        return self._model

    def transcribe(self, wav: Path, glossary: list[str], language: str) -> list[Word]:
        result = self._load().transcribe(str(wav), chunk_duration=CHUNK_S, overlap_duration=OVERLAP_S)
        return words_from_sentences(result.sentences)

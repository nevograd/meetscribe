"""Qwen3-ASR-0.6B через mlx-qwen3-asr: кандидат во вторые распознаватели, пока только в бенчмарке.

Текст пишет языковая модель, поэтому на шуме и тишине она может сочинять, а на длинном куске — зациклиться:
запись подаётся кусками речи (до 20 с, та же нарезка, что у GigaAM), а оборванные по длине ответы считаются
(`truncated`). Модель умеет брать фоновое знание из запроса: `set_bias` кладёт туда термины глоссария
(в бенчмарке — система `qwen3_asr_0.6b+bias`); всё остаётся на этом Mac. Время слов модель не сообщает — слова
раскладываются по куску равномерно: спикеров по таким таймкодам не расставить, для сравнения текстов этого хватает.
"""
from __future__ import annotations

from pathlib import Path

from ..config import AsrCfg
from ..models import Word
from .gigaam import RATE, read_wav16, speech_segments

MODEL_ID = "Qwen/Qwen3-ASR-0.6B"
LANGUAGES = {"ru": "Russian", "en": "English"}


def spread_words(text: str, start: float, end: float) -> list[Word]:
    """Слова куска, разложенные по его времени пропорционально длине."""
    parts = text.split()
    total = sum(len(p) + 1 for p in parts)
    out, at = [], start
    for p in parts:
        step = (end - start) * (len(p) + 1) / total
        out.append(Word(round(at, 2), round(at + step, 2), p, None))
        at += step
    return out


class Qwen3Asr:
    name = "qwen3_asr_0.6b"
    model_id = MODEL_ID

    def __init__(self, cfg: AsrCfg):
        self.cfg = cfg
        self._session = None
        self.truncated = 0                  # сколько кусков модель оборвала на пределе длины ответа
        self.context = ""                   # термины глоссария в запросе модели (set_bias)

    def load(self) -> None:
        if self._session is not None:
            return
        from mlx_qwen3_asr import Session  # type: ignore

        from ..trial import snapshot

        folder = snapshot(self.name)
        if folder is None:
            raise RuntimeError(f"модель {self.name} не скачана — команда: meetscribe trial download {self.name}")
        self._session = Session(model=str(folder))

    def set_bias(self, items: list[str], weight: float = 0.0) -> dict:
        """Подсказка: термины в запрос модели (фоновое знание, а не подмена слов). Вес у неё не задаётся.
        Формат — слова через пробел, как в документации пакета: список через запятую модель на части кусков
        переписывала в ответ целиком."""
        self.context = " ".join(dict.fromkeys(i.strip() for i in items if i.strip()))
        return {"phrases": len(items), "weight": 0.0, "chars": len(self.context)}

    def transcribe_segments(self, wav: Path, segments: list[tuple[float, float]]) -> list[Word]:
        self.load()
        sound = read_wav16(wav)
        words: list[Word] = []
        for a, b in segments:
            res = self._session.transcribe((sound[int(a * RATE):int(b * RATE)], RATE),
                                           language=LANGUAGES.get(self.cfg.language), context=self.context)
            self.truncated += bool(getattr(res, "truncated", False))
            words += spread_words(res.text, a, b)
        return words

    def transcribe(self, wav: Path, glossary: list[str], language: str) -> list[Word]:
        return self.transcribe_segments(wav, speech_segments(wav))

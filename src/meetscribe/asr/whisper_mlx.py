"""Whisper large-v3-turbo на MLX (Apple Silicon).

СТАТУС: проверено на Mac с mlx-whisper 0.4.3 (декабрь 2026): параметры transcribe() и формат
результата (segments[].words[] с word/start/end/probability) совпадают с кодом ниже.
"""
from __future__ import annotations

from pathlib import Path

from ..config import AsrCfg
from ..models import Word


class WhisperMlx:
    name = "whisper_mlx"

    def __init__(self, cfg: AsrCfg):
        self.cfg = cfg

    def _prompt(self, glossary: list[str]) -> str | None:
        if not glossary:
            return None
        # Подсказка в виде «продолжения» разговора: Whisper перенимает написание терминов.
        return "Рабочая встреча команды. Обсуждаем: " + ", ".join(glossary) + "."

    def transcribe(self, wav: Path, glossary: list[str], language: str) -> list[Word]:
        import mlx_whisper  # type: ignore

        res = mlx_whisper.transcribe(
            str(wav),
            path_or_hf_repo=self.cfg.model,
            language=language,
            word_timestamps=True,
            initial_prompt=self._prompt(glossary),
            condition_on_previous_text=False,   # меньше зацикливаний и «дрейфа» текста
            no_speech_threshold=0.6,
            compression_ratio_threshold=2.4,
            hallucination_silence_threshold=2.0,
            verbose=None,
        )
        return words_from_result(res)


def _is_tail(prev: str, text: str) -> bool:
    """«Слово» Whisper на самом деле хвост предыдущего: «Нью»+«-Йорком», «3»+«,5», «95»+«%»."""
    if len(text) > 1 and text[0] in "-‑" and text[1].isalnum():
        return True
    if prev[-1:].isdigit():
        return text[0] == "%" or (len(text) > 1 and text[0] in ",." and text[1].isdigit())
    return False


def words_from_result(res: dict) -> list[Word]:
    """Слова с таймкодами из результата mlx_whisper.transcribe(word_timestamps=True).

    Whisper режет «Нью-Йорком» на «Нью» + «-Йорком», а «3,5» на «3» + «,5»; такие хвосты
    приклеиваем обратно, иначе в стенограмме получается «Нью -Йорком» и «3 ,5». Тире как знак
    препинания приходит с пробелом («- это») и не трогается.
    """
    words: list[Word] = []
    for seg in res.get("segments", []):
        for w in seg.get("words", []) or []:
            text = str(w.get("word", "")).strip()
            if not text:
                continue
            if words and _is_tail(words[-1].text, text):
                prev = words[-1]
                words[-1] = Word(prev.start, float(w["end"]), prev.text + text, prev.prob)
                continue
            words.append(Word(float(w["start"]), float(w["end"]), text, w.get("probability")))
    return words

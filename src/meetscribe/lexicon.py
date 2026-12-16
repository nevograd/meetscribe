"""Словарь русского языка: есть ли такое слово (в любой падежной форме).

Нужен в двух местах: обычное слово не должно становиться вариантом термина (иначе правка по глоссарию
портила бы обычную речь), и слова, которых нет ни в словаре, ни в глоссарии, отмечаются в отчёте о качестве
стенограммы. Словарь — морфологический (пакет pymorphy3 со словарём OpenCorpora, несколько мегабайт, работает
без сети и без моделей). Если пакет не установлен, проверки по словарю пропускаются: known() отвечает None.
"""
from __future__ import annotations

import re
from functools import lru_cache

_state: dict = {"morph": None, "error": None}
_RUSSIAN = re.compile(r"[а-яё]+(?:-[а-яё]+)*")


def _analyzer():
    if _state["morph"] is None and _state["error"] is None:
        try:
            import pymorphy3  # type: ignore

            _state["morph"] = pymorphy3.MorphAnalyzer()
        except Exception as e:  # noqa: BLE001 - нет пакета или его словаря: работаем без проверки
            _state["error"] = f"{type(e).__name__}: {e}"
    return _state["morph"]


def available() -> bool:
    return _analyzer() is not None


def problem() -> str | None:
    """Почему словаря нет (для сообщения человеку) или None."""
    _analyzer()
    return _state["error"]


def _prefixed(morph, low: str) -> bool:
    """Обычное слово с обычной приставкой («недогрузить», «мегастрана»): отдельно его в словаре нет, но оно знакомое."""
    return any(type(step[0]).__name__ == "KnownPrefixAnalyzer" for p in morph.parse(low) for step in p.methods_stack)


@lru_cache(maxsize=100_000)
def known(word: str) -> bool | None:
    """Есть ли слово в словаре. None — словаря нет или слово не русское (латиница, цифры): судить нечем."""
    low = word.strip().lower()
    if not _RUSSIAN.fullmatch(low):
        return None
    morph = _analyzer()
    if morph is None:
        return None
    if morph.word_is_known(low) or _prefixed(morph, low):
        return True
    parts = low.split("-")                       # «кое-что» словарь знает целиком, «бизнес-план» — по частям
    return len(parts) > 1 and all(len(p) > 1 and morph.word_is_known(p) for p in parts)


def common(word: str) -> bool:
    """Обычное русское слово — такое вариантом термина делать нельзя. Без словаря — нет (проверить нечем)."""
    return known(word) is True


PROPER = ("Name", "Surn", "Patr", "Geox", "Orgn")


@lru_cache(maxsize=20_000)
def proper(word: str) -> bool | None:
    """Имя собственное по словарю: имя, фамилия, отчество, место, организация. None — судить нечем.

    Нужно, чтобы отличить в начале предложения имя («Матвей пришлёт») от обычного слова («Обсудили поставку»):
    заглавная буква там есть у обоих.
    """
    low = word.strip().lower()
    morph = _analyzer()
    if morph is None or not _RUSSIAN.fullmatch(low):
        return None
    return any(mark in parse.tag for parse in morph.parse(low) if parse.score >= 0.2 for mark in PROPER)

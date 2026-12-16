"""Оценка систем распознавания без эталона — по расхождению их текстов между собой. Только стандартная библиотека.

Эталона (текста, выверенного человеком) у встречи обычно нет. Но если один и тот же звук распознали три
независимые системы, то расстояние между текстами двух систем примерно равно сумме их ошибок:
d_XY ≈ e_X + e_Y. Из трёх расстояний получаются три оценки:

    e_X = (d_XY + d_XZ − d_YZ) / 2

Для четырёх и более систем те же равенства e_i + e_j = d_ij решаются методом наименьших квадратов.
Расстояние — доля правок между текстами после нормализации: нижний регистр, «ё» = «е», без пунктуации и
слов-паразитов, термины приведены к написанию из глоссария.

Это оценка, а не измерение (LIMITS): она верна настолько, насколько ошибки систем независимы.
"""
from __future__ import annotations

import math
from typing import Sequence

from . import replacements as repl
from .textalign import align, align_long, tokens

LIMITS = (
    "Ограничения оценки без эталона:",
    "  • ошибки систем не независимы: на шуме, перебивках и редких словах они ошибаются вместе, и общая ошибка",
    "    в расстояние не попадает — оценка занижена у всех;",
    "  • эталона, выверенного человеком, нет: число показывает, кто чаще расходится с остальными, а не кто прав;",
    "  • «причёсанный» текст (система выбрасывает повторы и оговорки или пишет гладко) стоит ближе к другим и",
    "    получает оценку лучше, чем заслуживает; система, пропускающая слова, — хуже;",
    "  • варианты одной модели (с глоссарием, с нормализацией звука) считаются по очереди на её месте:",
    "    между собой их ошибки заведомо общие.",
)

# Слова, которые системы то пишут, то пропускают, и которые не меняют смысла: в расстояние они не входят.
FILLERS = frozenset("э ээ эээ эм эмм мм ммм хм ну вот ага угу типа короче значит".split())
FILLER_PAIRS = frozenset({("как", "бы"), ("так", "сказать"), ("в", "общем"), ("это", "самое")})


def canonical(glossary) -> dict[tuple[str, ...], tuple[str, ...]]:
    """Как привести термины к одному написанию: {слова варианта: слова правильного написания}."""
    table: dict[tuple[str, ...], tuple[str, ...]] = {}
    if glossary is None:
        return table
    for term in glossary.terms:
        to = tuple(tokens(term.canonical))
        if not to:
            continue
        for alias in term.aliases:
            frm = tuple(tokens(alias))
            if frm and frm != to:
                table[frm] = to
    return table


def normalize(text: str, table: dict[tuple[str, ...], tuple[str, ...]] | None = None) -> list[str]:
    """Слова текста для сравнения: без регистра, пунктуации и слов-паразитов, термины — как в глоссарии
    (вариант на согласную узнаётся и с падежным окончанием: оно отбрасывается, как при обычной правке)."""
    toks = tokens(text)
    table = table or {}
    longest = max((len(k) for k in table), default=0)
    out: list[str] = []
    i = 0
    while i < len(toks):
        hit = None
        for n in range(min(longest, len(toks) - i), 0, -1):
            window = tuple(toks[i:i + n])
            if window in table:
                hit = (n, table[window])
                break
            last = window[-1]
            for e in repl.ENDINGS:              # «пеликена» -> вариант «пеликен»
                stem = last[:-len(e)]
                if last.endswith(e) and stem and stem[-1] in repl._CONSONANTS and (*window[:-1], stem) in table:
                    hit = (n, table[(*window[:-1], stem)])
                    break
            if hit:
                break
        if hit:
            out.extend(hit[1])
            i += hit[0]
            continue
        if i + 1 < len(toks) and (toks[i], toks[i + 1]) in FILLER_PAIRS:
            i += 2
            continue
        if toks[i] not in FILLERS:
            out.append(toks[i])
        i += 1
    return out


def edits(a: Sequence[str], b: Sequence[str]) -> int:
    """Число правок между двумя списками слов (короткие — точно, длинные — по опорным словам)."""
    a, b = list(a), list(b)
    if len(a) * len(b) <= 4_000_000:
        return align(a, b)[0]
    return sum(1 for i, j in align_long(a, b) if i is None or j is None or a[i] != b[j])


def distance(a: Sequence[str], b: Sequence[str]) -> float:
    """Расхождение двух текстов: правки, делённые на среднюю длину (симметрично, в отличие от WER)."""
    if not a and not b:
        return 0.0
    return edits(a, b) / ((len(a) + len(b)) / 2)


def estimate(d: dict[tuple[str, str], float]) -> dict[str, float]:
    """Оценки ошибок систем по попарным расстояниям: наименьшие квадраты для e_i + e_j = d_ij.

    d — расстояния по парам имён (в любом порядке, каждая пара один раз). Нужно не меньше трёх систем и
    все пары между ними. Для трёх это ровно e_X = (d_XY + d_XZ − d_YZ) / 2. Оценка может выйти
    отрицательной (ошибки зависимы сильнее, чем предполагает модель) — она возвращается как есть.
    """
    names = sorted({n for pair in d for n in pair})
    n = len(names)
    if n < 3:
        raise ValueError("для оценки без эталона нужно не меньше трёх систем")
    full: dict[tuple[str, str], float] = {}
    for (x, y), value in d.items():
        full[(x, y)] = full[(y, x)] = value
    for x in names:
        for y in names:
            if x != y and (x, y) not in full:
                raise ValueError(f"нет расстояния между {x} и {y}")
    total = sum(full[(x, y)] for i, x in enumerate(names) for y in names[i + 1:])
    s = total / (n - 1)                                  # сумма всех оценок
    return {x: (sum(full[(x, y)] for y in names if y != x) - s) / (n - 2) for x in names}


def swap(d: dict[tuple[str, str], float], base: str, variant: str,
         to_others: dict[str, float]) -> dict[tuple[str, str], float]:
    """Те же расстояния, но на месте системы base стоит её вариант (to_others — его расстояния до остальных)."""
    out = {}
    for (x, y), value in d.items():
        if base not in (x, y):
            out[(x, y)] = value
    for other, value in to_others.items():
        out[(variant, other)] = value
    return out


def spread(values: Sequence[float]) -> dict:
    """Среднее и разброс по окнам: {"mean", "std", "min", "max", "n"}."""
    vals = [v for v in values if v is not None]
    if not vals:
        return {"mean": None, "std": None, "min": None, "max": None, "n": 0}
    mean = sum(vals) / len(vals)
    std = math.sqrt(sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)) if len(vals) > 1 else 0.0
    return {"mean": mean, "std": std, "min": min(vals), "max": max(vals), "n": len(vals)}


def windows(duration_s: float, count: int, length_s: float, margin_s: float = 30.0) -> list[tuple[float, float]]:
    """Окна для оценки: count отрезков по length_s секунд, равномерно по встрече, без первых и последних
    margin_s секунд (там приветствия и прощания). Короткая встреча даёт меньше окон или одно — всю целиком."""
    usable = duration_s - 2 * margin_s
    if usable <= length_s:
        return [(0.0, duration_s)] if duration_s > 0 else []
    count = max(1, min(count, int(usable // length_s)))
    gap = (usable - count * length_s) / count
    return [(round(margin_s + gap / 2 + i * (length_s + gap), 1),
             round(margin_s + gap / 2 + i * (length_s + gap) + length_s, 1)) for i in range(count)]


def evaluate(texts: dict[str, list[str]], families: dict[str, str] | None = None) -> dict:
    """Оценки для одного окна. texts — слова каждой системы после normalize; families — к какой модели
    относится система ({"gigaam+glossary": "gigaam"}; по умолчанию каждая сама себе модель).

    В уравнения идут только главные системы моделей (имя равно модели); вариант оценивается на месте своей
    модели с теми же соседями. Возвращает {"distance": {"a|b": d}, "error": {система: e}, "base": [...]}.
    """
    families = families or {}
    family = {name: families.get(name, name) for name in texts}
    base = sorted(name for name in texts if family[name] == name)
    d: dict[tuple[str, str], float] = {}
    for i, x in enumerate(base):
        for y in base[i + 1:]:
            d[(x, y)] = distance(texts[x], texts[y])
    out = {"base": base, "distance": {f"{x}|{y}": round(v, 4) for (x, y), v in d.items()}, "error": {}}
    if len(base) < 3:
        return out
    out["error"] = {k: round(v, 4) for k, v in estimate(d).items()}
    for name in sorted(texts):
        fam = family[name]
        if name == fam or fam not in base:
            continue
        to_others = {y: distance(texts[name], texts[y]) for y in base if y != fam}
        out["error"][name] = round(estimate(swap(d, fam, name, to_others))[name], 4)
        for y, v in to_others.items():
            out["distance"][f"{name}|{y}"] = round(v, 4)
    return out

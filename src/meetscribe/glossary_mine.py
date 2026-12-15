"""Поиск вариантов для глоссария: как распознавание пишет на слух слова, которые в эталоне написаны правильно.

Стенограмма встречи сопоставляется по словам с эталонным текстом той же встречи (его пишет человек или другая
программа; таймкоды не нужны). Там, где тексты расходятся и в эталоне стоит слово латиницей или термин из
глоссария, а в стенограмме — русские буквы, получается кандидат «как слышится -> как писать». Кандидаты только
показываются: в глоссарий их вписывает владелец, сам. Эталон не истина, а совпадение слов — довод, не доказательство.
"""
from __future__ import annotations

import re
from collections import Counter

from . import replacements as repl
from .glossary import Glossary, quote
from .postprocess.glossary_fix import Fixer, similarity, sound_key
from .textalign import align_long, norm, spans, strip_speakers

MAX_HEARD = 3                   # слов в варианте «как слышится»
MIN_SCORE = 0.45                # ниже — слова рядом, но не про одно и то же
_LATIN = re.compile(r"[a-z]")
_CYR = re.compile(r"[а-яё]")
_WORD = re.compile(r"[^\W\d_]{2,}[\w-]*")


def _blocks(pairs: list, ref: list[str], hyp: list[str]) -> list[tuple[list[int], list[int]]]:
    """Места расхождения: подряд идущие слова эталона и стенограммы, которые не совпали."""
    out, r, h = [], [], []
    for i, j in pairs:
        if i is not None and j is not None and ref[i] == hyp[j]:
            if r or h:
                out.append((r, h))
                r, h = [], []
            continue
        if i is not None:
            r.append(i)
        if j is not None:
            h.append(j)
    if r or h:
        out.append((r, h))
    return out


def _runs(idx: list[int], ok) -> list[list[int]]:
    """Подряд идущие номера, для которых ok истинно."""
    out: list[list[int]] = []
    for i in idx:
        if not ok(i):
            continue
        if out and out[-1][-1] == i - 1:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def _best_window(term_key: str, h: list[int], hyp: list[str]) -> tuple[float, list[int]]:
    best: tuple[float, list[int]] = (0.0, [])
    for a in range(len(h)):
        for n in range(1, MAX_HEARD + 1):
            win = h[a:a + n]
            if len(win) < n or win[-1] - win[0] != n - 1:
                break
            if not all(_CYR.search(hyp[x]) and not _LATIN.search(hyp[x]) for x in win):
                break
            score = similarity("".join(sound_key(hyp[x]) for x in win), term_key)
            if score > best[0]:
                best = (score, win)
    return best


def mine(utterances: list[dict], ref_text: str, glossary: Glossary, fixer: Fixer | None = None) -> list[dict]:
    """Кандидаты в варианты: [{"term", "heard", "count", "score", "known", "covered"}], частые первыми.

    known — термин уже есть в глоссарии; covered — такое написание глоссарий уже исправляет сам.
    """
    text = strip_speakers(ref_text)
    ref_sp = spans(text)
    ref = [t for t, _, _ in ref_sp]
    ref_raw = [text[a:b] for _, a, b in ref_sp]
    hyp = [t for u in utterances for t, _, _ in spans(u["text"])]
    canon = {repl.norm(t.canonical): t.canonical for t in glossary.terms}
    # слова терминов глоссария, записанных по-русски: в эталоне их выдаёт не латиница, а сам глоссарий
    cyr_terms = {tok for t in glossary.terms for tok, _, _ in spans(t.canonical) if _CYR.search(tok)}
    fixer = fixer or Fixer(glossary)
    found: Counter = Counter()
    scores: dict[tuple[str, str], float] = {}
    for r, h in _blocks(align_long(ref, hyp), ref, hyp):
        if not r or not h:
            continue
        for run in _runs(r, lambda i: bool(_LATIN.search(ref[i])) or ref[i] in cyr_terms):
            term = " ".join(ref_raw[i] for i in run)
            term = canon.get(repl.norm(term), term)
            key = sound_key(term)
            if len(key) < 2:
                continue
            if len(run) == len(r) and len(h) <= MAX_HEARD:    # всё расхождение — это термин и пара слов напротив
                win = h
                score = similarity("".join(sound_key(hyp[x]) for x in win), key)
            else:
                score, win = _best_window(key, h, hyp)
                if score < MIN_SCORE:
                    continue
            if not all(re.search(r"[^\W\d_]", hyp[x]) for x in win):
                continue                                      # напротив — число, а не слово
            heard = " ".join(hyp[x] for x in win)
            if norm(heard) == norm(term):
                continue
            found[(term, heard)] += 1
            scores[(term, heard)] = max(scores.get((term, heard), 0.0), score)
    out = []
    for (term, heard), count in found.items():
        fixed, _ = fixer.fix(heard)
        out.append({"term": term, "heard": heard, "count": count, "score": round(scores[(term, heard)], 3),
                    "known": repl.norm(term) in canon, "covered": norm(fixed) == norm(term)})
    out.sort(key=lambda c: (-c["count"], c["term"].lower(), c["heard"]))
    return out


def stem(heard: str) -> str:
    """Основа варианта: «пеликена» -> «пеликен» — вариант на согласную ловит и падежные формы."""
    for e in repl.ENDINGS:
        base = heard[:-len(e)]
        if heard.endswith(e) and len(base) >= 4 and base[-1] in repl._CONSONANTS and " " not in heard:
            return base
    return heard


def snippet(candidates: list[dict]) -> str:
    """Заготовка для glossary.yaml из кандидатов, которых глоссарий ещё не исправляет. Вставлять — руками."""
    by_term: dict[str, list[str]] = {}
    for c in candidates:
        if c["covered"]:
            continue
        forms = by_term.setdefault(c["term"], [])
        s = stem(c["heard"])
        if s not in forms and _WORD.fullmatch(s.replace(" ", "")):
            forms.append(s)
    lines = []
    for term, forms in by_term.items():
        if forms:
            lines.append(f"  - canonical: {quote(term)}")
            lines.append("    aliases: [" + ", ".join(quote(f) for f in forms) + "]")
    return "\n".join(lines) + ("\n" if lines else "")

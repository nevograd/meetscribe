"""Сопоставление двух текстов по словам: для бенчмарка, черновика эталона и поиска вариантов терминов.
Только стандартная библиотека.

Слова сравниваются после нормализации: нижний регистр, без пунктуации, «ё» = «е».
"""
from __future__ import annotations

import bisect
import re
from collections import Counter

_TOKEN = re.compile(r"\w+")
_STAMP = re.compile(r"^\[(?:(\d+):)?(\d{1,2}):(\d{2})\]\s*(.*)$")


def norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(norm(text))


def spans(text: str) -> list[tuple[str, int, int]]:
    """Слова текста и их место в нём: (слово для сравнения, начало, конец)."""
    return [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(norm(text))]


def align(a: list[str], b: list[str]) -> tuple[int, list[tuple[int | None, int | None]]]:
    """Точное выравнивание: наименьшее число правок и пары (номер в a или None, номер в b или None).

    Память и время — произведение длин: годится для фрагмента (тысячи слов), для целой встречи — align_long.
    """
    n, m = len(a), len(b)
    back = [bytearray(m + 1) for _ in range(n + 1)]        # 0 — совпало или замена, 1 — слово только в a, 2 — только в b
    prev = list(range(m + 1))
    for j in range(1, m + 1):
        back[0][j] = 2
    for i in range(1, n + 1):
        cur = [i] + [0] * m
        row, x = back[i], a[i - 1]
        row[0] = 1
        for j in range(1, m + 1):
            best = prev[j - 1] + (x != b[j - 1])
            step = 0
            if prev[j] + 1 < best:
                best, step = prev[j] + 1, 1
            if cur[j - 1] + 1 < best:
                best, step = cur[j - 1] + 1, 2
            cur[j] = best
            row[j] = step
        prev = cur
    pairs: list[tuple[int | None, int | None]] = []
    i, j = n, m
    while i or j:
        step = back[i][j]
        if step == 0:
            i, j = i - 1, j - 1
            pairs.append((i, j))
        elif step == 1:
            i -= 1
            pairs.append((i, None))
        else:
            j -= 1
            pairs.append((None, j))
    pairs.reverse()
    return prev[m], pairs


def _anchors(a: list[str], i0: int, i1: int, b: list[str], j0: int, j1: int) -> list[tuple[int, int]]:
    """Опорные пары: слова, которые в обоих отрезках встречаются по одному разу, в одном порядке."""
    ca, cb = Counter(a[i0:i1]), Counter(b[j0:j1])
    where = {t: j for j, t in enumerate(b[j0:j1], j0) if cb[t] == 1 and ca.get(t) == 1}
    pairs = [(i, where[t]) for i, t in enumerate(a[i0:i1], i0) if t in where]
    # самая длинная возрастающая цепочка по номеру в b
    tails: list[int] = []
    idx: list[int] = []
    prev = [-1] * len(pairs)
    for k, (_, j) in enumerate(pairs):
        pos = bisect.bisect_left(tails, j)
        if pos == len(tails):
            tails.append(j)
            idx.append(k)
        else:
            tails[pos] = j
            idx[pos] = k
        prev[k] = idx[pos - 1] if pos else -1
    out = []
    k = idx[-1] if idx else -1
    while k >= 0:
        out.append(pairs[k])
        k = prev[k]
    out.reverse()
    return out


def align_long(a: list[str], b: list[str], max_cells: int = 400_000) -> list[tuple[int | None, int | None]]:
    """Выравнивание длинных текстов: по редким общим словам текст режется на куски, куски выравниваются точно.

    Число правок может получиться не наименьшим, зато целая встреча (десятки тысяч слов) сопоставляется
    за секунды. Кусок без единого общего редкого слова делится пополам и выравнивается по половинам.
    """
    out: list[tuple[int | None, int | None]] = []
    stack = [(0, len(a), 0, len(b))]
    while stack:
        item = stack.pop()
        if len(item) == 2:                                 # готовая опорная пара
            out.append(item)
            continue
        i0, i1, j0, j1 = item
        if i0 == i1 or j0 == j1:
            out.extend((i, None) for i in range(i0, i1))
            out.extend((None, j) for j in range(j0, j1))
            continue
        if (i1 - i0) * (j1 - j0) <= max_cells:
            _, pairs = align(a[i0:i1], b[j0:j1])
            out.extend((None if i is None else i + i0, None if j is None else j + j0) for i, j in pairs)
            continue
        anchors = _anchors(a, i0, i1, b, j0, j1)
        if not anchors:                                    # редких общих слов нет — режем оба куска пополам
            im, jm = (i0 + i1) // 2, (j0 + j1) // 2
            if im == i0 or jm == j0:                       # резать некуда: один из кусков — одно слово
                k = min(i1 - i0, j1 - j0)
                out.extend((i0 + x, j0 + x) for x in range(k))
                out.extend((i, None) for i in range(i0 + k, i1))
                out.extend((None, j) for j in range(j0 + k, j1))
                continue
            stack.append((im, i1, jm, j1))
            stack.append((i0, im, j0, jm))
            continue
        todo = []
        pi, pj = i0, j0
        for i, j in anchors:
            todo.append((pi, i, pj, j))
            todo.append((i, j))
            pi, pj = i + 1, j + 1
        todo.append((pi, i1, pj, j1))
        stack.extend(reversed(todo))                       # стек: первый кусок должен выйти первым
    return out


def parse_time(text: str) -> float:
    """«12:30», «1:02:30» или секунды -> секунды."""
    parts = text.strip().split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError as e:
        raise ValueError(f"время записывается как 12:30, 1:02:30 или число секунд, а не {text!r}") from e
    if len(nums) > 3 or any(x < 0 for x in nums):
        raise ValueError(f"время записывается как 12:30, 1:02:30 или число секунд, а не {text!r}")
    sec = 0.0
    for x in nums:
        sec = sec * 60 + x
    return sec


def parse_transcript(text: str) -> list[dict]:
    """Реплики из стенограммы meetscribe (.txt): [{"start", "speaker", "text"}]. Строки шапки («# …») пропускаются."""
    out: list[dict] = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        m = _STAMP.match(line)
        if not m:
            if out:                                        # продолжение реплики на новой строке
                out[-1]["text"] += " " + line.strip()
            continue
        h, mm, ss, rest = m.groups()
        speaker, sep, said = rest.partition(": ")
        if not sep:
            speaker, said = "", rest
        out.append({"start": int(h or 0) * 3600 + int(mm) * 60 + int(ss), "speaker": speaker, "text": said})
    for i, u in enumerate(out):
        u["end"] = out[i + 1]["start"] if i + 1 < len(out) else u["start"] + 30
    return out


# Подпись спикера в начале строки: «Имя:», «Имя Фамилия:», «Спикер 2 (мало речи):», «**Имя:**». Точек внутри нет —
# иначе подписью считалось бы начало обычной фразы с двоеточием.
_LABEL = re.compile(r"^\s*(?:[*_]{1,2})?[A-ZА-ЯЁ][\w\-]*(?: [\w\-]+){0,3}(?:\s*\([^)]{0,30}\))?(?:[*_]{1,2})?\s*:"
                    r"\s*(?:[*_]{1,2})?\s*")


def strip_speakers(text: str) -> str:
    """Убирает подписи спикеров в начале строк («Имя: …», «**Имя:** …»), если так размечена большая часть текста."""
    lines = text.splitlines()
    full = [line for line in lines if line.strip()]
    marked = sum(1 for line in full if _LABEL.match(line))
    if not full or marked < 0.6 * len(full):
        return text
    return "\n".join(_LABEL.sub("", line, count=1) for line in lines)

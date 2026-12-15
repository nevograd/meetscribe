"""Склейка слов распознавания с разметкой спикеров. Только стандартная библиотека."""
from __future__ import annotations

import bisect
import difflib
import re

from .models import Turn, Utterance, Word

_SENTENCE_END = (".", "!", "?", "…")
# Поддакивания: одиночный фрагмент из таких слов сам по себе не говорит, что на встрече есть ещё один человек.
FILLERS = frozenset({"угу", "ага", "да", "ну", "м", "мм", "ммм", "хм", "так", "вот", "ок", "окей", "ладно",
                     "понятно", "ясно", "хорошо"})


def assign_words_to_speakers(
    words: list[Word], turns: list[Turn], max_gap: float = 0.6, default: str = "SPEAKER_?"
) -> list[tuple[Word, str]]:
    """Каждому слову — спикер по его середине в непересекающихся репликах (exclusive diarization)."""
    turns = sorted(turns, key=lambda t: t.start)
    starts = [t.start for t in turns]
    out: list[tuple[Word, str]] = []
    prev = default
    for w in sorted(words, key=lambda x: x.start):
        mid = (w.start + w.end) / 2
        spk = None
        if turns:
            i = bisect.bisect_right(starts, mid) - 1
            if i >= 0 and turns[i].start <= mid <= turns[i].end:
                spk = turns[i].speaker
            else:
                best_d = max_gap
                for j in (i, i + 1):
                    if 0 <= j < len(turns):
                        t = turns[j]
                        d = max(t.start - mid, mid - t.end, 0.0)
                        if d <= best_d:
                            best_d, spk = d, t.speaker
        if spk is None:
            spk = prev
        prev = spk
        out.append((w, spk))
    return out


def _groups(labeled: list[tuple[Word, str]], gap_s: float, max_len_s: float) -> list[tuple[str, list[Word]]]:
    """Слова, сгруппированные в будущие реплики: смена спикера, пауза > gap_s или слишком длинный монолог."""
    groups: list[tuple[str, list[Word]]] = []
    cur: list[Word] = []
    cur_spk: str | None = None
    for w, spk in labeled:
        if cur:
            gap = w.start - cur[-1].end
            too_long = (cur[-1].end - cur[0].start) > max_len_s and cur[-1].text.rstrip().endswith(_SENTENCE_END)
            if spk != cur_spk or gap > gap_s or too_long:
                groups.append((cur_spk or "SPEAKER_?", cur))
                cur = []
        if not cur:
            cur_spk = spk
        cur.append(w)
    if cur:
        groups.append((cur_spk or "SPEAKER_?", cur))
    return groups


def build_utterances(
    labeled: list[tuple[Word, str]],
    track: str,
    gap_s: float = 2.5,
    max_len_s: float = 45.0,
) -> list[Utterance]:
    """Группирует слова в реплики: смена спикера, пауза > gap_s или слишком длинный монолог."""
    utts: list[Utterance] = []
    for spk, words in _groups(labeled, gap_s, max_len_s):
        said = [w for w in words if w.text.strip()]
        text = " ".join(w.text.strip() for w in said).strip()
        if text:
            utts.append(Utterance(words[0].start, words[-1].end, spk, text, track, said))
    return utts


def _is_filler(words: list[Word], max_words: int = 3) -> bool:
    toks = _norm_text(" ".join(w.text for w in words)).split()
    return 0 < len(toks) <= max_words and all(t in FILLERS for t in toks)


def absorb_low_speech(
    labeled: list[tuple[Word, str]],
    low: set[str],
    near_s: float = 1.0,
    gap_s: float = 2.5,
    max_len_s: float = 45.0,
) -> tuple[list[tuple[Word, str]], int]:
    """Отдаёт фрагменты спикеров с малой речью соседям по той же дорожке. Возвращает слова и число отданных фрагментов.

    Диаризация дробит речь одного человека: оторванные «это», «короче», «угу» уходят в отдельный кластер с парой
    секунд речи и рвут чужую фразу. low — такие кластеры (см. render.low_speech). Фрагмент — группа слов, которая
    стала бы отдельной репликой. Два правила:
    1) фрагмент стоит вплотную (пауза до near_s) к реплике другого спикера — становится её частью
       (если так с обеих сторон и спикеры разные — достаётся ближнему);
    2) одиночное поддакивание (FILLERS: «угу», «ну да») — тому, чьи реплики вокруг него. На краю дорожки
       сосед один, он и получает.
    Сосед — ближайшая с каждой стороны реплика спикера, у которого речи достаточно. Остальные фрагменты
    (не вплотную и не поддакивание) остаются с пометкой «мало речи».
    """
    if not low or near_s <= 0:
        return labeled, 0
    groups = _groups(labeled, gap_s, max_len_s)
    speakers = [spk for spk, _ in groups]
    moved = 0
    for i, (spk, words) in enumerate(groups):
        if spk not in low:
            continue
        prev = next((j for j in range(i - 1, -1, -1) if groups[j][0] not in low), None)
        nxt = next((j for j in range(i + 1, len(groups)) if groups[j][0] not in low), None)
        near = []
        if prev is not None:
            near.append((words[0].start - groups[prev][1][-1].end, 0, groups[prev][0]))
        if nxt is not None:
            near.append((groups[nxt][1][0].start - words[-1].end, 1, groups[nxt][0]))
        target = None
        close = sorted(n for n in near if n[0] <= near_s)
        if close:
            target = close[0][2]
        elif near and len({n[2] for n in near}) == 1 and _is_filler(words):
            target = near[0][2]
        if target is not None:
            speakers[i] = target
            moved += 1
    if not moved:
        return labeled, 0
    out = [(w, speakers[i]) for i, (_, words) in enumerate(groups) for w in words]
    return out, moved


def _norm_text(s: str) -> str:
    return re.sub(r"[^\w]+", " ", s.lower().replace("ё", "е")).strip()


def dedupe_bleed(
    mic: list[Utterance], system: list[Utterance], overlap: float = 0.5, similarity: float = 0.6
) -> list[Utterance]:
    """Убирает из дорожки микрофона реплики, которые являются эхом дорожки собеседников.

    Без наушников микрофон слышит динамики. Реплика микрофона считается эхом, если она
    пересекается по времени с репликой system и текст похож.
    """
    kept: list[Utterance] = []
    for m in mic:
        echo = False
        dur_m = max(m.end - m.start, 1e-6)
        for s in system:
            if s.end < m.start or s.start > m.end:
                continue
            ov = min(m.end, s.end) - max(m.start, s.start)
            if ov / min(dur_m, max(s.end - s.start, 1e-6)) < overlap:
                continue
            ratio = difflib.SequenceMatcher(None, _norm_text(m.text), _norm_text(s.text)).ratio()
            if ratio >= similarity:
                echo = True
                break
        if not echo:
            kept.append(m)
    return kept


def drop_hallucinations(utts: list[Utterance], patterns: list[str]) -> list[Utterance]:
    """Выкидывает типичные галлюцинации Whisper на тишине и зацикливания."""
    pats = [p.lower() for p in patterns]
    out = []
    for u in utts:
        low = u.text.lower()
        if any(p in low for p in pats):
            continue
        words = _norm_text(u.text).split()
        if len(words) >= 10 and len(set(words)) / len(words) < 0.2:
            continue
        out.append(u)
    return out


def merge_tracks(*tracks: list[Utterance]) -> list[Utterance]:
    allu = [u for t in tracks for u in t]
    allu.sort(key=lambda u: (u.start, u.end))
    return allu

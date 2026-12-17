"""Подсветка терминов при распознавании GigaAM: контекстное смещение в декодере RNN-T ([asr] bias).

GigaAM v3 e2e — трансдьюсер: на каждом шаге декодер выбирает следующий токен (кусочек слова из словаря модели,
1025 штук, латиница в нём есть) или «пусто» (blank). Обычно берётся самый вероятный. Модель в памяти та же, новых
пакетов нет: пакет распознавания (onnx-asr) не меняется, у загруженной модели подменяется только её цикл выбора
токенов (`_decoding`) — его копия (`decoding` ниже), где в начале слова проверяется ещё и термин.

Как устроено. Термины складываются в дерево по буквам (« пеликан» — с пробелом впереди: термин начинается с
начала слова); для каждого узла заранее посчитано, какие токены словаря его продолжают. Когда модель начинает новое
слово, а один из токенов, которыми начинается термин, ненамного менее вероятен, декодер пробует дописать термин
целиком (на каждом шаге — самый вероятный из токенов, которые его продолжают) и рядом — обычный путь до того же
места записи. Термин берётся, только если он дописан до конца и его путь, с прибавкой weight за весь термин,
вероятнее обычного. Вес — в единицах логарифма вероятности: 3 — термин берётся, если модель считала его хотя бы
в e³ ≈ 20 раз менее вероятным, чем то, что написала. Регистр и «ё» не важны: как писать, выбирает модель.

Защита от лишних вставок:
- термин только заменяет слово, которое модель и так собиралась писать: в паузе и в шуме он не появится;
- недописанный термин не берётся (жадная подсветка по токенам меняла начала обычных слов — проверено на записи);
- в список не берутся короткие записи, имена, исключения и записи, начинающиеся с обычного русского слова (phrases).
Польза проверяется бенчмарком (`meetscribe bench`, системы `gigaam+bias…`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MODES = ("off", "canonical", "aliases", "both")
VERSION = 1                # версия подсветки: входит в ключ шага распознавания и кэша бенчмарка — поменял алгоритм, подними
MIN_CHARS = 4              # короче — не подсвечивается (две-три буквы совпадают с чем угодно)
MAX_PHRASES = 2000
START_MARGIN = 2.0         # пробовать термин, если его первый токен не хуже лучшего больше чем на вес × это число
TRIES = 3                  # сколько разных начал термина пробовать в одном месте
MAX_FRAMES = 60            # термин должен уложиться в столько кадров декодера (у GigaAM кадр — 40 мс)


def _key(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def phrases(glossary, mode: str, common=None) -> list[str]:
    """Что подсвечивать. mode: canonical — правильные написания терминов (часто латиница), aliases — варианты «как
    слышится» (их потом заменит правка по глоссарию), both — то и другое. Не берутся: записи короче MIN_CHARS букв,
    исключения глоссария и записи, которые начинаются с обычного русского слова (common — проверка по словарю,
    по умолчанию lexicon.common): начало термина подсвечивалось бы на каждом таком слове. Имена не берутся."""
    if mode not in MODES:
        raise ValueError(f"[asr] bias: {mode!r} — можно {', '.join(MODES)}")
    if mode == "off" or glossary is None:
        return []
    if common is None:
        from .. import lexicon

        common = lexicon.common
    skip = {_key(x) for x in glossary.exceptions}
    out: list[str] = []
    seen: set[str] = set()
    for t in glossary.terms:
        items = ([t.canonical] if mode in ("canonical", "both") else []) + \
                (list(t.aliases) if mode in ("aliases", "both") else [])
        for text in items:
            key = _key(text)
            if key in seen or key in skip or sum(c.isalnum() for c in key) < MIN_CHARS:
                continue
            first = key.split()[0]
            if re.fullmatch(r"[а-яё-]+", first) and all(common(w) for w in first.split("-") if w):
                continue                                   # начинается с обычного слова — подсветка вставляла бы термин вместо него
            seen.add(key)
            out.append(text)
    return out[:MAX_PHRASES]


@dataclass
class Context:
    """Дерево терминов, переведённое в токены словаря модели."""
    blank: int
    weight: float
    nexts: list[dict[int, int]] = field(default_factory=list)   # узел -> {токен: следующий узел; -1 — термин закончен}
    ids: list = field(default_factory=list)                     # узел -> массив токенов, которые его продолжают
    terminal: set[int] = field(default_factory=set)             # узлы, где термин может закончиться
    word_start: object = None                                   # токен начинает слово (пробел впереди)
    phrases: int = 0                                            # сколько терминов вошло (остальные словарь не пишет)
    # сколько раз термин пробовали, сколько раз дописали до конца и сколько раз он победил обычный путь
    stats: dict = field(default_factory=lambda: {"tried": 0, "finished": 0, "taken": 0})


def build(vocab: dict[int, str], blank: int, items: list[str], weight: float) -> Context:
    """vocab — словарь модели {номер: текст токена, пробел в начале = начало слова} (так его хранит onnx-asr)."""
    import numpy as np

    letters = {c for t in vocab.values() for c in t.lower().replace("ё", "е")}
    children: list[dict[str, int]] = [{}]
    terminal: set[int] = set()
    used = 0
    for text in items:
        key = " " + _key(text)
        if not set(key) <= letters:
            continue                                       # такой буквы (например «_») в словаре модели нет
        node = 0
        for ch in key:
            nxt = children[node].get(ch)
            if nxt is None:
                children.append({})
                nxt = len(children) - 1
                children[node][ch] = nxt
            node = nxt
        terminal.add(node)
        used += 1
    tokens = {i: t.lower().replace("ё", "е") for i, t in vocab.items()
              if i != blank and t and not (t.startswith("<") and t.endswith(">"))}
    starts = np.zeros(max(vocab) + 1, dtype=bool)
    for i, text in tokens.items():
        starts[i] = text.startswith(" ")
    ctx = Context(blank=blank, weight=float(weight), terminal=terminal, word_start=starts, phrases=used)
    for node in range(len(children)):
        moves: dict[int, int] = {}
        for i, text in tokens.items():
            n = node
            nxt = None
            for ch in text:
                child = children[n].get(ch)
                if child is not None:
                    n = child
                    continue
                if n in terminal and not ch.isalnum():
                    nxt = -1                               # термин кончился, дальше знак препинания или пробел
                break
            else:
                nxt = -1 if (n in terminal and not children[n]) else n
            if nxt is not None and (node != 0 or text.startswith(" ")):
                moves[i] = nxt
        ctx.nexts.append(moves)
        ctx.ids.append(np.fromiter(moves, dtype=np.int64, count=len(moves)))
    return ctx


class _Path:
    """Путь декодера: позиция в записи, написанные токены, состояние, сумма логарифмов вероятностей решений."""
    __slots__ = ("t", "emitted", "tokens", "times", "lps", "state", "score")

    def __init__(self, state):
        self.t = self.emitted = 0
        self.tokens: list[int] = []
        self.times: list[int] = []
        self.lps: list[float] = []
        self.state = state
        self.score = 0.0

    def copy(self) -> "_Path":
        new = _Path(list(self.state))
        new.t, new.emitted, new.score = self.t, self.emitted, self.score
        new.tokens, new.times, new.lps = list(self.tokens), list(self.times), list(self.lps)
        return new


def decoding(model, ctx: Context):
    """Цикл выбора токенов для onnx-asr (`_AsrWithTransducerDecoding._decoding`) с подсветкой терминов.

    Повторяет цикл пакета: тот же вызов декодера модели, тот же предел токенов на шаг, то же время токенов. Отличие —
    в начале слова: попытка дописать термин и сравнение с обычным путём (см. описание модуля)."""
    import numpy as np

    blank = model._blank_idx
    limit = model._max_tokens_per_step
    w = ctx.weight
    root_ids, root = ctx.ids[0], ctx.nexts[0]

    def look(path, enc):
        logits, step, state = model._decode(path.tokens, path.state, enc[path.t])
        logits = np.asarray(logits, dtype=np.float64)
        top = logits.max()
        return logits - (top + np.log(np.exp(logits - top).sum())), step, state

    def advance(path, token, lp, step, state):
        path.score += float(lp[token])
        if token != blank:
            # своя копия: модель кладёт в список состояния выход декодера для последнего токена, а одно и то же
            # состояние после шага достаётся нескольким путям с разными токенами
            path.state = list(state)
            path.tokens.append(token)
            path.times.append(path.t)
            path.lps.append(float(lp[token]))
            path.emitted += 1
        if step > 0:
            path.t += step
            path.emitted = 0
        elif token == blank or path.emitted == limit:
            path.t += 1
            path.emitted = 0

    def plain_to(path, enc, length, end):
        """Обычный путь до кадра end (или до конца записи)."""
        while path.t < min(end, length):
            lp, step, state = look(path, enc)
            advance(path, int(lp.argmax()), lp, step, state)
        return path

    def plain_scores(path, enc, length, end):
        """Оценка обычного пути на каждом кадре до end: {кадр: сумма логарифмов вероятностей к его началу}."""
        p = path.copy()
        at = {}
        while p.t < min(end, length):
            lp, step, state = look(p, enc)
            t0 = p.t
            advance(p, int(lp.argmax()), lp, step, state)
            if p.t != t0:
                at[p.t] = p.score
        return at

    def term(path, first, lp, step, state, enc, length):
        """Дописать термин, начатый токеном first. Ответ — путь, дошедший до следующего кадра после термина, или None."""
        b = path.copy()
        advance(b, first, lp, step, state)
        node = root[first]
        stop = path.t + MAX_FRAMES
        while node != -1:
            if b.t >= min(stop, length):
                return None
            lp2, step2, state2 = look(b, enc)
            cont = ctx.ids[node]
            j = int(cont[lp2[cont].argmax()]) if len(cont) else blank
            best = int(lp2.argmax())
            if len(cont) and lp2[j] + w >= lp2[best]:
                advance(b, j, lp2, step2, state2)
                node = ctx.nexts[node][j]
            elif best == blank:
                advance(b, blank, lp2, step2, state2)      # пауза внутри слова: тот же узел на следующем кадре
            elif node in ctx.terminal:
                break                                      # термин кончился, дальше другое слово
            else:
                return None
        return plain_to(b, enc, length, b.t + 1)

    def _decoding(encoder_out, encoder_out_lens, /, **kwargs):
        need_logprobs = kwargs.get("need_logprobs")
        if getattr(model, "use_low_precision", False):
            encoder_out_lens = np.minimum(encoder_out_lens, encoder_out.shape[1])
        for enc, length in zip(encoder_out, encoder_out_lens, strict=True):
            length = int(length)
            path = _Path(model._create_state())
            while path.t < length:
                lp, step, state = look(path, enc)
                best = int(lp.argmax())
                if best != blank and ctx.word_start[best] and len(root_ids):
                    near = root_ids[lp[root_ids] >= lp[best] - w * START_MARGIN]
                    starts = near[np.argsort(-lp[near])][:TRIES]
                    tries = [t for t in (term(path, int(c), lp, step, state, enc, length) for c in starts) if t is not None]
                    ctx.stats["tried"] += len(starts)
                    ctx.stats["finished"] += len(tries)
                    if tries:
                        at = plain_scores(path, enc, length, max(t.t for t in tries))
                        gain, found = max(((t.score + w - at[t.t], t) for t in tries), key=lambda x: x[0])
                        if gain > 0:
                            ctx.stats["taken"] += 1
                            path = found
                            continue
                advance(path, best, lp, step, state)
            yield path.tokens, path.times, path.lps if need_logprobs else None

    return _decoding


def attach(model, items: list[str], weight: float) -> dict:
    """Включает подсветку у загруженной модели onnx-asr (её объект распознавания, `adapter.asr`).
    Ответ: {"phrases": сколько терминов вошло, "weight"}. ValueError — у модели нет такого цикла (CTC и др.)."""
    needed = ("_decode", "_create_state", "_max_tokens_per_step", "_vocab", "_blank_idx")
    if not all(hasattr(model, a) for a in needed):
        raise ValueError("подсветка терминов работает только с декодером RNN-T")
    if weight <= 0 or not items:
        model.__dict__.pop("_decoding", None)              # выключить: снова цикл самого пакета
        return {"phrases": 0, "weight": 0.0}
    ctx = build(model._vocab, model._blank_idx, items, weight)
    model._decoding = decoding(model, ctx)
    model._bias_stats = ctx.stats
    return {"phrases": ctx.phrases, "weight": float(weight)}

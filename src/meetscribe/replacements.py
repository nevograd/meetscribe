"""Словарь замен после распознавания: «как модель написала на слух» -> «как писать». Только стандартная библиотека.

Рабочие названия модели пишут на слух и каждая по-своему: «эйтвэйва», «эйт вейв», «пеликана», «апельсын».
Подсказку (glossary) понимает только Whisper, а словарь замен применяется к словам любой модели сразу после
распознавания, до склейки в реплики. Правило — правильное написание и варианты, которые им заменяются:

    {"to": "8Wave", "from": ["эйт-вейв", "эйтвэйв"]}

Как совпадает вариант:
- целиком по слову, без учёта регистра, «ё» = «е»; кусок внутри другого слова не трогаем;
- пробел и дефис равны: «эйт-вейв» ловит «эйт вейв», «эйт-вейв» и слитное «эйтвейв»;
- после варианта на согласную допускается падежное окончание (ENDINGS): «пеликан» ловит «пеликана».
  Если правильное написание — русское слово на согласную, окончание переносится («апельсыну» -> «апельсину»),
  иначе отбрасывается («эйтвэйва» -> «8Wave»);
- знаки препинания вокруг слова и заглавная буква в начале фразы сохраняются.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from .models import Word
from .util import nfc

MAX_RULES = 100
MAX_VARIANTS = 20      # вариантов у одной замены
MAX_LEN = 40           # знаков в варианте и в правильном написании
MAX_TOKENS = 4         # слов в одном варианте

# Окончания существительных, которые допускаются после варианта на согласную.
ENDINGS = ("ами", "ом", "ов", "ам", "ах", "а", "у", "е", "ы", "и")
_CONSONANTS = frozenset("бвгджзйклмнпрстфхцчшщ")
_HYPHENS = "-‐‑‒–—"
_SPLIT = re.compile(rf"[\s{re.escape(_HYPHENS)}]+")
_EDGES = re.compile(r"^(\W*)(.*?)(\W*)$", re.S)


class ReplacementError(ValueError):
    pass


def norm(text: str) -> str:
    return nfc(text).casefold().replace("ё", "е")


def tokens(text: str) -> tuple[str, ...]:
    """Слова варианта или названия в виде, в котором они сравниваются."""
    return tuple(t for t in _SPLIT.split(norm(text)) if t)


def _clean(value, what: str) -> str:
    if not isinstance(value, str):
        raise ReplacementError(f"{what}: ожидается строка, а не {type(value).__name__}")
    text = nfc(" ".join(value.split()))
    if not text:
        raise ReplacementError(f"{what}: пусто")
    if any(ord(c) < 32 for c in text):
        raise ReplacementError(f"{what} «{text}»: есть управляющие символы")
    if len(text) > MAX_LEN:
        raise ReplacementError(f"{what} «{text[:20]}…» длиннее {MAX_LEN} знаков")
    return text


def normalize(value, max_rules: int = MAX_RULES) -> list[dict]:
    """Проверяет словарь замен и приводит его к виду [{"to": "8Wave", "from": ["эйт-вейв", "эйтвэйв"]}, ...].

    Замены с одинаковым правильным написанием сливаются. ReplacementError — если словарь противоречив:
    один вариант у двух замен, вариант совпадает с чьим-то правильным написанием (замены пошли бы цепочкой).
    """
    if not isinstance(value, list):
        raise ReplacementError("ожидается список замен")
    rules: dict[str, dict] = {}                     # правильное написание -> правило
    keys: dict[str, set] = {}                       # правильное написание -> его варианты в виде для сравнения
    for item in value:
        if not isinstance(item, dict) or set(item) != {"to", "from"}:
            raise ReplacementError('замена записывается так: {"to": "как писать", "from": ["как распознаётся", …]}')
        to = _clean(item["to"], "правильное написание")
        if not isinstance(item["from"], list):
            raise ReplacementError(f"замена «{to}»: варианты — это список строк")
        for other in rules:
            if other != to and norm(other) == norm(to):
                raise ReplacementError(f"«{other}» и «{to}» отличаются только регистром — оставьте одно написание")
        rule = rules.setdefault(to, {"to": to, "from": []})
        seen = keys.setdefault(to, set())
        for raw in item["from"]:
            variant = _clean(raw, f"вариант для «{to}»")
            toks = tokens(variant)
            if not toks or not all(t.isalnum() for t in toks):
                raise ReplacementError(f"вариант «{variant}»: допустимы буквы, цифры, пробел и дефис")
            if len(toks) > MAX_TOKENS:
                raise ReplacementError(f"вариант «{variant}»: не больше {MAX_TOKENS} слов")
            if sum(len(t) for t in toks) < 2:
                raise ReplacementError(f"вариант «{variant}» слишком короткий — заменял бы отдельные буквы")
            if variant == to:
                raise ReplacementError(f"вариант «{variant}» совпадает с правильным написанием")
            if toks in seen:
                continue
            seen.add(toks)
            rule["from"].append(variant)
    out = list(rules.values())
    for rule in out:
        if not rule["from"]:
            raise ReplacementError(f"у замены «{rule['to']}» нет ни одного варианта")
        if len(rule["from"]) > MAX_VARIANTS:
            raise ReplacementError(f"у замены «{rule['to']}» {len(rule['from'])} вариантов, а можно не больше {MAX_VARIANTS}")
    if len(out) > max_rules:
        raise ReplacementError(f"замен {len(out)}, а можно не больше {max_rules}")
    owner: dict[tuple, str] = {}
    for to, seen in keys.items():
        for toks in seen:
            if toks in owner:
                raise ReplacementError(f"вариант «{' '.join(toks)}» указан для двух замен: «{owner[toks]}» и «{to}»")
            owner[toks] = to
    for to in rules:
        hit = owner.get(tokens(to))
        if hit is not None and hit != to:
            raise ReplacementError(f"«{to}» — правильное написание одной замены и вариант для «{hit}»: "
                                   "замены пошли бы цепочкой")
    return out


@dataclass(frozen=True)
class _Variant:
    tokens: tuple[str, ...]
    to: str
    endings: bool          # после последнего слова допускается падежное окончание


class Rules:
    """Словарь, подготовленный к поиску."""

    def __init__(self, rules: list[dict], exact_max_len: int = 0):
        """exact_max_len — варианты не длиннее стольких букв совпадают только точно, без падежного окончания
        (короткий вариант с окончанием слишком часто оказывается другим словом); 0 — как раньше."""
        self.single: dict[str, _Variant] = {}
        self.multi: dict[str, list[_Variant]] = {}
        derived: list[_Variant] = []
        for rule in rules:
            for variant in rule["from"]:
                toks = tokens(variant)
                v = _Variant(toks, rule["to"],
                             toks[-1][-1] in _CONSONANTS and sum(len(t) for t in toks) > exact_max_len)
                if len(toks) == 1:
                    self.single[toks[0]] = v
                else:
                    self.multi.setdefault(toks[0], []).append(v)
                    derived.append(_Variant(("".join(toks),), v.to, v.endings))      # слитное написание
        for v in derived:
            self.single.setdefault(v.tokens[0], v)                                   # явный вариант важнее
        for group in self.multi.values():
            group.sort(key=lambda v: -len(v.tokens))                                 # длинный вариант важнее

    def __bool__(self) -> bool:
        return bool(self.single or self.multi)


def compile_rules(value, max_rules: int = MAX_RULES, exact_max_len: int = 0) -> Rules:
    return Rules(normalize(value, max_rules), exact_max_len)


def _ending(token: str, stem: str, allowed: bool) -> str | None:
    """Окончание token относительно stem: "" при полном совпадении, None — не совпало."""
    if token == stem:
        return ""
    if allowed and token.startswith(stem) and token[len(stem):] in ENDINGS:
        return token[len(stem):]
    return None


def _glue(text: str) -> bool:
    """Между двумя словами варианта может стоять только пробел или дефис."""
    return not text.strip().strip(_HYPHENS)


def _text(v: _Variant, ending: str, first_raw: str) -> str:
    out = v.to
    if ending and out[-1].lower() in _CONSONANTS:
        out += ending                                # «апельсыну» -> «апельсину»; у «8Wave» окончание отбрасывается
    if first_raw[:1].isupper() and out == out.lower():
        out = out[:1].upper() + out[1:]              # начало фразы: «Апельсын отправил» -> «Апельсин отправил»
    return out


def apply(words: list[Word], rules: Rules) -> tuple[list[Word], dict[str, Counter]]:
    """Заменяет варианты правильными написаниями.

    Возвращает новый список слов и что на что заменено: {"8Wave": Counter({"эйтвэйва": 1, "эйт вейв": 1})}.
    Вариант из нескольких слов склеивается в одно слово со временем от начала первого до конца последнего.
    """
    if not rules or not words:
        return words, {}
    parts: list[tuple[str, list[str], str]] = []     # на каждое слово: знаки до, части через дефис, знаки после
    flat: list[tuple[int, int, str]] = []            # (номер слова, номер части, часть для сравнения)
    for wi, w in enumerate(words):
        lead, core, trail = _EDGES.match(w.text).groups()
        raw = [t for t in _SPLIT.split(core) if t]
        parts.append((lead, raw, trail))
        flat.extend((wi, ti, norm(t)) for ti, t in enumerate(raw))

    def adjacent(a: tuple, b: tuple) -> bool:
        if a[0] == b[0]:
            return True                              # части одного слова, между ними дефис
        return (b[0] == a[0] + 1 and a[1] == len(parts[a[0]][1]) - 1 and b[1] == 0
                and _glue(parts[a[0]][2]) and _glue(parts[b[0]][0]))

    def match(k: int) -> tuple[int, _Variant, str] | None:
        tok = flat[k][2]
        for v in rules.multi.get(tok, ()):
            n = len(v.tokens)
            if k + n > len(flat):
                continue
            if any(flat[k + j][2] != v.tokens[j] for j in range(1, n - 1)):
                continue
            ending = _ending(flat[k + n - 1][2], v.tokens[-1], v.endings)
            if ending is None or not all(adjacent(flat[k + j], flat[k + j + 1]) for j in range(n - 1)):
                continue
            first, last = flat[k], flat[k + n - 1]
            if first[0] != last[0] and (first[1] != 0 or last[1] != len(parts[last[0]][1]) - 1):
                continue                             # через границу слов заменяем только слова целиком
            return n, v, ending
        v = rules.single.get(tok)
        if v is not None:
            return 1, v, ""
        for e in ENDINGS:
            if len(tok) > len(e) and tok.endswith(e):
                v = rules.single.get(tok[:-len(e)])
                if v is not None and v.endings:
                    return 1, v, e
        return None

    inside: dict[int, list[tuple[int, int, str, str, str]]] = {}     # замены внутри одного слова
    spans: dict[int, tuple[int, str, str, str]] = {}                 # первое слово -> замена нескольких слов
    k = 0
    while k < len(flat):
        m = match(k)
        if m is None:
            k += 1
            continue
        n, v, ending = m
        first, last = flat[k], flat[k + n - 1]
        new = _text(v, ending, parts[first[0]][1][first[1]])
        heard = " ".join(f[2] for f in flat[k:k + n])
        if first[0] == last[0]:
            inside.setdefault(first[0], []).append((first[1], last[1], new, heard, v.to))
        else:
            spans[first[0]] = (last[0], new, heard, v.to)
        k += n

    hits: dict[str, Counter] = {}
    out: list[Word] = []
    wi = 0
    while wi < len(words):
        w = words[wi]
        lead, raw, trail = parts[wi]
        if wi in spans:
            last, new, heard, to = spans[wi]
            probs = [x.prob for x in words[wi:last + 1] if x.prob is not None]
            out.append(Word(w.start, words[last].end, lead + new + parts[last][2], min(probs) if probs else None))
            hits.setdefault(to, Counter())[heard] += 1
            wi = last + 1
            continue
        changed = False
        toks = list(raw)
        for a, b, new, heard, to in reversed(inside.get(wi, ())):
            if new != "-".join(raw[a:b + 1]):        # «8Wave» уже написан правильно — это не замена
                changed = True
                hits.setdefault(to, Counter())[heard] += 1
            toks[a:b + 1] = [new]
        out.append(Word(w.start, w.end, lead + "-".join(toks) + trail, w.prob) if changed else w)
        wi += 1
    return out, hits


def merge_hits(total: dict[str, Counter], found: dict[str, Counter]) -> None:
    for to, forms in found.items():
        total.setdefault(to, Counter()).update(forms)


def describe(hits: dict[str, Counter]) -> str:
    """Строка для заметок встречи: «замены по словарю: 8Wave — 2 (эйт вейв, эйтвэйва); Pelican — 1 (пеликана)»."""
    items = [f"{to} — {sum(forms.values())} ({', '.join(sorted(forms))})" for to, forms in sorted(hits.items())]
    return "замены по словарю: " + "; ".join(items)

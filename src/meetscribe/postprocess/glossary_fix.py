"""Правка терминов в готовых репликах по глоссарию: точные варианты и созвучие.

Русскоязычная модель распознавания пишет английские термины кириллицей на слух. Здесь два шага:

1. Точные варианты (aliases в глоссарии) — тем же кодом, что и прежний словарь замен (replacements.py): слово
   целиком, без учёта регистра, пробел = дефис = слитно, падежные окончания учитываются.
2. Созвучие. Услышанное слово и термин переводятся в общую запись «как звучит» латиницей («пеликен» ->
   peliken, Pelican -> pelikan) и сравниваются по числу правок. Гласные англицизмов на слух пишут как
   попало, поэтому замена гласной стоит дёшево, а согласной — дорого: решает «скелет» слова.
   Сходство не ниже fuzzy_threshold — заменяем; от ask_threshold до него — не трогаем, а записываем
   вопрос владельцу (окно «Что это за слово?»); термины короче min_len по созвучию не ищутся.

Склонение термина не восстанавливается: «в пеликене» -> «в Pelican». Таймкоды, спикеры и всё, кроме
самих слов, не меняются. На каждую правку — запись: что было, что стало, почему, насколько похоже.
"""
from __future__ import annotations

import re
from functools import lru_cache

from .. import replacements as repl
from ..glossary import Glossary
from ..models import Word

MAX_WINDOW = 3                 # сколько слов подряд может оказаться одним термином («лемон дроп»)
MIN_EDGE = 3                   # крайнее слово такой группы — не короче (иначе к термину прилипают «и», «в», «на»)
RUSSIAN_ASK_EXTRA = 0.05       # насколько строже порог вопроса для термина, записанного по-русски
MIN_STEM = 3                   # после снятия падежного окончания от слова должно остаться не меньше букв
SUGGESTIONS = 3                # сколько вариантов предлагать в вопросе
SHORT_ALIAS = 5                # правила второй очереди: вариант не длиннее — только точное совпадение

_VOWELS = frozenset("aeiou")
_PAIRS = frozenset(frozenset(p) for p in ("bp", "dt", "gk", "zs", "vf"))     # звонкая и глухая
COST_VOWEL_SUB = 0.25
COST_VOWEL_GAP = 0.4
COST_PAIR_SUB = 0.5

_CYR = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
        "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
        "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "",
        "э": "e", "ю": "u", "я": "a"}
# английское написание -> примерно то, как слово произносят по-русски (гласные неточны — они и стоят дёшево)
_C = "bdfgklmnprstvz"
_LAT = [(re.compile(p), r) for p, r in (
    ("tion", "shn"), ("sion", "zhn"), ("ture", "cher"), ("ph", "f"), ("ck", "k"), ("qu", "kv"), ("x", "ks"),
    (f"(?<=[^aeiou])i(?=[{_C}]e$)", "ai"), (f"(?<=[^aeiou])a(?=[{_C}]e$)", "ei"),    # sunrise -> санрайз, gate -> гейт
    ("igh", "ai"), ("dge", "dzh"), ("ge$", "dzh"), ("(?<=[aeiourd])g(?=ing$)", "dzh"),   # merge -> мёрдж, staging
    ("ou", "au"), ("ow", "ou"), ("wh", "v"), ("w", "v"), ("th", "t"), ("ee|ea", "i"), ("oo", "u"),
    ("c(?=[eiy])", "s"), ("c(?!h)", "k"), ("j", "dzh"), ("y", "i"),
)]
_LATIN = re.compile(r"[A-Za-z0-9]+")
_CYRILLIC = re.compile(r"[а-яёА-ЯЁ]+")
_MIXED = re.compile(r"([A-Za-z][A-Za-z0-9]*)([а-яё]{1,3})")          # «Pelicanов»: латиница с русским окончанием
_PARTS = re.compile(r"[^\W_]+")


def _squeeze(s: str) -> str:
    return re.sub(r"(.)\1+", r"\1", s)


def cyr_key(text: str) -> str:
    return _squeeze("".join(_CYR.get(c, c if c.isascii() and c.isalnum() else "") for c in text.lower()))


_DIGITS = {"0": "zero", "1": "van", "2": "tu", "3": "tri", "4": "for", "5": "faiv", "6": "siks", "7": "seven",
           "8": "eit", "9": "nain"}                      # цифру в английском названии произносят по-английски


def lat_key(text: str) -> str:
    out = []
    for s in re.findall(r"[a-z]+|[0-9]", text.lower()):
        if s.isdigit():
            out.append(_DIGITS[s])
            continue
        for rx, r in _LAT:
            s = rx.sub(r, s)
        if len(s) > 3 and s.endswith("e") and s[-2] not in _VOWELS:
            s = s[:-1]                                     # немая «e» на конце: code -> kod
        out.append(s)
    return _squeeze("".join(out))


def sound_key(text: str) -> str:
    """Запись «как звучит» для слова или названия из нескольких слов."""
    return "".join(lat_key(p) if _LATIN.fullmatch(p) else cyr_key(p) for p in _PARTS.findall(text))


def _sub(a: str, b: str) -> float:
    if a == b:
        return 0.0
    if a in _VOWELS and b in _VOWELS:
        return COST_VOWEL_SUB
    return COST_PAIR_SUB if frozenset((a, b)) in _PAIRS else 1.0


def _gap(c: str) -> float:
    return COST_VOWEL_GAP if c in _VOWELS else 1.0


@lru_cache(maxsize=400_000)
def similarity(a: str, b: str) -> float:
    """Сходство двух записей «как звучит»: 1 — одинаковы, 0 — ничего общего."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    prev = [0.0]
    for c in b:
        prev.append(prev[-1] + _gap(c))
    for x in a:
        cur = [prev[0] + _gap(x)]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + _gap(x), cur[j - 1] + _gap(y), prev[j - 1] + _sub(x, y)))
        prev = cur
    # Делим на «вес» более длинной записи в тех же единицах, что и цена правок: гласная весит мало. Иначе
    # короткие слова с одной общей парой согласных («ответ» и 8Wave) выходили бы похожими за счёт гласных.
    return max(0.0, 1.0 - prev[-1] / max(_weight(a), _weight(b)))


def _weight(key: str) -> float:
    return sum(_gap(c) for c in key)


def _cyrillic(text: str) -> bool:
    return bool(_CYRILLIC.search(text))


class Fixer:
    """Глоссарий, подготовленный к правке реплик."""

    def __init__(self, glossary: Glossary, threshold: float = 0.84, ask: float = 0.70, min_len: int = 5,
                 v2: bool = False, names: list[str] | tuple = (), lexicon=None):
        """v2 — правила второй очереди: вариант не длиннее SHORT_ALIAS букв совпадает только точно; вариант,
        который сам — обычное русское слово (по словарю lexicon), не заменяется (common_aliases — что пропущено);
        имена участников встречи (names) и слова имён из глоссария не трогаются."""
        self.glossary = glossary
        self.threshold = min(max(threshold, 0.0), 1.0)
        self.ask = min(max(ask, 0.0), self.threshold)
        self.min_len = max(min_len, 2)
        self.v2 = v2
        rules = glossary.rules()
        self.common_aliases: list[tuple[str, str]] = []    # (вариант, термин): обычные слова, которые не заменяем
        if v2:
            if lexicon is None:
                from .. import lexicon as _lexicon
                lexicon = _lexicon
            kept = []
            for rule in rules:
                good = []
                for alias in rule["from"]:
                    toks = repl.tokens(alias)
                    if len(toks) == 1 and lexicon.common(toks[0]):
                        self.common_aliases.append((alias, rule["to"]))
                    else:
                        good.append(alias)
                if good:
                    kept.append({"to": rule["to"], "from": good})
            rules = kept
        self.rules = repl.compile_rules(rules, max_rules=10_000, exact_max_len=SHORT_ALIAS if v2 else 0) if rules else None
        self.canon = {repl.norm(t.canonical): t.canonical for t in glossary.terms}
        self.known = set(self.canon) | {repl.norm(p) for p in glossary.people}
        if v2:                                             # «Иван Петров»: каждое слово имени — тоже имя
            for name in [*glossary.people, *names]:
                self.known.update(repl.norm(w) for w in name.split() if len(w) >= 3)
        # варианты «только по смыслу»: в тексте отмечаются, но не заменяются (их правит проход языковой модели)
        self.context = glossary.context_map()
        # слово «только по смыслу» по созвучию тоже не заменяется: иначе пометка ничего бы не значила
        self.exceptions = {repl.norm(x) for x in glossary.exceptions} | set(self.context)
        # термины, которые ищутся по созвучию: (запись «как звучит», правильное написание, русское ли слово)
        self.sounds: list[tuple[str, str, bool]] = []
        if self.threshold < 1.0:
            for t in glossary.terms:
                russian = _cyrillic(t.canonical) and not re.search(r"[A-Za-z]", t.canonical)
                if not t.fuzzy or sum(ch.isalnum() for ch in t.canonical) < self.min_len:
                    continue                               # короткие — только точные варианты
                if russian and t.canonical[-1].lower() not in repl._CONSONANTS:
                    continue                               # «груша»: падежную форму не восстановить — только варианты
                self.sounds.append((sound_key(t.canonical), t.canonical, russian))

    # -------------------------------------------------------------------------------------------------
    def fix(self, text: str, words: list[Word] | None = None) -> tuple[str, list[dict]]:
        """Правит одну реплику. Возвращает новый текст и записи о правках и вопросах.

        words — слова реплики со временем (если есть): тогда у записи будет время слова в записи встречи.
        У каждой записи в "_span" — место правки в новом тексте (знаки), у вопроса — место слова.
        """
        parts = text.split()
        if not parts:
            return text, []
        timed = words is not None and [w.text.strip() for w in words] == parts
        els = [{"text": p, "time": (words[i].start, words[i].end) if timed else None, "fix": None,
                "prob": words[i].prob if timed else None} for i, p in enumerate(parts)]
        if self.rules:
            els = self._aliases(els)
        els = self._sounds(els)
        if self.context:
            self._context(els)
        out, fixes, pos = [], [], 0
        for el in els:
            start = pos + len(repl._EDGES.match(el["text"]).group(1))
            for rec in ([el["fix"]] if el["fix"] else []) + el.get("asks", []):
                rec["_span"] = (start, start + len(rec["to"] if rec["status"] == "applied" else rec["from"]))
                rec["_time"] = el["time"]
                rec["_prob"] = el["prob"]
                fixes.append(rec)
            out.append(el["text"])
            pos += len(el["text"]) + 1
        return " ".join(out), fixes

    # -------------------------------------------------------------------------------------------------
    def _aliases(self, els: list[dict]) -> list[dict]:
        """Точные варианты: слова реплики прогоняются через словарь замен, номера слов едут вместо времени."""
        pseudo = [Word(float(i), float(i + 1), el["text"]) for i, el in enumerate(els)]
        changed, hits = repl.apply(pseudo, self.rules)
        if not hits:
            return els
        out = []
        for w in changed:
            a, b = int(w.start), int(w.end)
            src = els[a:b]
            old = " ".join(e["text"] for e in src)
            el = {"text": w.text, "time": _join_time(src), "fix": None, "prob": _min_prob(src)}
            if w.text != old:
                core = _core(w.text)
                term = max((t for t in hits if repl.norm(core).startswith(repl.norm(t))), key=len, default=core)
                el["fix"] = {"from": _core(old), "to": core, "term": term, "reason": "alias", "score": 1.0,
                             "status": "applied"}
            out.append(el)
        return out

    def _context(self, els: list[dict]) -> None:
        """Отмечает слова — варианты «только по смыслу» (обычное слово, которое иногда значит термин): запись
        со статусом context. Текст не меняется."""
        for el in els:
            if el["fix"]:
                continue
            core = _core(el["text"])
            low = repl.norm(core)
            term = self.context.get(low)
            if term is None:
                for e in repl.ENDINGS:
                    if low.endswith(e) and len(low) - len(e) >= MIN_STEM and low[:-len(e)] in self.context:
                        term = self.context[low[:-len(e)]]
                        break
            if term is not None and not any(a.get("term") == term for a in el.get("asks", [])):
                el.setdefault("asks", []).append({"from": core, "to": None, "term": term, "reason": "context",
                                                  "score": None, "status": "context"})

    # -------------------------------------------------------------------------------------------------
    def _candidates(self, els: list[dict], p: int, n: int) -> list[tuple[float, str, str]]:
        """Термины, созвучные словам els[p:p+n]: [(сходство, термин, окончание)], лучшие первыми."""
        window = els[p:p + n]
        if any(e["fix"] for e in window):
            return []
        split = [repl._EDGES.match(e["text"]).groups() for e in window]
        cores = [s[1] for s in split]
        if not all(cores) or not all(any(ch.isalpha() for ch in c) for c in cores):
            return []
        for i in range(n - 1):                             # между словами термина — только пробел или дефис
            if not (repl._glue(split[i][2]) and repl._glue(split[i + 1][0])):
                return []
        norms = [repl.norm(c) for c in cores]
        if any(x in self.exceptions for x in norms):
            return []
        if n > 1 and min(len(norms[0]), len(norms[-1])) < MIN_EDGE:
            return []                                      # «апельсин и»: предлог или союз — не часть термина
        joined = " ".join(norms)
        if joined in self.known or any(x in self.known for x in norms):
            return []                                      # уже термин или имя — трогать нечего
        last = cores[-1]
        variants = [("".join(sound_key(c) for c in cores), "")]
        head = "".join(sound_key(c) for c in cores[:-1])
        m = _MIXED.fullmatch(last)
        if m and m.group(2) in repl.ENDINGS:
            variants.append((head + sound_key(m.group(1)), ""))         # «Pelicanом»: окончание отбрасывается
        elif _cyrillic(last) and not _LATIN.search(last):
            low = repl.norm(last)
            for e in repl.ENDINGS:
                if low.endswith(e) and len(low) - len(e) >= MIN_STEM:
                    if low[:-len(e)] in self.exceptions:
                        return []
                    variants.append((head + cyr_key(low[:-len(e)]), e))
        best: dict[str, tuple[float, str]] = {}
        for key, ending in variants:
            if len(key) < self.min_len - 1:
                continue
            for tkey, term, russian in self.sounds:
                if not 0.6 * len(tkey) <= len(key) <= 1.6 * len(tkey):
                    continue
                if russian and n == 1 and _same_word(norms[0], repl.norm(term)):
                    continue                               # то же слово в другом падеже — оно написано верно
                score = similarity(key, tkey) - (0.01 if ending else 0.0)   # при равенстве — без снятия окончания
                # два русских слова чаще похожи случайно («порт» и «торт») — спрашиваем о них реже
                floor = min(self.ask + RUSSIAN_ASK_EXTRA, self.threshold) if russian else self.ask
                if score >= floor and score > best.get(term, (0.0, ""))[0]:
                    best[term] = (score, ending)
        return sorted(((s, t, e) for t, (s, e) in best.items()), reverse=True)

    def _sounds(self, els: list[dict]) -> list[dict]:
        if not self.sounds and not self.canon:
            return els
        found: list[tuple[float, int, int, list]] = []
        for p in range(len(els)):
            for n in range(1, min(MAX_WINDOW, len(els) - p) + 1):
                if n == 1 and not els[p]["fix"]:
                    case = self._case(els[p])
                    if case:
                        found.append((2.0, p, 1, case))    # то же слово другим регистром — вне очереди
                        continue
                cands = self._candidates(els, p, n) if self.sounds else []
                if cands:
                    found.append((cands[0][0], p, n, cands))
        if not found:
            return els
        taken: set[int] = set()
        plan: dict[int, tuple[int, list]] = {}
        for score, p, n, cands in sorted(found, key=lambda f: (-f[0], -f[2], f[1])):
            if any(i in taken for i in range(p, p + n)):
                continue
            taken.update(range(p, p + n))
            plan[p] = (n, cands)
        out, p = [], 0
        while p < len(els):
            if p not in plan:
                out.append(els[p])
                p += 1
                continue
            n, cands = plan[p]
            src = els[p:p + n]
            old = " ".join(e["text"] for e in src)
            lead = repl._EDGES.match(src[0]["text"]).group(1)
            trail = repl._EDGES.match(src[-1]["text"]).group(3)
            heard = _core(old)
            if isinstance(cands, dict):                    # регистр
                new = cands["to"]
                out.append({"text": lead + new + trail, "time": _join_time(src), "prob": _min_prob(src),
                            "fix": {"from": heard, **cands}})
            else:
                score, term, ending = cands[0]
                if score >= self.threshold and _cased(term, ending, heard) == heard:
                    out.extend(src)                        # уже написано как надо — правки нет
                elif score >= self.threshold:
                    new = _cased(term, ending, heard)
                    out.append({"text": lead + new + trail, "time": _join_time(src), "prob": _min_prob(src),
                                "fix": {"from": heard, "to": new, "term": term, "reason": "fuzzy",
                                        "score": round(score, 3), "status": "applied"}})
                else:                                      # похоже, но не настолько — спросим владельца
                    ask = {"from": heard, "to": None, "term": term, "reason": "fuzzy", "score": round(score, 3),
                           "status": "ask",
                           "suggestions": [{"term": t, "score": round(s, 3)} for s, t, _ in cands[:SUGGESTIONS]]}
                    src[0].setdefault("asks", []).append(ask)
                    out.extend(src)
            p += n
        return out

    def _case(self, el: dict) -> dict | None:
        """Слово совпадает с термином, но написано не так: «pelican» -> «Pelican»."""
        core = _core(el["text"])
        term = self.canon.get(repl.norm(core))
        if term is None or core == term or core == term[:1].upper() + term[1:]:
            return None
        if not any(c.isupper() for c in term) and not _LATIN.search(term):
            return None                                    # русское слово строчными: регистр — дело фразы
        return {"to": term, "term": term, "reason": "case", "score": 1.0, "status": "applied"}


def review(glossary: Glossary, lexicon=None) -> dict:
    """Что в глоссарии поведёт себя иначе с правилами второй очереди (для `glossary check`):
    common — варианты, которые сами обычные слова (не заменяются, пока не помечены context_only);
    short — короткие варианты (совпадают только точно); dictionary — есть ли словарь, чтобы судить об обычных."""
    if lexicon is None:
        from .. import lexicon as _lexicon
        lexicon = _lexicon
    common, short = [], []
    for t in glossary.terms:
        for alias in t.aliases:
            toks = repl.tokens(alias)
            if len(toks) == 1 and lexicon.common(toks[0]):
                common.append((alias, t.canonical))
            elif sum(len(x) for x in toks) <= SHORT_ALIAS and toks[-1][-1] in repl._CONSONANTS:
                short.append((alias, t.canonical))
    return {"common": common, "short": short, "dictionary": lexicon.available(),
            "dictionary_problem": None if lexicon.available() else lexicon.problem()}


def _same_word(word: str, term: str) -> bool:
    """Слово — это термин в какой-то падежной форме («апельсина» при термине «апельсин»)."""
    return word == term or (word.startswith(term) and word[len(term):] in repl.ENDINGS)


def find_word(text: str, heard: str) -> list[tuple[int, int]]:
    """Где в реплике стоит услышанное слово (или несколько слов подряд): места целых слов, без учёта регистра."""
    words = heard.split()
    pattern = r"(?<!\w)" + r"[\s\-‐‑–—]+".join(re.escape(w) for w in words) + r"(?!\w)"
    return [m.span() for m in re.finditer(pattern, text, flags=re.IGNORECASE)]


def heard_ending(heard: str, term: str) -> str:
    """Падежное окончание услышанного слова, если без него оно заметно ближе к термину."""
    key = sound_key(term)
    low = repl.norm(heard)
    best, ending = similarity(sound_key(low), key), ""
    for e in repl.ENDINGS:
        if low.endswith(e) and len(low) - len(e) >= MIN_STEM:
            score = similarity(sound_key(low[:-len(e)]), key)
            if score > best + 0.02:
                best, ending = score, e
    return ending


def spell(term: str, heard: str) -> str:
    """Как записать термин на месте услышанного: «апильсину» при термине «апельсин» -> «апельсину»,
    «пеликену» при «Pelican» -> «Pelican» (латинице и цифрам окончание не возвращается)."""
    russian = _cyrillic(term) and not _LATIN.search(term)
    ending = heard_ending(heard, term) if russian and term[-1].lower() in repl._CONSONANTS else ""
    return _cased(term, ending, heard)


def _core(text: str) -> str:
    """Слово без знаков препинания по краям (у нескольких слов — по краям всей группы)."""
    return repl._EDGES.match(text).group(2)


def _join_time(els: list[dict]) -> tuple[float, float] | None:
    times = [e["time"] for e in els if e["time"]]
    return (times[0][0], times[-1][1]) if times else None


def _min_prob(els: list[dict]) -> float | None:
    probs = [e["prob"] for e in els if e.get("prob") is not None]
    return min(probs) if probs else None


def _cased(term: str, ending: str, heard: str) -> str:
    """Как записать термин на месте услышанного: русскому слову возвращается окончание и заглавная буква."""
    out = term
    plain = bool(re.fullmatch(r"[\w -]+", term)) and "_" not in term
    if ending and _cyrillic(term) and not _LATIN.search(term) and term[-1].lower() in repl._CONSONANTS:
        out += ending
    if plain and heard[:1].isupper() and out == out.lower():
        out = out[:1].upper() + out[1:]
    return out


def apply(utterances: list[dict], glossary: Glossary, threshold: float = 0.84, ask: float = 0.70,
          min_len: int = 5, words: list | None = None, fixer: "Fixer | None" = None) -> tuple[list[str], list[dict]]:
    """Правит реплики встречи. Возвращает новые тексты (по одному на реплику) и записи о правках.

    utterances — реплики из meeting.json; words — слова каждой реплики со временем (или None).
    У записи: "utterance" — номер реплики с 1, "time"/"end" — время слова в записи встречи, если известно,
    иначе время реплики. fixer — готовый Fixer (с правилами второй очереди), иначе он собирается по порогам.
    """
    fixer = fixer or Fixer(glossary, threshold, ask, min_len)
    texts, fixes = [], []
    for i, u in enumerate(utterances):
        text, found = fixer.fix(u["text"], words[i] if words and i < len(words) else None)
        texts.append(text)
        for rec in found:
            t = rec.pop("_time")
            prob = rec.pop("_prob")
            if prob is not None:
                rec["prob"] = prob                       # уверенность модели распознавания в этом слове
            rec.update(utterance=i + 1, track=u.get("track"),
                       time=round(t[0] if t else u["start"], 2), end=round(t[1] if t else u["end"], 2),
                       exact_time=bool(t))
        fixes += found
    return texts, fixes

"""Глоссарий: как правильно писать термины и имена и как их пишет модель на слух. Файл glossary.yaml.

Русскоязычная модель распознавания пишет английские термины кириллицей на слух («пеликен», «эйтвэйв»), и
каждый раз по-своему. Глоссарий — единственное место, где записано, как надо:

    terms:
      - canonical: 8Wave                # как писать
        aliases: [эйт-вейв, эйтвэйв]    # как модель пишет на слух — заменяется точно (с падежными окончаниями)
      - canonical: Pelican              # без вариантов: ищется по созвучию (postprocess/glossary_fix.py)
      - canonical: UFO
        fuzzy: false                    # по созвучию не искать, только точные варианты
      - canonical: Mango
        aliases:
          - мэнго
          - {alias: манго, context_only: true}   # обычное слово: само не заменяется, только по смыслу —
                                                 # его правит проход языковой модели (если он включён)
    people: [Матвей, Мария]             # имена: на них разрешено править проходу языковой модели
    exceptions: [пеликан]               # обычные слова, которые по созвучию заменять нельзя

Варианты «только по смыслу» можно записать и на весь термин: `context_only: true` (все его варианты) или
`context_only: [манго]` (перечисленные). Незнакомые ключи файл не ломают — о них говорит `glossary check`.

Дополнения к глоссарию — отдельные файлы того же вида рядом с основным: всё, что начинается так же
(`glossary.команда.yaml`, `glossary-2.yml`), и всё из папки `glossary.d/`. Термины складываются; у термина,
который есть в обоих файлах, складываются варианты. Дополнение с ошибкой пропускается, основной файл действует.

Файл личный: в нём рабочие названия и имена коллег, поэтому он лежит вне репозитория, рядом с базой
голосов (`[paths] glossary`). В репозитории — только выдуманный образец glossary.example.yaml.
Пока файла нет, глоссарий собирается из старых настроек `[asr] glossary` и `[asr] replacements`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import replacements as repl
from .util import nfc, write_text_atomic

MAX_TERMS = 500
MAX_PEOPLE = 300
MAX_EXCEPTIONS = 500
_KEYS = {"terms", "people", "exceptions"}
_TERM_KEYS = {"canonical", "aliases", "alias", "fuzzy", "context_only", "context_aliases"}
_ALIAS_KEYS = ("alias", "text", "value", "from", "heard")      # как может называться вариант, записанный таблицей
EXTRA_SUFFIXES = (".yaml", ".yml")

HEADER = """\
# Глоссарий meetscribe: как писать термины и имена в стенограммах.
#   canonical — правильное написание;
#   aliases   — как распознавание пишет это слово на слух (заменяется точно, падежные окончания учитываются);
#   fuzzy: false — не искать этот термин по созвучию (для коротких слов и слов, похожих на обычные);
#   context_only: [вариант] — обычные слова, которые значат термин только по смыслу: сами не заменяются,
#                их правит проход языковой модели;
#   people    — имена; exceptions — обычные слова, которые заменять нельзя.
# Файл личный, в git не попадает. Проверить: meetscribe glossary check
# Пример:
#   terms:
#     - canonical: Pelican
#       aliases: [пеликен, пиликан]
#     - canonical: UFO
#       aliases: [уфо]
#       fuzzy: false
#   people: [Матвей, Мария]
#   exceptions: [манго]
"""


class GlossaryError(ValueError):
    pass


@dataclass(frozen=True)
class Term:
    canonical: str
    aliases: tuple[str, ...] = ()
    fuzzy: bool = True
    # варианты «только по смыслу» (context_only): обычные слова, которые механически не заменяются
    context: tuple[str, ...] = ()


@dataclass
class Glossary:
    terms: list[Term] = field(default_factory=list)
    people: list[str] = field(default_factory=list)
    exceptions: list[str] = field(default_factory=list)
    source: str = ""                      # откуда прочитан: путь к файлу или «настройки»
    warnings: list[str] = field(default_factory=list)     # что в файлах не так, но работе не мешает
    files: list[str] = field(default_factory=list)        # дополнения, которые вошли в глоссарий

    def context_map(self) -> dict[str, str]:
        """Варианты «только по смыслу»: {вариант для сравнения: правильное написание}."""
        return {repl.norm(a): t.canonical for t in self.terms for a in t.context}

    def with_names(self, names) -> "Glossary":
        """Тот же глоссарий, к именам которого добавлены участники встречи (их имена — тоже правильные написания)."""
        seen = {repl.norm(p) for p in self.people}
        extra = []
        for name in names or []:
            name = nfc(" ".join(str(name).split()))
            if name and repl.norm(name) not in seen:
                seen.add(repl.norm(name))
                extra.append(name)
        if not extra:
            return self
        return Glossary(self.terms, self.people + extra, self.exceptions, self.source, self.warnings, self.files)

    def __bool__(self) -> bool:
        return bool(self.terms or self.people)

    def canonicals(self) -> list[str]:
        return [t.canonical for t in self.terms]

    def rules(self) -> list[dict]:
        """Точные замены в виде словаря замен (replacements.py)."""
        return [{"to": t.canonical, "from": list(t.aliases)} for t in self.terms if t.aliases]

    def allowed(self) -> dict[str, str]:
        """На что можно править: {написание для сравнения: правильное написание} по терминам и именам."""
        return {repl.norm(x): x for x in [*self.people, *self.canonicals()]}

    def stats(self) -> dict:
        return {"terms": len(self.terms), "aliases": sum(len(t.aliases) for t in self.terms),
                "people": len(self.people), "exceptions": len(self.exceptions)}

    def context_count(self) -> int:
        return sum(len(t.context) for t in self.terms)


def _scalar(value, what: str) -> str:
    if not isinstance(value, str):
        raise GlossaryError(f"{what}: ожидается строка, а не {type(value).__name__}")
    text = nfc(" ".join(value.split()))
    if not text:
        raise GlossaryError(f"{what}: пусто")
    if len(text) > repl.MAX_LEN:
        raise GlossaryError(f"{what} «{text[:20]}…» длиннее {repl.MAX_LEN} знаков")
    return text


def _strings(value, what: str) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise GlossaryError(f"{what}: ожидается список")
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _scalar(item, what)
        if repl.norm(text) not in seen:
            seen.add(repl.norm(text))
            out.append(text)
    return out


def _flag(value, what: str) -> bool:
    if isinstance(value, bool):
        return value
    low = str(value).strip().lower()
    if low in ("true", "yes", "on", "да", "1"):
        return True
    if low in ("false", "no", "off", "нет", "0"):
        return False
    raise GlossaryError(f"{what}: нужно true или false, а не {value!r}")


def _aliases(item: dict, canonical: str, warnings: list[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Варианты термина: (обычные, «только по смыслу»). Вариант — строка или таблица {alias: …, context_only: true}."""
    what = f"термин «{canonical}», aliases"
    raw: list = []
    for key in ("aliases", "alias"):                       # «alias» — частая описка, читается так же
        value = item.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, (str, dict)):
            value = [value]
        if not isinstance(value, list):
            raise GlossaryError(f"{what}: ожидается список")
        raw += value
    plain: list = []
    context: list = []
    for entry in raw:
        if isinstance(entry, dict):
            key = next((k for k in _ALIAS_KEYS if k in entry), None)
            if key is None:
                raise GlossaryError(f"{what}: у варианта-таблицы нужен ключ alias")
            odd = set(entry) - {key, "context_only"}
            if odd:
                warnings.append(f"термин «{canonical}», вариант «{entry[key]}»: ключи "
                                f"{', '.join(sorted(map(str, odd)))} не используются")
            (context if _flag(entry.get("context_only", False), f"{what}, context_only") else plain).append(entry[key])
        else:
            plain.append(entry)
    whole = item.get("context_only")
    if isinstance(whole, list):                            # context_only: [вариант, вариант]
        context += whole
    elif whole not in (None, "") and _flag(whole, f"термин «{canonical}», context_only"):
        context, plain = context + plain, []               # context_only: true — все варианты термина
    listed = item.get("context_aliases")
    if listed not in (None, ""):
        context += listed if isinstance(listed, list) else [listed]
    context_out = tuple(a for a in _strings(context, f"термин «{canonical}», context_only") if a != canonical)
    for a in context_out:
        toks = repl.tokens(a)
        if not toks or not all(t.isalnum() for t in toks) or len(toks) > repl.MAX_TOKENS:
            raise GlossaryError(f"термин «{canonical}», вариант «{a}»: допустимы буквы, цифры, пробел и дефис, "
                                f"не больше {repl.MAX_TOKENS} слов")
    only = {repl.norm(a) for a in context_out}
    plain_out = tuple(a for a in _strings(plain, what) if a != canonical and repl.norm(a) not in only)
    return plain_out, context_out


def parse(data, source: str = "") -> Glossary:
    """Проверяет разобранный YAML и собирает глоссарий. GlossaryError — с указанием, что и где не так.
    Незнакомые разделы и ключи — не ошибка: о них говорят warnings (файл могут дополнять не только мы)."""
    if data in (None, ""):
        return Glossary(source=source)
    if not isinstance(data, dict):
        raise GlossaryError("в файле ожидаются разделы terms, people, exceptions")
    warnings: list[str] = []
    unknown = set(data) - _KEYS
    if unknown:
        warnings.append(f"разделы {', '.join(sorted(map(str, unknown)))} не используются (есть terms, people, exceptions)")
    raw_terms = data.get("terms") or []
    if not isinstance(raw_terms, list):
        raise GlossaryError("terms: ожидается список")
    terms: list[Term] = []
    seen: dict[str, str] = {}
    for i, item in enumerate(raw_terms, 1):
        if isinstance(item, str):
            item = {"canonical": item}
        if not isinstance(item, dict) or "canonical" not in item:
            raise GlossaryError(f"terms, запись {i}: нужен ключ canonical")
        canonical = _scalar(item["canonical"], f"terms, запись {i}, canonical")
        extra = set(item) - _TERM_KEYS
        if extra:
            warnings.append(f"термин «{canonical}»: ключи {', '.join(sorted(map(str, extra)))} не используются")
        key = repl.norm(canonical)
        if key in seen:
            raise GlossaryError(f"термин «{canonical}» записан дважды (второй раз — запись {i})")
        seen[key] = canonical
        aliases, context = _aliases(item, canonical, warnings)
        terms.append(Term(canonical, aliases, _flag(item.get("fuzzy", True), f"термин «{canonical}», fuzzy"), context))
    if len(terms) > MAX_TERMS:
        raise GlossaryError(f"терминов {len(terms)}, а можно не больше {MAX_TERMS}")
    out = Glossary(terms, _strings(data.get("people"), "people"), _strings(data.get("exceptions"), "exceptions"),
                   source, warnings)
    if len(out.people) > MAX_PEOPLE or len(out.exceptions) > MAX_EXCEPTIONS:
        raise GlossaryError(f"слишком длинный список: имён не больше {MAX_PEOPLE}, исключений — {MAX_EXCEPTIONS}")
    _validate(out)
    return out


def _validate(glossary: Glossary) -> None:
    try:
        # один вариант у двух терминов, вариант, равный чужому термину, слишком короткий вариант — всё ловится здесь
        repl.normalize(glossary.rules(), max_rules=MAX_TERMS)
    except repl.ReplacementError as e:
        raise GlossaryError(str(e)) from e


def merge(base: Glossary, extra: Glossary) -> Glossary:
    """Основной глоссарий с дополнением: новые термины добавляются, у общих складываются варианты.
    GlossaryError — если вместе они противоречат друг другу (один вариант у двух терминов)."""
    terms = list(base.terms)
    index = {repl.norm(t.canonical): i for i, t in enumerate(terms)}
    for t in extra.terms:
        i = index.get(repl.norm(t.canonical))
        if i is None:
            index[repl.norm(t.canonical)] = len(terms)
            terms.append(t)
            continue
        old = terms[i]
        context = old.context + tuple(a for a in t.context if repl.norm(a) not in {repl.norm(x) for x in old.context})
        only = {repl.norm(a) for a in context}
        aliases = tuple(a for a in old.aliases + tuple(a for a in t.aliases
                                                       if repl.norm(a) not in {repl.norm(x) for x in old.aliases})
                        if repl.norm(a) not in only and a != old.canonical)
        terms[i] = Term(old.canonical, aliases, old.fuzzy and t.fuzzy, context)

    def union(a: list[str], b: list[str]) -> list[str]:
        seen = {repl.norm(x) for x in a}
        return a + [x for x in b if repl.norm(x) not in seen]

    out = Glossary(terms, union(base.people, extra.people), union(base.exceptions, extra.exceptions), base.source,
                   base.warnings + extra.warnings, base.files)
    if len(out.terms) > MAX_TERMS or len(out.people) > MAX_PEOPLE or len(out.exceptions) > MAX_EXCEPTIONS:
        raise GlossaryError(f"вместе с дополнением слишком много записей (терминов не больше {MAX_TERMS})")
    _validate(out)
    return out


def extra_files(path: Path) -> list[Path]:
    """Дополнения к глоссарию: файлы рядом с основным, чьё имя начинается так же («glossary.команда.yaml»,
    «glossary-2.yml»), и всё из папки «glossary.d». Образцы (.example) и резервные копии не считаются."""
    path = Path(path)
    out: list[Path] = []
    try:
        near = sorted(p for p in path.parent.iterdir() if p.name.startswith(path.stem) and p != path)
    except OSError:
        near = []
    for p in near:
        if p.is_file() and p.suffix.lower() in EXTRA_SUFFIXES and ".example" not in p.name:
            out.append(p)
    folder = path.parent / f"{path.stem}.d"
    if folder.is_dir():
        out += sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in EXTRA_SUFFIXES)
    return out


def loads(text: str, source: str = "") -> Glossary:
    try:
        import yaml  # type: ignore
    except ImportError as e:
        raise GlossaryError("не установлен пакет для чтения YAML: uv sync") from e
    try:
        # BaseLoader: все значения — строки («NO», «8», «1.0» остаются словами), объектов Python не создаёт
        data = yaml.load(text, Loader=yaml.BaseLoader)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f"строка {mark.line + 1}: " if mark is not None else ""
        raise GlossaryError(f"{where}{getattr(e, 'problem', None) or e}") from e
    return parse(data, source)


def read(path: Path) -> Glossary:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise GlossaryError(f"{path.name} не читается: {e.strerror or e}") from e
    try:
        return loads(text, str(path))
    except GlossaryError as e:
        raise GlossaryError(f"{path.name}: {e}") from e


def info(cfg) -> dict:
    """Состояние глоссария для окна настроек и `meetscribe glossary show`: где лежит, читается ли, сколько в нём."""
    path = cfg.glossary_path
    out = {"path": str(path), "exists": path.exists(), "ok": True, "error": None,
           "enabled": cfg.postprocess.glossary_enabled}
    try:
        g = load(cfg)
        out.update(source=g.source, **g.stats(), context=g.context_count(), files=g.files, warnings=g.warnings)
    except GlossaryError as e:
        out.update(ok=False, error=str(e), source=str(path), terms=0, aliases=0, people=0, exceptions=0,
                   context=0, files=[], warnings=[])
    return out


def from_settings(terms: list[str], rules: list[dict]) -> Glossary:
    """Глоссарий из старых настроек: список терминов-подсказок и словарь замен."""
    out: dict[str, Term] = {}
    for rule in repl.normalize(rules or []):
        out[repl.norm(rule["to"])] = Term(rule["to"], tuple(rule["from"]))
    for term in terms or []:
        out.setdefault(repl.norm(term), Term(nfc(term)))
    return Glossary(list(out.values()), source="настройки")


def load(cfg) -> Glossary:
    """Глоссарий этого Mac: файл `[paths] glossary` (а пока его нет — старые настройки [asr]) и дополнения к нему
    (extra_files). Ошибка в основном файле — GlossaryError; дополнение с ошибкой пропускается с предупреждением."""
    path = cfg.glossary_path
    if path.exists():
        out = read(path)
    else:
        try:
            out = from_settings(cfg.asr.glossary, cfg.asr.replacements)
        except repl.ReplacementError as e:
            raise GlossaryError(f"словарь замен в настройках: {e}") from e
    for extra in extra_files(path):
        try:
            out = merge(out, read(extra))
            out.files.append(str(extra))
        except GlossaryError as e:
            text = str(e)
            out.warnings.append(f"дополнение пропущено — {text if text.startswith(extra.name) else f'{extra.name}: {text}'}")
    return out


# ---------------------------------------------------------------------------------------------------------
# Запись. Файл правят руками, поэтому программа дописывает его построчно и не трогает чужие строки и комментарии.

_PLAIN = re.compile(r"[\wа-яА-ЯёЁ][\wа-яА-ЯёЁ .+/@()-]*")


def quote(text: str) -> str:
    """Значение для YAML: без кавычек, если оно простое, иначе в двойных кавычках."""
    if _PLAIN.fullmatch(text) and text == text.strip() and ": " not in text and " #" not in text:
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _flow(items) -> str:
    return "[" + ", ".join(quote(x) for x in items) + "]"


def _term_lines(term: Term) -> list[str]:
    lines = [f"  - canonical: {quote(term.canonical)}"]
    if term.aliases:
        lines.append(f"    aliases: {_flow(term.aliases)}")
    if not term.fuzzy:
        lines.append("    fuzzy: false")
    if term.context:
        lines.append(f"    context_only: {_flow(term.context)}")
    return lines


def dumps(glossary: Glossary) -> str:
    lines = [HEADER, "terms:"]
    for term in glossary.terms:
        lines += _term_lines(term)
    if not glossary.terms:
        lines[-1] = "terms: []"
    lines.append(f"people: {_flow(glossary.people)}")
    lines.append(f"exceptions: {_flow(glossary.exceptions)}")
    return "\n".join(lines) + "\n"


def ensure_file(cfg) -> Path:
    """Файл глоссария для правки. Если его ещё нет, создаётся из терминов и замен в настройках: иначе первая
    же дописанная строка стала бы всем глоссарием, а прежние термины перестали бы читаться."""
    path = cfg.glossary_path
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        write(path, from_settings(cfg.asr.glossary, cfg.asr.replacements))
    return path


def write(path: Path, glossary: Glossary) -> None:
    text = dumps(glossary)
    loads(text)                                        # то, что записали, обязано читаться
    write_text_atomic(Path(path), text)


def _backup(path: Path) -> None:
    write_text_atomic(path.with_name(path.name + ".bak"), path.read_text(encoding="utf-8"))


def _rewrite(path: Path, change) -> Glossary:
    """Запасной путь правки: файл переписывается целиком (комментарии пропадают, прежний остаётся в .bak)."""
    current = read(path) if path.exists() else Glossary()
    new = change(current)
    parse({"terms": [{"canonical": t.canonical, "aliases": list(t.aliases), "fuzzy": t.fuzzy} for t in new.terms],
           "people": new.people, "exceptions": new.exceptions})
    if path.exists():
        _backup(path)
    write(path, new)
    return read(path)


def _try_lines(path: Path, edit, check) -> Glossary | None:
    """Правит файл построчно. None — строки не нашлись или результат не тот: тогда файл переписывается целиком."""
    if not path.exists():
        return None
    old = path.read_text(encoding="utf-8")
    lines = old.split("\n")
    if not edit(lines):
        return None
    text = "\n".join(lines)
    try:
        new = loads(text, str(path))
    except GlossaryError:
        return None
    if not check(new):
        return None
    write_text_atomic(path, text)
    return new


def add_alias(path: Path, canonical: str, alias: str) -> Glossary:
    """Дописывает вариант «как слышится» к термину; термина ещё нет — добавляет его вместе с вариантом."""
    path, canonical, alias = Path(path), nfc(" ".join(canonical.split())), nfc(" ".join(alias.split()))
    key = repl.norm(canonical)

    def change(g: Glossary) -> Glossary:
        terms, found = [], False
        for t in g.terms:
            if repl.norm(t.canonical) == key:
                found = True
                if alias != t.canonical and repl.norm(alias) not in {repl.norm(a) for a in t.aliases}:
                    t = Term(t.canonical, t.aliases + (alias,), t.fuzzy)
            terms.append(t)
        if not found:
            terms.append(Term(canonical, (alias,) if alias != canonical else ()))
        return Glossary(terms, g.people, g.exceptions, g.source)

    current = read(path) if path.exists() else Glossary()
    wanted = change(current)
    if wanted.terms == current.terms:
        return current                                 # такой вариант уже записан
    parse({"terms": [{"canonical": t.canonical, "aliases": list(t.aliases)} for t in wanted.terms]})   # противоречия — до записи
    existing = next((t for t in current.terms if repl.norm(t.canonical) == key), None)

    def edit(lines: list[str]) -> bool:
        if existing is None:
            return _insert_term(lines, Term(canonical, (alias,) if alias != canonical else ()))
        at = _find_term(lines, existing.canonical)
        if at is None:
            return False
        indent = re.match(r"\s*", lines[at]).group() + "  "
        end = _entry_end(lines, at)
        for i in range(at + 1, end):
            m = re.match(r"^(\s*aliases:\s*)\[(.*)\](\s*(?:#.*)?)$", lines[i])
            if m:
                inner = m.group(2).strip()
                lines[i] = f"{m.group(1)}[{inner + ', ' if inner else ''}{quote(alias)}]{m.group(3)}"
                return True
            if re.match(r"^\s*aliases:\s*(#.*)?$", lines[i]):          # варианты столбиком: «- вариант» на строку
                last = i
                for j in range(i + 1, end):
                    if re.match(r"^\s*-\s", lines[j]):
                        last = j
                item_indent = re.match(r"\s*", lines[last]).group() if last > i else indent + "  "
                lines.insert(last + 1, f"{item_indent}- {quote(alias)}")
                return True
        lines.insert(at + 1, f"{indent}aliases: {_flow([alias])}")
        return True

    done = _try_lines(path, edit, lambda g: g.terms == wanted.terms)
    return done if done is not None else _rewrite(path, change)


def add_exception(path: Path, word: str) -> Glossary:
    """Дописывает обычное слово, которое по созвучию заменять нельзя."""
    path, word = Path(path), nfc(" ".join(word.split()))

    def change(g: Glossary) -> Glossary:
        if repl.norm(word) in {repl.norm(x) for x in g.exceptions}:
            return g
        return Glossary(g.terms, g.people, g.exceptions + [word], g.source)

    current = read(path) if path.exists() else Glossary()
    wanted = change(current)
    if wanted.exceptions == current.exceptions:
        return current

    def edit(lines: list[str]) -> bool:
        for i, line in enumerate(lines):
            m = re.match(r"^(exceptions:\s*)\[(.*)\](\s*(?:#.*)?)$", line)
            if m:
                inner = m.group(2).strip()
                lines[i] = f"{m.group(1)}[{inner + ', ' if inner else ''}{quote(word)}]{m.group(3)}"
                return True
        if any(re.match(r"^exceptions:", line) for line in lines):
            return False                               # список записан столбиком — переписываем файл целиком
        while lines and not lines[-1].strip():
            lines.pop()
        lines += [f"exceptions: {_flow([word])}", ""]
        return True

    done = _try_lines(path, edit, lambda g: g.exceptions == wanted.exceptions)
    return done if done is not None else _rewrite(path, change)


def _find_term(lines: list[str], canonical: str) -> int | None:
    for i, line in enumerate(lines):
        m = re.match(r"^\s*-\s*canonical:\s*(.*?)\s*(?:#.*)?$", line)
        if m and repl.norm(nfc(m.group(1).strip("\"'"))) == repl.norm(canonical):
            return i
    return None


def _entry_end(lines: list[str], at: int) -> int:
    """Номер строки, на которой запись термина кончилась: следующая запись или следующий раздел."""
    base = len(re.match(r"\s*", lines[at]).group())
    for i in range(at + 1, len(lines)):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if len(re.match(r"\s*", line).group()) <= base:
            return i
    return len(lines)


def _insert_term(lines: list[str], term: Term) -> bool:
    """Новый термин — в конец раздела terms."""
    start = next((i for i, line in enumerate(lines) if re.match(r"^terms:\s*(#.*)?$", line)), None)
    if start is None:
        return False
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if re.match(r"^\S", lines[i]) and not lines[i].startswith("#"):
            end = i
            break
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines[end:end] = _term_lines(term)
    return True

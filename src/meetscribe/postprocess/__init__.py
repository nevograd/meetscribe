"""Постобработка готовых реплик: правка терминов по глоссарию и (по желанию) проход локальной языковой модели.

Работает после сборки реплик и сверки голосов, до записи стенограммы. Меняет только текст реплик: таймкоды,
спикеры и близость голосов остаются как были. Что именно поправлено — в `<имя>.fixes.json`, текст до правок —
в `<имя>.raw.txt`. Если постобработка упала, стенограмма записывается как распознана (см. Pipeline.postprocess).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import replacements as repl
from ..config import Config
from ..glossary import Glossary
from ..util import now_iso, read_json, write_json_atomic

FIXES_VERSION = 1


@dataclass
class Result:
    texts: list[str]                                   # новый текст каждой реплики
    fixes: list[dict] = field(default_factory=list)    # правки (applied), вопросы (ask), отклонённое (rejected)
    notes: list[str] = field(default_factory=list)     # строки для заметок встречи
    glossary: dict = field(default_factory=dict)       # откуда глоссарий и сколько в нём всего

    def count(self, status: str, reason: str | None = None) -> int:
        return sum(1 for f in self.fixes if f["status"] == status and (reason is None or f["reason"] == reason))


def _forms(fixes: list[dict], reasons: tuple[str, ...]) -> dict[str, Counter]:
    out: dict[str, Counter] = {}
    for f in fixes:
        if f["status"] == "applied" and f["reason"] in reasons:
            out.setdefault(f["term"], Counter())[" ".join(repl.tokens(f["from"]))] += 1
    return out


def replaced(fixes: list[dict]) -> dict[str, dict]:
    """Что на что заменено по глоссарию: {"8Wave": {"эйтвэйва": 1}} — для сводки сравнения моделей."""
    return {to: dict(forms) for to, forms in sorted(_forms(fixes, ("alias", "fuzzy", "case")).items())}


def _describe(title: str, forms: dict[str, Counter]) -> str:
    items = [f"{to} — {sum(c.values())} ({', '.join(sorted(c))})" for to, c in sorted(forms.items())]
    return f"{title}: " + "; ".join(items)


def meeting_names(meeting: dict) -> list[str]:
    """Имена участников встречи: владелец и спикеры, которых программа опознала или которых назвали."""
    out: list[str] = []
    for info in (meeting.get("speakers") or {}).values():
        name = info.get("name") if isinstance(info, dict) else None
        if info.get("status") in ("self", "matched", "named") and isinstance(name, str) and name.strip():
            if name.strip() not in out:
                out.append(name.strip())
    return out


def run(meeting: dict, cfg: Config, glossary: Glossary, words: list | None = None, llm: bool = True,
        step: Callable[[str, float], None] | None = None, log: Callable[[str], None] | None = None,
        before_llm: Callable[[], None] | None = None, backend=None,
        wrap_llm: Callable | None = None) -> Result:
    """Правит реплики встречи. meeting не меняется: новые тексты и записи о правках — в ответе.

    llm=False — без прохода языковой модели, даже если он включён (сравнение моделей распознавания).
    before_llm вызывается перед загрузкой языковой модели: конвейер освобождает в нём память от моделей
    распознавания и диаризации и ждёт, пока её хватит. wrap_llm оборачивает способ запроса к модели
    (конвейер так сохраняет её ответы, чтобы прерванный проход не начинался заново).
    """
    pp = cfg.postprocess
    utts = meeting.get("utterances", [])
    result = Result([u["text"] for u in utts], glossary={"source": Path(glossary.source).name or glossary.source,
                                                         **glossary.stats()})
    if pp.glossary_v2:
        # участники встречи: их имена не правятся по созвучию, а языковой модели подсказываются как написания
        glossary = glossary.with_names(meeting_names(meeting))
    if pp.glossary_enabled and glossary.terms:
        from . import glossary_fix

        done = False
        if pp.glossary_v2:
            try:
                fixer = glossary_fix.Fixer(glossary, pp.fuzzy_threshold, pp.ask_threshold, pp.fuzzy_min_len,
                                           v2=True, names=meeting_names(meeting))
                result.texts, result.fixes = glossary_fix.apply(utts, glossary, words=words, fixer=fixer)
                done = True
                if fixer.common_aliases:
                    shown = ", ".join(f"«{a}»" for a, _ in fixer.common_aliases[:5])
                    more = len(fixer.common_aliases) - 5
                    result.notes.append(f"варианты — обычные слова, сами не заменялись: {shown}"
                                        + (f" и ещё {more}" if more > 0 else "")
                                        + " (пометка context_only в глоссарии отдаст их проходу языковой модели)")
            except Exception as e:  # noqa: BLE001 — новые правила не должны стоить встрече правки терминов
                result.notes.append(f"новые правила глоссария не сработали ({type(e).__name__}: {e}) — "
                                    "правка по прежним")
                if log is not None:
                    log(result.notes[-1])
        if not done:
            result.texts, result.fixes = glossary_fix.apply(utts, glossary, pp.fuzzy_threshold, pp.ask_threshold,
                                                            pp.fuzzy_min_len, words)
        exact = _forms(result.fixes, ("alias", "case"))
        if exact:
            result.notes.append(_describe("замены по словарю", exact))
        sound = _forms(result.fixes, ("fuzzy",))
        if sound:
            result.notes.append(_describe("заменено по созвучию с глоссарием", sound))
    if llm and pp.llm.enabled and glossary:
        from . import llm_fix

        try:
            be = backend or llm_fix.get_backend(pp.llm)     # модель не найдена — узнаём до ожидания памяти
            if before_llm is not None:
                before_llm()
            if wrap_llm is not None:
                be = wrap_llm(be)
            stats = llm_fix.apply(utts, result, glossary, pp.llm, cfg, step=step, log=log, backend=be)
            result.notes.append(llm_fix.describe(stats))
        except llm_fix.LlmFixError as e:                 # модель не скачана, сервер не отвечает — правки по глоссарию остаются
            result.notes.append(f"проход языковой модели не выполнен: {e}")
    asks = result.count("ask")
    if asks:
        result.notes.append(f"слов, в которых программа не уверена: {asks} (окно «Что это за слово?»)")
    hints = result.count("context")
    if hints:
        result.notes.append(f"слов, которые могут значить термин только по смыслу: {hints} — они не заменялись")
    return result


def fixes_path(session_dir: Path) -> Path:
    return Path(session_dir) / f"{Path(session_dir).name}.fixes.json"


def raw_path(session_dir: Path) -> Path:
    return Path(session_dir) / f"{Path(session_dir).name}.raw.txt"


def public(rec: dict) -> dict:
    """Запись о правке без служебных полей (они нужны только в памяти)."""
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def save_fixes(session_dir: Path, result: Result) -> Path:
    from .questions import question_count

    path = fixes_path(session_dir)
    write_json_atomic(path, {
        "version": FIXES_VERSION,
        "created_at": now_iso(),
        "glossary": result.glossary,
        # questions — сколько вопросов владельцу (одно слово в разных репликах и падежах — один вопрос)
        "counts": {**{s: result.count(s) for s in ("applied", "ask", "rejected")},
                   "questions": question_count(result.fixes)},
        "fixes": [public(f) for f in result.fixes],
    })
    return path


def load_fixes(session_dir: Path) -> dict:
    data = read_json(fixes_path(session_dir), None)
    return data if isinstance(data, dict) and isinstance(data.get("fixes"), list) else {"fixes": []}

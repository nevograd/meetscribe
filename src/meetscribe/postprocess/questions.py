"""Слова, в которых программа не уверена: вопросы владельцу (окно «Что это за слово?») и его ответы.

Вопрос — запись со статусом ask в `<имя>.fixes.json`: слово похоже на термин из глоссария, но не настолько,
чтобы заменить его без спроса. Одно и то же слово в разных падежах — один вопрос. Владелец слушает фрагмент
и отвечает одним из трёх способов:
  - это термин (из предложенных, из глоссария или новый) — слово исправляется в стенограмме, а в глоссарий
    дописывается вариант «как слышится», чтобы дальше такое же слово исправлялось само;
  - это обычное слово — оно уходит в исключения глоссария и больше не спрашивается;
  - пропустить — вопрос снимается только у этой встречи.
Звук режется из дорожки спикера, а если сырых дорожек уже нет — из общего mp3.
"""
from __future__ import annotations

from pathlib import Path

from .. import audio
from .. import glossary as gloss
from .. import replacements as repl
from ..glossary_mine import stem
from ..render import display_name
from ..status import busy_reason
from ..util import nfc, now_iso, read_json, write_json_atomic
from ..models import Word
from . import fixes_path, load_fixes
from .glossary_fix import Fixer, find_word, spell

CLIP_BEFORE_S = 2.0            # сколько звука до слова: одно слово без фразы вокруг не разобрать
CLIP_AFTER_S = 1.5
CLIP_MAX_S = 10.0              # когда время слова неизвестно, звучит начало реплики — не длиннее этого
MAX_TERM_LEN = 60
PLACES = 2                     # сколько мест (и фрагментов) показывать на один вопрос


class QuestionError(Exception):
    pass


def key_of(heard: str) -> str:
    """По чему слова собираются в один вопрос: основа без падежного окончания («пеликена» и «пеликену»)."""
    return stem(repl.norm(nfc(heard)))


def question_count(fixes: list[dict]) -> int:
    """Сколько вопросов открыто: одно слово в разных падежах и в разных репликах — один вопрос."""
    return len({key_of(f["from"]) for f in fixes
                if f.get("status") == "ask" and isinstance(f.get("from"), str) and f["from"].strip()})


def _meeting(session_dir: Path) -> dict:
    meeting = read_json(session_dir / f"{session_dir.name}.json")
    if not meeting:
        raise QuestionError(f"нет {session_dir.name}.json — встреча ещё не транскрибирована")
    return meeting


def _groups(data: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for rec in data["fixes"]:
        if rec.get("status") == "ask" and isinstance(rec.get("from"), str) and rec["from"].strip():
            out.setdefault(key_of(rec["from"]), []).append(rec)
    return out


def _source(session_dir: Path, track: str | None) -> Path | None:
    for p in (session_dir / f"{track or 'system'}.wav", session_dir / f"{session_dir.name}.mp3"):
        if p.exists():
            return p
    return None


def _clip(session_dir: Path, rec: dict, utt: dict, name: str) -> str | None:
    """Фрагмент со словом и фразой вокруг него; None, если звука встречи уже нет или вырезать не вышло."""
    src = _source(session_dir, rec.get("track") or utt.get("track"))
    if src is None:
        return None
    if rec.get("exact_time"):
        start, end = max(0.0, float(rec["time"]) - CLIP_BEFORE_S), float(rec.get("end", rec["time"])) + CLIP_AFTER_S
    else:
        start = max(0.0, float(utt["start"]) - 0.2)
        end = min(float(utt["end"]) + 0.3, start + CLIP_MAX_S)
    if end - start < 0.3:
        return None
    out_dir = session_dir / "clips"
    dst = out_dir / f"{name}.mp3"
    try:
        out_dir.mkdir(exist_ok=True)
        audio.cut_mp3(src, dst, start, end - start)
    except (OSError, RuntimeError):
        return None
    return str(dst)


def questions(session_dir: Path, cfg, clips: bool = True) -> dict:
    """Открытые вопросы встречи: слово, сколько раз встретилось, что предложить, где послушать."""
    session_dir = Path(session_dir)
    name = session_dir.name
    meeting = _meeting(session_dir)
    utts, speakers = meeting.get("utterances", []), meeting.get("speakers", {})
    out = []
    for n, (key, recs) in enumerate(_groups(load_fixes(session_dir)).items(), 1):
        best: dict[str, float] = {}
        for rec in recs:
            for s in rec.get("suggestions") or [{"term": rec.get("term"), "score": rec.get("score")}]:
                if s.get("term"):
                    best[s["term"]] = max(best.get(s["term"], 0.0), float(s.get("score") or 0.0))
        places = []
        for rec in recs:
            i = rec.get("utterance")
            if not isinstance(i, int) or not 1 <= i <= len(utts) or len(places) >= PLACES:
                continue
            utt = utts[i - 1]
            if not find_word(utt["text"], rec["from"]):
                continue                                  # стенограмму с тех пор правили — слова там уже нет
            places.append({
                "utterance": i, "time": round(float(rec.get("time", utt["start"])), 2),
                "speaker": display_name(speakers, utt["speaker"], cfg.speakers.min_person_speech_s),
                "text": utt["text"], "heard": rec["from"],
                "clip": _clip(session_dir, rec, utt, f"word_{n}_{len(places) + 1}") if clips else None,
            })
        forms = sorted({rec["from"] for rec in recs}, key=lambda f: (repl.norm(f), f))
        out.append({
            "id": key, "word": recs[0]["from"], "forms": forms, "count": len(recs),
            "suggestions": [{"term": t, "score": round(s, 3)} for t, s in sorted(best.items(), key=lambda x: -x[1])],
            "places": places,
        })
    info = gloss.info(cfg)
    try:
        g = gloss.load(cfg)
        terms = sorted({t.canonical for t in g.terms} | set(g.people), key=str.lower)
    except gloss.GlossaryError:
        terms = []
    txt = session_dir / f"{name}.txt"
    return {"session": name, "dir": str(session_dir), "txt": str(txt) if txt.exists() else None,
            "glossary": info["path"], "glossary_ok": info["ok"], "glossary_error": info["error"],
            "terms": terms, "questions": out}


def _alias(term: str, heard_forms: list[str], key: str) -> str:
    """Вариант для глоссария: основа слова, если словарь по ней находит все услышанные формы; иначе — само слово."""
    rules = repl.compile_rules([{"to": term, "from": [key]}])
    for form in heard_forms:
        probe = [Word(float(i), float(i + 1), w) for i, w in enumerate(form.split())]
        if not repl.apply(probe, rules)[1]:
            return repl.norm(heard_forms[0])
    return key


def _replace(text: str, heard: str, new: str) -> tuple[str, int]:
    out, last, n = [], 0, 0
    for a, b in find_word(text, heard):
        found = text[a:b]
        written = new[:1].upper() + new[1:] if found[:1].isupper() and new == new.lower() else new
        out.append(text[last:a] + written)
        last, n = b, n + 1
    return "".join(out) + text[last:], n


def _save(session_dir: Path, data: dict) -> int:
    counts = dict(data.get("counts") or {})
    for status in ("applied", "ask", "rejected"):
        counts[status] = sum(1 for f in data["fixes"] if f.get("status") == status)
    counts["questions"] = question_count(data["fixes"])
    data["counts"] = counts
    write_json_atomic(fixes_path(session_dir), data)
    return counts["questions"]


def answer(session_dir: Path, cfg, word: str, to: str | None = None, keep: bool = False, skip: bool = False,
           learn: bool = True) -> dict:
    """Ответ на вопрос о слове word (id вопроса или любая его форма). Ровно одно из: to — как писать,
    keep — это обычное слово, skip — не спрашивать у этой встречи. learn=False — глоссарий не трогать."""
    session_dir = Path(session_dir)
    if sum((to is not None, keep, skip)) != 1:
        raise QuestionError("нужен один ответ: как писать (--to), обычное слово (--keep) или пропустить (--skip)")
    reason = busy_reason(session_dir)
    if reason:
        raise QuestionError(f"{reason} — ответьте, когда она закончится")
    meeting = _meeting(session_dir)
    data = load_fixes(session_dir)
    groups = _groups(data)
    key = nfc(word).strip()
    recs = groups.get(key) or groups.get(key_of(key))
    if not recs:
        raise QuestionError(f"вопроса о слове «{key}» у встречи {session_dir.name} нет")
    key = key_of(recs[0]["from"])
    forms = sorted({rec["from"] for rec in recs}, key=repl.norm)
    out = {"session": session_dir.name, "word": recs[0]["from"], "action": "skipped", "to": None, "changed": 0,
           "learned": None, "glossary": str(cfg.glossary_path), "glossary_error": None}
    stamp = now_iso()

    if skip:
        for rec in recs:
            rec.update(status="skipped", answered_at=stamp)
    elif keep:
        out["action"] = "kept"
        for rec in recs:
            rec.update(status="kept", answered_at=stamp)
        if learn:
            try:
                path = gloss.ensure_file(cfg)
                g = gloss.add_exception(path, key)
                fixer = Fixer(g, cfg.postprocess.fuzzy_threshold, cfg.postprocess.ask_threshold,
                              cfg.postprocess.fuzzy_min_len)
                for form in forms:                       # основа не закрыла какую-то форму — дописываем её саму
                    if fixer.fix(form)[1]:
                        gloss.add_exception(path, repl.norm(form))
                out["learned"] = key
            except (gloss.GlossaryError, OSError, ValueError) as e:
                out["glossary_error"] = str(e)
    else:
        to = nfc(" ".join((to or "").split()))
        if not to or len(to) > MAX_TERM_LEN or any(ch in to for ch in "\n\r\t"):
            raise QuestionError(f"как писать слово: от 1 до {MAX_TERM_LEN} знаков")
        try:
            g = gloss.load(cfg)
        except gloss.GlossaryError as e:
            g, out["glossary_error"] = gloss.Glossary(), str(e)
        canon = {repl.norm(t.canonical): t.canonical for t in g.terms}
        people = {repl.norm(p): p for p in g.people}
        term = canon.get(repl.norm(to)) or people.get(repl.norm(to)) or to
        utts = meeting.get("utterances", [])
        for rec in recs:
            i = rec.get("utterance")
            new = spell(term, rec["from"])
            n = 0
            if isinstance(i, int) and 1 <= i <= len(utts):
                utts[i - 1]["text"], n = _replace(utts[i - 1]["text"], rec["from"], new)
            out["changed"] += n
            if n:
                rec.update(status="applied", to=new, term=term, reason="answer", answered_at=stamp)
            else:
                rec.update(status="resolved", note="слова в реплике уже нет", answered_at=stamp)
        out.update(action="fixed", to=term)
        if out["changed"]:
            from ..naming import redraw

            write_json_atomic(session_dir / f"{session_dir.name}.json", meeting)
            redraw(session_dir, meeting, cfg.speakers.min_person_speech_s)
        if learn and repl.norm(term) not in people and out["glossary_error"] is None:
            try:
                alias = _alias(term, forms, key)
                if repl.norm(alias) != repl.norm(term):
                    gloss.add_alias(gloss.ensure_file(cfg), term, alias)
                    out["learned"] = alias
                elif repl.norm(term) not in canon:
                    gloss.add_alias(gloss.ensure_file(cfg), term, term)         # новый термин без вариантов
            except (gloss.GlossaryError, repl.ReplacementError, OSError, ValueError) as e:
                out["glossary_error"] = str(e)
    out["left"] = _save(session_dir, data)
    from .. import quality

    quality.refresh_quietly(session_dir, cfg)        # слово больше не под вопросом — отчёт о качестве обновляется
    return out

"""Отчёт о качестве стенограммы: <имя>.quality.json — в каких репликах программа не уверена и почему.

Отчёт не меняет стенограмму. Он нужен, чтобы сомнительное было видно: итогам (пункт по сомнительной реплике
получает пометку «проверить по записи», исполнитель с неуверенно опознанным голосом — «вероятно»), человеку и
следующим шагам обработки. Текста реплик в файле нет — только номера, время и отдельные слова.

Формат (версия 1; новые поля добавляются, прежние не меняют смысла):

    {"version": 1, "session": "<имя>", "created_at": "<ISO>",
     "thresholds": {"weak_voice": 0.70, "voice_match": 0.65, "term_fix": 0.84, "term_ask": 0.70},
     "dictionary": true,                       # был ли словарь русского языка (без него незнакомые слова не ищутся)
     "speakers": {"<ключ>": {"label": "Иван", "status": "matched", "voice_score": 0.63, "weak_voice": true,
                             "speech_s": 320.5, "utterances": 41}},
     "counts": {"utterances": 532, "doubtful": 40, "weak_voice": 31, "low_speech": 2,
                "term_candidate": 8, "unknown_word": 5},
     "utterances": [{"n": 12, "time": 83.2, "speaker": "<ключ>", "voice_score": 0.63,
                     "flags": ["weak_voice", "term_candidate", "unknown_word"],
                     "term_candidates": [{"word": "пеликен", "term": "Pelican", "score": 0.78}],
                     "unknown_words": ["пеликен"]}]}

"n" — номер реплики с 1, как "utterance" в <имя>.fixes.json. "voice_score" — близость голоса к образцу из базы
(косинус, не вероятность); null — голос ни с кем не сверялся (владелец на своей дорожке, названный вручную,
неопознанный). Признаки ("flags"):
  weak_voice      — спикер опознан по голосу неуверенно: близость ниже порога weak_voice или программа только
                    предполагает, кто это;
  low_speech      — спикер с малым количеством речи (не отдельный человек, пока владелец не проверил);
  term_candidate  — в реплике слово, похожее на термин из глоссария, но не заменённое;
  unknown_word    — слово, которого нет ни в словаре русского языка, ни в глоссарии.
Сомнительной ("doubtful") считается реплика с признаком term_candidate или unknown_word: в ней под вопросом сам
текст. weak_voice и low_speech — про то, кто говорил, а не что сказано.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import replacements as repl
from .render import LOW_SPEECH_S, display_name, low_speech
from .util import now_iso, read_json, write_json_atomic

VERSION = 1
TEXT_FLAGS = ("term_candidate", "unknown_word")       # признаки, по которым реплика считается сомнительной
MIN_UNKNOWN_LEN = 4                                   # короче — междометия и обрывки, а не слова под вопросом
OPEN_STATUSES = ("ask", "skipped", "context")         # записи журнала правок: слово похоже на термин, но не заменено

_WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")


def path(session_dir: Path) -> Path:
    return Path(session_dir) / f"{Path(session_dir).name}.quality.json"


def voice(info: dict, weak_threshold: float) -> tuple[float | None, bool]:
    """(близость голоса, неуверенно ли опознан). Своя дорожка и имя, данное владельцем, под сомнение не ставятся."""
    status = info.get("status")
    score = info.get("score")
    score = float(score) if isinstance(score, (int, float)) else None
    if status == "uncertain":
        return score, True
    if status == "matched":
        return score, score is not None and score < weak_threshold
    return (None if status in ("self", "named") else score), False


def _vocabulary(glossary, meeting: dict) -> set[str]:
    """Слова, которые незнакомыми не считаются: глоссарий (термины, варианты, имена, исключения) и имена участников."""
    words: set[str] = set()
    texts: list[str] = []
    if glossary is not None:
        for t in glossary.terms:
            texts += [t.canonical, *t.aliases]
        texts += [*glossary.people, *glossary.exceptions]
    texts += [str(info.get(k) or "") for info in meeting.get("speakers", {}).values() for k in ("name", "candidate")]
    for text in texts:
        for w in _WORD.findall(text):
            words.add(repl.norm(w))
    return words


def _known_here(word: str, vocabulary: set[str]) -> bool:
    """Слово из глоссария или имя участника — в том числе в падеже («Матвею» при имени «Матвей»)."""
    low = repl.norm(word)
    if low in vocabulary:
        return True
    for e in repl.ENDINGS:
        if low.endswith(e) and len(low) - len(e) >= 3 and (low[:-len(e)] in vocabulary
                                                           or any(low[:-len(e)] + x in vocabulary for x in "йьая")):
            return True
    return False


def unknown_words(text: str, vocabulary: set[str], lexicon) -> list[str]:
    """Слова реплики, которых нет ни в словаре, ни в глоссарии (без повторов, в порядке появления)."""
    out: list[str] = []
    for w in _WORD.findall(text):
        low = w.lower()
        if len(low) < MIN_UNKNOWN_LEN or low in out or lexicon.known(low) is not False:
            continue
        if not _known_here(low, vocabulary):
            out.append(low)
    return out


def build(meeting: dict, cfg, fixes: list[dict] | None = None, glossary=None, lexicon=None) -> dict:
    """Отчёт по готовой встрече. fixes — записи журнала правок терминов; lexicon — словарь (в тестах — подставной)."""
    if lexicon is None:
        from . import lexicon as _lexicon       # без пакета словаря отчёт всё равно строится (available() -> False)
        lexicon = _lexicon
    weak_thr = cfg.speakers.weak_voice_threshold
    low_thr = getattr(cfg.speakers, "min_person_speech_s", LOW_SPEECH_S)
    speakers = meeting.get("speakers", {})
    has_dict = bool(lexicon.available())
    vocabulary = _vocabulary(glossary, meeting) if has_dict else set()

    candidates: dict[int, list[dict]] = {}
    for f in fixes or []:
        if f.get("status") not in OPEN_STATUSES:
            continue
        best = (f.get("suggestions") or [{}])[0]
        term = f.get("term") or best.get("term")
        score = f.get("score") if f.get("score") is not None else best.get("score")
        rec = {"word": f.get("from", ""), "term": term, "score": score}
        if rec not in candidates.setdefault(int(f.get("utterance", 0)), []):
            candidates[int(f["utterance"])].append(rec)

    info_out: dict[str, dict] = {}
    for key, info in speakers.items():
        score, weak = voice(info, weak_thr)
        info_out[key] = {"label": display_name(speakers, key, low_thr), "status": info.get("status"),
                         "voice_score": score, "weak_voice": weak, "speech_s": info.get("speech_s"), "utterances": 0}
    counts = {"utterances": 0, "doubtful": 0, "weak_voice": 0, "low_speech": 0, "term_candidate": 0, "unknown_word": 0}
    rows = []
    for n, u in enumerate(meeting.get("utterances", []), 1):
        key = u.get("speaker")
        sp = info_out.get(key)
        flags: list[str] = []
        row = {"n": n, "time": round(float(u.get("start") or 0), 1), "speaker": key,
               "voice_score": sp["voice_score"] if sp else None, "flags": flags}
        if sp:
            sp["utterances"] += 1
            if sp["weak_voice"]:
                flags.append("weak_voice")
            if low_speech(speakers.get(key, {}), low_thr):
                flags.append("low_speech")
        if n in candidates:
            flags.append("term_candidate")
            row["term_candidates"] = candidates[n]
        if has_dict:
            unknown = unknown_words(u.get("text", ""), vocabulary, lexicon)
            if unknown:
                flags.append("unknown_word")
                row["unknown_words"] = unknown
        counts["utterances"] += 1
        for f in flags:
            counts[f] += 1
        counts["doubtful"] += any(f in TEXT_FLAGS for f in flags)
        rows.append(row)
    pp = cfg.postprocess
    return {"version": VERSION, "session": meeting.get("session", ""), "created_at": now_iso(),
            "thresholds": {"weak_voice": weak_thr, "voice_match": cfg.speakers.match_threshold,
                           "term_fix": pp.fuzzy_threshold, "term_ask": pp.ask_threshold},
            "dictionary": has_dict, "speakers": info_out, "counts": counts, "utterances": rows}


def save(session_dir: Path, report: dict) -> Path:
    target = path(session_dir)
    write_json_atomic(target, report)
    return target


def load(session_dir: Path) -> dict | None:
    data = read_json(path(session_dir), None)
    return data if isinstance(data, dict) and isinstance(data.get("utterances"), list) else None


def refresh(session_dir: Path, cfg, glossary=None, lexicon=None) -> dict | None:
    """Строит отчёт по файлам встречи и записывает его. None — стенограммы ещё нет."""
    from .postprocess import load_fixes

    session_dir = Path(session_dir)
    meeting = read_json(session_dir / f"{session_dir.name}.json")
    if not meeting:
        return None
    report = build(meeting, cfg, load_fixes(session_dir)["fixes"], glossary, lexicon)
    save(session_dir, report)
    return report


def refresh_quietly(session_dir: Path, cfg) -> dict | None:
    """То же, что refresh, после правки стенограммы (ответ о слове, применение глоссария): отчёт — подспорье,
    его сбой правку не срывает. Если отчёт в настройках выключен, ничего не делает."""
    if not getattr(cfg.output, "quality_report", True):
        return None
    try:
        from . import glossary as gloss

        try:
            glossary = gloss.load(cfg)
        except Exception:  # noqa: BLE001 - без глоссария отчёт строится по журналу правок и словарю
            glossary = None
        return refresh(session_dir, cfg, glossary)
    except Exception:  # noqa: BLE001
        return None


def doubtful(report: dict | None) -> dict[int, list[str]]:
    """{номер реплики: признаки} для реплик, где под вопросом сам текст."""
    out: dict[int, list[str]] = {}
    for row in (report or {}).get("utterances", []):
        flags = [f for f in row.get("flags", []) if f in TEXT_FLAGS]
        if flags:
            out[int(row["n"])] = flags
    return out


def doubtful_words(report: dict | None) -> dict[int, dict[str, list[str]]]:
    """{номер реплики: {признак: слова, из-за которых он поставлен}}. Пустой список — признак относится ко всей
    реплике. По словам видно, задевает ли сомнение цитату: в длинной реплике оно бывает совсем в другом месте."""
    out: dict[int, dict[str, list[str]]] = {}
    for row in (report or {}).get("utterances", []):
        words = {"term_candidate": [str(c.get("word") or "") for c in row.get("term_candidates", [])],
                 "unknown_word": [str(w) for w in row.get("unknown_words", [])]}
        flags = {f: [w for w in words.get(f, []) if w] for f in row.get("flags", []) if f in TEXT_FLAGS}
        if flags:
            out[int(row["n"])] = flags
    return out


def weak_speakers(report: dict | None) -> dict[str, float | None]:
    """{подпись спикера: близость голоса} для тех, кто опознан неуверенно."""
    return {s["label"]: s.get("voice_score") for s in (report or {}).get("speakers", {}).values() if s.get("weak_voice")}


def summary_line(report: dict) -> str:
    """Строка для журнала и заметок: только числа."""
    c = report["counts"]
    parts = [f"сомнительных реплик {c['doubtful']} из {c['utterances']}"]
    if c["weak_voice"]:
        parts.append(f"голос опознан неуверенно — {c['weak_voice']}")
    if c["term_candidate"]:
        parts.append(f"слова, похожие на термины, — {c['term_candidate']}")
    if c["unknown_word"]:
        parts.append(f"незнакомые слова — {c['unknown_word']}")
    if not report.get("dictionary"):
        parts.append("словаря русского языка нет — незнакомые слова не искались")
    return "качество: " + "; ".join(parts)

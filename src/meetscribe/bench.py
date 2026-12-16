"""Бенчмарк терминов: на одном фрагменте встречи сравнивает способы получить текст с верными терминами.

    meetscribe bench --audio <запись или папка встречи> --ref ref.txt --glossary glossary.yaml \\
        --from 12:00 --to 25:00 --systems gigaam,gigaam+glossary,gigaam+glossary+llm,whisper_prompt,parakeet

Системы:
  gigaam               — стенограмма как сейчас (берётся готовая, если она есть, иначе фрагмент распознаётся заново);
  gigaam+glossary      — она же после правки по глоссарию (postprocess/glossary_fix.py);
  gigaam+glossary+llm  — плюс проход локальной языковой модели (postprocess/llm_fix.py);
  gigaam+norm          — распознавание по копии звука с выровненной громкостью ([asr] normalize);
  whisper_prompt       — Whisper с подсказкой из терминов глоссария; whisper — без подсказки;
  parakeet             — Parakeet.
Whisper и Parakeet здесь только для сравнения: в обычной обработке работает модель, выбранная в настройках.

Без эталона (ключа --ref нет) модели распознавания сравниваются между собой — asrbench.py.

Что считается (эталон — текст той же встречи, выверенный руками; слова сравниваются без регистра и пунктуации):
  WER              — доля правок, которыми гипотеза превращается в эталон;
  полнота терминов — сколько вхождений каждого термина из эталона нашлось в гипотезе на том же месте;
  ложные замены    — правки постобработки, которые эталон не подтверждает (в этом месте эталона термина нет).
Эталон не истина: неподтверждённые правки выписываются в отчёт с окружением — судить по ним человеку.
Всё считается на этом Mac; файлы отчёта кладутся рядом с эталоном и в git попадать не должны (там текст встречи).
"""
from __future__ import annotations

import csv
import shutil
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

from . import audio, postprocess, resources
from . import replacements as repl
from .config import Config
from .glossary import Glossary
from .merge import build_utterances, drop_hallucinations, merge_tracks
from .render import fmt_ts
from .textalign import align, align_long, parse_transcript, spans, strip_speakers, tokens
from .util import read_json, write_json_atomic, write_text_atomic

SYSTEMS = ("gigaam", "gigaam+glossary", "gigaam+glossary+llm", "gigaam+norm", "whisper_prompt", "whisper", "parakeet")
ASR_OF = {"gigaam": "gigaam", "gigaam+norm": "gigaam", "whisper_prompt": "whisper_mlx", "whisper": "whisper_mlx",
          "parakeet": "parakeet"}
DEFAULT_NORMALIZE = "dynaudnorm"       # чем выравнивать громкость в системе gigaam+norm, если в настройках выключено
NEAR = 4                       # на сколько слов выравнивание может «промахнуться» мимо термина


class BenchError(Exception):
    pass


# ---- входные данные -------------------------------------------------------------------------------------

def load_transcript(path: Path) -> list[dict]:
    """Реплики из готовой стенограммы: meeting.json или .txt в формате meetscribe."""
    path = Path(path)
    if path.suffix == ".json":
        meeting = read_json(path)
        if not meeting or "utterances" not in meeting:
            raise BenchError(f"{path.name}: это не стенограмма meetscribe (.json без реплик)")
        return [{"start": u["start"], "end": u["end"], "text": u["text"], "track": u.get("track")}
                for u in meeting["utterances"]]
    utts = parse_transcript(path.read_text(encoding="utf-8"))
    if not utts:
        raise BenchError(f"{path.name}: не нашёл реплик вида «[12:34] Имя: текст»")
    return utts


def find_transcript(session_dir: Path) -> Path | None:
    """Готовая стенограмма в папке встречи: текст до правок, если он сохранён, иначе основной."""
    name = session_dir.name
    for cand in (postprocess.raw_path(session_dir), session_dir / f"{name}.json", session_dir / f"{name}.txt"):
        if cand.exists():
            return cand
    return None


def cut(utts: list[dict], t0: float, t1: float | None) -> list[dict]:
    return [u for u in utts if u["start"] >= t0 and (t1 is None or u["start"] < t1)]


def sources(audio_path: Path) -> list[Path]:
    """Что распознавать: две дорожки встречи (каждая отдельно, как в обычной обработке) или один файл."""
    audio_path = Path(audio_path)
    if audio_path.is_dir():
        tracks = [audio_path / f"{t}.wav" for t in ("mic", "system") if (audio_path / f"{t}.wav").exists()]
        if tracks:
            return tracks
        mp3 = audio_path / f"{audio_path.name}.mp3"
        if mp3.exists():
            return [mp3]
        raise BenchError(f"в {audio_path} нет ни дорожек mic.wav / system.wav, ни mp3")
    if not audio_path.exists():
        raise BenchError(f"нет файла {audio_path}")
    return [audio_path]


def norm_mode(cfg: Config) -> str:
    """Чем выравнивается громкость в системе gigaam+norm: способ из настроек, а если там выключено — обычный."""
    return cfg.asr.normalize if cfg.asr.normalize != "off" else DEFAULT_NORMALIZE


def transcribe(cfg: Config, backend: str, files: list[Path], t0: float, t1: float | None, hints: list[str],
               work: Path, backend_for: Callable | None = None, normalize: str = "off", asr=None) -> list[dict]:
    """Распознаёт фрагмент каждой дорожки и собирает реплики по времени — так же, как обычная обработка.
    normalize — выровнять громкость в копии фрагмента; asr — уже загруженная модель (чтобы не грузить её заново)."""
    if asr is None:
        if backend_for is None:
            from .asr import get_backend as backend_for
        asr = backend_for(replace(cfg.asr, backend=backend))
    work.mkdir(parents=True, exist_ok=True)
    tracks = []
    for src in files:
        wav = work / f"{src.stem}_{backend}.wav"
        audio.to_asr_wav(src, wav, start_s=t0, length_s=None if t1 is None else t1 - t0)
        if audio.max_volume_db(wav) < cfg.asr.min_track_db:
            continue                                         # пустая дорожка (мёртвый микрофон) — как в конвейере
        if normalize != "off":
            audio.to_asr_wav(src, wav, normalize, start_s=t0, length_s=None if t1 is None else t1 - t0)
        words = asr.transcribe(wav, hints, cfg.asr.language)
        utts = build_utterances([(w, "S") for w in words], src.stem, cfg.output.utterance_gap_s)
        tracks.append(utts)
    utts = drop_hallucinations(merge_tracks(*tracks), cfg.asr.hallucination_patterns)
    return [{"start": u.start + t0, "end": u.end + t0, "text": u.text, "track": u.track} for u in utts]


# ---- метрики --------------------------------------------------------------------------------------------

def term_tokens(canonical: str) -> list[str]:
    return tokens(canonical)


def _same(tok: str, want: str, last: bool) -> bool:
    if tok == want:
        return True
    return last and tok.startswith(want) and tok[len(want):] in repl.ENDINGS      # «Pelicanа», «апельсину»


def occurrences(seq: list[str], term: list[str]) -> list[int]:
    """Где в тексте стоит термин (номера первого слова); у последнего слова допускается падежное окончание."""
    k = len(term)
    if not k:
        return []
    return [i for i in range(len(seq) - k + 1)
            if all(_same(seq[i + x], term[x], x == k - 1) for x in range(k))]


def _nearest(mapping: dict[int, int], i: int, limit: int) -> int | None:
    """Куда выравнивание ставит слово i; если само оно без пары — берётся ближайший сосед."""
    for d in range(limit + 1):
        for x in (i - d, i + d):
            if x in mapping:
                return mapping[x] + (i - x)
    return None


def hyp_tokens(texts: list[str]) -> tuple[list[str], list[tuple[int, int, int]]]:
    """Слова гипотезы и откуда каждое: (номер реплики, начало, конец в её тексте)."""
    toks, where = [], []
    for u, text in enumerate(texts):
        for tok, a, b in spans(text):
            toks.append(tok)
            where.append((u, a, b))
    return toks, where


def evaluate(ref: list[str], texts: list[str], fixes: list[dict], glossary: Glossary) -> dict:
    """Метрики одной системы. fixes — записи постобработки с "_span" и "utterance" (номер реплики с 1)."""
    hyp, where = hyp_tokens(texts)
    dist, pairs = align(ref, hyp)
    r2h = {i: j for i, j in pairs if i is not None and j is not None}
    h2r = {j: i for i, j in r2h.items()}
    terms = []
    ref_occ: dict[str, list[int]] = {}
    for t in glossary.terms:
        tt = term_tokens(t.canonical)
        in_ref = occurrences(ref, tt)
        ref_occ[t.canonical] = in_ref
        in_hyp = occurrences(hyp, tt)
        free = set(in_hyp)
        found = 0
        for i in in_ref:
            j = _nearest(r2h, i, NEAR + len(tt))
            hit = min((o for o in free if j is not None and abs(o - j) <= NEAR + len(tt)),
                      key=lambda o: abs(o - j), default=None)
            if hit is not None:
                free.discard(hit)
                found += 1
        if in_ref or in_hyp:
            terms.append({"term": t.canonical, "ref": len(in_ref), "found": found, "hyp": len(in_hyp)})
    first_of = {}                                           # (номер реплики, начало слова) -> номер слова гипотезы
    for h, (u, a, _) in enumerate(where):
        first_of.setdefault(u, []).append((a, h))
    verdicts = []
    places: list[tuple[int, int, str]] = []                 # (номер вердикта, место в эталоне, термин)
    for f in fixes:
        if f["status"] != "applied":
            continue
        a, b = f["_span"]
        hs = [h for start, h in first_of.get(f["utterance"] - 1, []) if a <= start < b]
        at = _nearest(h2r, hs[0], NEAR + len(term_tokens(f["term"]))) if hs else None
        if at is not None:
            places.append((len(verdicts), at, f["term"]))
        verdicts.append({**postprocess.public(f), "confirmed": False,
                         "hyp_context": " ".join(hyp[max(hs[0] - 6, 0):hs[-1] + 7]) if hs else "",
                         "ref_context": " ".join(ref[max(at - 6, 0):at + 8]) if at is not None else ""})
    # Правку подтверждает вхождение термина в эталоне рядом с её местом; одно вхождение — только одну правку,
    # иначе ложная замена по соседству с настоящей сошла бы за верную.
    near = sorted((abs(o - at), k, o, term) for k, at, term in places
                  for o in ref_occ.get(term, occurrences(ref, term_tokens(term)))
                  if abs(o - at) <= NEAR + len(term_tokens(term)))
    used: set[tuple[str, int]] = set()
    for _, k, o, term in near:
        if not verdicts[k]["confirmed"] and (term, o) not in used:
            verdicts[k]["confirmed"] = True
            used.add((term, o))
    total = sum(t["ref"] for t in terms)
    found = sum(t["found"] for t in terms)
    applied = len(verdicts)
    return {
        "wer": round(dist / len(ref), 4) if ref else None,
        "ref_words": len(ref), "hyp_words": len(hyp),
        "terms_total": total, "terms_found": found,
        "terms_recall": round(found / total, 4) if total else None,
        "fixes_applied": applied, "fixes_false": sum(1 for v in verdicts if not v["confirmed"]),
        "asks": sum(1 for f in fixes if f["status"] == "ask"),
        "rejected": sum(1 for f in fixes if f["status"] == "rejected"),
        "terms": terms, "fixes": verdicts,
    }


# ---- прогон ---------------------------------------------------------------------------------------------

def run(cfg: Config, audio_path: Path | None, ref_path: Path, glossary: Glossary, systems: list[str],
        t0: float = 0.0, t1: float | None = None, hyp_path: Path | None = None, out_dir: Path | None = None,
        log: Callable[[str], None] = print, backend_for: Callable | None = None, llm_backend=None) -> dict:
    """Прогоняет системы по фрагменту и пишет отчёт в out_dir. Возвращает сводку."""
    for s in systems:
        if s not in SYSTEMS:
            raise BenchError(f"неизвестная система {s!r}. Есть: {', '.join(SYSTEMS)}")
    ref_path = Path(ref_path)
    ref = tokens(strip_speakers(ref_path.read_text(encoding="utf-8")))
    if not ref:
        raise BenchError(f"эталон {ref_path.name} пуст")
    out_dir = Path(out_dir) if out_dir else ref_path.parent / "bench"
    out_dir.mkdir(parents=True, exist_ok=True)
    if hyp_path is None and audio_path is not None and Path(audio_path).is_dir():
        hyp_path = find_transcript(Path(audio_path))
    work = Path(tempfile.mkdtemp(prefix="meetscribe-bench-"))
    base: list[dict] | None = None
    results: dict[str, dict] = {}
    pp = cfg.postprocess
    try:
        for name in systems:
            t_start = time.monotonic()
            fixes: list[dict] = []
            rec: dict = {"system": name}
            try:
                if name.startswith("gigaam") and name != "gigaam+norm":
                    if base is None:
                        if hyp_path is not None:
                            base = cut(load_transcript(Path(hyp_path)), t0, t1)
                            rec["source"] = Path(hyp_path).name
                        elif audio_path is not None:
                            log("gigaam: готовой стенограммы нет — распознаю фрагмент")
                            base = transcribe(cfg, "gigaam", sources(Path(audio_path)), t0, t1, [], work, backend_for)
                        else:
                            raise BenchError("нужна запись (--audio) или готовая стенограмма (--hyp)")
                    utts = base
                    texts = [u["text"] for u in utts]
                    if name != "gigaam":
                        on = replace(cfg, postprocess=replace(pp, glossary_enabled=True,
                                                              llm=replace(pp.llm, enabled=name.endswith("+llm"))))
                        res = postprocess.run({"utterances": utts}, on, glossary, log=log, backend=llm_backend)
                        texts, fixes = res.texts, res.fixes
                        rec["notes"] = [n for n in res.notes if "не выполнен" in n]
                else:
                    if audio_path is None:
                        raise BenchError("для этой системы нужна запись (--audio)")
                    hints = glossary.canonicals() if name == "whisper_prompt" else []
                    utts = transcribe(cfg, ASR_OF[name], sources(Path(audio_path)), t0, t1, hints, work, backend_for,
                                      normalize=norm_mode(cfg) if name == "gigaam+norm" else "off")
                    texts = [u["text"] for u in utts]
                    resources.release()                      # следующая система загрузит свою модель
                rec.update(evaluate(ref, texts, fixes, glossary))
                stem = name.replace("+", "_")
                write_text_atomic(out_dir / f"hyp_{stem}.txt",
                                  "".join(f"[{fmt_ts(u['start'])}] {t}\n" for u, t in zip(utts, texts)))
                if fixes:
                    _write_fixes(out_dir / f"fixes_{stem}.csv", rec["fixes"], fixes)
            except Exception as e:  # noqa: BLE001
                rec["error"] = f"{type(e).__name__}: {e}"
            rec["seconds"] = round(time.monotonic() - t_start, 1)
            results[name] = rec
            log(f"{name}: " + (rec["error"] if "error" in rec else
                               f"WER {rec['wer']:.1%}, термины {rec['terms_found']}/{rec['terms_total']}"))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    summary = {"ref": str(ref_path), "from": t0, "to": t1, "out": str(out_dir),
               "glossary": {"source": glossary.source, **glossary.stats()},
               "settings": {"fuzzy_threshold": pp.fuzzy_threshold, "ask_threshold": pp.ask_threshold,
                            "fuzzy_min_len": pp.fuzzy_min_len},
               "systems": results}
    write_json_atomic(out_dir / "bench.json", summary)
    _write_csv(out_dir, results)
    return summary


_COLUMNS = ("system", "wer", "ref_words", "hyp_words", "terms_found", "terms_total", "terms_recall",
            "fixes_applied", "fixes_false", "asks", "rejected", "seconds", "error")


def _write_csv(out_dir: Path, results: dict[str, dict]) -> None:
    with open(out_dir / "bench.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(_COLUMNS)
        for rec in results.values():
            w.writerow([rec.get(c, "") if rec.get(c) is not None else "" for c in _COLUMNS])
    names = [n for n, r in results.items() if "terms" in r]
    by_term: dict[str, dict] = {}
    for n in names:
        for t in results[n]["terms"]:
            row = by_term.setdefault(t["term"], {"ref": t["ref"]})
            row[n] = (t["found"], t["hyp"])
    with open(out_dir / "bench_terms.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["term", "in_ref"] + [f"{n}:{kind}" for n in names for kind in ("found", "in_hyp")])
        for term, row in sorted(by_term.items(), key=lambda kv: (-kv[1]["ref"], kv[0].lower())):
            w.writerow([term, row["ref"]] + [x for n in names for x in row.get(n, (0, 0))])


def _write_fixes(path: Path, verdicts: list[dict], fixes: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["utterance", "time", "from", "to", "term", "reason", "score", "status", "confirmed",
                    "hyp_context", "ref_context", "note"])
        for v in verdicts:
            w.writerow([v["utterance"], fmt_ts(v.get("time") or 0), v["from"], v["to"], v["term"], v["reason"],
                        v["score"], v["status"], "да" if v["confirmed"] else "НЕТ", v["hyp_context"], v["ref_context"], ""])
        for x in fixes:
            if x["status"] != "applied":
                w.writerow([x["utterance"], fmt_ts(x.get("time") or 0), x["from"], x.get("to") or "", x.get("term") or "",
                            x["reason"], x.get("score", ""), x["status"], "", "", "", x.get("note", "")])


def table(summary: dict) -> str:
    """Таблица для консоли: системы и метрики, ниже — полнота по каждому термину."""
    rows = [("система", "WER", "термины", "полнота", "правок", "ложных", "вопросов", "секунд")]
    for name, r in summary["systems"].items():
        if "error" in r:
            rows.append((name, "ошибка: " + r["error"][:70], "", "", "", "", "", str(r.get("seconds", ""))))
            continue
        rows.append((name, f"{r['wer']:.1%}", f"{r['terms_found']}/{r['terms_total']}",
                     "—" if r["terms_recall"] is None else f"{r['terms_recall']:.0%}",
                     str(r["fixes_applied"]), str(r["fixes_false"]), str(r["asks"]), str(r["seconds"])))
    out = _grid(rows)
    names = [n for n, r in summary["systems"].items() if "terms" in r]
    by_term: dict[str, dict] = {}
    for n in names:
        for t in summary["systems"][n]["terms"]:
            by_term.setdefault(t["term"], {"ref": t["ref"]})[n] = t["found"]
    if by_term:
        rows = [("термин", "в эталоне", *names)]
        for term, row in sorted(by_term.items(), key=lambda kv: (-kv[1]["ref"], kv[0].lower())):
            if row["ref"]:
                rows.append((term, str(row["ref"]), *(str(row.get(n, 0)) for n in names)))
        out += "\n\n" + _grid(rows)
    return out


def _grid(rows: list[tuple]) -> str:
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows)


# ---- черновик эталона -----------------------------------------------------------------------------------

def ref_draft(full_text: str, utts: list[dict], t0: float, t1: float | None) -> tuple[str, dict]:
    """Вырезает из полного эталона (без таймкодов) участок, который соответствует времени [t0, t1) стенограммы.

    Эталон и стенограмма сопоставляются по словам целиком; границы участка — первое и последнее слова
    эталона, совпавшие со словами нужных реплик. Результат — черновик: края надо проверить глазами.
    """
    text = strip_speakers(full_text)
    ref = spans(text)
    hyp: list[str] = []
    h0 = h1 = None
    for u in utts:
        toks = tokens(u["text"])
        if u["start"] >= t0 and h0 is None:
            h0 = len(hyp)
        if t1 is not None and u["start"] >= t1 and h1 is None:
            h1 = len(hyp)
        hyp += toks
    if h0 is None:
        raise BenchError("в стенограмме нет реплик после указанного начала")
    h1 = len(hyp) if h1 is None else h1
    if h1 <= h0:
        raise BenchError("в указанном промежутке нет реплик")
    ref_toks = [t for t, _, _ in ref]
    same = [(i, j) for i, j in align_long(ref_toks, hyp) if i is not None and j is not None and ref_toks[i] == hyp[j]]
    inside = [i for i, j in same if h0 <= j < h1]
    if not inside:
        raise BenchError("эталон и стенограмма в этом промежутке не совпали ни одним словом — та ли это встреча?")
    r0, r1 = inside[0], inside[-1]
    end = ref[r1][2]
    while end < len(text) and text[end] in ".!?…»\")":
        end += 1
    draft = text[ref[r0][1]:end].strip() + "\n"
    info = {"hyp_words": h1 - h0, "ref_words": r1 - r0 + 1, "matched": len(inside),
            "matched_share": round(len(inside) / max(h1 - h0, 1), 3),
            "whole_matched_share": round(len(same) / max(len(hyp), 1), 3)}
    return draft, info


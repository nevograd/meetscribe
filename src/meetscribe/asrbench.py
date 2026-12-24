"""Сравнение моделей распознавания без эталона: на одних и тех же окнах встреч, по расхождению их текстов.

    meetscribe bench --audio <папка встречи> --systems gigaam,gigaam+glossary,gigaam+norm,parakeet,whisper
    meetscribe bench --protocol tests/fixtures/protocol.yaml

Система — это модель и то, что с ней сделано: `<модель>[+glossary][+norm][+bias]`. Модели: gigaam (v3, модель
приложения), parakeet, whisper и кандидаты из trial.py — gigaam_v4_rnnt, gigaam_v4_ctc (у обоих есть вариант _raw,
«сырой» вывод без пунктуации), gigaam_multilingual_v2, gigaam_dev (дообученная v4),
fluid_speech_pro (дообученный Parakeet) и qwen3_asr_0.6b. +glossary — после правки по глоссарию,
+norm — по копии звука с выровненной громкостью, +bias — подсказка терминами: у GigaAM подсветка в декодере
(asr/bias.py), у Parakeet усиление слов в beam-декодере, у Qwen3-ASR термины глоссария в запросе модели.

Как устроен прогон:
  • каждая модель работает в отдельном процессе, по одной: память возвращается системе, пик виден точно; кандидаты —
    в своём окружении (trial.py). Во время встречи прогон ждёт, как и обычная обработка;
  • кандидаты получают те же куски речи, на которые запись режет приложение (VAD, до 20 с);
  • готовые окна сохраняются в папке отчёта: прерванный прогон продолжается, а не начинается заново.

Что считается (всё по словам после нормализации, дорожки встречи — каждая отдельно):
  • оценка ошибки каждой системы по расхождениям с остальными (consensus.py) — среднее и разброс по окнам;
  • прямое сравнение кандидата с моделью приложения: кто ближе к остальным моделям как к судьям;
  • термины глоссария: сколько нашлось до и после правки от общего счёта (сколько раз термин слышат хотя бы две
    модели), какая доля сразу написана латиницей, какие замены не подтверждает ни одна другая модель;
  • скорость и пик памяти.
Реплики, где модели разошлись сильнее всего, выписываются в samples.md — судить по ним человеку, со звуком.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Callable

from . import audio, consensus, postprocess, resources, stages, trial
from .bench import BenchError, _grid, norm_mode, occurrences, sources, term_tokens
from .config import Config
from .glossary import Glossary
from .merge import build_utterances, drop_hallucinations, merge_tracks
from .render import fmt_ts
from .textalign import align_long, parse_time, tokens
from .util import read_json, write_json_atomic, write_text_atomic

# модель в имени системы -> (бэкенд распознавания, семейство). Варианты одной модели в уравнения вместе не идут.
BASES = {
    "gigaam": ("gigaam", "gigaam"),
    "gigaam_v4_rnnt": ("gigaam_v4_rnnt", "gigaam_v4"), "gigaam_v4_rnnt_raw": ("gigaam_v4_rnnt_raw", "gigaam_v4"),
    "gigaam_v4_ctc": ("gigaam_v4_ctc", "gigaam_v4"), "gigaam_v4_ctc_raw": ("gigaam_v4_ctc_raw", "gigaam_v4"),
    "parakeet": ("parakeet", "parakeet"),
    "qwen3_asr_0.6b": ("qwen3_asr_0.6b", "qwen3_asr"),
    "gigaam_multilingual_v2": ("gigaam_multilingual_v2", "gigaam_multilingual"),
    "gigaam_dev": ("gigaam_dev", "gigaam_v4"),              # дообученная v4: с v4 в уравнения вместе не идёт
    "fluid_speech_pro": ("fluid_speech_pro", "parakeet"),   # дообученный Parakeet v3 — то же семейство
    "whisper": ("whisper_mlx", "whisper"),
}
DEFAULT_SYSTEMS = ("gigaam", "gigaam+glossary", "gigaam+norm", "parakeet", "whisper")
BIASABLE = ("gigaam", "gigaam_v4_rnnt", "gigaam_v4_rnnt_raw", "parakeet")   # подсказка терминов с весом
CONTEXTUAL = ("qwen3_asr_0.6b",)        # у этих «+bias» — термины глоссария в запросе модели (без веса)
CONTEXT_FORMAT = 2                      # как термины складываются в запрос (asr/qwen3.py); входит в ключ кэша
BIAS_SHARE = 6 / 8                      # правило для подсветки: полнота терминов выше хотя бы в 6 окнах из 8
EXTRA_SLACK = 5                         # и лишних терминов не больше чем вдвое (или на 5, если их почти нет)
_BIAS = re.compile(r"bias(?:-(canonical|aliases|both))?(?:@(\d+(?:\.\d+)?))?")
CURRENT = "gigaam"                      # модель приложения: с ней сравнивают кандидатов
WIN_SHARE = 5 / 8                       # правило решения: кандидат лучше хотя бы в 5 окнах из 8
MAX_PEAK_GB = 6.0                       # потолок памяти для любой модели конвейера
SAMPLES = 10
RELATED = ("  • модели GigaAM одной линии учились на похожих данных: часть ошибок у них общая, и друг друга они",
           "    «подтверждают» чаще, чем независимые модели — смотрите и прямое сравнение при других судьях;",
           "  • «сырой» вывод пишет числа словами, а e2e — цифрами: часть расхождения с ним — отсюда.")


def parse_system(name: str) -> tuple[str, bool, bool, tuple | None]:
    """«gigaam+bias-aliases@6+glossary+norm» -> (модель, после глоссария?, выровнена громкость?, подсветка).

    Подсветка — (способ или None, вес или None): «+bias» берёт способ и вес из настроек ([asr] bias и bias_weight;
    при выключенной — правильные написания), «+bias-aliases@6» задаёт их сам. У моделей из CONTEXTUAL «+bias» —
    правильные написания терминов в запросе модели: ("context", None)."""
    base, *extra = name.split("+")
    bias = [m for m in map(_BIAS.fullmatch, extra) if m]
    plain = [x for x in extra if not _BIAS.fullmatch(x)]
    if base not in BASES or any(x not in ("glossary", "norm") for x in plain) or len(set(plain)) != len(plain) \
            or len(bias) > 1:
        raise BenchError(f"неизвестная система {name!r}. Модели: {', '.join(BASES)}; к ним можно добавить +glossary, "
                         "+norm и +bias (к GigaAM: подсветка терминов, +bias-canonical|aliases|both@вес; к Qwen3-ASR: "
                         "термины в запросе модели)")
    if bias and base not in BIASABLE + CONTEXTUAL:
        raise BenchError(f"{name}: подсказки терминами есть только у {', '.join(BIASABLE + CONTEXTUAL)}")
    spec = (bias[0].group(1), float(bias[0].group(2)) if bias[0].group(2) else None) if bias else None
    if spec is not None and base in CONTEXTUAL:
        if spec != (None, None) and spec != ("canonical", None):
            raise BenchError(f"{name}: у {base} подсказка — термины в запросе модели: только «+bias», без способа и веса")
        spec = ("context", None)
    return base, "glossary" in plain, "norm" in plain, spec


def bias_setup(cfg: Config, glossary: Glossary, spec: tuple | None) -> dict | None:
    """Подсветка системы: {"mode", "weight", "phrases": [...]} или None."""
    if spec is None:
        return None
    if spec[0] == "context":
        skip = {x.casefold() for x in glossary.exceptions}
        terms = [t.canonical for t in glossary.terms if t.canonical.casefold() not in skip]
        return {"mode": "context", "weight": 0.0, "phrases": list(dict.fromkeys(terms)), "format": CONTEXT_FORMAT}
    from .asr import bias as biasing

    mode = spec[0] or (cfg.asr.bias if cfg.asr.bias != "off" else "canonical")
    weight = spec[1] if spec[1] is not None else cfg.asr.bias_weight
    return {"mode": mode, "weight": weight, "phrases": biasing.phrases(glossary, mode)}


# ---- что распознавать -----------------------------------------------------------------------------------

def _window(value) -> tuple[float, float]:
    if isinstance(value, str) and "-" in value:
        value = value.split("-", 1)
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise BenchError(f"окно {value!r}: нужно «начало-конец» — секунды или мм:сс")
    a, b = (float(v) if isinstance(v, (int, float)) else parse_time(str(v)) for v in value)
    if not 0 <= a < b:
        raise BenchError(f"окно {value!r}: конец должен быть позже начала")
    return a, b


def load_protocol(path: Path, find: Callable[[str], Path]) -> list[dict]:
    """Протокол проверки: {"recordings": [{"audio": <встреча, папка или файл>, "windows": ["600-840", …]}]}.

    У записи может стоять `decide: false` — её окна показываются, но в счёт «лучше в N окнах» не идут."""
    import yaml

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    items = data.get("recordings") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        raise BenchError(f"{path}: нужен список recordings с полями audio и windows")
    plan = []
    for k, item in enumerate(items, 1):
        if not isinstance(item, dict) or not item.get("audio") or not item.get("windows"):
            raise BenchError(f"{path}: запись {k} — нужны audio и windows")
        plan.append({"audio": find(str(item["audio"])), "windows": [_window(w) for w in item["windows"]],
                     "decide": bool(item.get("decide", True))})
    return plan


def even_plan(audio_path: Path, count: int, length_s: float) -> list[dict]:
    """Окна поровну по одной встрече."""
    duration = max((audio.duration_s(f) for f in sources(audio_path)), default=0.0)
    wins = consensus.windows(duration, count, length_s)
    if not wins:
        raise BenchError("запись пуста")
    return [{"audio": Path(audio_path), "windows": wins, "decide": True}]


# ---- распознавание одной моделью --------------------------------------------------------------------------

def recognize(cfg: Config, backend: str, normalize: str, jobs: list[dict], segments: dict | None = None,
              asr=None, log: Callable[[str], None] = print, bias: dict | None = None) -> dict:
    """Распознаёт окна одной моделью. jobs — [{"files": [...], "a": с, "b": с}]; segments — готовые куски речи
    {"<окно>:<дорожка>": [[начало, конец], …]} для моделей, у которых своей нарезки нет; bias — подсветка терминов
    (bias_setup)."""
    t0 = time.monotonic()
    if asr is None:
        from .asr import get_backend
        asr = get_backend(replace(cfg.asr, backend=backend))
    if hasattr(asr, "load"):
        asr.load()
    bias_info = None
    if bias is not None:
        if not hasattr(asr, "set_bias"):
            raise BenchError(f"{backend}: подсветка терминов не поддерживается")
        bias_info = {"mode": bias["mode"], **asr.set_bias(bias["phrases"], bias["weight"])}
    load_s = time.monotonic() - t0
    work = Path(tempfile.mkdtemp(prefix="meetscribe-bench-"))
    out, spent, sound = [], 0.0, 0.0
    try:
        for i, job in enumerate(jobs):
            log(f"{backend}: окно {i + 1} из {len(jobs)} ({fmt_ts(job['a'])}–{fmt_ts(job['b'])})")
            tracks = []
            for src in map(Path, job["files"]):
                wav = cut_track(cfg, src, work / f"{src.stem}_{backend}.wav", job, normalize)
                if wav is None:
                    continue                                 # пустая дорожка (мёртвый микрофон) — как в конвейере
                sound += audio.duration_s(wav)
                t1 = time.monotonic()
                ready = (segments or {}).get(f"{i}:{src.stem}")
                if ready is not None and hasattr(asr, "transcribe_segments"):
                    words = asr.transcribe_segments(wav, [tuple(x) for x in ready])
                else:
                    words = asr.transcribe(wav, [], cfg.asr.language)
                spent += time.monotonic() - t1
                tracks.append(build_utterances([(w, "S") for w in words], src.stem, cfg.output.utterance_gap_s))
            utts = drop_hallucinations(merge_tracks(*tracks), cfg.asr.hallucination_patterns)
            out.append([{"start": round(u.start + job["a"], 2), "end": round(u.end + job["a"], 2), "text": u.text,
                         "track": u.track} for u in utts])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if bias_info is not None and hasattr(asr, "bias_stats"):
        bias_info["stats"] = asr.bias_stats()
    return {"backend": backend, "model": getattr(asr, "model_id", backend), "normalize": normalize, "windows": out,
            "bias": bias_info, "load_s": round(load_s, 1), "recognize_s": round(spent, 1), "sound_s": round(sound, 1),
            "truncated": getattr(asr, "truncated", 0), "peak_gb": resources.gb(resources.peak_bytes())}


def cut_track(cfg: Config, src: Path, wav: Path, job: dict, normalize: str) -> Path | None:
    """Кусок дорожки в формате для распознавания или None, если дорожка в этом окне пуста."""
    length = job["b"] - job["a"]
    audio.to_asr_wav(src, wav, start_s=job["a"], length_s=length)
    if audio.max_volume_db(wav) < cfg.asr.min_track_db:
        return None
    if normalize != "off":
        audio.to_asr_wav(src, wav, normalize, start_s=job["a"], length_s=length)
    return wav


def cut_speech(cfg: Config, normalize: str, jobs: list[dict]) -> dict:
    """Куски речи каждого окна — те, на которые запись режет приложение."""
    from .asr.gigaam import speech_segments

    work = Path(tempfile.mkdtemp(prefix="meetscribe-bench-"))
    out = {}
    try:
        for i, job in enumerate(jobs):
            for src in map(Path, job["files"]):
                wav = cut_track(cfg, src, work / f"{src.stem}.wav", job, normalize)
                if wav is not None:
                    out[f"{i}:{src.stem}"] = [[round(a, 3), round(b, 3)] for a, b in speech_segments(wav)]
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"segments": out}


def work_file(cfg: Config, path: Path) -> None:
    """Тело дочернего процесса (`meetscribe bench-worker <файл>`): прочитать задание, записать результат."""
    job = json.loads(Path(path).read_text(encoding="utf-8"))
    if job["kind"] == "segments":
        result = cut_speech(cfg, job["normalize"], job["jobs"])
    else:
        result = recognize(cfg, job["backend"], job["normalize"], job["jobs"], job.get("segments"),
                           log=lambda m: print(m, file=sys.stderr, flush=True), bias=job.get("bias"))
    write_json_atomic(Path(job["out"]), result)


def _child(job: dict, folder: Path) -> dict:
    """Запускает задание отдельным процессом: кандидатов — в их окружении, остальных — в нашем. В сеть не ходят."""
    folder.mkdir(parents=True, exist_ok=True)
    task, out = folder / "task.json", folder / "result.json"
    out.unlink(missing_ok=True)
    write_json_atomic(task, {**job, "out": str(out)})
    python, env = sys.executable, {**os.environ, "HF_HUB_OFFLINE": "1"}
    if trial.is_candidate(job.get("backend", "")):
        if not trial.python().exists():
            raise BenchError(f"{job['backend']}: модель не скачана (meetscribe trial)")
        python, env = str(trial.python()), trial.environment()
    proc = subprocess.Popen([python, "-m", "meetscribe", "bench-worker", str(task)], stdin=subprocess.DEVNULL, env=env,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    tail: list[str] = []
    try:
        for line in proc.stderr:
            if re.match(r"\S+: окно \d+ из ", line):
                print("  " + line.rstrip(), file=sys.stderr, flush=True)
            else:
                tail = (tail + [line.rstrip()])[-4:]
        code = proc.wait()
    except BaseException:
        proc.terminate()
        raise
    if code != 0 or not out.exists():
        raise BenchError(next((t for t in reversed(tail) if t.strip()), f"код {code}")[:300])
    return read_json(out)


# ---- прогон -----------------------------------------------------------------------------------------------

def run(cfg: Config, plan: list[dict], glossary: Glossary, systems: list[str], out_dir: Path,
        log: Callable[[str], None] = print, backend_for: Callable | None = None, fresh: bool = False) -> dict:
    """Прогоняет системы по окнам плана и пишет отчёт в out_dir. backend_for — подставные модели (тесты)."""
    if not systems:
        raise BenchError("не названо ни одной системы")
    systems = list(dict.fromkeys(systems))
    parsed = {s: parse_system(s) for s in systems}
    jobs, windows = [], []
    for k, rec in enumerate(plan, 1):
        files = [str(f) for f in sources(Path(rec["audio"]))]
        for a, b in rec["windows"]:
            jobs.append({"files": files, "a": a, "b": b})
            windows.append({"recording": k, "from": a, "to": b, "decide": rec.get("decide", True)})
    out_dir = Path(out_dir)
    cache = out_dir / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    mode = norm_mode(cfg)
    runs: dict[tuple[str, str, str], list[str]] = {}
    biases: dict[str, dict] = {}
    for s, p in parsed.items():
        b = bias_setup(cfg, glossary, p[3])
        if b is not None:
            biases[_bias_label(b)] = b
        runs.setdefault(_run_key(p, mode, b), []).append(s)
    gate = stages.Gate(cfg.queue, cfg.recordings_dir, log=log)
    stamp = [[f, os.stat(f).st_size, int(os.stat(f).st_mtime)] for f in sorted({f for j in jobs for f in j["files"]})]
    cut: dict[str, dict] = {}
    done: dict[tuple[str, str, str], dict] = {}
    errors: dict[str, str] = {}
    for (backend, normalize, bias_label), users in runs.items():
        bias = biases.get(bias_label)
        label = backend + ("" if normalize == "off" else f" ({normalize})") + (
            "" if not bias else " +термины в запросе" if bias["mode"] == "context" else f" +подсветка {bias_label}")
        extra = [] if bias is None else [bias["mode"], bias["weight"], bias["phrases"], _bias_version(),
                                         *([bias["format"]] if "format" in bias else [])]
        saved = cache / (f"{backend}_{normalize}{'_' + bias_label if bias else ''}_"
                         f"{stages.digest(backend, normalize, jobs, stamp, _revision(backend), *extra)}.json")
        data = None if fresh else read_json(saved, None)
        if data is not None:
            log(f"{label}: готовый результат из прошлого прогона")
            done[(backend, normalize, bias_label)] = data
            continue
        try:
            segments = None
            if backend_for is not None:
                data = recognize(cfg, backend, normalize, jobs, asr=backend_for(replace(cfg.asr, backend=backend)), log=log,
                                 bias=bias)
            elif not cfg.queue.isolate and not trial.is_candidate(backend):
                gate.wait(f"бенчмарк, {label}", stages.need_gb("asr:" + _need(backend)))
                data = recognize(cfg, backend, normalize, jobs, log=log, bias=bias)
            else:
                free = gate.wait(f"бенчмарк, {label}", stages.need_gb("asr:" + _need(backend)))["free_before_gb"]
                if trial.is_candidate(backend):
                    if trial.snapshot(backend.removesuffix("_raw")) is None:
                        raise BenchError("модель не скачана (что и откуда качается — meetscribe trial)")
                    if normalize not in cut:
                        log(f"режу окна на куски речи{'' if normalize == 'off' else f' ({normalize})'}")
                        cut[normalize] = _child({"kind": "segments", "normalize": normalize, "jobs": jobs},
                                                cache / "work")["segments"]
                    segments = cut[normalize]
                log(f"{label}: запускаю отдельным процессом, свободно памяти {free} ГБ")
                data = _child({"kind": "asr", "backend": backend, "normalize": normalize, "jobs": jobs,
                               "segments": segments, "bias": bias}, cache / "work")
                data.update(free_before_gb=free, free_after_gb=resources.gb(resources.free_bytes()))
            done[(backend, normalize, bias_label)] = data
            write_json_atomic(saved, data)
            log(f"{label}: распознавание {data['recognize_s']} с, загрузка {data['load_s']} с, пик {data['peak_gb']} ГБ")
        except Exception as e:  # noqa: BLE001 — одна модель не должна срывать сравнение остальных
            for s in users:
                errors[s] = str(e) if isinstance(e, BenchError) else f"{type(e).__name__}: {e}"
            log(f"{label}: не получилось — {errors[users[0]]}")
        resources.release()
    shutil.rmtree(cache / "work", ignore_errors=True)
    keys = {s: _run_key(p, mode, bias_setup(cfg, glossary, p[3])) for s, p in parsed.items()}
    summary = score(cfg, glossary, systems, parsed, windows, {s: done.get(k) for s, k in keys.items()}, mode, errors,
                    out_dir, log)
    summary["recordings"] = [str(rec["audio"]) for rec in plan]
    write_json_atomic(out_dir / "bench_consensus.json", summary)
    _write_csv(out_dir, summary)
    return summary


def _bias_version() -> int:
    from .asr.bias import VERSION

    return VERSION


def _bias_label(bias: dict) -> str:
    return "context" if bias["mode"] == "context" else f"{bias['mode']}@{bias['weight']:g}"


def _run_key(p: tuple, mode: str, bias: dict | None) -> tuple[str, str, str]:
    """Один прогон модели на все системы, которые отличаются только правкой по глоссарию."""
    return BASES[p[0]][0], mode if p[2] else "off", "" if bias is None else _bias_label(bias)


def _need(backend: str) -> str:
    """Чья строка в stages.NEED_GB годится этой модели: своя, а у остальных GigaAM — строка модели приложения."""
    return "gigaam" if backend.startswith("gigaam") and f"asr:{backend}" not in stages.NEED_GB else backend


def _revision(backend: str) -> str:
    return trial.get(backend.removesuffix("_raw")).revision if trial.is_candidate(backend) else ""


# ---- подсчёт ----------------------------------------------------------------------------------------------

def in_order(utts: list[dict]) -> list[int]:
    """Номера реплик: дорожка за дорожкой. Модели режут речь по-разному, и реплики двух дорожек перемежаются у
    них по-разному — расхождением это считать нельзя."""
    return sorted(range(len(utts)), key=lambda i: (str(utts[i].get("track")), utts[i]["start"]))


def count_terms(words: list[str], glossary: Glossary) -> Counter:
    out = Counter()
    for t in glossary.terms:
        n = len(occurrences(words, term_tokens(t.canonical)))
        if n:
            out[t.canonical] = n
    return out


def is_latin(term: str) -> bool:
    return bool(re.search(r"[A-Za-z]", term))


def pool_terms(counts: dict[str, Counter]) -> Counter:
    """Общий счёт терминов окна: столько раз термин слышат хотя бы два семейства моделей (второе по величине число)."""
    out = Counter()
    for term in {t for c in counts.values() for t in c}:
        ranked = sorted((c.get(term, 0) for c in counts.values()), reverse=True)
        if len(ranked) > 1 and ranked[1]:
            out[term] = ranked[1]
    return out


def own_words(mine: list[str], others: list[list[str]]) -> int:
    """Сколько слов системы не стоят ни против одного слова других моделей: на этом месте все остальные молчат.
    Это и слова, которые другие пропустили, и выдумки на шуме: у модели, которая сочиняет, их заметно больше."""
    if not mine or not others:
        return 0
    paired: set[int] = set()
    for other in others:
        paired |= {i for i, j in align_long(mine, other) if i is not None and j is not None}
    return len(mine) - len(paired)


def duel(texts: dict[str, list[str]], a: str, b: str, judges: list[str]) -> float | None:
    """Насколько a ближе к судьям, чем b: среднее (d(b, судья) − d(a, судья)); больше нуля — a лучше."""
    if a not in texts or b not in texts or not judges:
        return None
    diffs = [consensus.distance(texts[b], texts[j]) - consensus.distance(texts[a], texts[j]) for j in judges]
    return round(sum(diffs) / len(diffs), 4)


def score(cfg: Config, glossary: Glossary, systems: list[str], parsed: dict, windows: list[dict],
          done: dict, mode: str, errors: dict[str, str], out_dir: Path, log: Callable[[str], None]) -> dict:
    table = consensus.canonical(glossary)
    n = len(windows)
    norm_words: list[dict[str, list[str]]] = [{} for _ in windows]     # для расстояний
    before: list[dict[str, Counter]] = [{} for _ in windows]           # термины до правки по глоссарию
    after: list[dict[str, Counter]] = [{} for _ in windows]            # и после неё
    applied: dict[str, list[dict]] = {}
    on = replace(cfg, postprocess=replace(cfg.postprocess, glossary_enabled=True,
                                          llm=replace(cfg.postprocess.llm, enabled=False)))
    plain: dict[str, list[list[dict]]] = {}
    for s in systems:
        glossed = parsed[s][1]
        data = done.get(s)
        if s in errors or data is None:
            errors.setdefault(s, "нет текста модели")
            continue
        applied[s] = []
        for i, utts in enumerate(data["windows"]):
            order = in_order(utts)
            raw = [u["text"] for u in utts]
            res = postprocess.run({"utterances": [dict(u) for u in utts]}, on, glossary, log=lambda m: None) if utts else None
            fixed = res.texts if res is not None else raw
            shown = fixed if glossed else raw
            norm_words[i][s] = consensus.normalize(" ".join(shown[k] for k in order), table)
            before[i][s] = count_terms(tokens(" ".join(raw[k] for k in order)), glossary)
            after[i][s] = count_terms(tokens(" ".join(fixed[k] for k in order)), glossary)
            for f in (res.fixes if res is not None else []):
                if f["status"] == "applied" and f["reason"] != "case":
                    applied[s].append({"window": i, "time": f.get("time") or utts[f["utterance"] - 1]["start"],
                                       "from": f["from"], "to": f["to"], "term": f["term"], "reason": f["reason"],
                                       "score": f.get("score")})
            plain.setdefault(s, []).append([{**utts[k], "text": shown[k]} for k in order])
            stem = s.replace("+", "_")
            write_text_atomic(out_dir / f"hyp_{stem}_w{i + 1}.txt",
                              "".join(f"[{fmt_ts(u['start'])}] {t}\n" for u, t in zip(utts, shown)))
    live = [s for s in systems if s not in errors]
    family = {s: BASES[parsed[s][0]][1] for s in systems}
    lead: dict[str, str] = {}                                   # семейство -> его главная система (без добавок, если есть)
    for s in sorted(live, key=lambda s: ("+" in s, s.endswith("_raw"), systems.index(s))):
        lead.setdefault(family[s], s)
    # окно, где ни одна система ничего не распознала (тишина или окно за концом записи), в оценку не идёт:
    # иначе ноль ошибки у всех тянет средние вниз
    empty = [i for i, w in enumerate(norm_words) if not any(w.values())]
    for i in empty:
        log(f"окно {i + 1}: ни одна система ничего не распознала (тишина или окно за концом записи) — в оценку не идёт")
    nothing = {"distance": {}, "error": {}, "base": []}
    per_window = [nothing if i in empty else consensus.evaluate(w, {s: lead[family[s]] for s in w})
                  for i, w in enumerate(norm_words)]
    # та же оценка без слов терминов: не испортила ли подсветка (или правка) остальной текст
    term_words = {w for t in glossary.terms for w in consensus.normalize(t.canonical)}
    outside = [nothing if i in empty else
               consensus.evaluate({s: [x for x in ws if x not in term_words] for s, ws in w.items()},
                                  {s: lead[family[s]] for s in w}) for i, w in enumerate(norm_words)]
    pools = [pool_terms(_by_family(after[i], live, family, lead)) for i in range(n)]
    own: dict[str, list[int]] = {}                              # слова, которых на этом месте нет у других моделей
    for w in norm_words:
        leads = {family[s]: lead[family[s]] for s in w}
        for s, mine in w.items():
            mark = own.setdefault(s, [0, 0])
            mark[0] += own_words(mine, [w[x] for f, x in leads.items() if f != family[s] and x in w])
            mark[1] += len(mine)
    results = {}
    for s in systems:
        rec: dict = {"system": s, "model": family[s]}
        results[s] = rec
        if s in errors:
            rec["error"] = errors[s]
            continue
        data = done[s]
        values = [w["error"].get(s) for w in per_window]
        rec["windows"] = [None if v is None else round(v, 4) for v in values]
        rec["estimate"] = _round(consensus.spread(values))
        values = [w["error"].get(s) for w in outside]
        rec["windows_outside"] = [None if v is None else round(v, 4) for v in values]
        rec["estimate_outside"] = _round(consensus.spread(values))
        if data.get("bias"):
            rec["bias"] = data["bias"]
        rec["words"] = round(sum(len(w.get(s, [])) for w in norm_words) / n)
        mark = own.get(s, [0, 0])
        rec["own_words"] = {"count": mark[0], "share": round(mark[0] / mark[1], 4) if mark[1] else None}
        # судьи по терминам — системы без подсказок: подсказанная модель пишет термины и там, где их не было,
        # и «подтверждала» бы чужие замены и прятала лишние
        rec["terms"] = term_stats(s, before, after, pools, applied[s], [x for x in live if x == s or parsed[x][3] is None],
                                  family)
        minutes = sum(w["to"] - w["from"] for w in windows) / 60
        rec["run"] = {"recognize_s": data["recognize_s"], "load_s": data["load_s"], "sound_s": data["sound_s"],
                      "s_per_10min": round(data["recognize_s"] / minutes * 10, 1) if minutes else None,
                      "speed_x": round(data["sound_s"] / data["recognize_s"], 1) if data["recognize_s"] else None,
                      "peak_gb": data["peak_gb"], "truncated": data.get("truncated", 0), "asr_model": data.get("model")}
    pairs: dict[str, list] = {}
    for i, w in enumerate(per_window):
        for pair, value in w["distance"].items():
            pairs.setdefault(pair, [None] * n)[i] = value
    models = sorted({family[s] for s in live})
    summary = {"mode": "consensus", "out": str(out_dir), "windows": windows, "empty_windows": [i + 1 for i in empty],
               "glossary": {"source": glossary.source, **glossary.stats()},
               "normalize": mode if any(p[2] for p in parsed.values()) else None,
               "models": models, "enough_models": len(models) >= 3, "systems": results,
               "distances": {pair: {"windows": vals, **_round(consensus.spread(vals))} for pair, vals in sorted(pairs.items())},
               "against": compare_candidates(systems, errors, parsed, family, lead, norm_words, windows, results),
               "bias": compare_bias(systems, errors, parsed, windows, results),
               "limits": list(consensus.LIMITS)
               + (list(RELATED) if "gigaam" in models and {"gigaam_v4", "gigaam_multilingual"} & set(models) else [])}
    summary["samples"] = write_samples(out_dir, windows, plain, lead, table)
    unconfirmed = [{"system": s, **f} for s in live for f in results[s]["terms"].pop("unconfirmed_list")]
    with open(out_dir / "bench_unconfirmed.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, ["system", "window", "time", "from", "to", "term", "reason", "score"])
        w.writeheader()
        for f in unconfirmed:
            w.writerow({**f, "window": f["window"] + 1, "time": fmt_ts(f["time"])})
    return summary


def _round(spread: dict) -> dict:
    return {k: v if k == "n" or v is None else round(v, 4) for k, v in spread.items()}


def _by_family(counts: dict[str, Counter], live: list[str], family: dict, lead: dict) -> dict[str, Counter]:
    return {f: counts[s] for f, s in lead.items() if s in live and s in counts}


def term_stats(s: str, before: list, after: list, pools: list[Counter], fixes: list[dict], live: list[str],
               family: dict) -> dict:
    total = sum(sum(p.values()) for p in pools)
    hit = {"before": 0, "after": 0}
    for name, side in (("before", before), ("after", after)):
        for i, pool in enumerate(pools):
            hit[name] += sum(min(side[i][s].get(t, 0), k) for t, k in pool.items())
    latin_before = sum(k for c in before for t, k in c[s].items() if is_latin(t))
    latin_after = sum(k for c in after for t, k in c[s].items() if is_latin(t))
    others = [o for o in live if family[o] != family[s]]
    lonely = [f for f in fixes if others and not any(after[f["window"]][o].get(f["term"]) for o in others)]
    per_window = []
    for i, pool in enumerate(pools):
        size = sum(pool.values())
        found = sum(min(after[i][s].get(t, 0), k) for t, k in pool.items())
        per_window.append(round(found / size, 4) if size else None)
    # лишние термины: сколько раз система пишет термин сверх того, сколько его слышит любая другая модель
    extra = sum(max(0, k - max((after[i][o].get(t, 0) for o in others), default=k))
                for i in range(len(pools)) for t, k in after[i][s].items()) if others else None
    return {"pool": total, "found_before": hit["before"], "found_after": hit["after"],
            "recall_windows": per_window, "extra": extra,
            "recall_before": round(hit["before"] / total, 4) if total else None,
            "recall_after": round(hit["after"] / total, 4) if total else None,
            "latin_written": latin_before, "latin_total": latin_after,
            "latin_share": round(latin_before / latin_after, 4) if latin_after else None,
            "fixes": len(fixes), "unconfirmed": len(lonely), "unconfirmed_list": lonely}


def compare_candidates(systems, errors, parsed, family, lead, norm_words, windows, results) -> list[dict]:
    """Каждый кандидат против модели приложения: по оценке троек (обе и Parakeet) и при остальных моделях как судьях."""
    if CURRENT not in systems or CURRENT in errors:
        return []
    out = []
    for s in systems:
        if s in errors or not trial.is_candidate(parsed[s][0]):
            continue
        judges = [x for f, x in lead.items() if f not in (family[s], family[CURRENT])]
        third = lead.get("parakeet") if "parakeet" in lead and family[s] != "parakeet" else (judges or [None])[0]
        trio = []
        for w in norm_words:
            if third is None or not {s, CURRENT, third} <= set(w):
                trio.append(None)
                continue
            d = {(x, y): consensus.distance(w[x], w[y]) for x, y in ((s, CURRENT), (s, third), (CURRENT, third))}
            e = consensus.estimate(d)
            trio.append({"candidate": round(e[s], 4), "current": round(e[CURRENT], 4), "third": round(e[third], 4)})
        gains = [duel(w, s, CURRENT, [j for j in judges if j in w]) for w in norm_words]
        voting = [i for i, w in enumerate(windows) if w["decide"] and gains[i] is not None]
        wins = sum(1 for i in voting if gains[i] > 0)
        mine, cur = results[s]["terms"], results[CURRENT]["terms"]
        peak = results[s]["run"]["peak_gb"]
        checks = {"windows": bool(voting) and wins >= WIN_SHARE * len(voting),
                  "terms": mine["recall_after"] is None or mine["recall_after"] >= cur["recall_after"],
                  "memory": peak is None or peak <= MAX_PEAK_GB}
        out.append({"system": s, "current": CURRENT, "judges": judges, "third": third, "trio": trio, "gain": gains,
                    "wins": wins, "of": len(voting), "checks": checks, "rule_met": all(checks.values())})
    return out


def compare_bias(systems, errors, parsed, windows, results) -> list[dict]:
    """Подсветка против той же модели без неё (обе — после правки по глоссарию, если она есть у системы с подсветкой).

    Правило: полнота терминов выше хотя бы в BIAS_SHARE окон, а ошибка вне слов глоссария не выше."""
    out = []
    for s in systems:
        p = parsed[s]
        if s in errors or p[3] is None:
            continue
        ref = next((x for x in systems if x not in errors and parsed[x][:3] == p[:3] and parsed[x][3] is None), None)
        if ref is None:
            continue
        mine, theirs = results[s], results[ref]
        a, b = mine["terms"]["recall_windows"], theirs["terms"]["recall_windows"]
        voting = [i for i, w in enumerate(windows) if w["decide"]]
        wins = sum(1 for i in voting if a[i] is not None and b[i] is not None and a[i] > b[i])
        losses = sum(1 for i in voting if a[i] is not None and b[i] is not None and a[i] < b[i])
        e1, e0 = mine["estimate_outside"]["mean"], theirs["estimate_outside"]["mean"]
        x1, x0 = mine["terms"]["extra"], theirs["terms"]["extra"]
        # третья проверка строже правила владельца, не мягче: подсказка не должна вписывать термины туда, где их нет
        checks = {"windows": bool(voting) and wins >= BIAS_SHARE * len(voting),
                  "outside": e1 is None or e0 is None or e1 <= e0,
                  "extra": x1 is None or x0 is None or x1 <= x0 + max(EXTRA_SLACK, x0)}
        out.append({"system": s, "reference": ref, "wins": wins, "losses": losses, "of": len(voting),
                    "recall": [mine["terms"]["recall_after"], theirs["terms"]["recall_after"]],
                    "outside": [e1, e0], "extra": [mine["terms"]["extra"], theirs["terms"]["extra"]],
                    "checks": checks, "rule_met": all(checks.values())})
    return out


# ---- показательные реплики --------------------------------------------------------------------------------

def spans_of(utts: list[dict], table: dict) -> tuple[list[str], list[int]]:
    """Слова реплик подряд и номер реплики каждого слова."""
    words, owner = [], []
    for k, u in enumerate(utts):
        w = consensus.normalize(u["text"], table)
        words += w
        owner += [k] * len(w)
    return words, owner


def counterpart(base: list[dict], other: list[dict], table: dict) -> list[str]:
    """Что другая модель услышала на месте каждой реплики: слова без пары достаются предыдущей реплике — так видно
    и оборванный хвост фразы."""
    a, owner = spans_of(base, table)
    b, _ = spans_of(other, table)
    got: list[list[str]] = [[] for _ in base]
    at = 0
    for i, j in align_long(a, b):
        if i is not None:
            at = owner[i]
        if j is not None and base:
            got[at].append(b[j])
    return [" ".join(g) for g in got]


def samples(windows: list[dict], plain: dict, base: str, others: list[str], table: dict, count: int = SAMPLES) -> list[dict]:
    """Реплики, где base расходится с двумя другими моделями, а они между собой сходятся."""
    out = []
    for i, w in enumerate(windows):
        if any(s not in plain for s in (base, *others)):
            return []
        utts = plain[base][i]
        for track in sorted({str(u.get("track")) for u in utts}):
            mine = [u for u in utts if str(u.get("track")) == track]
            theirs = [counterpart(mine, [u for u in plain[o][i] if str(u.get("track")) == track], table) for o in others]
            for k, u in enumerate(mine):
                me = consensus.normalize(u["text"], table)
                x, y = (t[k].split() for t in theirs[:2])
                if max(len(x), len(y)) < 5:
                    continue
                far = min(consensus.distance(me, x), consensus.distance(me, y))
                apart = consensus.distance(x, y)
                if far > apart:
                    out.append({"window": i, "recording": w["recording"], "time": u["start"], "track": track,
                                "score": round((far - apart) * min(len(x), len(y), 20) / 20, 3), base: u["text"],
                                **{o: t[k] for o, t in zip(others, theirs)}})
    return sorted(out, key=lambda r: -r["score"])[:count]


def write_samples(out_dir: Path, windows: list[dict], plain: dict, lead: dict, table: dict) -> dict:
    """samples.md: где модель приложения одна против двух других и где один против двух кандидат."""
    cur, third = lead.get("gigaam"), lead.get("parakeet") or lead.get("whisper")
    new = lead.get("gigaam_v4") or lead.get("gigaam_multilingual") or lead.get("qwen3_asr")
    if not (cur and new and third):
        return {}
    mine = samples(windows, plain, cur, [new, third], table)
    his = samples(windows, plain, new, [cur, third], table, SAMPLES // 2)
    out = ["# Показательные реплики", "",
           "Отбор автоматический: одна модель расходится с двумя другими, а те между собой сходятся. Кто прав — слышно",
           "только на записи. Текст других моделей — без пунктуации, термины приведены к глоссарию.", ""]
    for title, rows, order in ((f"{cur} — один против двух", mine, (cur, new, third)),
                               (f"{new} — один против двух", his, (cur, new, third))):
        out += [f"## {title}", ""]
        for k, r in enumerate(rows, 1):
            out.append(f"{k}. запись {r['recording']}, {fmt_ts(r['time'])}, дорожка {r['track']}")
            out += [f"   - **{s}**: {r.get(s) or '—'}" for s in order]
        out += ["" if rows else "таких реплик нет", ""]
    write_text_atomic(out_dir / "samples.md", "\n".join(out))
    return {"current_alone": len(mine), "candidate_alone": len(his)}


# ---- отчёт ------------------------------------------------------------------------------------------------

def _pct(value, digits: int = 1) -> str:
    return "—" if value is None else f"{value:.{digits}%}"


def _write_csv(out_dir: Path, summary: dict) -> None:
    n = len(summary["windows"])
    with open(out_dir / "bench_consensus.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        terms = ("pool", "found_before", "found_after", "recall_before", "recall_after", "latin_written", "latin_total",
                 "latin_share", "fixes", "unconfirmed", "extra")
        runs = ("s_per_10min", "speed_x", "peak_gb", "load_s", "truncated")
        w.writerow(["system", "model", "error_mean", "error_std", "error_min", "error_max",
                    *[f"window_{i + 1}" for i in range(n)], "outside_glossary_mean",
                    *[f"outside_window_{i + 1}" for i in range(n)], "words", *[f"terms_{t}" for t in terms],
                    *[f"terms_recall_window_{i + 1}" for i in range(n)], "own_words", "own_words_share", *runs, "bias",
                    "error"])
        for rec in summary["systems"].values():
            est, t, r = rec.get("estimate") or {}, rec.get("terms") or {}, rec.get("run") or {}
            b = rec.get("bias")
            cells = [*[est.get(k) for k in ("mean", "std", "min", "max")], *rec.get("windows", [None] * n),
                     (rec.get("estimate_outside") or {}).get("mean"), *rec.get("windows_outside", [None] * n),
                     rec.get("words"), *[t.get(k) for k in terms], *t.get("recall_windows", [None] * n),
                     *[(rec.get("own_words") or {}).get(k) for k in ("count", "share")], *[r.get(k) for k in runs],
                     f"{b['mode']}@{b['weight']:g}:{b['phrases']}" if b else None,
                     rec.get("error")]
            w.writerow([rec["system"], rec["model"], *["" if c is None else c for c in cells]])
    with open(out_dir / "bench_distances.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pair", "mean", *[f"window_{i + 1}" for i in range(n)]])
        for pair, rec in summary["distances"].items():
            w.writerow([pair, "" if rec["mean"] is None else rec["mean"], *["" if v is None else v for v in rec["windows"]]])


def report(summary: dict) -> str:
    """Отчёт для консоли: таблицы, прямое сравнение кандидатов, ограничения. Текста встреч в нём нет."""
    wins = summary["windows"]
    n = len(wins)
    out = [f"окон: {n}" + (f", из них пустых (в оценку не идут): {', '.join(map(str, summary['empty_windows']))}"
                           if summary.get("empty_windows") else "") + " (" + ", ".join((f"запись {w['recording']}: " if len({x['recording'] for x in wins}) > 1 else "")
                                      + f"{fmt_ts(w['from'])}–{fmt_ts(w['to'])}" for w in wins) + ")", ""]
    rows = [("система", "оценка ошибки", "разброс по окнам", *[str(i + 1) for i in range(n)], "слов")]
    for name, r in summary["systems"].items():
        if "error" in r:
            rows.append((name, "ошибка: " + r["error"][:60], "", *[""] * n, ""))
            continue
        est = r["estimate"]
        rows.append((name, _pct(est["mean"]),
                     "—" if est["mean"] is None else f"{_pct(est['min'])}…{_pct(est['max'])} (±{est['std']:.1%})",
                     *[_pct(v) for v in r["windows"]], str(r["words"])))
    out.append(_grid(rows))
    if not summary["enough_models"]:
        out += ["", f"Оценка ошибки не посчитана: нужны тексты трёх разных моделей, а есть {len(summary['models'])} "
                    f"({', '.join(summary['models']) or 'ни одной'}). Ниже — только расстояния между текстами."]
    live = {k: r for k, r in summary["systems"].items() if "error" not in r}
    if live:
        rows = [("система", "термины до глоссария", "после", "латиницей сразу", "замен", "не подтверждено", "лишних",
                 "своих слов", "ошибка вне глоссария", "с на 10 мин", "скорость", "пик памяти")]
        for name, r in live.items():
            t, run_ = r["terms"], r["run"]
            rows.append((name, f"{t['found_before']}/{t['pool']} ({_pct(t['recall_before'], 0)})",
                         f"{t['found_after']}/{t['pool']} ({_pct(t['recall_after'], 0)})",
                         f"{t['latin_written']}/{t['latin_total']} ({_pct(t['latin_share'], 0)})",
                         str(t["fixes"]), str(t["unconfirmed"]), "—" if t["extra"] is None else str(t["extra"]),
                         _pct((r.get("own_words") or {}).get("share")), _pct(r["estimate_outside"]["mean"]), str(run_["s_per_10min"]),
                         "—" if run_["speed_x"] is None else f"{run_['speed_x']}x",
                         "—" if run_["peak_gb"] is None else f"{run_['peak_gb']} ГБ"))
        out += ["", _grid(rows), "термины — от общего счёта: сколько раз термин слышат хотя бы две разные модели; "
                "лишних — сколько раз система пишет термин сверх любой другой модели; своих слов — доля слов, которых на "
                "этом месте нет ни у одной другой модели (пропущенное другими и выдуманное на шуме)"]
        biased = {k: r["bias"] for k, r in live.items() if r.get("bias")}
        if biased:
            out.append("подсказки: " + "; ".join(
                f"{k} — термины в запросе модели, {b['phrases']} шт." if b["mode"] == "context" else
                f"{k} — подсветка {b['mode']}, вес {b['weight']:g}, записей {b['phrases']}"
                + (f", термин пробовали {b['stats']['tried']} раз, дописан {b['stats']['finished']}, взят {b['stats']['taken']}"
                   if b.get("stats") else "") for k, b in biased.items()))
        cut_off = {k: r["run"]["truncated"] for k, r in live.items() if r["run"]["truncated"]}
        if cut_off:
            out.append("оборвано на пределе длины ответа: " + ", ".join(f"{k} — {v}" for k, v in cut_off.items()))
    for c in summary["against"]:
        ok = {True: "да", False: "нет"}
        out += ["", f"{c['system']} против {c['current']} (судьи: {', '.join(c['judges']) or 'нет'}): ближе к судьям в "
                    f"{c['wins']} из {c['of']} окон; разница по окнам: "
                    + " ".join("—" if g is None else f"{g * 100:+.1f}" for g in c["gain"]) + " п. п."]
        trio = [t for t in c["trio"] if t]
        if trio:
            mean = {k: sum(t[k] for t in trio) / len(trio) for k in ("candidate", "current", "third")}
            out.append(f"  тройка: {c['system']} {_pct(mean['candidate'])}, {c['current']} {_pct(mean['current'])}, "
                       f"{c['third']} {_pct(mean['third'])}")
        out.append(f"  правило решения: окна — {ok[c['checks']['windows']]}, полнота терминов не хуже — "
                   f"{ok[c['checks']['terms']]}, память до {MAX_PEAK_GB:.0f} ГБ — {ok[c['checks']['memory']]} -> "
                   + ("выполнено; менять ли модель, решаете вы" if c["rule_met"] else "не выполнено, остаётся прежняя модель"))
    for c in summary.get("bias", []):
        ok = {True: "да", False: "нет"}
        out += ["", f"{c['system']} против {c['reference']}: полнота терминов выше в {c['wins']} из {c['of']} окон "
                    f"(ниже — в {c['losses']}); всего {_pct(c['recall'][0], 0)} против {_pct(c['recall'][1], 0)}; "
                    f"ошибка вне глоссария {_pct(c['outside'][0])} против {_pct(c['outside'][1])}; лишних терминов "
                    f"{c['extra'][0]} против {c['extra'][1]}",
                f"  правило: окна (не меньше {BIAS_SHARE * c['of']:.0f}) — {ok[c['checks']['windows']]}, ошибка вне "
                f"глоссария не выше — {ok[c['checks']['outside']]}, лишних терминов не вдвое больше — "
                f"{ok[c['checks'].get('extra', True)]} -> "
                + ("выполнено; включать ли, решаете вы" if c["rule_met"] else "не выполнено: подсказку не включать")]
    rows = [("пара систем", "расхождение", *[str(i + 1) for i in range(n)])]
    for pair, rec in summary["distances"].items():
        rows.append((pair.replace("|", " ↔ "), _pct(rec["mean"]), *[_pct(v) for v in rec["windows"]]))
    if len(rows) > 1:
        out += ["", _grid(rows)]
    return "\n".join(out + ["", *summary["limits"]])

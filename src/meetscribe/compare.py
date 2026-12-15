"""Сравнение моделей распознавания на одной записи.

Каждая модель делает из одной и той же записи свою стенограмму: `<сессия>/compare/<модель>.txt` (и .json).
Диаризация считается один раз на все модели, так что тексты отличаются только распознаванием.
Основные файлы сессии (.json, .txt, .mp3, speakers.json, status.json) не трогаются.

Итог каждого прогона записывается в models_checked.json рядом с config.toml: по нему настройки приложения
ставят модели отметку «проверена». Отметка значит одно: модель на этом Mac прошла всю запись и выдала
текст. Насколько текст точен, прогон не знает — это видно только глазами, по файлам в compare/.
"""
from __future__ import annotations

import shutil
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

from . import modelstore, postprocess
from .config import Config
from .pipeline import Pipeline
from .render import render_txt
from .util import now_iso, read_json, write_json_atomic, write_text_atomic

DIR = "compare"
SUMMARY = "summary.json"


def run(cfg: Config, session_dir: Path, model_ids: list[str] | None = None, log: Callable[[str], None] = print,
        backend_for: Callable | None = None, diarizer=None, require_downloaded: bool = True) -> dict:
    """Прогоняет модели по записи. Возвращает сводку: {"session", "dir", "models": {id: {...}}}."""
    session_dir = Path(session_dir)
    model_ids = model_ids or modelstore.model_ids()
    for mid in model_ids:
        modelstore.get_spec(mid)                         # опечатка в имени — сразу, а не через десять минут
    if not any((session_dir / f"{t}.wav").exists() for t in ("mic", "system")):
        # Негодная запись — не провал модели: отметки «проверена» не трогаем.
        raise modelstore.ModelError(f"в {session_dir} нет mic.wav / system.wav — сравнивать не на чем")
    out = session_dir / DIR
    out.mkdir(exist_ok=True)
    work = out / "_work"
    summary_path = out / SUMMARY
    summary = read_json(summary_path, None) or {}
    summary = {"session": session_dir.name, "dir": str(out), "models": summary.get("models", {})}
    diar_cache: dict = {}
    if backend_for is None:
        from .asr import get_backend as backend_for
    try:
        for mid in model_ids:
            spec = modelstore.get_spec(mid)
            rec: dict = {"model": mid, "title": spec.title, "ok": False, "run_at": now_iso()}
            t0 = time.monotonic()
            try:
                if require_downloaded and not modelstore.is_downloaded(spec):
                    raise modelstore.ModelError(f"модель не скачана (meetscribe models download {mid})")
                acfg = replace(cfg.asr, backend=mid)
                pipe = Pipeline(replace(cfg, asr=acfg), asr=backend_for(acfg), diarizer=diarizer, log=log)
                stats: dict = {}
                meeting, _, _ = pipe.build(session_dir, work, lambda m, p, mid=mid: log(f"{mid}: {m}"),
                                           diar_cache=diar_cache, stats=stats)
                diarizer = diarizer or pipe._diarizer     # загруженную диаризацию не грузим второй раз
                # правка терминов по глоссарию — как в обычной обработке, но без прохода языковой модели
                fixed = pipe.postprocess(meeting, llm=False)
                stats["replacements"] = postprocess.replaced(fixed.fixes) if fixed else {}
                write_json_atomic(out / f"{mid}.json", meeting)
                txt = out / f"{mid}.txt"
                write_text_atomic(txt, render_txt(meeting, cfg.speakers.min_person_speech_s))
                words = stats.get("words", {})
                asr_s = stats.get("asr_s", 0.0)
                audio_s = meeting["duration_s"]
                rec.update(
                    txt=str(txt), audio_s=audio_s, asr_s=round(asr_s, 1),
                    # скорость — по звуку, который модель действительно распознавала (обычно две дорожки)
                    asr_audio_s=round(stats.get("asr_audio_s", 0.0), 1),
                    speed_x=round(stats.get("asr_audio_s", 0.0) / asr_s, 1) if asr_s > 0 else None,
                    words=words, words_total=sum(words.values()),
                    utterances=len(meeting["utterances"]),
                    chars=sum(len(u["text"]) for u in meeting["utterances"]),
                    speakers=len(meeting["speakers"]), notes=meeting["notes"],
                    # что словарь замен поправил у этой модели: {"8Wave": {"эйтвэйва": 1}}
                    replacements=stats.get("replacements", {}),
                )
                empty = [t for t, n in words.items() if n == 0]
                if not words:
                    rec["error"] = "все дорожки пустые — распознавать было нечего"
                    rec["inconclusive"] = True               # модель тут ни при чём
                elif empty:
                    rec["error"] = f"на дорожке {', '.join(empty)} модель не распознала ни слова"
                elif not meeting["utterances"]:
                    rec["error"] = "после фильтров не осталось ни одной реплики"
                else:
                    rec["ok"] = True
            except Exception as e:  # noqa: BLE001
                rec["error"] = f"{type(e).__name__}: {e}"
            rec["total_s"] = round(time.monotonic() - t0, 1)
            summary["models"][mid] = rec
            write_json_atomic(summary_path, summary)
            if not rec.get("inconclusive"):
                modelstore.save_check(cfg.models_state_path, mid, {
                    k: rec.get(k) for k in ("ok", "error", "audio_s", "asr_s", "speed_x", "words_total", "utterances")
                } | {"session": session_dir.name})
            log(f"{mid}: " + (f"прошла: {rec['words_total']} слов, {rec['utterances']} реплик, "
                              f"распознавание {rec['asr_s']} с" if rec["ok"] else f"НЕ прошла: {rec.get('error')}"))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return summary

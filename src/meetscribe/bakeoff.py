"""Сравнение ASR-моделей на одном и том же образце: время и WER к эталону."""
from __future__ import annotations

import re
import time
from pathlib import Path

from .config import Config


def normalize(text: str) -> list[str]:
    text = text.lower().replace("ё", "е")
    return re.sub(r"[^\w\s]", " ", text).split()


def wer(ref: str, hyp: str) -> float:
    r, h = normalize(ref), normalize(hyp)
    if not r:
        return 0.0 if not h else 1.0
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i]
        for j, hw in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw)))
        prev = cur
    return prev[-1] / len(r)


def term_hits(text: str, terms: list[str]) -> dict[str, bool]:
    low = text.lower()
    return {t: t.lower() in low for t in terms}


def run(cfg: Config, audio_path: Path, ref_path: Path, backends: list[str], terms: list[str], out_dir: Path) -> list[dict]:
    from dataclasses import replace

    from .asr import get_backend

    ref = ref_path.read_text(encoding="utf-8")
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for b in backends:
        acfg = replace(cfg.asr, backend=b)
        t0 = time.time()
        try:
            words = get_backend(acfg).transcribe(audio_path, cfg.asr.glossary, cfg.asr.language)
        except Exception as e:  # noqa: BLE001
            results.append({"backend": b, "error": f"{type(e).__name__}: {e}"})
            continue
        dt = time.time() - t0
        hyp = " ".join(w.text for w in words)
        (out_dir / f"bakeoff_{b}.txt").write_text(hyp, encoding="utf-8")
        hits = term_hits(hyp, terms) if terms else {}
        results.append({
            "backend": b, "seconds": round(dt, 1), "wer": round(wer(ref, hyp), 4),
            "terms_found": sum(hits.values()), "terms_total": len(hits),
        })
    return results

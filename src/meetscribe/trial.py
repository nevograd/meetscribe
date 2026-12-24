"""Модели-кандидаты: проверить на своих записях, не трогая приложение. Только стандартная библиотека.

Кандидаты живут отдельно: своё окружение Python и свой кэш моделей в одной папке (TRIAL_DIR, вне проекта) —
приложение их не видит, а убрать всё можно, удалив эту папку. Ничего не скачивается само: `meetscribe trial`
показывает, что, откуда и сколько весит, `meetscribe trial download <модели>` — явная команда владельца.

Версии пакетов и ревизии моделей закреплены: повторное скачивание даёт те же файлы. Модели берутся в готовых
форматах (ONNX, MLX) — код из репозиториев моделей (trust_remote_code) не скачивается и не запускается.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PACKAGES = ("onnx-asr[cpu,hub]==0.13.0", "mlx-qwen3-asr==0.4.4", "pyyaml>=6")
PACKAGES_MB = 400                       # сколько примерно займёт окружение на диске


@dataclass(frozen=True)
class Candidate:
    id: str
    title: str
    repo: str
    revision: str                       # закреплённая ревизия (хэш коммита)
    files: tuple[str, ...]              # что качается
    size_mb: int
    license: str
    note: str


_V4_REV = "fd46e027c4be9f94f56d2aa53443aacf7dad340d"
CANDIDATES: tuple[Candidate, ...] = (
    Candidate(
        "gigaam_v4_rnnt", "GigaAM v4 RNN-T (e2e и «сырой» вывод)", "istupakov/gigaam-v4-onnx", _V4_REV,
        ("config.json", "v4_rnnt_encoder.onnx", "v4_rnnt_decoder.onnx", "v4_rnnt_joint.onnx", "v4_rnnt_vocab.txt",
         "v4_rnnt_e2e_decoder.onnx", "v4_rnnt_e2e_joint.onnx", "v4_rnnt_e2e_vocab.txt"),
        954, "MIT", "ONNX на процессоре, без ускорителя и без кода из репозитория модели — как v3 в приложении"),
    Candidate(
        "gigaam_v4_ctc", "GigaAM v4 CTC (e2e и «сырой» вывод)", "istupakov/gigaam-v4-onnx", _V4_REV,
        ("config.json", "v4_ctc.onnx", "v4_ctc_vocab.txt", "v4_ctc_e2e_vocab.txt"),
        940, "MIT", "то же, другой декодер: быстрее, по данным авторов чуть менее точный"),
    Candidate(
        "qwen3_asr_0.6b", "Qwen3-ASR 0.6B", "Qwen/Qwen3-ASR-0.6B", "5eb144179a02acc5e5ba31e748d22b0cf3e303b0",
        ("config.json", "generation_config.json", "chat_template.json", "merges.txt", "vocab.json",
         "tokenizer_config.json", "preprocessor_config.json", "model.safetensors"),
        1881, "Apache 2.0", "MLX; возможный второй распознаватель"),
    Candidate(
        "gigaam_multilingual_v2", "GigaAM Multilingual v2 RNN-T (с пунктуацией)",
        "istupakov/gigaam-multilingual-v2-onnx", "39b9977f675ece233cb98c6a6aad03262bc47165",
        ("config.json", "multilingual_v2_rnnt_encoder.onnx", "multilingual_v2_rnnt_encoder.onnx.data",
         "multilingual_v2_rnnt_e2e_decoder.onnx", "multilingual_v2_rnnt_e2e_joint.onnx",
         "multilingual_v2_rnnt_e2e_vocab.txt"),
        3095, "MIT", "полные веса; языки задаются — берём «ru-en», английские слова пишет латиницей"),
    Candidate(
        "gigaam_dev", "GigaAM v4, дообученная под ИТ-термины", "Valeriy-P/gigaam-dev-onnx",
        "a7f0ae4fc7f2d062db156ab7d4e5ba96663f8dfe",
        ("config.json", "encoder.int8.onnx", "decoder.onnx", "joint.onnx", "vocab.txt"),
        254, "MIT", "сжатые веса (int8); репозиторий одного человека, обучение на синтетической речи"),
    Candidate(
        "fluid_speech_pro", "Parakeet v3, дообученный (Fluid Speech Pro)", "FluidVoice-Labs/fluid-speech-pro-onnx",
        "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581",
        ("config.json", "encoder-model.int8.onnx", "encoder-model.int8.onnx.data", "decoder_joint-model.int8.onnx",
         "decoder_joint-model.int8.onnx.data", "vocab.txt"),
        801, "CC BY 4.0", "сжатые веса (int8), ONNX на процессоре"),
)


class TrialError(Exception):
    pass


def trial_dir() -> Path:
    return Path(os.environ.get("MEETSCRIBE_TRIAL") or "~/.local/share/meetscribe-trial").expanduser()


def python() -> Path:
    return trial_dir() / "venv" / "bin" / "python"


def hub() -> Path:
    return trial_dir() / "hub"


def get(model_id: str) -> Candidate:
    for c in CANDIDATES:
        if c.id == model_id:
            return c
    raise TrialError(f"неизвестная модель {model_id!r}. Есть: {', '.join(c.id for c in CANDIDATES)}")


def is_candidate(backend: str) -> bool:
    return any(backend == c.id or backend == c.id + "_raw" for c in CANDIDATES)


def snapshot(model_id: str) -> Path | None:
    """Папка скачанной модели — ровно той ревизии, что закреплена; None — не скачана целиком."""
    c = get(model_id)
    folder = hub() / ("models--" + c.repo.replace("/", "--")) / "snapshots" / c.revision
    return folder if all((folder / f).is_file() for f in c.files) else None


def environment() -> dict[str, str]:
    """Переменные для процесса в отдельном окружении: код проекта, свой кэш моделей, без выхода в сеть."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "VIRTUAL_ENV")}
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]), HF_HUB_CACHE=str(hub()), HF_HUB_OFFLINE="1",
               MEETSCRIBE_TRIAL=str(trial_dir()))
    return env


def report() -> dict:
    free = shutil.disk_usage(next(p for p in (trial_dir(), *trial_dir().parents) if p.exists())).free
    return {"dir": str(trial_dir()), "python": str(python()), "environment_ready": python().exists(),
            "packages": list(PACKAGES), "packages_mb": PACKAGES_MB, "disk_free_gb": round(free / 1e9, 1),
            "models": [{"id": c.id, "title": c.title, "repo": c.repo, "revision": c.revision, "size_mb": c.size_mb,
                        "license": c.license, "note": c.note, "downloaded": snapshot(c.id) is not None}
                       for c in CANDIDATES]}


def describe(rep: dict) -> str:
    out = ["Модели-кандидаты — только для бенчмарка, приложение их не видит.", f"Папка: {rep['dir']}", ""]
    width = max((len(m["id"]) for m in rep["models"]), default=16)
    for m in rep["models"]:
        out.append(f"  {m['id']:<{width}} {m['size_mb'] / 1000:.1f} ГБ  {'скачана' if m['downloaded'] else 'не скачана'}")
        out.append(f"  {'':<{width}} {m['title']}; {m['note']}")
        out.append(f"  {'':<{width}} откуда: huggingface.co/{m['repo']}, ревизия {m['revision'][:12]}, лицензия {m['license']}")
    left = sum(m["size_mb"] for m in rep["models"] if not m["downloaded"])
    out += ["", f"Окружение: {'готово' if rep['environment_ready'] else 'не создано'} — пакеты "
                f"{', '.join(rep['packages'])} (около {rep['packages_mb'] / 1000:.1f} ГБ, откуда: pypi.org)",
            f"Осталось скачать моделей: {left / 1000:.1f} ГБ; свободно на диске: {rep['disk_free_gb']} ГБ"]
    if left:
        out.append("Скачать: meetscribe trial download "
                   + " ".join(m["id"] for m in rep["models"] if not m["downloaded"]))
    return "\n".join(out)


_DOWNLOAD = """
import sys
from huggingface_hub import snapshot_download
repo, revision, cache, *files = sys.argv[1:]
snapshot_download(repo, revision=revision, cache_dir=cache, allow_patterns=files)
"""


def download(ids: list[str], log: Callable[[str], None] = print, run=subprocess.run) -> None:
    """Создаёт отдельное окружение (если его нет) и скачивает названные модели. Только по явной команде."""
    chosen = [get(i) for i in ids]
    if not chosen:
        raise TrialError("не названо ни одной модели: meetscribe trial download <модель> …")
    need = sum(c.size_mb for c in chosen if snapshot(c.id) is None) + (0 if python().exists() else PACKAGES_MB)
    free = report()["disk_free_gb"] * 1000
    if free < need + 2000:
        raise TrialError(f"мало места на диске: нужно {need / 1000:.1f} ГБ и запас 2 ГБ, свободно {free / 1000:.1f} ГБ")
    uv = shutil.which("uv") or next((str(p) for p in (Path("/opt/homebrew/bin/uv"), Path("~/.local/bin/uv").expanduser())
                                     if p.exists()), None)
    if not python().exists():
        if uv is None:
            raise TrialError("не найден uv — он создаёт окружение (brew install uv)")
        trial_dir().mkdir(parents=True, exist_ok=True)
        log(f"создаю окружение {trial_dir() / 'venv'}")
        _check(run([uv, "venv", "--quiet", "--python", f"{sys.version_info[0]}.{sys.version_info[1]}", str(trial_dir() / "venv")]), "окружение не создано")
        _check(run([uv, "pip", "install", "--quiet", "--python", str(python()), *PACKAGES]), "пакеты не поставлены")
    env = {**environment(), "HF_HUB_OFFLINE": "0", "HF_HUB_DISABLE_XET": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    for c in chosen:
        if snapshot(c.id) is not None:
            log(f"{c.id}: уже скачана")
            continue
        log(f"{c.id}: качаю {c.size_mb / 1000:.1f} ГБ из huggingface.co/{c.repo}")
        _check(run([str(python()), "-c", _DOWNLOAD, c.repo, c.revision, str(hub()), *c.files], env=env),
               f"{c.id}: скачать не удалось")
        if snapshot(c.id) is None:
            raise TrialError(f"{c.id}: скачалось не всё — повторите команду")
        log(f"{c.id}: готово")


def _check(done, message: str) -> None:
    if done.returncode != 0:
        raise TrialError(f"{message} (код {done.returncode})")

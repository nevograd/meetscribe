"""Модели распознавания: какие есть, скачаны ли, сколько весят, скачивание с прогрессом, отметка «проверена».

Чтение состояния (list_models) — только стандартная библиотека: оно смотрит в кэш Hugging Face на диске и в
сеть не ходит. Сеть нужна только download(): скачиваются веса модели, наружу ничего не отправляется.
"""
from __future__ import annotations

import fnmatch
import importlib.util
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .util import now_iso, read_json, write_json_atomic

STATE_FILE = "models_checked.json"      # лежит рядом с config.toml
STATE_VERSION = 1
STALE_INCOMPLETE_S = 3600.0             # недокачанный файл, который час никто не трогал, — брошенный


@dataclass(frozen=True)
class Repo:
    repo: str
    files: tuple[str, ...]                  # что должно лежать в кэше, чтобы модель считалась скачанной
    patterns: tuple[str, ...] | None = None  # что качать; None — весь репозиторий


@dataclass(frozen=True)
class ModelSpec:
    id: str                 # значение [asr] backend
    title: str
    repos: tuple[Repo, ...]
    size_mb: int            # ожидаемый размер — показываем, пока модель не скачана
    package: str            # модуль Python, без которого бэкенд не запустится
    extra: str              # extra в pyproject.toml, который его ставит
    uses_glossary: bool
    note: str

    @property
    def repo(self) -> str:
        return self.repos[0].repo


GIGAAM_FILES = ("config.json", "v3_e2e_rnnt_encoder.onnx", "v3_e2e_rnnt_decoder.onnx",
                "v3_e2e_rnnt_joint.onnx", "v3_e2e_rnnt_vocab.txt")

MODELS: tuple[ModelSpec, ...] = (
    ModelSpec(
        id="whisper_mlx", title="Whisper large-v3-turbo",
        repos=(Repo("mlx-community/whisper-large-v3-turbo", ("config.json", "weights.safetensors")),),
        size_mb=1614, package="mlx_whisper", extra="whisper", uses_glossary=True,
        note="OpenAI, MLX. Многоязычная, учитывает список терминов.",
    ),
    ModelSpec(
        id="parakeet", title="Parakeet TDT v3",
        repos=(Repo("mlx-community/parakeet-tdt-0.6b-v3", ("config.json", "model.safetensors")),),
        size_mb=2509, package="parakeet_mlx", extra="parakeet", uses_glossary=False,
        note="NVIDIA, MLX. 25 европейских языков, список терминов не использует.",
    ),
    ModelSpec(
        id="gigaam", title="GigaAM v3 (e2e, с пунктуацией)",
        repos=(Repo("istupakov/gigaam-v3-onnx", GIGAAM_FILES, GIGAAM_FILES + ("v3_e2e_rnnt.yaml",)),
               Repo("istupakov/silero-vad-onnx", ("silero_vad.onnx",), ("silero_vad.onnx", "config.json"))),
        size_mb=895, package="onnx_asr", extra="gigaam", uses_glossary=False,
        note="Сбер, ONNX на процессоре. Только русский, список терминов не использует.",
    ),
)


class ModelError(Exception):
    pass


def get_spec(model_id: str) -> ModelSpec:
    for spec in MODELS:
        if spec.id == model_id:
            return spec
    raise ModelError(f"неизвестная модель {model_id!r}. Есть: {', '.join(m.id for m in MODELS)}")


def model_ids() -> list[str]:
    return [m.id for m in MODELS]


# -- кэш Hugging Face на диске ----------------------------------------------------------------

def hub_cache_dir() -> Path:
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"]).expanduser()
    home = os.environ.get("HF_HOME") or os.path.join(os.environ.get("XDG_CACHE_HOME") or "~/.cache", "huggingface")
    return Path(home).expanduser() / "hub"


def _repo_dir(repo: str, cache: Path) -> Path:
    return cache / ("models--" + repo.replace("/", "--"))


def _complete_snapshot(repo: Repo, cache: Path) -> Path | None:
    """Снимок репозитория, в котором есть все нужные файлы (недокачанные в снимок не попадают)."""
    snaps = _repo_dir(repo.repo, cache) / "snapshots"
    try:
        candidates = sorted(snaps.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for snap in candidates:
        if all((snap / f).is_file() for f in repo.files):       # is_file() идёт по ссылке до самого файла
            return snap
    return None


def _snapshot_bytes(repo: Repo, snap: Path) -> int:
    return sum((snap / f).stat().st_size for f in repo.files)


def _blobs(repo: str, cache: Path) -> list[Path]:
    try:
        return list((_repo_dir(repo, cache) / "blobs").iterdir())
    except OSError:
        return []


def _incomplete(repo: str, cache: Path) -> set[Path]:
    return {p for p in _blobs(repo, cache) if p.name.endswith(".incomplete")}


def _blob_bytes(repo: str, cache: Path, skip: set[Path] = frozenset()) -> int:
    """Сколько байт уже лежит в кэше репозитория, включая недокачанные файлы — для прогресса."""
    total = 0
    for p in _blobs(repo, cache):
        if p in skip:
            continue
        try:
            total += p.stat().st_size          # stat идёт по ссылке: часть файлов лежит в общем hub/blobs
        except OSError:
            pass
    return total


def _drop_stale(repo: str, cache: Path, older_s: float = STALE_INCOMPLETE_S) -> set[Path]:
    """Убирает брошенные недокачанные файлы и возвращает те, что остались (возможно, их качает другой процесс).

    huggingface_hub 2.x качает каждый файл во временный `<хеш>.<случайное>.incomplete` и докачивать его
    после перезапуска не умеет: если процесс убили, файл остаётся мусором на сотни мегабайт.
    """
    left = set()
    for p in _incomplete(repo, cache):
        try:
            if time.time() - p.stat().st_mtime > older_s:
                p.unlink()
                continue
        except OSError:
            continue
        left.add(p)
    return left


def local_snapshot(repo: str, cache: Path | None = None) -> Path | None:
    """Папка скачанной модели в кэше (по имени репозитория) или None, если она не скачана целиком."""
    cache = cache or hub_cache_dir()
    for spec in MODELS:
        for r in spec.repos:
            if r.repo == repo:
                return _complete_snapshot(r, cache)
    return None


def is_downloaded(spec: ModelSpec, cache: Path | None = None) -> bool:
    cache = cache or hub_cache_dir()
    return all(_complete_snapshot(r, cache) is not None for r in spec.repos)


# -- отметка «проверена» ------------------------------------------------------------------------

def load_checks(state_path: Path) -> dict:
    data = read_json(Path(state_path), None) or {}
    return data.get("models", {}) if data.get("version") == STATE_VERSION else {}


def save_check(state_path: Path, model_id: str, record: dict) -> None:
    """Записывает итог проверочного прогона модели (`meetscribe compare`)."""
    get_spec(model_id)
    checks = load_checks(state_path)
    checks[model_id] = {**record, "checked_at": now_iso()}
    write_json_atomic(Path(state_path), {"version": STATE_VERSION, "models": checks})


# -- состояние ---------------------------------------------------------------------------------

def model_status(spec: ModelSpec, selected: str, checks: dict, cache: Path | None = None) -> dict:
    cache = cache or hub_cache_dir()
    snaps = [(r, _complete_snapshot(r, cache)) for r in spec.repos]
    downloaded = all(s is not None for _, s in snaps)
    check = checks.get(spec.id) or None
    return {
        "id": spec.id,
        "title": spec.title,
        "repo": spec.repo,
        "note": spec.note,
        "uses_glossary": spec.uses_glossary,
        "selected": spec.id == selected,
        # без пакета Python модель не запустится, даже если веса скачаны
        "installed": importlib.util.find_spec(spec.package) is not None,
        "install_hint": f"uv sync --extra {spec.extra}",
        "downloaded": downloaded,
        "size_bytes": sum(_snapshot_bytes(r, s) for r, s in snaps if s is not None) if downloaded else None,
        "expected_bytes": spec.size_mb * 1_000_000,
        # «проверена» — только если модель прошла прогон на настоящей записи; иначе None
        "verified": check if (check and check.get("ok")) else None,
        "last_check": check,
    }


def list_models(selected: str, state_path: Path, cache: Path | None = None) -> list[dict]:
    checks = load_checks(state_path)
    return [model_status(m, selected, checks, cache) for m in MODELS]


# -- скачивание --------------------------------------------------------------------------------

def _remote_bytes(repo: Repo) -> int:
    from huggingface_hub import HfApi  # type: ignore

    info = HfApi().model_info(repo.repo, files_metadata=True)
    total = 0
    for s in info.siblings or []:
        if repo.patterns is None or any(fnmatch.fnmatch(s.rfilename, p) for p in repo.patterns):
            total += s.size or 0
    return total


def download(spec: ModelSpec, on_progress: Callable[[int, int], None] = lambda done, total: None,
             poll_s: float = 0.5, cache: Path | None = None,
             fetch: Callable[[Repo], None] | None = None, remote_bytes: Callable[[Repo], int] | None = None) -> int:
    """Скачивает веса модели в кэш Hugging Face. Возвращает размер на диске.

    Прогресс считаем по росту файлов в кэше, а не по внутренним счётчикам библиотеки: так он не зависит
    от её версии и продолжает с места обрыва, если скачивание прервали.
    """
    cache = cache or hub_cache_dir()
    if fetch is None:
        def fetch(repo: Repo) -> None:
            import huggingface_hub.constants as hub_constants  # type: ignore
            from huggingface_hub import snapshot_download  # type: ignore

            # Обычный HTTP вместо xet: файл растёт равномерно (по нему считаем прогресс), а на медленной
            # сети xet-загрузка на этом Mac вставала на минуты без единого записанного байта.
            hub_constants.HF_HUB_DISABLE_XET = True
            snapshot_download(repo.repo, allow_patterns=list(repo.patterns) if repo.patterns else None,
                              cache_dir=str(cache))
    remote_bytes = remote_bytes or _remote_bytes

    todo = [r for r in spec.repos if _complete_snapshot(r, cache) is None]
    have = sum(_snapshot_bytes(r, s) for r in spec.repos if (s := _complete_snapshot(r, cache)) is not None)
    try:
        total = have + sum(remote_bytes(r) for r in todo)
    except Exception as e:  # noqa: BLE001
        raise ModelError(f"не удалось узнать размер {spec.title} на Hugging Face: {type(e).__name__}: {e}") from e
    foreign = {r.repo: _drop_stale(r.repo, cache) for r in todo}      # чужие недокачанные файлы в счёт не идут

    error: list[BaseException] = []

    def work() -> None:
        try:
            for r in todo:
                fetch(r)
        except BaseException as e:  # noqa: BLE001
            error.append(e)

    def done_bytes() -> int:
        return min(total, have + sum(_blob_bytes(r.repo, cache, foreign[r.repo]) for r in todo))

    def cleanup() -> None:
        """Скачивание прервали: убираем свои недокачанные файлы — докачать их всё равно нельзя."""
        for r in todo:
            for p in _incomplete(r.repo, cache) - foreign[r.repo]:
                try:
                    p.unlink()
                except OSError:
                    pass

    on_progress(done_bytes(), total)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    try:
        while t.is_alive():
            t.join(poll_s)
            on_progress(done_bytes(), total)
    except BaseException:
        cleanup()
        raise
    if error:
        raise ModelError(f"скачивание {spec.title} не удалось: {type(error[0]).__name__}: {error[0]}") from error[0]
    missing = [r.repo for r in spec.repos if _complete_snapshot(r, cache) is None]
    if missing:
        raise ModelError(f"после скачивания в кэше нет нужных файлов: {', '.join(missing)}")
    return sum(_snapshot_bytes(r, _complete_snapshot(r, cache)) for r in spec.repos)

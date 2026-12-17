"""Модели распознавания: какие есть, скачаны ли, сколько весят, скачивание с прогрессом, отметка «проверена».

Чтение состояния (list_models) — только стандартная библиотека: оно смотрит в кэш моделей на диске и в
сеть не ходит. Сеть нужна только download(): скачиваются веса модели, наружу ничего не отправляется.
"""
from __future__ import annotations

import fnmatch
import importlib.util
import os
import shutil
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
    selectable: bool = True  # False — только для сравнения моделей (bench, compare): в настройках не выбирается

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
        note="MLX. Многоязычная. Только для сравнения моделей (bench, compare): встречи ею не обрабатываются — "
             "медленнее остальных и занимает до 10 ГБ памяти.",
        selectable=False,
    ),
    ModelSpec(
        id="parakeet", title="Parakeet TDT v3",
        repos=(Repo("mlx-community/parakeet-tdt-0.6b-v3", ("config.json", "model.safetensors")),),
        size_mb=2509, package="parakeet_mlx", extra="parakeet", uses_glossary=False,
        note="MLX. 25 европейских языков; подсказок не берёт — термины правятся после распознавания.",
    ),
    ModelSpec(
        id="gigaam", title="GigaAM v3 (e2e, с пунктуацией)",
        repos=(Repo("istupakov/gigaam-v3-onnx", GIGAAM_FILES, GIGAAM_FILES + ("v3_e2e_rnnt.yaml",)),
               Repo("istupakov/silero-vad-onnx", ("silero_vad.onnx",), ("silero_vad.onnx", "config.json"))),
        size_mb=895, package="onnx_asr", extra="gigaam", uses_glossary=False,
        note="ONNX на процессоре. Только русский; подсказок не берёт — термины правятся после распознавания.",
    ),
)


# Языковая модель для итогов встречи (minutes_local.py) — не модель распознавания: в [asr] backend её не выбрать,
# в списке моделей распознавания её нет. Скачивается той же командой `meetscribe models download summary_local`.
SUMMARY_MODEL = ModelSpec(
    id="summary_local", title="Qwen3.5 9B",
    repos=(Repo("mlx-community/Qwen3.5-9B-4bit",
                ("config.json", "tokenizer.json", "tokenizer_config.json", "chat_template.jinja",
                 "model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors")),),
    size_mb=5977, package="mlx_lm", extra="summary", uses_glossary=False,
    note="MLX. Работает на этом Mac: текст встречи никуда не уходит.",
)
ALL_MODELS: tuple[ModelSpec, ...] = MODELS + (SUMMARY_MODEL,)


class ModelError(Exception):
    pass


def get_spec(model_id: str) -> ModelSpec:
    for spec in ALL_MODELS:
        if spec.id == model_id:
            return spec
    raise ModelError(f"неизвестная модель {model_id!r}. Есть: {', '.join(m.id for m in ALL_MODELS)}")


def model_ids() -> list[str]:
    return [m.id for m in MODELS]


# -- кэш моделей на диске ----------------------------------------------------------------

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

    Библиотека скачивания (2.x) качает каждый файл во временный `<хеш>.<случайное>.incomplete` и докачивать его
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
    for spec in ALL_MODELS:
        for r in spec.repos:
            if r.repo == repo:
                return _complete_snapshot(r, cache)
    return None


def is_downloaded(spec: ModelSpec, cache: Path | None = None) -> bool:
    cache = cache or hub_cache_dir()
    return all(_complete_snapshot(r, cache) is not None for r in spec.repos)


# -- удаление скачанной модели --------------------------------------------------------------------

def _shared_blobs(repo_dir: Path, cache: Path) -> set[Path]:
    """Файлы в общей папке <кэш>/blobs, на которые ссылается этот репозиторий (так кладёт часть файлов библиотека)."""
    shared = (cache / "blobs").resolve()
    out: set[Path] = set()
    try:
        entries = list((repo_dir / "blobs").iterdir())
    except OSError:
        return out
    for p in entries:
        if p.is_symlink():
            target = p.resolve()
            if target.is_file() and shared in target.parents:
                out.add(target)
    return out


def _tree_bytes(root: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = Path(dirpath) / f
            try:
                if not p.is_symlink():                  # ссылки снимка ведут в blobs — их не считаем дважды
                    total += p.stat().st_size
            except OSError:
                pass
    return total


def remove(spec: ModelSpec, cache: Path | None = None) -> int:
    """Удаляет скачанные файлы модели из кэша на диске; возвращает, сколько байт освободилось.

    Трогает только папки репозиториев этой модели внутри кэша (и её файлы в общей папке blobs, если на них не
    ссылается другой репозиторий). Скачать модель заново можно в любой момент.
    """
    cache = cache or hub_cache_dir()
    others = {r.repo for m in ALL_MODELS if m.id != spec.id for r in m.repos}
    freed = 0
    for r in spec.repos:
        d = _repo_dir(r.repo, cache)
        if r.repo in others or d.is_symlink() or not d.is_dir():
            continue
        shared = _shared_blobs(d, cache)
        size = _tree_bytes(d)
        try:
            shutil.rmtree(d)
        except OSError as e:
            raise ModelError(f"не удалось удалить {spec.title}: {e.strerror or e}") from e
        freed += size
        shutil.rmtree(cache / ".locks" / d.name, ignore_errors=True)       # пустые файлы блокировок скачивания
        if shared:
            still_used: set[Path] = set()
            for other in cache.glob("models--*"):
                still_used |= _shared_blobs(other, cache)
            for target in shared - still_used:
                try:
                    size = target.stat().st_size
                    target.unlink()
                    freed += size
                except OSError:
                    pass
    return freed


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
        "selectable": spec.selectable,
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


# Что уходит наружу при каждом способе и что для него нужно — подписи в настройках приложения.
SERVICE_NOTES = {
    "openai": "Текст стенограммы отправляется на серверы OpenAI; звук и голоса остаются на этом Mac. Нужны интернет "
              "и ключ API с оплатой по счёту (подписка ChatGPT его не заменяет).",
    "deepseek": "Текст стенограммы отправляется на серверы DeepSeek (по её правилам данные обрабатываются и хранятся "
                "в Китае); звук и голоса остаются на этом Mac. Нужны интернет и ключ API с пополненным счётом.",
}


def summary_status(enabled: bool, backend: str, program: dict, services: dict | None = None,
                   cache: Path | None = None) -> dict:
    """Кто пишет итоги встречи и готов ли каждый способ — для раздела «Итоги встречи» в настройках.

    program  — что известно о внешней программе: {"found", "path", "binary", "model"};
    services — о внешних службах (minutes.services_status): по имени способа {"title", "model", "base_url",
               "has_key", "key_source", "key_env", "problem"}. Самих ключей здесь нет.
    У каждого способа: kind (program | api | local) и connection — что можно настроить в окне.
    """
    from .config import SummaryCfg

    defaults = SummaryCfg()
    local = model_status(SUMMARY_MODEL, SUMMARY_MODEL.id if backend == "local" else "", {}, cache)
    out = [
        {"id": "claude", "kind": "program", "title": "Claude", "selected": backend == "claude",
         "ready": bool(program.get("found")),
         "note": "Текст стенограммы отправляется на серверы Claude; звук и голоса остаются на этом Mac. "
                 "Нужны интернет и вход в программу claude.",
         "detail": (f"программа найдена: {program.get('path')}" if program.get("found") else
                    f"программа «{program.get('binary')}» не найдена — установите её и войдите в неё в Терминале"),
         "model": None,
         "connection": {"model": program.get("model", defaults.claude_model), "model_default": defaults.claude_model,
                        "model_hint": "sonnet, opus, haiku; пусто — модель, выбранная в самой программе"}},
    ]
    for name, info in (services or {}).items():
        if info["problem"]:
            detail = info["problem"]
        elif not info["model"]:
            detail = "не задана модель"
        elif info["key_source"] == "keychain":
            detail = "ключ API сохранён в связке ключей macOS"
        elif info["key_source"] == "env":
            detail = f"ключ API взят из переменной окружения {info['key_env']}"
        else:
            detail = "нет ключа API — откройте «Подключение» и введите его"
        out.append({
            "id": name, "kind": "api", "title": info["title"], "selected": backend == name,
            "ready": bool(info["has_key"] and info["model"] and not info["problem"]),
            "note": SERVICE_NOTES.get(name, "Текст стенограммы отправляется на серверы службы."),
            "detail": detail, "model": None,
            "connection": {"model": info["model"], "model_default": getattr(defaults, f"{name}_model"),
                           "model_hint": "имя модели, как оно пишется в запросах к службе",
                           "base_url": info["base_url"], "base_url_default": getattr(defaults, f"{name}_base_url"),
                           "has_key": bool(info["has_key"]), "key_source": info["key_source"]}})
    out.append({"id": "local", "kind": "local", "title": f"Модель на этом Mac — {SUMMARY_MODEL.title}",
                "selected": backend == "local", "ready": local["downloaded"] and local["installed"],
                "note": SUMMARY_MODEL.note, "detail": "", "model": local, "connection": None})
    return {"enabled": enabled, "backend": backend, "backends": out}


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
    """Скачивает веса модели в кэш моделей на диске. Возвращает размер на диске.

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
        raise ModelError(f"не удалось узнать размер {spec.title} в каталоге моделей: {type(e).__name__}: {e}") from e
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

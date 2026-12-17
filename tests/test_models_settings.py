"""Настройки приложения: модель распознавания, термины, люди. Модели и сеть здесь не нужны."""
import json
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from meetscribe import compare, modelstore
from meetscribe.asr import get_backend
from meetscribe.asr.gigaam import words_from_tokens
from meetscribe.asr.parakeet import words_from_sentences
from meetscribe.cli import main
from meetscribe.config import load_config
from meetscribe.config_edit import (ASR_BACKENDS, BENCH_ONLY, GLOSSARY_MAX_TERMS, ConfigEditError, parse_value, set_in_file, set_value,
                                    snapshot, validate)
from meetscribe.modelstore import ModelError, Repo, get_spec, list_models
from meetscribe.util import read_json
from meetscribe.voices import NameConflict, VoiceDB

from test_pipeline_e2e import FakeAsr, FakeDiar, setup

ROOT = Path(__file__).resolve().parents[1]

CONFIG = '''# Конфиг
[asr]
backend = "whisper_mlx"   # whisper_mlx | parakeet | gigaam
model = "mlx-community/whisper-large-v3-turbo"
# Термины, которые модель должна писать правильно:
glossary = ["Mango", "Melon", "walnut", "UFO", "DIY", "sunrise", "Нью-Йорк",
            "8Wave", "Pelican"]   # список правит приложение
hallucination_patterns = ["Субтитры", "Продолжение следует"]

[speakers]
self_name = "Матвей"
'''


# ---- config_edit: модель и термины ------------------------------------------------------------

def test_backend_is_checked_against_known_models(tmp_path):
    assert list(ASR_BACKENDS) == modelstore.model_ids()         # список в config_edit и реестр моделей не расходятся
    assert list(BENCH_ONLY) == [m.id for m in modelstore.MODELS if not m.selectable]
    p = tmp_path / "config.toml"
    p.write_text(CONFIG, encoding="utf-8")
    set_value(p, "asr.backend", "gigaam")
    text = p.read_text(encoding="utf-8")
    assert 'backend = "gigaam"   # whisper_mlx | parakeet | gigaam' in text
    assert load_config(p).asr.backend == "gigaam"
    for bad in ("whisper", "GigaAM", "", "gigaam; rm -rf", 5, "whisper_mlx"):     # Whisper — только для сравнения
        with pytest.raises(ConfigEditError):
            set_value(p, "asr.backend", bad)
    assert load_config(p).asr.backend == "gigaam"               # после отказов файл не изменился
    with pytest.raises(ConfigEditError):
        parse_value("asr.model", "что-нибудь")                  # сам репозиторий модели из настроек не меняется


def test_glossary_replaces_multiline_array_and_keeps_the_rest(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(CONFIG, encoding="utf-8")
    terms = ["Mango", "8Wave", 'Кавычка "тут"', "решётка # и ] скобка", "путь\\файл", "апельсин"]
    set_in_file(p, "asr.glossary", terms)
    text = p.read_text(encoding="utf-8")
    assert load_config(p).asr.glossary == terms
    assert "]   # список правит приложение\n" in text                       # комментарий после массива цел
    assert "# Термины, которые модель должна писать правильно:\nglossary = [" in text
    assert 'hallucination_patterns = ["Субтитры", "Продолжение следует"]' in text
    assert text.startswith("# Конфиг\n[asr]\nbackend") and text.endswith('self_name = "Матвей"\n')
    assert "Pelican" not in text                                            # старая вторая строка массива ушла

    set_in_file(p, "asr.glossary", [])                                         # пустой список — можно
    assert load_config(p).asr.glossary == [] and "glossary = []   # список правит приложение" in p.read_text("utf-8")

    long = [f"термин-{i:02d}" for i in range(40)]                            # длинный список переносится по строкам
    set_in_file(p, "asr.glossary", long)
    text = p.read_text(encoding="utf-8")
    assert load_config(p).asr.glossary == long
    assert max(len(line) for line in text.splitlines()) <= 120 and text.count("\n") > CONFIG.count("\n")
    set_in_file(p, "asr.glossary", ["Melon"])                                   # и обратно в одну строку
    assert 'glossary = ["Melon"]   # список правит приложение' in p.read_text("utf-8")
    assert load_config(p).asr.hallucination_patterns == ["Субтитры", "Продолжение следует"]


def test_glossary_is_added_when_key_or_section_is_missing(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[speakers]\nself_name = "Матвей"\n', encoding="utf-8")
    set_in_file(p, "asr.glossary", ["Melon", "UFO"])
    assert load_config(p).asr.glossary == ["Melon", "UFO"] and load_config(p).speakers.self_name == "Матвей"
    p.write_text('[asr]\nlanguage = "ru"\n[speakers]\nself_name = "Матвей"\n', encoding="utf-8")
    set_in_file(p, "asr.glossary", ["Melon"])
    assert p.read_text("utf-8").startswith('[asr]\nglossary = ["Melon"]\nlanguage = "ru"\n')


def test_glossary_values_are_validated():
    assert validate("asr.glossary", ["  Melon ", "melon", "", "UFO\n", "8Wave"]) == ["Melon", "UFO", "8Wave"]
    for bad in ("Melon", [1, 2], ["ok", None], ["x" * 41], [f"t{i}" for i in range(GLOSSARY_MAX_TERMS + 1)],
                ["a\x07b"], ["слово-" + "я" * 30 + str(i) for i in range(20)]):
        with pytest.raises(ConfigEditError):
            validate("asr.glossary", bad)
    assert parse_value("asr.glossary", '["Melon", "Нью-Йорк"]') == ["Melon", "Нью-Йорк"]
    for bad in ("Melon, UFO", '{"a": 1}', '["a", 2]'):
        with pytest.raises(ConfigEditError):
            parse_value("asr.glossary", bad)


def test_glossary_edit_on_real_config_changes_only_glossary(tmp_path):
    p = tmp_path / "config.toml"
    shutil.copy(ROOT / "config.toml", p)
    before = p.read_text(encoding="utf-8")
    old = load_config(p)
    set_value(p, "asr.glossary", old.asr.glossary + ["Новый термин"])
    set_value(p, "asr.backend", old.asr.backend)
    after = p.read_text(encoding="utf-8")
    new = load_config(p)
    assert new.asr.glossary == old.asr.glossary + ["Новый термин"]
    assert new.asr.hallucination_patterns == old.asr.hallucination_patterns and new.apps == old.apps
    changed = [line for line in before.splitlines() if line not in after.splitlines()]
    assert changed == []                                        # термины ушли в личный файл, общий не тронут
    assert [l for l in before.splitlines() if l.lstrip().startswith("#")] == \
           [l for l in after.splitlines() if l.lstrip().startswith("#")]


def test_cli_config_set_glossary_and_backend(tmp_path, capsys):
    p = tmp_path / "config.toml"
    p.write_text(CONFIG, encoding="utf-8")
    c = ["--config", str(p)]
    assert main(c + ["config", "set", "asr.glossary", '["Melon", "апельсин"]']) == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["values"]["asr.glossary"] == ["Melon", "апельсин"] and "asr.glossary" in snap["editable"]
    assert snap["limits"]["glossary_max_terms"] == GLOSSARY_MAX_TERMS
    assert main(c + ["config", "set", "asr.backend", "parakeet"]) == 0
    assert json.loads(capsys.readouterr().out)["values"]["asr.backend"] == "parakeet"
    assert main(c + ["config", "set", "asr.backend", "siri"]) == 1
    assert main(c + ["config", "set", "asr.glossary", "не список"]) == 1
    assert load_config(p).asr.backend == "parakeet" and load_config(p).asr.glossary == ["Melon", "апельсин"]


# ---- люди: база голосов ------------------------------------------------------------------------

def _db(tmp_path):
    db = VoiceDB(tmp_path / "voices.json")
    db.add_sample("Иван", [1.0, 0.0, 0.0], "2026-12-01_1000:SPEAKER_00", 60)
    db.add_sample("Иван", [0.9, 0.1, 0.0], "2026-12-02_1000:SPEAKER_01", 30)
    db.add_sample("Мария", [0.0, 1.0, 0.0], "2026-12-01_1000:SPEAKER_01", 45)
    db.save()
    return db


def test_voices_rename_merge_and_summary(tmp_path):
    db = _db(tmp_path)
    assert [(p["name"], p["samples"], p["speech_s"]) for p in db.summary()] == [("Иван", 2, 90.0), ("Мария", 1, 45.0)]
    assert db.summary()[0]["sources"] == ["2026-12-01_1000", "2026-12-02_1000"]
    assert "embedding" not in json.dumps(db.summary()) and "centroid" not in json.dumps(db.summary())

    centroid = list(db.people["Иван"]["centroid"])
    assert db.rename("Иван", " Иван Петров ") == 2
    assert db.names() == ["Иван Петров", "Мария"] and db.people["Иван Петров"]["centroid"] == centroid
    assert db.rename("Иван Петров", "иван петров") == 2          # сменить только регистр — не конфликт
    with pytest.raises(NameConflict) as e:
        db.rename("иван петров", "мария")
    assert e.value.args[0] == "Мария" and db.names() == ["Мария", "иван петров"]
    with pytest.raises(KeyError):
        db.rename("Никто", "Кто-то")
    with pytest.raises(ValueError):
        db.rename("Мария", "   ")

    assert db.rename("иван петров", "мария", merge=True) == 3    # объединение: образцы складываются
    assert db.names() == ["Мария"] and len(db.people["Мария"]["samples"]) == 3
    assert db.people["Мария"]["centroid"] != [0.0, 1.0, 0.0]     # центр пересчитан
    assert db.scores([1.0, 0.0, 0.0])["Мария"] > 0.5             # голос «Ивана» теперь опознаётся как Мария
    db.save()
    data = read_json(tmp_path / "voices.json")
    assert data["version"] == 1 and set(data) == {"version", "people", "updated_at"}      # формат файла прежний
    assert set(data["people"]["Мария"]) == {"centroid", "samples"}


def test_voices_merge_respects_sample_limit_and_dimensions(tmp_path):
    db = _db(tmp_path)
    assert db.rename("Иван", "Мария", merge=True, max_samples=2) == 2
    assert sorted(s["speech_s"] for s in db.people["Мария"]["samples"]) == [45, 60]       # остались самые длинные
    db.add_sample("Чужой", [1.0, 0.0], "x", 10)
    with pytest.raises(ValueError):
        db.rename("Чужой", "Мария", merge=True)
    assert "Чужой" in db.people


def test_cli_voices_list_json_rename_remove(cfg, capsys):
    db = VoiceDB(cfg.voices_path)
    db.add_sample("Иван", [1.0, 0.0, 0.0], "s1:SPEAKER_00", 60)
    db.add_sample("Мария", [0.0, 1.0, 0.0], "s1:SPEAKER_01", 45)
    db.save()
    c = ["--config", str(cfg.root / "config.toml")]
    assert main(c + ["voices", "list", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [(p["name"], p["samples"]) for p in out["people"]] == [("Иван", 1), ("Мария", 1)]
    assert out["path"] == str(cfg.voices_path)
    assert main(c + ["voices", "rename", "Иван", "Иван П."]) == 0
    assert json.loads(capsys.readouterr().out) == {"name": "Иван П.", "samples": 1, "merged": False}
    assert main(c + ["voices", "rename", "Иван П.", "Мария"]) == 3                        # занято — без --merge нельзя
    assert VoiceDB.load(cfg.voices_path).names() == ["Иван П.", "Мария"]
    capsys.readouterr()
    bak = cfg.voices_path.with_name("voices.json.bak")
    assert not bak.exists()                                                               # простое переименование — без копии
    assert main(c + ["voices", "rename", "--merge", "--", "Иван П.", "Мария"]) == 0       # так команду зовёт приложение
    assert json.loads(capsys.readouterr().out) == {"name": "Мария", "samples": 2, "merged": True}
    assert sorted(read_json(bak)["people"]) == ["Иван П.", "Мария"]                       # до объединения было двое
    assert main(c + ["voices", "rename", "Нет такого", "Кто"]) == 1
    assert main(c + ["voices", "rename", "Мария"]) == 2
    assert main(c + ["voices", "rename", "--", "Мария", "-Дефис"]) == 0                   # имя с дефиса — не ключ команды
    assert main(c + ["voices", "remove", "--", "-Дефис"]) == 0 and VoiceDB.load(cfg.voices_path).names() == []
    assert list(read_json(bak)["people"]) == ["-Дефис"] and len(read_json(bak)["people"]["-Дефис"]["samples"]) == 2
    assert main(c + ["voices", "remove", "Никто"]) == 1
    assert main(c + ["voices", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["people"] == []


# ---- реестр моделей -----------------------------------------------------------------------------

def _put(cache: Path, repo: str, files: dict[str, int], rev: str = "abc123") -> Path:
    """Кладёт в подставной кэш моделей снимок репозитория: blobs + ссылки из snapshots, как настоящий."""
    base = cache / ("models--" + repo.replace("/", "--"))
    (base / "blobs").mkdir(parents=True, exist_ok=True)
    snap = base / "snapshots" / rev
    snap.mkdir(parents=True, exist_ok=True)
    for i, (name, size) in enumerate(files.items()):
        blob = base / "blobs" / f"blob{i}-{name}"
        blob.write_bytes(b"x" * size)
        (snap / name).unlink(missing_ok=True)
        (snap / name).symlink_to(blob)
    return snap


def test_model_status_reads_cache_without_network(tmp_path):
    cache, state = tmp_path / "hub", tmp_path / "models_checked.json"
    models = {m["id"]: m for m in list_models("whisper_mlx", state, cache)}
    assert list(models) == ["whisper_mlx", "parakeet", "gigaam"]
    assert all(not m["downloaded"] and m["size_bytes"] is None and m["verified"] is None for m in models.values())
    assert models["whisper_mlx"]["selected"] and not models["gigaam"]["selected"]
    assert models["parakeet"]["expected_bytes"] > 2_000_000_000 and models["gigaam"]["uses_glossary"] is False
    assert models["whisper_mlx"]["uses_glossary"] is True and "uv sync --extra gigaam" in models["gigaam"]["install_hint"]

    _put(cache, "mlx-community/whisper-large-v3-turbo", {"config.json": 10, "weights.safetensors": 5000})
    spec = get_spec("gigaam")
    _put(cache, spec.repos[0].repo, {f: 100 for f in spec.repos[0].files if "encoder" not in f})     # недокачана
    models = {m["id"]: m for m in list_models("gigaam", state, cache)}
    assert models["whisper_mlx"]["downloaded"] and models["whisper_mlx"]["size_bytes"] == 5010
    assert not models["gigaam"]["downloaded"] and models["gigaam"]["selected"]
    _put(cache, spec.repos[0].repo, {f: 100 for f in spec.repos[0].files})
    assert not modelstore.is_downloaded(spec, cache)                                              # нет VAD
    _put(cache, spec.repos[1].repo, {"silero_vad.onnx": 7})
    assert modelstore.is_downloaded(spec, cache)
    assert {m["id"]: m for m in list_models("gigaam", state, cache)}["gigaam"]["size_bytes"] == 507
    assert modelstore.local_snapshot(spec.repos[0].repo, cache).name == "abc123"
    assert modelstore.local_snapshot("mlx-community/parakeet-tdt-0.6b-v3", cache) is None
    with pytest.raises(ModelError):
        get_spec("siri")


def test_broken_link_in_snapshot_is_not_downloaded(tmp_path):
    cache = tmp_path / "hub"
    snap = _put(cache, "mlx-community/parakeet-tdt-0.6b-v3", {"config.json": 10, "model.safetensors": 20})
    assert modelstore.is_downloaded(get_spec("parakeet"), cache)
    (snap / "model.safetensors").resolve().unlink()                # веса удалили, ссылка осталась
    assert not modelstore.is_downloaded(get_spec("parakeet"), cache)


def test_verified_only_after_passed_run(tmp_path):
    cache, state = tmp_path / "hub", tmp_path / "models_checked.json"
    modelstore.save_check(state, "gigaam", {"ok": True, "session": "test-1", "words_total": 500})
    modelstore.save_check(state, "parakeet", {"ok": False, "error": "RuntimeError: не взлетело"})
    models = {m["id"]: m for m in list_models("whisper_mlx", state, cache)}
    assert models["gigaam"]["verified"]["session"] == "test-1" and models["gigaam"]["verified"]["checked_at"]
    assert models["parakeet"]["verified"] is None and models["parakeet"]["last_check"]["error"].startswith("RuntimeError")
    assert models["whisper_mlx"]["verified"] is None and models["whisper_mlx"]["last_check"] is None
    modelstore.save_check(state, "gigaam", {"ok": False, "error": "сломалась"})       # последний прогон главный
    assert {m["id"]: m for m in list_models("x", state, cache)}["gigaam"]["verified"] is None
    with pytest.raises(ModelError):
        modelstore.save_check(state, "siri", {"ok": True})
    state.write_text('{"version": 99, "models": {"gigaam": {"ok": true}}}', encoding="utf-8")
    assert modelstore.load_checks(state) == {}                                          # чужой формат не читаем


def test_download_reports_progress_and_cleans_up(tmp_path):
    cache = tmp_path / "hub"
    spec = get_spec("parakeet")
    blobs = cache / "models--mlx-community--parakeet-tdt-0.6b-v3" / "blobs"
    blobs.mkdir(parents=True)
    stale = blobs / "old.11111111.incomplete"
    stale.write_bytes(b"x" * 999)
    import os
    import time
    os.utime(stale, (time.time() - 7200, time.time() - 7200))      # брошен два часа назад
    fresh = blobs / "other.22222222.incomplete"
    fresh.write_bytes(b"x" * 555)                                  # свежий: возможно, его качает другой процесс
    half = threading.Event()

    def fetch(repo: Repo) -> None:
        tmp = blobs / "weights.33333333.incomplete"
        tmp.write_bytes(b"x" * 400)
        half.wait(2)
        tmp.unlink()
        _put(cache, repo.repo, {"config.json": 100, "model.safetensors": 900})

    seen = []

    def progress(done: int, total: int) -> None:
        seen.append((done, total))
        if done >= 400:
            half.set()

    size = modelstore.download(spec, progress, poll_s=0.02, cache=cache, fetch=fetch, remote_bytes=lambda r: 1000)
    assert size == 1000 and modelstore.is_downloaded(spec, cache)
    assert seen[0] == (0, 1000) and (400, 1000) in seen            # чужой недокачанный файл в прогресс не попал
    assert all(a[0] <= b[0] for a, b in zip(seen, seen[1:])) and all(d <= t for d, t in seen)
    assert not stale.exists() and fresh.exists()

    calls = []
    assert modelstore.download(spec, lambda d, t: calls.append((d, t)), cache=cache,
                               fetch=lambda r: pytest.fail("уже скачано"), remote_bytes=lambda r: 1) == 1000
    assert calls == [(1000, 1000)]


CANCEL_DRIVER = """
import sys, time, types
from concurrent.futures import ThreadPoolExecutor

# Подставная библиотека скачивания: как настоящая, качает несколькими рабочими потоками, и те не слышат отмену.
hub, consts = types.ModuleType("huggingface_hub"), types.ModuleType("huggingface_hub.constants")
def snapshot_download(repo, allow_patterns=None, cache_dir=None):
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(time.sleep, [60, 60]))
hub.snapshot_download, hub.constants = snapshot_download, consts
sys.modules["huggingface_hub"], sys.modules["huggingface_hub.constants"] = hub, consts

from meetscribe import modelstore
modelstore._remote_bytes = lambda repo: 1000
from meetscribe.cli import main
sys.exit(main(["--config", sys.argv[1], "models", "download", "gigaam", "--progress-json"]))
"""


def test_cancelled_download_exits_at_once_even_if_library_threads_keep_working(cfg, tmp_path):
    """«Отмена» = SIGTERM процессу скачивания: он обязан выйти сразу, а не ждать потоки библиотеки (иначе окно
    настроек остаётся в «Скачивается…», а процесс докачивает уже удалённые файлы)."""
    import os
    import signal
    import subprocess
    import sys
    import time

    driver = tmp_path / "driver.py"
    driver.write_text(CANCEL_DRIVER, encoding="utf-8")
    env = {**os.environ, "HF_HUB_CACHE": str(tmp_path / "cache"), "PYTHONUNBUFFERED": "1"}
    p = subprocess.Popen([sys.executable, str(driver), str(cfg.root / "config.toml")], env=env, text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        first = json.loads(p.stdout.readline())
        assert first["phase"] == "download" and first["total"] == 1000 * len(get_spec("gigaam").repos)
        time.sleep(0.3)                                             # рабочие потоки уже заняты
        t0 = time.monotonic()
        p.send_signal(signal.SIGTERM)
        out, _ = p.communicate(timeout=15)
    finally:
        if p.poll() is None:
            p.kill()
    assert p.returncode == 130 and time.monotonic() - t0 < 10
    assert json.loads(out.strip().splitlines()[-1])["phase"] == "cancelled"


def test_download_failure_and_cancel(tmp_path):
    cache = tmp_path / "hub"
    spec = get_spec("parakeet")
    blobs = cache / "models--mlx-community--parakeet-tdt-0.6b-v3" / "blobs"
    blobs.mkdir(parents=True)

    def boom(repo: Repo) -> None:
        raise OSError("сеть пропала")

    with pytest.raises(ModelError, match="сеть пропала"):
        modelstore.download(spec, cache=cache, fetch=boom, remote_bytes=lambda r: 10)
    with pytest.raises(ModelError, match="размер"):
        modelstore.download(spec, cache=cache, fetch=boom, remote_bytes=lambda r: 1 / 0)
    with pytest.raises(ModelError, match="нет нужных файлов"):
        modelstore.download(spec, cache=cache, fetch=lambda r: None, remote_bytes=lambda r: 10)

    stop = threading.Event()

    def slow(repo: Repo) -> None:
        (blobs / "weights.44444444.incomplete").write_bytes(b"x" * 300)
        stop.wait(5)

    def cancel(done: int, total: int) -> None:
        if done >= 300:
            raise KeyboardInterrupt                                 # «Отмена» в приложении = SIGTERM процессу

    with pytest.raises(KeyboardInterrupt):
        modelstore.download(spec, cancel, poll_s=0.02, cache=cache, fetch=slow, remote_bytes=lambda r: 1000)
    stop.set()
    assert list(blobs.iterdir()) == []                              # недокачанное убрано


def test_cli_models_list_json(cfg, capsys, monkeypatch, tmp_path):
    cache = tmp_path / "hub"
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    _put(cache, "mlx-community/whisper-large-v3-turbo", {"config.json": 10, "weights.safetensors": 90})
    modelstore.save_check(cfg.models_state_path, "whisper_mlx", {"ok": True, "session": "s"})
    c = ["--config", str(cfg.root / "config.toml")]
    assert main(c + ["models", "list", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["selected"] == "gigaam" and [m["id"] for m in out["models"]] == ["parakeet", "gigaam"]   # Whisper — для сравнения
    conf = cfg.root / "config.toml"
    conf.write_text(conf.read_text(encoding="utf-8") + '[asr]\nbackend = "whisper_mlx"\n', encoding="utf-8")
    assert main(c + ["models", "list", "--json"]) == 0              # выбран руками в файле — виден, чтобы было понятно
    out = json.loads(capsys.readouterr().out)
    assert out["selected"] == "whisper_mlx" and [m["id"] for m in out["models"]] == ["whisper_mlx", "parakeet", "gigaam"]
    assert out["models"][0]["selectable"] is False and out["models"][2]["selectable"] is True
    w = out["models"][0]
    assert w["downloaded"] and w["size_bytes"] == 100 and w["verified"]["session"] == "s" and w["selected"]
    assert not out["models"][1]["downloaded"] and out["models"][1]["verified"] is None
    assert main(c + ["models", "list"]) == 0 and "проверена" in capsys.readouterr().out
    assert main(c + ["models", "download"]) == 2
    assert cfg.models_state_path == cfg.root / "models_checked.json"


# ---- слова из токенов ------------------------------------------------------------------------------

def test_gigaam_words_from_tokens():
    tokens = [" При", "вет", ",", " кол", "ле", "ги", ".", " ", "5", "%", " —", " это", " «", "Соз", "вон", "».", " ...", "<unk>"]
    times = [0.0, 0.12, 0.2, 0.52, 0.6, 0.72, 0.8, 1.6, 1.6, 1.68, 2.0, 2.4, 3.0, 3.0, 3.08, 3.2, 3.6, 3.7]
    words = words_from_tokens(tokens, times, [-0.1] * len(tokens), offset=10.0, end=14.0)
    assert [w.text for w in words] == ["Привет,", "коллеги.", "5%", "—", "это", "«Созвон»....", ]
    assert (words[0].start, words[0].end) == (10.0, 10.36)        # до следующего слова далеко: хвост 0,24 с от «вет»
    assert (words[1].start, words[1].end) == (10.52, 10.96)       # точка «выпала» позже — конец слова по «ги»
    assert words[2].start == 11.6 and words[3].start == 12.0 and words[4].end == 12.64
    assert all(w.end > w.start for w in words) and all(a.end <= b.start for a, b in zip(words, words[1:]))
    assert words[0].prob == pytest.approx(0.905, abs=0.001)
    assert words_from_tokens([], []) == [] and words_from_tokens([" да"], [1.0])[0].prob is None
    two = words_from_tokens([" а", " б"], [5.0, 5.0], end=5.01)   # два слова в одном кадре — длина не нулевая
    assert [w.text for w in two] == ["а", "б"] and all(w.end > w.start for w in two)
    assert words_from_tokens([" да"], [0.3], offset=3.0, end=3.5)[0].end == 3.5          # не дальше конца куска


@dataclass
class Tok:
    text: str
    start: float
    end: float
    confidence: float = 0.9


@dataclass
class Sent:
    tokens: list = field(default_factory=list)


def test_parakeet_words_from_sentences():
    sents = [Sent([Tok(" При", 0.0, 0.1), Tok("вет", 0.1, 0.3, 0.7), Tok(",", 0.3, 0.32), Tok(" кол", 0.5, 0.6)]),
             Sent([Tok("леги", 0.6, 0.9), Tok(".", 0.9, 0.95), Tok(" Да", 2.0, 2.2)])]
    words = words_from_sentences(sents)
    assert [(w.text, w.start, w.end) for w in words] == [("Привет,", 0.0, 0.32), ("коллеги.", 0.5, 0.95), ("Да", 2.0, 2.2)]
    assert words[0].prob == pytest.approx(0.833, abs=0.001)
    assert words_from_sentences([]) == []


def test_all_backends_are_wired():
    cfg = load_config(ROOT / "config.toml")
    from dataclasses import replace
    for name in ASR_BACKENDS:                                     # сами модели тут не грузятся
        b = get_backend(replace(cfg.asr, backend=name))
        assert b.name == name
    assert get_backend(replace(cfg.asr, backend="parakeet")).model_id == "mlx-community/parakeet-tdt-0.6b-v3"
    with pytest.raises(ValueError):
        get_backend(replace(cfg.asr, backend="siri"))


# ---- сравнение моделей -------------------------------------------------------------------------------

class CountingDiar(FakeDiar):
    calls = 0

    def diarize(self, wav):
        CountingDiar.calls += 1
        return super().diarize(wav)


class MuteAsr(FakeAsr):
    def transcribe(self, wav, glossary, language):
        return [] if "system" in wav.name else super().transcribe(wav, glossary, language)


def test_compare_writes_texts_next_to_session_and_marks_models(cfg):
    from meetscribe.pipeline import Pipeline
    sd = setup(cfg)
    Pipeline(cfg, asr=FakeAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    main_files = {p.name: p.read_bytes() for p in sd.iterdir() if p.is_file()}
    CountingDiar.calls = 0

    def backend_for(acfg):
        if acfg.backend == "parakeet":
            raise RuntimeError("не взлетело")
        return MuteAsr() if acfg.backend == "gigaam" else FakeAsr()

    res = compare.run(cfg, sd, log=lambda s: None, backend_for=backend_for, diarizer=CountingDiar(),
                      require_downloaded=False)
    out = sd / "compare"
    assert res["dir"] == str(out) and list(res["models"]) == ["whisper_mlx", "parakeet", "gigaam"]
    w = res["models"]["whisper_mlx"]
    assert w["ok"] and w["words"] == {"mic": 3, "system": 5} and w["words_total"] == 8 and w["utterances"] == 4
    assert "Здравствуйте. Начнём" in (out / "whisper_mlx.txt").read_text(encoding="utf-8")
    assert read_json(out / "whisper_mlx.json")["asr"]["backend"] == "fake"
    assert not res["models"]["parakeet"]["ok"] and "не взлетело" in res["models"]["parakeet"]["error"]
    assert not (out / "parakeet.txt").exists()
    g = res["models"]["gigaam"]
    assert not g["ok"] and "system" in g["error"] and (out / "gigaam.txt").exists()       # текст есть, отметки нет
    assert CountingDiar.calls == 1                                                          # диаризация одна на всех
    assert read_json(out / "summary.json")["models"].keys() == res["models"].keys()
    assert not (out / "_work").exists()
    # основные файлы сессии не тронуты, новых рядом с ними нет
    assert {p.name: p.read_bytes() for p in sd.iterdir() if p.is_file()} == main_files

    checks = {m["id"]: m for m in list_models("whisper_mlx", cfg.models_state_path, cfg.root / "nohub")}
    assert checks["whisper_mlx"]["verified"]["session"] == sd.name and checks["whisper_mlx"]["verified"]["words_total"] == 8
    assert checks["parakeet"]["verified"] is None and checks["gigaam"]["verified"] is None

    # повторный прогон одной модели дополняет сводку, а не затирает её
    res = compare.run(cfg, sd, ["parakeet"], log=lambda s: None, backend_for=lambda a: FakeAsr(),
                      diarizer=CountingDiar(), require_downloaded=False)
    assert res["models"]["parakeet"]["ok"] and res["models"]["whisper_mlx"]["ok"]
    assert list_models("x", cfg.models_state_path, cfg.root / "nohub")[1]["verified"] is not None


def test_compare_requires_downloaded_model_and_known_id(cfg, monkeypatch, tmp_path):
    sd = setup(cfg)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    res = compare.run(cfg, sd, ["gigaam"], log=lambda s: None, backend_for=lambda a: FakeAsr(), diarizer=FakeDiar())
    assert not res["models"]["gigaam"]["ok"] and "не скачана" in res["models"]["gigaam"]["error"]
    assert list_models("x", cfg.models_state_path, tmp_path / "hub")[2]["verified"] is None
    with pytest.raises(ModelError):
        compare.run(cfg, sd, ["siri"], log=lambda s: None)


def test_compare_on_unusable_recording_does_not_touch_marks(cfg):
    """Запись без дорожек или с тишиной — не провал модели: прежняя отметка «проверена» остаётся."""
    from conftest import make_wav
    modelstore.save_check(cfg.models_state_path, "gigaam", {"ok": True, "session": "раньше"})
    empty = cfg.recordings_dir / "2026-12-05_0900"
    empty.mkdir(parents=True)
    with pytest.raises(ModelError, match="нет mic.wav"):
        compare.run(cfg, empty, ["gigaam"], log=lambda s: None, backend_for=lambda a: FakeAsr(), require_downloaded=False)
    assert not (empty / "compare").exists()
    silent = cfg.recordings_dir / "2026-12-05_1000"
    silent.mkdir()
    make_wav(silent / "mic.wav", 3, silent=True)
    res = compare.run(cfg, silent, ["gigaam"], log=lambda s: None, backend_for=lambda a: FakeAsr(),
                      diarizer=FakeDiar(), require_downloaded=False)
    assert not res["models"]["gigaam"]["ok"] and res["models"]["gigaam"]["inconclusive"]
    assert list_models("x", cfg.models_state_path, cfg.root / "nohub")[2]["verified"]["session"] == "раньше"


# ---- имена из приложения: macOS раскладывает «й» и «ё» в аргументах процесса (NFD) ----------------------

def _nfd(text: str) -> str:
    import unicodedata
    out = unicodedata.normalize("NFD", text)
    assert out != text, "в образце должны быть й или ё"
    return out


def test_names_from_the_app_are_stored_in_one_unicode_form(cfg, capsys):
    from meetscribe.naming import name_speaker
    from meetscribe.pipeline import Pipeline
    sd = setup(cfg)
    Pipeline(cfg, asr=FakeAsr(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    c = ["--config", str(cfg.root / "config.toml")]

    # «Кто это?»: имя приходит разложенным, в стенограмму и в базу попадает обычным
    assert main(c + ["name", str(sd), "Спикер 1", _nfd("Гордей Королёв")]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "Гордей Королёв"
    assert "Гордей Королёв: Здравствуйте." in (sd / f"{sd.name}.txt").read_text(encoding="utf-8")
    assert VoiceDB.load(cfg.voices_path).names() == ["Гордей Королёв"]
    # повторно назвали (разложенным именем) второго спикера — это тот же человек, а не двойник
    name_speaker(sd, "SPEAKER_01", _nfd("Гордей Королёв"), cfg.voices_path, min_speech_s=1)
    db = VoiceDB.load(cfg.voices_path)
    assert db.names() == ["Гордей Королёв"] and len(db.people["Гордей Королёв"]["samples"]) == 2

    # «Люди»: переименование и удаление по разложенному имени
    assert main(c + ["voices", "rename", "--", _nfd("Гордей Королёв"), _nfd("Матвей")]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "Матвей"
    assert VoiceDB.load(cfg.voices_path).names() == ["Матвей"]
    assert VoiceDB.load(cfg.voices_path).find(_nfd("матвей")) == "Матвей"
    assert main(c + ["voices", "remove", "--", _nfd("Матвей")]) == 0 and VoiceDB.load(cfg.voices_path).names() == []

    # настройки: своё имя и термины
    assert main(c + ["config", "set", "speakers.self_name", _nfd("Матвей")]) == 0
    assert main(c + ["config", "set", "asr.glossary", json.dumps([_nfd("Чёрный список"), "апельсин"], ensure_ascii=False)]) == 0
    new = load_config(cfg.root / "config.toml")
    assert new.speakers.self_name == "Матвей" and new.asr.glossary == ["Чёрный список", "апельсин"]
    assert validate("asr.glossary", ["Чёрный", _nfd("чёрный")]) == ["Чёрный"]          # одна и та же строка — не два термина


def test_voice_db_finds_names_saved_in_decomposed_form(tmp_path):
    db = VoiceDB(tmp_path / "voices.json")
    db.people[_nfd("Гордей")] = {"centroid": [1.0, 0.0], "samples": [{"embedding": [1.0, 0.0], "source": "s", "speech_s": 30, "added_at": ""}]}
    assert db.find("гордей") == _nfd("Гордей") and db.key("Гордей") == _nfd("Гордей")
    assert db.add_sample("Гордей", [1.0, 0.0], "s2", 20) == 2                              # не двойник
    assert db.rename("Гордей", "Гордей") == 2 and db.names() == ["Гордей"]                # и можно привести к обычной форме


# ---- конвейер сам докачивает выбранную модель -------------------------------------------------------------

def test_pipeline_downloads_selected_model_before_asr(cfg, monkeypatch):
    from dataclasses import replace
    from meetscribe.pipeline import Pipeline
    calls, steps = [], []
    state = {"downloaded": False}

    def fake_download(spec, on_progress, poll_s=0.5, **kw):
        calls.append(spec.id)
        for done in (0, 50, 50, 100):
            on_progress(done, 100)
        state["downloaded"] = True
        return 100

    monkeypatch.setattr(modelstore, "is_downloaded", lambda spec, cache=None: state["downloaded"])
    monkeypatch.setattr(modelstore, "download", fake_download)
    step = lambda message, progress: steps.append(message)

    pipe = Pipeline(replace(cfg, asr=replace(cfg.asr, backend="gigaam")), log=lambda s: None)
    pipe._ensure_model(step)
    assert calls == ["gigaam"]
    assert steps == [f"скачиваю модель GigaAM v3 (e2e, с пунктуацией): {p}%" for p in (0, 50, 100)]    # без повторов
    pipe._ensure_model(step)
    assert calls == ["gigaam"]                                       # уже скачана — второй раз не качаем

    state["downloaded"] = False
    Pipeline(cfg, asr=FakeAsr(), log=lambda s: None)._ensure_model(step)     # бэкенд подставлен — модель не нужна
    custom = replace(cfg, asr=replace(cfg.asr, backend="whisper_mlx", model="mlx-community/whisper-small"))
    Pipeline(custom, log=lambda s: None)._ensure_model(step)                 # своя модель Whisper — её качает mlx-whisper
    assert calls == ["gigaam"]
    whisper = replace(cfg, asr=replace(cfg.asr, backend="whisper_mlx"))
    Pipeline(whisper, log=lambda s: None)._ensure_model(step)                # штатная Whisper — качаем сами
    assert calls == ["gigaam", "whisper_mlx"]


def test_meeting_records_the_model_that_actually_ran(cfg):
    """У Parakeet и GigaAM модель своя: в meeting.json пишется она, а не [asr] model (там модель Whisper)."""
    from meetscribe.pipeline import Pipeline

    class Named(FakeAsr):
        name = "gigaam"
        model_id = "istupakov/gigaam-v3-onnx (v3_e2e_rnnt)"

    sd = setup(cfg)
    meeting = Pipeline(cfg, asr=Named(), diarizer=FakeDiar(), log=lambda s: None).process(sd)
    assert meeting["asr"] == {"backend": "gigaam", "model": "istupakov/gigaam-v3-onnx (v3_e2e_rnnt)"}
    assert set(meeting) == {"version", "session", "app", "started_at", "processed_at", "duration_s", "language",
                            "asr", "notes", "speakers", "utterances"} and meeting["version"] == 2       # версия 2 = версия 1 + поле app

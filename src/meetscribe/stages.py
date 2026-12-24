"""Шаги обработки встречи: сохранённые результаты, проверка памяти перед тяжёлым шагом, журнал пиков.
Только стандартная библиотека.

Тяжёлые шаги (распознавание дорожки, диаризация, запрос к языковой модели) идут по одному. Результат каждого
лежит в папке встречи, в `.stages/`, под ключом — хэшем входа (звук дорожки и настройки шага): перезапуск
обработки готовое не пересчитывает. Перед шагом `Gate` проверяет, что не идёт встреча и что свободной памяти
хватит; если нет — ждёт на месте и пишет причину в статус встречи. Сколько шаг длился и сколько памяти занял
на пике, дописывается в `.stages/log.jsonl`.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import resources
from .util import now_iso, read_json, write_json_atomic

DIR = ".stages"
LOG = "log.jsonl"
HASHES = "hashes.json"
VERSION = 1
DAEMON_STATE = ".daemon.json"        # то же имя, что в daemon.STATE_FILE
DAEMON_FRESH_S = 60.0                # состояние движка старше этого — движок не работает, встречу не ждём
EXIT_DEFERRED = 5                    # код выхода работы, которую отложили (началась встреча): заявка остаётся
DEFERRED = "отложено: "              # так начинается сообщение статуса у работы, которая ждёт

# Сколько памяти нужно шагу, ГБ: пик процесса на этом Mac (M2, 16 ГБ) с запасом — замеры в README, раздел
# «Память». Шаг начинается, когда свободно не меньше этого и ещё [queue] reserve_gb.
# Замер 16.12.2026 на встрече в 66 минут (Mac с 16 ГБ; пик — наибольший объём памяти процесса шага):
# распознавание gigaam — 1,6 и 1,9 ГБ на дорожку, диаризация — 5,7 ГБ (из них около 4 ГБ — память ускорителя),
# языковая модель для итогов — 6,9 ГБ при запросах до 8 тысяч токенов. Остальное — оценки, не замеры.
NEED_GB = {
    "asr:gigaam": 2.0,
    "asr:whisper_mlx": 3.0,
    "asr:parakeet": 4.0,
    "asr:gigaam_multilingual_v2": 4.5,      # кандидат из бенчмарка: полные веса, пик 4,1 ГБ
    "diar": 6.0,
    "llm": 7.0,
    "llm_small": 4.5,       # запасная модель для итогов ([summary] local_fallback_model): оценка по размеру весов
}


def need_gb(kind: str) -> float:
    return NEED_GB.get(kind, NEED_GB.get(kind.split(":")[0], 2.0))


def digest(*parts) -> str:
    """Ключ шага: хэш от всего, что определяет его результат."""
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class Store:
    """Результаты шагов одной встречи: `<папка встречи>/.stages/<шаг>.json`."""

    def __init__(self, session_dir: Path):
        self.session_dir = Path(session_dir)
        self.dir = self.session_dir / DIR

    def path(self, name: str) -> Path:
        return self.dir / (name.replace(":", "_").replace("/", "_") + ".json")

    def load(self, name: str, key: str):
        """Сохранённый результат шага, если он посчитан для того же входа; иначе None."""
        rec = read_json(self.path(name), None)
        if isinstance(rec, dict) and rec.get("version") == VERSION and rec.get("key") == key and "data" in rec:
            return rec["data"]
        return None

    def save(self, name: str, key: str, data, **meta) -> None:
        write_json_atomic(self.path(name), {"version": VERSION, "stage": name, "key": key, "created_at": now_iso(),
                                            **meta, "data": data}, indent=None)

    def drop(self, name: str) -> None:
        self.path(name).unlink(missing_ok=True)

    def file_hash(self, path: Path) -> str:
        """sha256 файла. Запоминается по размеру и времени изменения: дорожка в сотни мегабайт не читается
        заново при каждом перезапуске."""
        path = Path(path)
        st = path.stat()
        stamp = [st.st_size, st.st_mtime_ns]
        known = read_json(self.dir / HASHES, {}) or {}
        hit = known.get(path.name)
        if isinstance(hit, dict) and hit.get("stamp") == stamp and hit.get("sha256"):
            return hit["sha256"]
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        known[path.name] = {"stamp": stamp, "sha256": h.hexdigest()}
        write_json_atomic(self.dir / HASHES, known)
        return known[path.name]["sha256"]

    def log(self, stage: str, **record) -> dict:
        """Запись о выполненном шаге: длительность, пик памяти, сколько было свободно до и после."""
        rec = {"stage": stage, "at": now_iso(), **record}
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass
        return rec

    def records(self) -> list[dict]:
        out = []
        try:
            for line in (self.dir / LOG).read_text(encoding="utf-8").splitlines():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
        except OSError:
            pass
        return out


def describe(rec: dict) -> str:
    """Строка журнала о шаге: «распознавание mic: 330 с, пик 1,4 ГБ; свободно до 6,5 ГБ, после 6,4 ГБ»."""
    if rec.get("cached"):
        return f"{rec['stage']}: готовый результат прошлого запуска"
    parts = [f"{rec.get('seconds', 0):.0f} с"]
    if rec.get("peak_gb") is not None:
        parts.append("пик " + resources.fmt_gb(rec["peak_gb"] * resources.GB))
    text = f"{rec['stage']}: " + ", ".join(parts)
    if rec.get("free_before_gb") is not None and rec.get("free_after_gb") is not None:
        text += (f"; свободно до {resources.fmt_gb(rec['free_before_gb'] * resources.GB)}, "
                 f"после {resources.fmt_gb(rec['free_after_gb'] * resources.GB)}")
    if rec.get("waited_s"):
        text += f"; ждал {rec['waited_s']:.0f} с" + (" (памяти так и не хватило)" if rec.get("forced") else "")
    return text


# ---- идёт ли встреча -------------------------------------------------------------------------------------

def _alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def meeting_reason(recordings_dir: Path, now: float | None = None) -> str | None:
    """Причина не начинать тяжёлый шаг из-за встречи — по состоянию работающего движка; None — встречи нет.

    Движок раз в несколько секунд пишет состояние в `.daemon.json`; устаревшее или оставшееся от убитого
    движка состояние не учитывается.
    """
    st = read_json(Path(recordings_dir) / DAEMON_STATE, None)
    if not isinstance(st, dict) or not _alive(st.get("pid")):
        return None
    try:
        age = (time.time() if now is None else now) - datetime.fromisoformat(st.get("updated_at") or "").timestamp()
    except (TypeError, ValueError):
        return None
    if age > DAEMON_FRESH_S:
        return None
    if st.get("state") == "recording":
        return "идёт запись встречи"
    if st.get("meeting"):
        return str(st["meeting"]) if isinstance(st["meeting"], str) else "идёт встреча"
    return None


def engine_repeats(recordings_dir: Path) -> bool:
    """Повторит ли движок отложенную работу. Движок, запущенный до обновления программы, об очереди не знает (в его
    состоянии нет поля queue): код EXIT_DEFERRED он примет за сбой и снимет заявку на итоги — при нём не откладываем."""
    st = read_json(Path(recordings_dir) / DAEMON_STATE, None)
    return not isinstance(st, dict) or "queue" in st


# ---- ожидание перед тяжёлым шагом ------------------------------------------------------------------------

class Deferred(BaseException):
    """Шаг сейчас начинать нельзя (идёт встреча), а ждать на месте работа не может: языковая модель уже в
    памяти и занимала бы её всю встречу. Работу нужно повторить позже — готовые шаги сохранены.

    Это не ошибка шага, поэтому не Exception: обработчики «что бы ни упало — оставить текст как есть» её
    пропускают, и работа завершается с кодом EXIT_DEFERRED."""


class Gate:
    """Перед тяжёлым шагом: не идёт ли встреча и хватит ли памяти. Ждёт на месте, причину сообщает в status."""

    POLL_S = 15.0

    def __init__(self, qcfg, recordings_dir: Path | None = None, status: Callable[[str], None] = lambda m: None,
                 log: Callable[[str], None] = print, free: Callable[[], int | None] | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 meeting: Callable[[], str | None] | None = None, resumed: Callable[[], None] = lambda: None):
        self.can_defer = (lambda: True) if recordings_dir is None else (lambda: engine_repeats(recordings_dir))
        self.qcfg = qcfg
        self.status = status
        self.resumed = resumed       # ожидание кончилось: вернуть в статус, чем работа занята на самом деле
        self.log = log
        self.free = free or (lambda: resources.free_bytes())
        self.sleep = sleep
        self.clock = clock
        if meeting is None and recordings_dir is not None:
            meeting = lambda: meeting_reason(recordings_dir)        # noqa: E731
        self.meeting = meeting or (lambda: None)

    def memory_reason(self, need: float) -> str | None:
        free = self.free()
        want = (need + max(self.qcfg.reserve_gb, 0.0)) * resources.GB
        if free is None or free >= want:
            return None
        return (f"мало свободной памяти: нужно {resources.fmt_gb(want)} "
                f"(шагу {resources.fmt_gb(need * resources.GB)} и запас), свободно {resources.fmt_gb(free)}")

    def wait(self, title: str, need: float, can_wait_meeting: bool = True) -> dict:
        """Ждёт, пока шаг можно начать. Возвращает {"waited_s", "forced", "free_before_gb"}.

        Память ждём не дольше [queue] max_wait_min: потом шаг запускается как есть (forced), иначе на вечно
        занятой машине обработка не началась бы никогда. Встречу ждём сколько нужно; если ждать на месте
        нельзя (can_wait_meeting=False: модель уже в памяти) — Deferred.
        """
        start = self.clock()
        limit = max(self.qcfg.max_wait_min, 0.0) * 60.0
        said = None
        forced = False
        while True:
            why = self.meeting()
            if why and not can_wait_meeting:
                if self.can_defer():
                    raise Deferred(why)
                why = None
            mem = None if why else self.memory_reason(need)
            if not why and mem and limit and self.clock() - start >= limit:
                forced = True
                self.log(f"{title}: {mem}; ждал {(self.clock() - start) / 60:.0f} мин — запускаю как есть")
                break
            reason = why or mem
            if not reason:
                break
            if reason != said:
                said = reason
                self.log(f"{title}: отложено — {reason}")
            self.status(f"{DEFERRED}{reason}")       # каждый раз: по свежей отметке видно, что работа жива
            self.sleep(self.POLL_S)
        if said is not None:
            if not forced:
                self.log(f"{title}: начинаю (ждал {self.clock() - start:.0f} с)")
            self.resumed()
        return {"waited_s": round(self.clock() - start, 1), "forced": forced,
                "free_before_gb": resources.gb(self.free())}

    def check_meeting(self) -> None:
        """Между запросами к уже загруженной языковой модели: началась встреча — Deferred."""
        why = self.meeting()
        if why and self.can_defer():
            raise Deferred(why)


# ---- тяжёлый шаг отдельным процессом ---------------------------------------------------------------------

def child_cmd(kind: str, session_dir: Path, wav: Path, name: str, key: str) -> list[str]:
    # Конфиг дочернему процессу передаётся через MEETSCRIBE_CONFIG (его выставляет cli.main).
    return [sys.executable, "-m", "meetscribe", "stage", kind, str(session_dir), "--wav", str(wav),
            "--name", name, "--key", key]


def exit_with_parent(poll_s: float = 2.0) -> None:
    """Для шага в отдельном процессе: если работа, которая его запустила, исчезла (её убили), шаг тоже
    выходит — иначе он остался бы занимать память без присмотра, в том числе во время встречи."""
    import threading

    parent = os.getppid()

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(poll_s)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def run_child(cmd: list[str]) -> int:
    """Запускает шаг отдельным процессом и ждёт его. Если работу прерывают, шаг останавливается вместе с ней."""
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)
    try:
        return proc.wait()
    except BaseException:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise


# ---- запросы к языковой модели: готовые ответы не запрашиваются заново ------------------------------------

class CachedLLM:
    """Обёртка над способом (объект с generate): ответ на тот же запрос той же модели берётся из папки встречи
    (без хранилища — только вызывает before перед запросом).

    Работа над итогами длинной встречи — десятки запросов по минуте и больше; если её прервали (началась
    встреча, выключили Mac), сделанные запросы не повторяются.
    """

    def __init__(self, backend, store: Store | None, scope: str, before: Callable[[int], None] | None = None):
        self._backend = backend
        self._store = store
        self._scope = scope
        self._before = before        # вызывается перед каждым настоящим запросом: сколько запросов уже сделано
        self.hits = 0
        self.calls = 0

    def __getattr__(self, name):
        return getattr(self._backend, name)

    def __setattr__(self, name, value):
        if name.startswith("_") or name in ("hits", "calls"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._backend, name, value)

    def generate(self, system: str, user: str, max_tokens: int = 0) -> str:
        model = getattr(self._backend, "cache_id", None) or getattr(self._backend, "model_id", "")
        key = digest(getattr(self._backend, "name", ""), model, system, user, max_tokens)
        name = f"llm_{self._scope}_{key[:16]}"
        hit = self._store.load(name, key) if self._store is not None else None
        if isinstance(hit, dict) and isinstance(hit.get("answer"), str):
            self.hits += 1
            if hit.get("model"):                         # кто на самом деле отвечал — для подписи итогов
                try:
                    self._backend.model_id = hit["model"]
                except AttributeError:
                    pass
            return hit["answer"]
        if self._before is not None:
            self._before(self.calls)
        answer = self._backend.generate(system, user, max_tokens)
        self.calls += 1
        if self._store is not None:
            self._store.save(name, key, {"answer": answer, "model": getattr(self._backend, "model_id", "")})
        return answer


def clear_llm_cache(store: Store, scope: str) -> None:
    """Убирает сохранённые ответы модели (после готового результата они больше не нужны)."""
    try:
        for p in store.dir.glob(f"llm_{scope}_*.json"):
            p.unlink(missing_ok=True)
    except OSError:
        pass


def llm_guard(gate: Gate | None, title: str, info: dict, release: Callable[[], None] | None = None,
              need: str = "llm") -> Callable[[int], None]:
    """Что делать перед запросом к языковой модели на этом Mac (для CachedLLM.before): перед первым —
    освободить память (release) и дождаться, пока её хватит; перед следующими — проверить, не началась ли
    встреча. В info складывается, сколько ждали и сколько памяти было свободно."""
    def before(done: int) -> None:
        if done == 0:
            if release is not None:
                release()
            info["t0"] = time.monotonic()
            if gate is not None:
                info.update(gate.wait(title, need_gb(need)))
                info["t0"] = time.monotonic()
        elif gate is not None:
            gate.check_meeting()
    return before

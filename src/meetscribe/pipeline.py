"""Конвейер: дорожки -> текст по спикерам -> mp3/txt/json рядом с записью."""
from __future__ import annotations

import re
import shutil
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import audio, minutes, postprocess, resources, stages
from . import glossary as gloss
from .config import Config
from .merge import (absorb_low_speech, assign_words_to_speakers, build_utterances, dedupe_bleed,
                    drop_hallucinations, merge_tracks)
from .models import Turn, Utterance, Word
from .render import low_speech, render_txt, speaker_counts, summary
from .status import MARKER, read_status, write_status
from .titles import session_time
from .util import now_iso, read_json, write_json_atomic, write_text_atomic
from .voices import VoiceDB, match_clusters

SELF = "SELF"
# Формат meeting.json. 2 — добавлено необязательное поле "app" (приложение, в котором шла встреча);
# файлы версии 1 читаются как есть: поля нет — приложение неизвестно. Переписывать их не нужно.
MEETING_VERSION = 2
# Версии шагов: меняются вместе с кодом шага, если прежний сохранённый результат (.stages/) больше не годится.
ASR_STAGE = 1
DIAR_STAGE = 1


def _started_at(session_dir: Path) -> str:
    t = session_time(session_dir.name)            # «2026-12-08 11.02 — Тема» или старое «2026-12-08_1102»
    if t is not None:
        return t.astimezone().isoformat(timespec="seconds")
    manifest = read_json(session_dir / "manifest.json", {}) or {}
    for key in ("started_at", "start", "start_time"):
        if isinstance(manifest.get(key), str):
            return manifest[key]
    return datetime.fromtimestamp(session_dir.stat().st_mtime).astimezone().isoformat(timespec="seconds")


class Pipeline:
    def __init__(self, cfg: Config, asr=None, diarizer=None, log: Callable[[str], None] = print):
        self.cfg = cfg
        self._asr = asr
        self._diarizer = diarizer
        # Модели подставили снаружи (тесты, сравнение моделей): тогда шаги идут в этом же процессе.
        self._asr_given = asr is not None
        self._diar_given = diarizer is not None
        self.log = log
        self.asr_info: dict | None = None         # какая модель распознавала (из шага, если он шёл отдельным процессом)
        self._bias: dict | None = None            # подсветка терминов у этой модели: включена ли и сколько записей
        self._glossary: gloss.Glossary | None = None
        self.glossary_error: str | None = None
        self.last_words: list | None = None       # слова реплик последней собранной встречи (для постобработки)

    @property
    def glossary(self) -> gloss.Glossary:
        """Глоссарий этого Mac. Ошибка в файле — не повод остаться без стенограммы: тогда он пустой."""
        if self._glossary is None:
            try:
                self._glossary = gloss.load(self.cfg)
            except gloss.GlossaryError as e:
                self._glossary = gloss.Glossary()
                self.glossary_error = str(e)
        return self._glossary

    @property
    def asr(self):
        if self._asr is None:
            from .asr import get_backend
            self._asr = get_backend(self.cfg.asr)
        return self._asr

    @property
    def diarizer(self):
        if self._diarizer is None:
            from .diarize import Diarizer
            self._diarizer = Diarizer(self.cfg.diarization)
        return self._diarizer

    # ------------------------------------------------------------------
    def process(self, session_dir: Path, force: bool = False, fresh: bool = False) -> dict:
        """Обрабатывает встречу. force — заново, даже если стенограмма есть (готовые шаги с тем же входом
        берутся из .stages/); fresh — заново и без сохранённых шагов."""
        session_dir = Path(session_dir)
        name = session_dir.name
        out_json = session_dir / f"{name}.json"
        if out_json.exists() and not (force or fresh):
            self.log(f"{name}: уже обработана (используйте --force)")
            return read_json(out_json, {})
        write_status(session_dir, "running", "идёт обработка")
        (session_dir / MARKER).unlink(missing_ok=True)
        work = session_dir / "_work"
        store = stages.Store(session_dir)
        if fresh:
            shutil.rmtree(store.dir, ignore_errors=True)
        self._last_step = ("идёт обработка", 0.0)
        gate = stages.Gate(self.cfg.queue, self.cfg.recordings_dir, log=lambda m: self.log(f"{name}: {m}"),
                           status=lambda m: write_status(session_dir, "running", m, deferred=True),
                           resumed=lambda: write_status(session_dir, "running", self._last_step[0],
                                                        progress=round(self._last_step[1], 2)))
        try:
            meeting = self._process(session_dir, work, store, gate)
        except stages.Deferred as e:
            # Началась встреча, а языковая модель уже в памяти: обработка повторится после встречи по заявке,
            # распознавание и диаризация возьмутся готовые.
            (session_dir / MARKER).write_text(now_iso() + "\n", encoding="utf-8")
            write_status(session_dir, "queued", f"{stages.DEFERRED}{e} — продолжу после встречи")
            self.log(f"{name}: обработка отложена — {e}")
            raise
        except Exception as e:  # noqa: BLE001
            write_status(session_dir, "error", f"{type(e).__name__}: {e}", traceback=traceback.format_exc()[-1500:])
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        # Спикеров с малым количеством речи не считаем людьми и не предлагаем называть (см. render.low_speech).
        thr = self.cfg.speakers.min_person_speech_s
        counts = speaker_counts(meeting, thr)
        write_status(session_dir, "done", summary(meeting, thr),
                     unknown_speakers=counts["unknown"], low_speech_speakers=counts["low_speech"])
        if self.cfg.summary.enabled:
            # Итоги пишет отдельный процесс (движок подхватит заявку): здесь память занята моделями распознавания.
            minutes.request(session_dir)
        return meeting

    def _step(self, session_dir: Path, message: str, progress: float) -> None:
        """Шаг обработки: в журнал и в status.json (оттуда его берёт демон для строки статуса)."""
        self.log(f"{session_dir.name}: {message} ...")
        self._last_step = (message, progress)
        write_status(session_dir, "running", message, progress=round(progress, 2))

    def _ensure_model(self, step: Callable[[str, float], None]) -> None:
        """Скачивает выбранную модель распознавания, если её ещё нет (обычно это делают настройки приложения)."""
        if self._asr_given:                         # бэкенд подставили снаружи (тесты, сравнение моделей)
            return
        from . import modelstore
        try:
            spec = modelstore.get_spec(self.cfg.asr.backend)
        except modelstore.ModelError:
            return
        if spec.id == "whisper_mlx" and self.cfg.asr.model != spec.repo:
            return                                  # в конфиге своя модель Whisper — её скачает mlx-whisper
        if modelstore.is_downloaded(spec):
            return
        last = [-1]

        def progress(done: int, total: int) -> None:
            pct = int(100 * done / total) if total else 0
            if pct != last[0]:
                last[0] = pct
                step(f"скачиваю модель {spec.title}: {pct}%", 0.02)

        modelstore.download(spec, progress, poll_s=2.0)

    def _process(self, session_dir: Path, work: Path, store: "stages.Store | None" = None,
                 gate: "stages.Gate | None" = None) -> dict:
        cfg = self.cfg
        name = session_dir.name
        meeting, spk_data, raw = self.build(session_dir, work, lambda m, p: self._step(session_dir, m, p),
                                            store=store, gate=gate)

        # Текст до правок сохраняется отдельно; если правка терминов упадёт, стенограмма останется как распознана.
        raw_txt = render_txt(meeting, cfg.speakers.min_person_speech_s)
        self._step(session_dir, "правлю термины по глоссарию", 0.9)
        result = self.postprocess(meeting, step=lambda m, p: self._step(session_dir, m, p), store=store, gate=gate)

        self._step(session_dir, "свожу mp3 и стенограмму", 0.95)
        mp3 = session_dir / f"{name}.mp3"
        try:
            audio.mix_to_mp3(list(raw.values()), mp3, cfg.output.mp3_bitrate)
        except audio.AudioError as e:
            meeting["notes"].append(f"mp3 не создан: {e}")
        write_json_atomic(session_dir / "speakers.json", spk_data)
        write_json_atomic(session_dir / f"{name}.json", meeting)
        write_text_atomic(session_dir / f"{name}.txt", render_txt(meeting, cfg.speakers.min_person_speech_s))
        if result is not None and result.fixes:
            write_text_atomic(postprocess.raw_path(session_dir), raw_txt)
            postprocess.save_fixes(session_dir, result)
        else:                                       # остались от прошлой обработки — к этой они не относятся
            postprocess.raw_path(session_dir).unlink(missing_ok=True)
            postprocess.fixes_path(session_dir).unlink(missing_ok=True)
        self.quality(session_dir, meeting, result)
        if cfg.output.delete_raw and mp3.exists():
            for p in raw.values():
                p.unlink(missing_ok=True)
        return meeting

    def quality(self, session_dir: Path, meeting: dict, result: "postprocess.Result | None") -> dict | None:
        """Отчёт о качестве стенограммы (<имя>.quality.json): в каких репликах программа не уверена.
        Стенограмму не меняет; если не получился — обработка всё равно считается удачной."""
        from . import quality

        if not self.cfg.output.quality_report:
            return None
        try:
            fixes = [postprocess.public(f) for f in result.fixes] if result is not None else []
            report = quality.build(meeting, self.cfg, fixes, None if self.glossary_error else self.glossary)
            quality.save(session_dir, report)
            self.log(f"{session_dir.name}: {quality.summary_line(report)}")
            return report
        except Exception as e:  # noqa: BLE001
            self.log(f"{session_dir.name}: отчёт о качестве не записан: {type(e).__name__}: {e}")
            return None

    def postprocess(self, meeting: dict, llm: bool = True, step: Callable[[str, float], None] | None = None,
                    store: "stages.Store | None" = None, gate: "stages.Gate | None" = None,
                    ) -> "postprocess.Result | None":
        """Правит термины в репликах встречи (на месте) и дописывает заметки. В папку встречи пишет только
        ответы языковой модели (store) — чтобы прерванный проход не начинался заново.

        Любая ошибка здесь оставляет текст как распознан: в заметках встречи будет причина.
        """
        cfg = self.cfg
        if not (cfg.postprocess.glossary_enabled or cfg.postprocess.llm.enabled):
            return None
        info: dict = {}               # сколько языковая модель ждала памяти и сколько её было свободно
        used: list = []

        def wrap(backend):
            # Перед первым запросом — освободить память от других моделей и дождаться, пока её хватит; ответы
            # модели сохраняются в папке встречи, чтобы прерванный проход не начинался заново.
            used.append(backend)
            return stages.CachedLLM(backend, store, "fix", stages.llm_guard(gate, "языковая модель (термины)", info,
                                                                           release=self._release_models))

        def llm_done() -> None:
            for backend in used:      # модель больше не нужна: дальше только запись файлов
                getattr(backend, "unload", lambda: None)()
            if "t0" in info and store is not None:      # проход шёл в этом процессе: его пик — наш пик
                rec = store.log("языковая модель (термины)", seconds=round(time.monotonic() - info["t0"], 1),
                                peak_gb=resources.gb(resources.peak_bytes()),
                                free_before_gb=info.get("free_before_gb"),
                                free_after_gb=resources.gb(resources.free_bytes()),
                                waited_s=info.get("waited_s", 0), forced=info.get("forced", False))
                self.log(stages.describe(rec))

        try:
            glossary = self.glossary
            if self.glossary_error:
                meeting["notes"].append(f"глоссарий не применён, в нём ошибка: {self.glossary_error}")
                self.log(meeting["notes"][-1])
                return None
            if not glossary:
                return None
            words = self.last_words if self.last_words and len(self.last_words) == len(meeting["utterances"]) else None
            result = postprocess.run(meeting, cfg, glossary, words=words, llm=llm, step=step, log=self.log,
                                     wrap_llm=wrap)
        except Exception as e:  # noqa: BLE001
            meeting["notes"].append(f"правка терминов не выполнена, текст оставлен как распознан: {type(e).__name__}: {e}")
            self.log(meeting["notes"][-1])
            llm_done()
            return None
        llm_done()
        if store is not None:
            stages.clear_llm_cache(store, "fix")
        for u, text in zip(meeting["utterances"], result.texts):
            u["text"] = text
        meeting["notes"] += result.notes
        return result

    def _release_models(self) -> None:
        """Освобождает память от моделей распознавания и диаризации: на Mac с 16 ГБ в памяти должна быть одна
        тяжёлая модель. Подставленные снаружи модели (тесты, сравнение) не трогаются — они не наши."""
        if not self._asr_given:
            self._asr = None
        if not self._diar_given:
            self._diarizer = None
        resources.release()

    # -- тяжёлые шаги: результат по ключу входа, отдельный процесс, замер памяти ------------------------------
    def _heavy(self, title: str, kind: str, name: str, key: str | None, session_dir: Path, wav: Path,
               store: "stages.Store | None", gate: "stages.Gate | None", given: bool, compute: Callable[[], dict]) -> dict:
        """Выполняет тяжёлый шаг и возвращает его данные. С хранилищем: готовый результат берётся из него, а
        шаг с настоящей моделью идёт отдельным процессом ([queue] isolate) — его память возвращается системе."""
        if store is not None and key is not None:
            data = store.load(name, key)
            if data is not None:
                self.log(f"{session_dir.name}: " + stages.describe(store.log(title, cached=True)))
                return data
        # подставленная модель (тесты, сравнение) памяти не занимает — ждать нечего
        info = gate.wait(title, stages.need_gb(kind)) if gate is not None and not given else {}
        t0 = time.monotonic()
        isolated = store is not None and key is not None and not given and self.cfg.queue.isolate
        if isolated:
            rc = stages.run_child(stages.child_cmd(kind.split(":")[0], session_dir, wav, name, key))
            data = store.load(name, key)
            if rc != 0 or data is None:
                raise RuntimeError(f"шаг «{title}» не выполнен (код {rc})")
            meta = read_json(store.path(name), {}) or {}
            seconds, peak = meta.get("seconds"), meta.get("peak_gb")
        else:
            data = compute()
            seconds, peak = round(time.monotonic() - t0, 1), None
            if not given:                                # модель жила в этом процессе: её пик — наш пик
                peak = resources.gb(resources.peak_bytes())
            if store is not None and key is not None:
                store.save(name, key, data, seconds=seconds, peak_gb=peak)
        if store is not None:
            rec = store.log(title, seconds=seconds if seconds is not None else round(time.monotonic() - t0, 1),
                            peak_gb=peak, isolated=isolated, free_before_gb=info.get("free_before_gb"),
                            free_after_gb=resources.gb(resources.free_bytes()),
                            waited_s=info.get("waited_s", 0), forced=info.get("forced", False))
            self.log(f"{session_dir.name}: " + stages.describe(rec))
        return data

    def _asr_data(self, wav: Path, hints: list[str]) -> dict:
        bias = self._bias_on()
        words = self.asr.transcribe(wav, hints, self.cfg.asr.language)
        out = {"words": [[w.start, w.end, w.text, w.prob] for w in words],
               "backend": getattr(self.asr, "name", self.cfg.asr.backend),
               "model": getattr(self.asr, "model_id", self.cfg.asr.model)}
        if bias is not None:
            out["bias"] = bias
        return out

    def _bias_on(self) -> dict | None:
        """Подсветка терминов при распознавании ([asr] bias; asr/bias.py). Только у модели, которая её умеет (GigaAM).
        Не включилась — распознаём как обычно, а причина уходит в заметки встречи."""
        mode = self.cfg.asr.bias
        if mode == "off" or not hasattr(self.asr, "set_bias"):
            return None
        if self._bias is None:
            try:
                from .asr import bias

                self._bias = {"mode": mode, **self.asr.set_bias(bias.phrases(self.glossary, mode), self.cfg.asr.bias_weight)}
            except Exception as e:  # noqa: BLE001 - подсветка — добавка: без неё распознавание обычное
                self._bias = {"mode": mode, "error": f"{type(e).__name__}: {e}"[:300]}
                try:
                    self.asr.set_bias([], 0)
                except Exception:  # noqa: BLE001
                    pass
        return self._bias

    def bias_key(self) -> str | None:
        """Часть ключа шага распознавания: от подсветки зависит текст, а от неё — глоссарий и вес."""
        if self.cfg.asr.bias == "off" or self.cfg.asr.backend != "gigaam":
            return None
        from .asr.bias import VERSION

        g = self.glossary
        return "bias=" + stages.digest(VERSION, self.cfg.asr.bias, self.cfg.asr.bias_weight,
                                       [[t.canonical, list(t.aliases)] for t in g.terms], g.exceptions)

    def _diar_data(self, wav: Path) -> dict:
        d = self.diarizer.diarize(wav)
        return {"turns": [[t.start, t.end, t.speaker] for t in d.turns], "embeddings": d.embeddings,
                "speech_s": d.speech_s}

    def run_stage(self, kind: str, session_dir: Path, wav: Path, name: str, key: str) -> None:
        """Тяжёлый шаг в отдельном процессе (`meetscribe stage`): считает и кладёт результат в хранилище."""
        t0 = time.monotonic()
        if kind == "asr":
            data = self._asr_data(Path(wav), self.glossary.canonicals())
        elif kind == "diar":
            data = self._diar_data(Path(wav))
        else:
            raise ValueError(f"неизвестный шаг {kind!r}")
        stages.Store(session_dir).save(name, key, data, seconds=round(time.monotonic() - t0, 1),
                                       peak_gb=resources.gb(resources.peak_bytes()))

    def build(self, session_dir: Path, work: Path, step: Callable[[str, float], None] = lambda m, p: None,
              diar_cache: dict | None = None, stats: dict | None = None, store: "stages.Store | None" = None,
              gate: "stages.Gate | None" = None) -> tuple[dict, dict, dict[str, Path]]:
        """Дорожки -> встреча (словарь формата meeting.json), отпечатки спикеров, пути сырых дорожек.

        Без store в папку сессии ничего не пишет: только во временную work. Так работает сравнение моделей
        (`compare.py`): diar_cache позволяет посчитать диаризацию один раз на все модели, в stats
        складывается число распознанных слов и время распознавания. Со store (обычная обработка) результаты
        распознавания и диаризации сохраняются в `.stages/` и при повторном запуске не пересчитываются.
        """
        cfg = self.cfg
        name = session_dir.name
        work.mkdir(parents=True, exist_ok=True)
        raw = {t: session_dir / f"{t}.wav" for t in ("mic", "system") if (session_dir / f"{t}.wav").exists()}
        if not raw:
            raise FileNotFoundError(f"в {session_dir} нет mic.wav / system.wav")
        self._ensure_model(step)

        words_by_track, notes = {}, []
        # Термины из глоссария — подсказка модели (её понимает только Whisper). Правка слов по глоссарию идёт
        # позже, по готовым репликам (Pipeline.postprocess).
        hints = self.glossary.canonicals()
        for track, path in raw.items():
            vol = audio.max_volume_db(path)
            if vol < cfg.asr.min_track_db:
                notes.append(f"дорожка {track} пуста (пик {vol:.0f} дБ) — пропущена")
                self.log(notes[-1])
                continue
            wav16 = work / f"{track}16.wav"
            if not wav16.exists():
                audio.to_asr_wav(path, wav16)
            # Распознавание может идти по копии с выровненной громкостью; диаризация и отпечатки голосов —
            # всегда по обычной (отпечатки в базе голосов сняты с неё). Не получилось выровнять — распознаём как есть.
            asr_wav, mode = wav16, cfg.asr.normalize
            if mode != "off":
                try:
                    leveled = work / f"{track}16.{mode}.wav"
                    if not leveled.exists():
                        audio.to_asr_wav(path, leveled, mode)
                    asr_wav = leveled
                except audio.AudioError as e:
                    mode = "off"
                    notes.append(f"громкость дорожки {track} выровнять не удалось — распознана как есть ({e})")
                    self.log(notes[-1])
            step(f"распознаю {track}", 0.05 if track == "mic" else 0.35)
            t0 = time.monotonic()
            key = None
            if store is not None:
                # подсказку из терминов понимает только Whisper: у остальных моделей глоссарий на результат не влияет
                key = stages.digest("asr", ASR_STAGE, store.file_hash(path), cfg.asr.backend, cfg.asr.model,
                                    cfg.asr.language, hints if cfg.asr.backend == "whisper_mlx" else None,
                                    *([f"normalize={mode}"] if mode != "off" else []),
                                    *([b] if (b := self.bias_key()) else []))
            data = self._heavy(f"распознавание {track}", f"asr:{cfg.asr.backend}", f"asr_{track}", key, session_dir,
                               asr_wav, store, gate, self._asr_given, lambda w=asr_wav: self._asr_data(w, hints))
            if mode != "off" and not any("выровненной" in n for n in notes):
                notes.append(f"распознавание шло по копии звука с выровненной громкостью ({mode})")
            words = [Word(*w) for w in data["words"]]
            b = data.get("bias")
            if b and b.get("error") and not any("подсветка терминов" in n for n in notes):
                notes.append(f"подсветка терминов не включилась ({b['error']}) — распознано как обычно")
                self.log(notes[-1])
            elif b and not any("подсветка терминов" in n for n in notes):
                notes.append(f"распознавание с подсветкой терминов: {b.get('phrases', 0)} записей глоссария "
                             f"({b['mode']}, вес {b.get('weight')})")
            self.asr_info = {"backend": data.get("backend") or cfg.asr.backend,
                             "model": data.get("model") or cfg.asr.model}
            if stats is not None:
                stats["asr_s"] = stats.get("asr_s", 0.0) + time.monotonic() - t0
                stats["asr_audio_s"] = stats.get("asr_audio_s", 0.0) + audio.duration_s(wav16)
                stats.setdefault("words", {})[track] = len(words)
            words_by_track[track] = (wav16, words)

        gap = cfg.output.utterance_gap_s
        speakers: dict[str, dict] = {}
        spk_data: dict[str, dict] = {}
        mic_utts: list[Utterance] = []
        sys_utts: list[Utterance] = []

        if "mic" in words_by_track:
            _, words = words_by_track["mic"]
            mic_utts = build_utterances([(w, SELF) for w in words], "mic", gap)
            if mic_utts:
                speakers[SELF] = {"name": cfg.speakers.self_name, "status": "self", "score": None, "candidate": None}

        if "system" in words_by_track:
            wav16, words = words_by_track["system"]
            if words:
                d = diar_cache.get("system") if diar_cache is not None else None
                if d is None:
                    if not self._asr_given:              # модель распознавания больше не нужна — одна тяжёлая за раз
                        self._asr = None
                        resources.release()
                    step("диаризация system", 0.65)
                    key = None
                    if store is not None:
                        dc = cfg.diarization
                        key = stages.digest("diar", DIAR_STAGE, store.file_hash(raw["system"]), dc.model,
                                            dc.num_speakers, dc.min_speakers, dc.max_speakers)
                    data = self._heavy("диаризация", "diar", "diar_system", key, session_dir, wav16, store, gate,
                                       self._diar_given, lambda w=wav16: self._diar_data(w))
                    from .diarize import DiarizationResult
                    d = DiarizationResult([Turn(*t) for t in data["turns"]], data["embeddings"], data["speech_s"])
                    if diar_cache is not None:
                        diar_cache["system"] = d
                labeled = assign_words_to_speakers(words, d.turns)
                found = sorted({spk for _, spk in labeled})
                db = VoiceDB.load(cfg.voices_path)
                clusters = {k: v for k, v in d.embeddings.items() if k in found}
                matches = match_clusters(db, clusters, cfg.speakers.match_threshold, cfg.speakers.uncertain_threshold)
                infos: dict[str, dict] = {}
                for key in found:
                    m = matches.get(key)
                    info = m.to_dict() if m else {"name": None, "score": None, "status": "unknown", "candidate": None}
                    info["speech_s"] = round(d.speech_s.get(key, 0.0), 1)
                    infos[key] = info
                # Обрывки, которые диаризация записала на кластер с малой речью, возвращаем соседним репликам:
                # вплотную стоящие — приклеиваем, одиночные «угу» — тому, кто говорит вокруг.
                low = {k for k, info in infos.items() if low_speech(info, cfg.speakers.min_person_speech_s)}
                labeled, moved = absorb_low_speech(labeled, low, cfg.speakers.glue_low_speech_s, gap)
                if moved:
                    notes.append(f"обрывки спикеров с малой речью отданы соседним репликам: {moved}")
                sys_utts = build_utterances(labeled, "system", gap)
                used = sorted({u.speaker for u in sys_utts})
                for key in used:
                    speakers[key] = infos[key]
                    if key in d.embeddings:
                        spk_data[key] = {"embedding": [round(x, 5) for x in d.embeddings[key]],
                                         "speech_s": round(d.speech_s.get(key, 0.0), 1)}

        if cfg.output.dedupe_bleed and mic_utts and sys_utts:
            before = len(mic_utts)
            mic_utts = dedupe_bleed(mic_utts, sys_utts)
            if before != len(mic_utts):
                notes.append(f"убрано эхо собеседников из микрофона: {before - len(mic_utts)} реплик (лучше работать в наушниках)")

        utts = merge_tracks(mic_utts, sys_utts)
        utts = drop_hallucinations(utts, cfg.asr.hallucination_patterns)
        self.last_words = [u.words for u in utts]
        present = {u.speaker for u in utts}
        speakers = {k: v for k, v in speakers.items() if k in present}
        spk_data = {k: v for k, v in spk_data.items() if k in present}

        duration = max((audio.duration_s(p) for p in raw.values()), default=0.0)

        meeting = {
            "version": MEETING_VERSION,
            "session": name,
            "app": read_status(session_dir).get("app"),      # в каком приложении шла встреча; None — неизвестно
            "started_at": _started_at(session_dir),
            "processed_at": now_iso(),
            "duration_s": round(duration, 1),
            "language": cfg.asr.language,
            # у Parakeet и GigaAM модель своя, а не та, что записана в [asr] model (там модель Whisper)
            "asr": self.asr_info or {"backend": getattr(self.asr, "name", cfg.asr.backend),
                                     "model": getattr(self.asr, "model_id", cfg.asr.model)},
            "notes": notes,
            "speakers": speakers,
            "utterances": [u.to_dict() for u in utts],
        }
        return meeting, spk_data, raw

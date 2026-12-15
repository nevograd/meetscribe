"""Конвейер: дорожки -> текст по спикерам -> mp3/txt/json рядом с записью."""
from __future__ import annotations

import re
import shutil
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import audio, minutes, postprocess
from . import glossary as gloss
from .config import Config
from .merge import (absorb_low_speech, assign_words_to_speakers, build_utterances, dedupe_bleed,
                    drop_hallucinations, merge_tracks)
from .models import Utterance
from .render import low_speech, render_txt, speaker_counts, summary
from .status import MARKER, read_status, write_status
from .titles import session_time
from .util import now_iso, read_json, write_json_atomic, write_text_atomic
from .voices import VoiceDB, match_clusters

SELF = "SELF"
# Формат meeting.json. 2 — добавлено необязательное поле "app" (приложение, в котором шла встреча);
# файлы версии 1 читаются как есть: поля нет — приложение неизвестно. Переписывать их не нужно.
MEETING_VERSION = 2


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
        self.log = log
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
    def process(self, session_dir: Path, force: bool = False) -> dict:
        session_dir = Path(session_dir)
        name = session_dir.name
        out_json = session_dir / f"{name}.json"
        if out_json.exists() and not force:
            self.log(f"{name}: уже обработана (используйте --force)")
            return read_json(out_json, {})
        write_status(session_dir, "running", "идёт обработка")
        (session_dir / MARKER).unlink(missing_ok=True)
        work = session_dir / "_work"
        try:
            meeting = self._process(session_dir, work)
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
        write_status(session_dir, "running", message, progress=round(progress, 2))

    def _ensure_model(self, step: Callable[[str, float], None]) -> None:
        """Скачивает выбранную модель распознавания, если её ещё нет (обычно это делают настройки приложения)."""
        if self._asr is not None:                   # бэкенд подставили снаружи (тесты, сравнение моделей)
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

    def _process(self, session_dir: Path, work: Path) -> dict:
        cfg = self.cfg
        name = session_dir.name
        meeting, spk_data, raw = self.build(session_dir, work, lambda m, p: self._step(session_dir, m, p))

        # Текст до правок сохраняется отдельно; если правка терминов упадёт, стенограмма останется как распознана.
        raw_txt = render_txt(meeting, cfg.speakers.min_person_speech_s)
        self._step(session_dir, "правлю термины по глоссарию", 0.9)
        result = self.postprocess(meeting, step=lambda m, p: self._step(session_dir, m, p))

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
        if cfg.output.delete_raw and mp3.exists():
            for p in raw.values():
                p.unlink(missing_ok=True)
        return meeting

    def postprocess(self, meeting: dict, llm: bool = True,
                    step: Callable[[str, float], None] | None = None) -> "postprocess.Result | None":
        """Правит термины в репликах встречи (на месте) и дописывает заметки. Ничего не пишет на диск.

        Любая ошибка здесь оставляет текст как распознан: в заметках встречи будет причина.
        """
        cfg = self.cfg
        if not (cfg.postprocess.glossary_enabled or cfg.postprocess.llm.enabled):
            return None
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
                                     before_llm=self._release_models)
        except Exception as e:  # noqa: BLE001
            meeting["notes"].append(f"правка терминов не выполнена, текст оставлен как распознан: {type(e).__name__}: {e}")
            self.log(meeting["notes"][-1])
            return None
        for u, text in zip(meeting["utterances"], result.texts):
            u["text"] = text
        meeting["notes"] += result.notes
        return result

    def _release_models(self) -> None:
        """Перед языковой моделью освобождает память от моделей распознавания и диаризации (на Mac с 16 ГБ всё
        вместе не помещается)."""
        import gc
        import sys

        self._asr = self._diarizer = None
        gc.collect()
        torch = sys.modules.get("torch")
        try:
            if torch is not None and torch.backends.mps.is_available():
                torch.mps.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def build(self, session_dir: Path, work: Path, step: Callable[[str, float], None] = lambda m, p: None,
              diar_cache: dict | None = None, stats: dict | None = None) -> tuple[dict, dict, dict[str, Path]]:
        """Дорожки -> встреча (словарь формата meeting.json), отпечатки спикеров, пути сырых дорожек.

        В папку сессии ничего не пишет: только во временную work. Этим же пользуется сравнение моделей
        (`compare.py`): diar_cache позволяет посчитать диаризацию один раз на все модели, в stats
        складывается число распознанных слов и время распознавания.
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
            step(f"распознаю {track}", 0.05 if track == "mic" else 0.35)
            t0 = time.monotonic()
            words = self.asr.transcribe(wav16, hints, cfg.asr.language)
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
                    step("диаризация system", 0.65)
                    d = self.diarizer.diarize(wav16)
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
            "asr": {"backend": getattr(self.asr, "name", cfg.asr.backend),
                    "model": getattr(self.asr, "model_id", cfg.asr.model)},
            "notes": notes,
            "speakers": speakers,
            "utterances": [u.to_dict() for u in utts],
        }
        return meeting, spk_data, raw

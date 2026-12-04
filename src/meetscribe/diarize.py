"""Диаризация (модель community-1) и отпечатки голосов спикеров.

СТАТУС (04.12.2026, библиотека диаризации 4.2.0, Mac M2): диаризация запущена на синтетике и на реальной записи звонка,
код ниже заработал без правок. Подтверждено: результат — DiarizeOutput с полями speaker_diarization,
exclusive_speaker_diarization и speaker_embeddings (256 чисел, строки в порядке labels()); отпечатки пайплайна
совпадают с _embed_fallback (косинус 0,99), то есть оба пути дают совместимые векторы. По исходникам «лишние»
спикеры дополняются нулями — их отсекает usable_embedding (в живом прогоне не встретилось).
device="mps" работает, cpu в разы медленнее. Скорость на MPS — 3,5–8x реального времени (10 мин за 169 с),
90% времени — шаг embeddings; embedding_batch_size менять бесполезно (проверено). На часовой записи не замерялось.
Без принятых условий модели from_pretrained бросает GatedRepoError, а не возвращает None.
НЕ ПЕЧАТАТЬ параметры пайплайна (pipe.embedding, pipe.plda и т. п.): библиотека хранит в них токен доступа.
Аудио загружается через soundfile и передаётся тензором, чтобы не зависеть от torchcodec и системных библиотек кодеков.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

from .config import DiarCfg
from .models import Turn


@dataclass
class DiarizationResult:
    turns: list[Turn]                      # непересекающиеся реплики
    embeddings: dict[str, list[float]]     # метка спикера -> отпечаток
    speech_s: dict[str, float]             # метка спикера -> секунд речи


def model_token() -> str | None:
    tok = os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN")
    if tok:
        return tok
    p = Path.home() / ".cache" / "huggingface" / "token"
    if p.exists():
        return p.read_text().strip() or None
    return None


def usable_embedding(vec: list[float]) -> bool:
    """Отпечаток годится для сравнения и записи в базу: не пустой, без NaN/inf и не нулевой.

    Библиотека диаризации дополняет speaker_embeddings нулевыми строками, когда кластеров меньше, чем
    спикеров в разметке; у коротких спикеров бывают NaN. Такой вектор в voices.json испортил бы
    центроид человека, а NaN ещё и ломает JSON.
    """
    return bool(vec) and all(math.isfinite(x) for x in vec) and any(x != 0.0 for x in vec)


def speech_seconds(turns: list[Turn]) -> dict[str, float]:
    out: dict[str, float] = {}
    for t in turns:
        out[t.speaker] = out.get(t.speaker, 0.0) + (t.end - t.start)
    return out


class Diarizer:
    def __init__(self, cfg: DiarCfg):
        self.cfg = cfg
        self._pipe = None
        self._torch = None

    def _load(self):
        if self._pipe is not None:
            return
        import torch  # type: ignore
        from pyannote.audio import Pipeline  # type: ignore

        token = model_token()
        if not token:
            raise RuntimeError("нет токена для скачивания моделей: выполните `hf auth login` или задайте HF_TOKEN")
        try:
            pipe = Pipeline.from_pretrained(self.cfg.model, token=token)
        except TypeError:  # 3-я версия библиотеки
            pipe = Pipeline.from_pretrained(self.cfg.model, use_auth_token=token)
        if pipe is None:
            raise RuntimeError(f"не удалось загрузить {self.cfg.model}: примите условия на странице модели")
        device = self.cfg.device
        if device == "mps" and not torch.backends.mps.is_available():
            device = "cpu"
        pipe.to(torch.device(device))
        self._pipe, self._torch = pipe, torch

    def _load_audio(self, wav: Path) -> dict:
        import soundfile as sf  # type: ignore

        data, sr = sf.read(str(wav), dtype="float32", always_2d=True)  # (time, ch)
        waveform = self._torch.from_numpy(data.T.copy())               # (ch, time)
        return {"waveform": waveform, "sample_rate": sr}

    def diarize(self, wav: Path) -> DiarizationResult:
        self._load()
        kwargs = {}
        if self.cfg.num_speakers:
            kwargs["num_speakers"] = self.cfg.num_speakers
        if self.cfg.min_speakers:
            kwargs["min_speakers"] = self.cfg.min_speakers
        if self.cfg.max_speakers:
            kwargs["max_speakers"] = self.cfg.max_speakers
        audio = self._load_audio(wav)
        out = self._pipe(audio, **kwargs)

        full = getattr(out, "speaker_diarization", out)
        excl = getattr(out, "exclusive_speaker_diarization", None) or full
        turns = [Turn(float(seg.start), float(seg.end), str(spk)) for seg, _, spk in excl.itertracks(yield_label=True)]
        turns.sort(key=lambda t: t.start)

        labels = [str(x) for x in full.labels()]
        embeddings: dict[str, list[float]] = {}
        raw = getattr(out, "speaker_embeddings", None)
        if raw is not None and len(raw) == len(labels):
            for lab, vec in zip(labels, raw):
                emb = [float(x) for x in vec]
                if usable_embedding(emb):
                    embeddings[lab] = emb
        else:
            embeddings = self._embed_fallback(audio, turns)
        speech = speech_seconds(turns)
        return DiarizationResult(turns, {k: v for k, v in embeddings.items() if k in speech}, speech)

    def _embed_fallback(self, audio: dict, turns: list[Turn]) -> dict[str, list[float]]:
        """Если pipeline не отдал отпечатки: считаем WeSpeaker по самым длинным репликам каждого спикера."""
        torch = self._torch
        from pyannote.audio.pipelines.speaker_verification import PretrainedSpeakerEmbedding  # type: ignore

        # У Pipeline нет .parameters() (это не nn.Module), зато есть .device.
        device = getattr(self._pipe, "device", None) or torch.device("cpu")
        model = PretrainedSpeakerEmbedding("pyannote/wespeaker-voxceleb-resnet34-LM", device=device, token=model_token())
        wf, sr = audio["waveform"], audio["sample_rate"]
        by_spk: dict[str, list[Turn]] = {}
        for t in turns:
            by_spk.setdefault(t.speaker, []).append(t)
        out: dict[str, list[float]] = {}
        for spk, ts in by_spk.items():
            ts = sorted((t for t in ts if t.end - t.start >= 1.5), key=lambda t: t.end - t.start, reverse=True)
            vecs, total = [], 0.0
            for t in ts:
                if total >= 40.0:
                    break
                crop = wf[:1, int(t.start * sr): int(t.end * sr)]
                emb = model(crop[None])  # (1, dim)
                vecs.append([float(x) for x in emb[0]])
                total += t.end - t.start
            if vecs:
                emb = [sum(c) / len(vecs) for c in zip(*vecs)]
                if usable_embedding(emb):
                    out[spk] = emb
        return out

"""Бэкенды распознавания речи. Все реализуют AsrBackend.transcribe()."""
from __future__ import annotations

from ..config import AsrCfg
from .base import AsrBackend


def get_backend(cfg: AsrCfg) -> AsrBackend:
    name = cfg.backend
    if name == "whisper_mlx":
        from .whisper_mlx import WhisperMlx
        return WhisperMlx(cfg)
    if name == "parakeet":
        from .parakeet import Parakeet
        return Parakeet(cfg)
    if name == "gigaam":
        from .gigaam import GigaAM
        return GigaAM(cfg)
    raise ValueError(f"неизвестный ASR-бэкенд: {name!r}")

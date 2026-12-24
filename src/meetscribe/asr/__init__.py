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
    # кандидаты этапа проверки (trial.py): работают в бенчмарке, в настройках приложения их нет
    if name in ("gigaam_v4_rnnt", "gigaam_v4_ctc", "gigaam_v4_rnnt_raw", "gigaam_v4_ctc_raw"):
        from .gigaam import GigaAMv4
        return GigaAMv4(cfg, "ctc" if "_ctc" in name else "rnnt", e2e=not name.endswith("_raw"))
    if name == "gigaam_multilingual_v2":
        from .gigaam import GigaAMMultilingual
        return GigaAMMultilingual(cfg)
    if name == "gigaam_dev":
        from .gigaam import GigaAMDev
        return GigaAMDev(cfg)
    if name == "fluid_speech_pro":
        from .gigaam import FluidSpeechPro
        return FluidSpeechPro(cfg)
    if name == "qwen3_asr_0.6b":
        from .qwen3 import Qwen3Asr
        return Qwen3Asr(cfg)
    raise ValueError(f"неизвестный ASR-бэкенд: {name!r}")

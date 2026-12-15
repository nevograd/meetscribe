"""Итоги встречи локальной языковой моделью (mlx-lm, Apple Silicon). Наружу ничего не уходит.

Модель одна и задана в коде (`modelstore.SUMMARY_MODEL`); скачивается так же, как модели распознавания:
из окна настроек или `meetscribe models download summary_local`. Грузится с диска, сеть не нужна.
"""
from __future__ import annotations

from . import modelstore
from .minutes import MinutesError, strip_thinking


class LocalBackend:
    name = "local"
    whole = False
    # До этого размера (в знаках, это 10–15 минут разговора) модель читает стенограмму целиком; длиннее — через
    # конспекты частей (minutes.compose). Замер 08.12.2026 на встрече в 69 минут (57 тысяч знаков): целиком —
    # 13 минут и пик 8,4 ГБ, но в итогах 8 пунктов и 3 задачи; по частям — 28 минут и 6,6 ГБ, зато 27 пунктов и
    # 11 задач (в образце — 19 и 10). Полнота важнее времени: итоги пишутся в фоне.
    max_chars = 12_000
    # Как модель выбирает слова: для итогов — немного свободы и штраф за повторы; правке терминов
    # (postprocess/llm_fix.py) нужен один и тот же ответ на один и тот же вход — там temp = 0 и без штрафа.
    temp = 0.2
    top_p = 0.9
    repetition_penalty = 1.05

    def __init__(self, spec: modelstore.ModelSpec | None = None, path: str | None = None):
        self.spec = spec or modelstore.SUMMARY_MODEL
        self.model_id = self.spec.repo
        self.path = path                     # папка другой модели MLX на диске (вместо модели из каталога)
        self._model = None
        self._tokenizer = None
        self.stats: list[dict] = []          # по запросу: токенов на входе и выходе, скорость, пик памяти

    def _load(self) -> None:
        if self._model is not None:
            return
        try:
            from mlx_lm import load  # type: ignore
        except ImportError as e:
            raise MinutesError("не установлен пакет локальной модели: uv sync --extra summary") from e
        snap = self.path or modelstore.local_snapshot(self.spec.repo)
        if snap is None:
            raise MinutesError(f"локальная модель «{self.spec.title}» не скачана — скачайте её в настройках "
                               f"(раздел «Итоги встречи») или командой meetscribe models download {self.spec.id}")
        self._model, self._tokenizer = load(str(snap))

    def generate(self, system: str, user: str, max_tokens: int = 2000) -> str:
        self._load()
        from mlx_lm import stream_generate  # type: ignore
        from mlx_lm.sample_utils import make_logits_processors, make_sampler  # type: ignore

        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        try:        # рассуждения вслух не нужны: они съедают время и место в ответе
            prompt = self._tokenizer.apply_chat_template(messages, add_generation_prompt=True, enable_thinking=False)
        except TypeError:
            prompt = self._tokenizer.apply_chat_template(messages, add_generation_prompt=True)
        text, last = "", None
        for last in stream_generate(self._model, self._tokenizer, prompt, max_tokens=max_tokens,
                                    sampler=make_sampler(temp=self.temp, top_p=self.top_p),
                                    logits_processors=(make_logits_processors(
                                        repetition_penalty=self.repetition_penalty, repetition_context_size=64)
                                        if self.repetition_penalty else None)):
            text += last.text
        if last is not None:
            self.stats.append({"prompt_tokens": last.prompt_tokens, "prompt_tps": round(last.prompt_tps, 1),
                               "generation_tokens": last.generation_tokens,
                               "generation_tps": round(last.generation_tps, 1),
                               "peak_memory_gb": round(last.peak_memory, 2), "finish_reason": last.finish_reason})
        return strip_thinking(text)

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from ..models import Word


class AsrBackend(Protocol):
    name: str

    def transcribe(self, wav: Path, glossary: list[str], language: str) -> list[Word]:
        """Вернуть слова с таймкодами (секунды от начала файла)."""
        ...

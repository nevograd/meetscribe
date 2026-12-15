"""Базовые структуры данных. Только стандартная библиотека."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Word:
    start: float
    end: float
    text: str
    prob: float | None = None


@dataclass
class Turn:
    start: float
    end: float
    speaker: str


@dataclass
class Utterance:
    start: float
    end: float
    speaker: str   # ключ спикера: "SELF" или метка кластера ("SPEAKER_00")
    text: str
    track: str     # "mic" | "system"
    # слова реплики со временем и уверенностью модели; только в памяти, в meeting.json не пишутся
    words: list | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict:
        return {
            "start": round(self.start, 2),
            "end": round(self.end, 2),
            "speaker": self.speaker,
            "text": self.text,
            "track": self.track,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Utterance":
        return cls(d["start"], d["end"], d["speaker"], d["text"], d.get("track", "system"))

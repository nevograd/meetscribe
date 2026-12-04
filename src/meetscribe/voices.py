"""База голосов (voices.json) и сопоставление отпечатков.

ТОЛЬКО стандартная библиотека: этот модуль запускается и в Linux-песочнице чата
(для назначения имён), где нет numpy/torch.

«Процент совпадения» — это косинусная близость векторов-отпечатков, а не вероятность.
Пороги в config.toml нужно подобрать на реальных записях.
"""
from __future__ import annotations

import math
import shutil
from dataclasses import dataclass
from pathlib import Path

from .util import nfc, now_iso, read_json, write_json_atomic

VERSION = 1


def _norm(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n else list(v)


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError(f"разная размерность отпечатков: {len(a)} и {len(b)}")
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if not na or not nb:
        return 0.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def _mean(vs: list[list[float]]) -> list[float]:
    n = len(vs)
    return [sum(col) / n for col in zip(*vs)]


def _round(v: list[float]) -> list[float]:
    return [round(float(x), 5) for x in v]


@dataclass
class Match:
    name: str | None        # имя при уверенном совпадении
    score: float            # лучшая близость (даже если ниже порога)
    status: str             # "matched" | "uncertain" | "unknown"
    candidate: str | None   # лучший кандидат (для uncertain/unknown)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "score": round(self.score, 4),
            "status": self.status,
            "candidate": self.candidate,
        }


class NameConflict(Exception):
    """Человек с таким именем уже есть в базе (в args[0] — его имя, как оно записано)."""


class VoiceDB:
    def __init__(self, path: Path, data: dict | None = None):
        self.path = Path(path)
        self.data = data or {"version": VERSION, "people": {}}
        self.data.setdefault("people", {})

    @classmethod
    def load(cls, path: Path) -> "VoiceDB":
        data = read_json(Path(path), None)
        if data is None:
            return cls(path)
        if data.get("version") != VERSION:
            raise ValueError(f"voices.json: неизвестная версия {data.get('version')!r}")
        return cls(path, data)

    def save(self) -> None:
        self.data["updated_at"] = now_iso()
        write_json_atomic(self.path, self.data, indent=1)

    def backup(self) -> Path | None:
        """Копия базы, как она сейчас лежит на диске: <имя>.bak рядом. Перед удалением и объединением людей —
        образцы голоса заново не собрать. Хранится одна, последняя копия."""
        src = Path(self.path)
        if not src.exists():
            return None
        dst = src.with_name(src.name + ".bak")
        shutil.copyfile(src, dst)
        return dst

    @property
    def people(self) -> dict:
        return self.data["people"]

    def names(self) -> list[str]:
        return sorted(self.people)

    def add_sample(
        self,
        name: str,
        embedding: list[float],
        source: str,
        speech_s: float,
        max_samples: int = 20,
    ) -> int:
        """Добавляет отпечаток человеку (создаёт запись, если её нет). Возвращает число образцов."""
        name = self.key(name) or nfc(name)
        person = self.people.setdefault(name, {"centroid": [], "samples": []})
        if person["samples"] and len(person["samples"][0]["embedding"]) != len(embedding):
            raise ValueError("размерность отпечатка не совпадает с уже сохранённой в базе")
        person["samples"].append(
            {
                "embedding": _round(_norm(embedding)),
                "source": source,
                "speech_s": round(speech_s, 1),
                "added_at": now_iso(),
            }
        )
        # Храним самые «содержательные» образцы: больше речи — надёжнее отпечаток.
        if len(person["samples"]) > max_samples:
            person["samples"].sort(key=lambda s: s["speech_s"], reverse=True)
            del person["samples"][max_samples:]
        person["centroid"] = _round(_norm(_mean([s["embedding"] for s in person["samples"]])))
        return len(person["samples"])

    def key(self, name: str) -> str | None:
        """Имя, как оно записано в базе, по имени в любой форме Юникода (см. util.nfc)."""
        if name in self.people:
            return name
        want = nfc(name)
        return next((n for n in self.people if nfc(n) == want), None)

    def remove(self, name: str) -> bool:
        return self.people.pop(self.key(name), None) is not None

    def find(self, name: str) -> str | None:
        """Имя в базе, совпадающее без учёта регистра («иван» -> «Иван»)."""
        want = nfc(name.strip()).casefold()
        return next((n for n in self.people if nfc(n).casefold() == want), None)

    def rename(self, old: str, new: str, merge: bool = False, max_samples: int = 20) -> int:
        """Переименовывает человека. Возвращает число его образцов после переименования.

        Если человек с именем new уже есть: merge=False -> NameConflict, merge=True -> образцы
        объединяются (остаются самые «содержательные», как в add_sample). Объединение необратимо.
        """
        new = nfc(new.strip())
        found = self.key(old)
        if found is None:
            raise KeyError(old)
        old = found
        if not new:
            raise ValueError("пустое имя")
        existing = self.find(new)
        if existing is None or existing == old:           # нового имени нет (или меняется только регистр)
            self.people[new] = self.people.pop(old)
            return len(self.people[new]["samples"])
        if not merge:
            raise NameConflict(existing)
        src, dst = self.people[old], self.people[existing]
        if src["samples"] and dst["samples"] and \
                len(src["samples"][0]["embedding"]) != len(dst["samples"][0]["embedding"]):
            raise ValueError("размерность отпечатков у этих людей разная — объединить нельзя")
        dst["samples"] = sorted(dst["samples"] + src["samples"], key=lambda s: s["speech_s"], reverse=True)[:max_samples]
        dst["centroid"] = _round(_norm(_mean([s["embedding"] for s in dst["samples"]])))
        del self.people[old]
        return len(dst["samples"])

    def summary(self) -> list[dict]:
        """Люди в базе без самих отпечатков: имя, число образцов, сколько речи, когда добавлен последний."""
        out = []
        for name in sorted(self.people, key=str.casefold):
            samples = self.people[name].get("samples", [])
            out.append({
                "name": name,
                "samples": len(samples),
                "speech_s": round(sum(s.get("speech_s", 0.0) for s in samples), 1),
                "last_added": max((s.get("added_at", "") for s in samples), default="") or None,
                "sources": sorted({str(s.get("source", "")).split(":")[0] for s in samples} - {""}),
            })
        return out

    def scores(self, embedding: list[float]) -> dict[str, float]:
        out = {}
        for name, p in self.people.items():
            if p.get("centroid"):
                out[name] = cosine(embedding, p["centroid"])
        return out


def match_clusters(
    db: VoiceDB,
    clusters: dict[str, list[float]],
    match_threshold: float,
    uncertain_threshold: float,
) -> dict[str, Match]:
    """Для каждого кластера (метки спикера) ищет лучшего человека в базе."""
    result: dict[str, Match] = {}
    for label, emb in clusters.items():
        scores = db.scores(emb)
        if not scores:
            result[label] = Match(None, 0.0, "unknown", None)
            continue
        best_name, best = max(scores.items(), key=lambda kv: kv[1])
        if best >= match_threshold:
            result[label] = Match(best_name, best, "matched", best_name)
        elif best >= uncertain_threshold:
            result[label] = Match(None, best, "uncertain", best_name)
        else:
            result[label] = Match(None, best, "unknown", best_name)

    # Неуверенный кандидат не должен дублировать человека, уверенно найденного в другом кластере.
    confident = {m.name for m in result.values() if m.status == "matched"}
    for label, m in list(result.items()):
        if m.status == "uncertain" and m.candidate in confident:
            result[label] = Match(None, m.score, "unknown", m.candidate)
    return result

"""Срок хранения сырых дорожек. Только стандартная библиотека.

mic.wav и system.wav — около 575 МБ на час встречи. Через `[output] raw_keep_days` дней после готовой
стенограммы они удаляются (безвозвратно: в Корзине место не освободилось бы). Остаются общий mp3,
стенограмма (.txt/.json) и отпечатки спикеров. Заново распознать встречу другой моделью или заново
разделить спикеров после этого нельзя — поэтому удаляем только там, где всё уже получилось:

- сессия обработана (status.json: done), есть <имя>.json и непустой <имя>.mp3;
- с момента обработки (`processed_at` в <имя>.json) прошло не меньше raw_keep_days суток;
- в папке сессии нет файла `.keep` (так владелец оставляет дорожки конкретной встречи насовсем).

Необработанные, упавшие и отменённые сессии не трогаем: там сырые дорожки — единственная копия звука.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from .status import read_status
from .util import read_json

RAW = ("mic.wav", "system.wav")
KEEP_MARK = ".keep"
MIN_MP3_BYTES = 1024


def _processed_at(session_dir: Path) -> datetime | None:
    meeting = read_json(session_dir / f"{session_dir.name}.json", None)
    if not isinstance(meeting, dict):
        return None
    try:
        when = datetime.fromisoformat(str(meeting.get("processed_at")))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def candidates(rec_dir: Path, keep_days: float, now: datetime | None = None, exclude: set[str] | None = None) -> list[dict]:
    """Что пора удалить: [{"session", "dir", "files": [Path], "bytes", "processed_at", "age_days"}], старые первыми."""
    rec_dir = Path(rec_dir)
    if keep_days <= 0 or not rec_dir.is_dir():
        return []
    now = now or datetime.now().astimezone()
    out = []
    for sd in sorted(rec_dir.iterdir()):
        if not sd.is_dir() or sd.name.startswith((".", "_")) or sd.name in (exclude or ()):
            continue
        files = [sd / name for name in RAW if (sd / name).is_file()]
        if not files or (sd / KEEP_MARK).exists():
            continue
        if read_status(sd).get("state") != "done":
            continue
        mp3 = sd / f"{sd.name}.mp3"
        if not mp3.is_file() or mp3.stat().st_size < MIN_MP3_BYTES:
            continue                                   # без mp3 сырые дорожки — единственный звук встречи
        when = _processed_at(sd)
        if when is None or now - when < timedelta(days=keep_days):
            continue
        out.append({"session": sd.name, "dir": sd, "files": files, "bytes": sum(f.stat().st_size for f in files),
                    "processed_at": when.isoformat(timespec="seconds"),
                    "age_days": round((now - when).total_seconds() / 86400, 1)})
    return out


def sweep(rec_dir: Path, keep_days: float, now: datetime | None = None, exclude: set[str] | None = None,
          log: Callable[[str], None] = print) -> list[dict]:
    """Удаляет сырые дорожки, срок которых вышел. Возвращает то же, что candidates, для удалённого."""
    done = []
    for item in candidates(rec_dir, keep_days, now, exclude):
        removed = []
        for f in item["files"]:
            try:
                f.unlink()
                removed.append(f.name)
            except OSError as e:
                log(f"{item['session']}: не удалось удалить {f.name}: {e}")
        if removed:
            log(f"{item['session']}: срок хранения сырых дорожек вышел ({item['age_days']} дн. после обработки) — "
                f"удалены {', '.join(removed)}, {item['bytes'] / 1e6:.0f} МБ; mp3 и стенограмма на месте")
            done.append(item)
    return done

"""Пиковый уровень дорожки, которая ещё пишется. Только стандартная библиотека.

Внешний конвертер для этого не годится: у недописанного WAV длина в заголовке нулевая. Читаем заголовок сами
и берём все сэмплы от начала данных до текущего конца файла.
"""
from __future__ import annotations

import array
import math
import struct
import sys
from pathlib import Path

# Мёртвый микрофон (закрытая крышка MacBook, не тот вход) — цифровая тишина: пик в пределах 1–2 младших
# разрядов, то есть −90…−84 дБ. Живой микрофон даже в тишине даёт шум заметно выше −80 дБ.
MIC_SILENCE_DB = -80.0
# В дорожке приложения вместо нулей бывает шум на уровне −90…−80 дБ; речь — выше −40 дБ.
SYSTEM_SILENCE_DB = -60.0
FLOOR_DB = -120.0


def _layout(head: bytes) -> tuple[int, int, int, int, int] | None:
    """(код формата, каналов, частота, бит, смещение данных) или None, если это не WAV."""
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    pos, fmt = 12, None
    while pos + 8 <= len(head):
        cid = head[pos:pos + 4]
        size = struct.unpack("<I", head[pos + 4:pos + 8])[0]
        if cid == b"fmt " and pos + 24 <= len(head):
            tag, ch, rate, _, _, bits = struct.unpack("<HHIIHH", head[pos + 8:pos + 24])
            if tag == 0xFFFE and pos + 34 <= len(head):      # WAVE_FORMAT_EXTENSIBLE: настоящий код в SubFormat
                tag = struct.unpack("<H", head[pos + 32:pos + 34])[0]
            fmt = (tag, ch, rate, bits)
        elif cid == b"data":
            return (*fmt, pos + 8) if fmt else None
        pos += 8 + size + (size & 1)
    return None


def peak_db(path: Path, tail_s: float = 120.0) -> float | None:
    """Пик в дБ относительно полной шкалы по последним tail_s секундам. None — файла нет или формат незнаком."""
    try:
        with open(path, "rb") as f:
            lay = _layout(f.read(4096))
            if lay is None:
                return None
            tag, ch, rate, bits, off = lay
            code = {(1, 16): "h", (1, 32): "i", (3, 32): "f"}.get((tag, bits))
            if code is None or ch < 1:
                return None
            frame = ch * bits // 8
            f.seek(0, 2)
            n = (f.tell() - off) // frame * frame
            if n <= 0:
                return FLOOR_DB
            take = min(n, int(tail_s * rate) * frame)
            f.seek(off + n - take)
            raw = f.read(take)
    except OSError:
        return None
    a = array.array(code)
    a.frombytes(raw[: len(raw) // a.itemsize * a.itemsize])
    if sys.byteorder == "big":
        a.byteswap()
    if not a:
        return FLOOR_DB
    peak = max(max(a), -min(a))
    full = 1.0 if code == "f" else float(1 << (bits - 1))
    if not (peak > 0) or not math.isfinite(peak):
        return FLOOR_DB
    return round(max(FLOOR_DB, 20 * math.log10(peak / full)), 1)


def track_sizes(session_dir: Path) -> dict[str, int | None]:
    """Размеры файлов дорожек в байтах (None — файла нет). Пока идёт запись, оба файла растут непрерывно,
    даже в тишине (замер 04.12.2026: дозапись не реже раза в 0,2 с) — по остановке роста Watcher видит зависание."""
    out: dict[str, int | None] = {}
    for t in ("mic", "system"):
        try:
            out[t] = (Path(session_dir) / f"{t}.wav").stat().st_size
        except OSError:
            out[t] = None
    return out


def session_levels(session_dir: Path, tail_s: float = 120.0) -> dict[str, float | None]:
    """Пики обеих дорожек по последним tail_s секундам: {"mic": дБ | None, "system": ...}."""
    session_dir = Path(session_dir)
    return {t: peak_db(session_dir / f"{t}.wav", tail_s) for t in ("mic", "system")}

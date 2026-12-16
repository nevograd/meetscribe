"""Работа со звуком: вызовы внешнего конвертера."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path


class AudioError(RuntimeError):
    pass


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise AudioError(f"{cmd[0]} завершился с кодом {p.returncode}: {p.stderr[-500:]}")
    return p


# Выравнивание громкости для распознавания ([asr] normalize): мягкий срез низких частот (гул, удары по столу)
# и один из двух способов подтянуть тихую речь. Шум не давится: модели распознавания это чаще вредит.
#   loudnorm   — общая громкость дорожки приводится к одному уровню (тихая запись целиком становится громче);
#   dynaudnorm — громкость выравнивается по ходу записи (тихий участник подтягивается к громкому).
NORMALIZE = {
    "loudnorm": "highpass=f=70,loudnorm=I=-20:TP=-2:LRA=11",
    "dynaudnorm": "highpass=f=70,dynaudnorm=f=300:g=15:p=0.9:m=8",
}


def to_asr_wav(src: Path, dst: Path, normalize: str = "off", start_s: float | None = None,
               length_s: float | None = None) -> None:
    """Любой вход -> WAV 16 кГц, моно, 16 бит. normalize — выравнивание громкости (NORMALIZE) в этой копии;
    исходный файл не меняется. start_s и length_s — взять только отрезок (для бенчмарка)."""
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if start_s is not None:
        cmd += ["-ss", f"{max(start_s, 0.0):.2f}"]
    if length_s is not None:
        cmd += ["-t", f"{length_s:.2f}"]
    cmd += ["-i", str(src)]
    if normalize and normalize != "off":
        if normalize not in NORMALIZE:
            raise AudioError(f"неизвестный способ выравнивания громкости {normalize!r}. Есть: {', '.join(NORMALIZE)}")
        cmd += ["-af", "aformat=channel_layouts=mono," + NORMALIZE[normalize]]
    _run(cmd + ["-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)])


def duration_s(path: Path) -> float:
    p = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    try:
        return float(p.stdout.strip())
    except ValueError:
        return 0.0


def max_volume_db(path: Path) -> float:
    """Пиковая громкость дорожки в дБ (-120 для полной тишины)."""
    p = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    m = re.search(r"max_volume:\s*(-?[0-9.]+|-inf)\s*dB", p.stderr)
    if not m or m.group(1) == "-inf":
        return -120.0
    return float(m.group(1))


def cut_mp3(src: Path, dst: Path, start_s: float, duration_s: float, bitrate: str = "96k") -> None:
    """Вырезает кусок в моно-MP3 (фрагменты речи для окна «Кто это?»)."""
    _run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(start_s, 0.0):.2f}", "-t", f"{duration_s:.2f}",
          "-i", str(src), "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", bitrate, str(dst)])


def mix_to_mp3(tracks: list[Path], dst: Path, bitrate: str = "96k") -> None:
    """Сводит дорожки в один моно-MP3 для архива и прослушивания."""
    if not tracks:
        raise AudioError("нет дорожек для MP3")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for t in tracks:
        cmd += ["-i", str(t)]
    if len(tracks) == 1:
        cmd += ["-ac", "1"]
    else:
        ins = "".join(f"[{i}:a]aformat=sample_rates=16000:channel_layouts=mono[a{i}];" for i in range(len(tracks)))
        mix = "".join(f"[a{i}]" for i in range(len(tracks)))
        cmd += ["-filter_complex", f"{ins}{mix}amix=inputs={len(tracks)}:normalize=0:duration=longest[out]",
                "-map", "[out]", "-ac", "1"]
    cmd += ["-c:a", "libmp3lame", "-b:a", bitrate, str(dst)]
    _run(cmd)

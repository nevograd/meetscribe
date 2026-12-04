"""Загрузка config.toml в типизированные секции."""
from __future__ import annotations

import os
from dataclasses import MISSING, dataclass, field, fields
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore


@dataclass
class PathsCfg:
    recordings: str = "../recordings"
    voices: str = "../voices/voices.json"


@dataclass
class AppCfg:
    owner_name: str = ""
    bundle_id: str = ""
    title_regex: str = ""
    exclude_title_regex: str = ""
    min_width: int = 300
    min_height: int = 200
    require_on_screen: bool = False
    layer: int = 0


@dataclass
class RecorderCfg:
    binary: str = "audiorec"
    sample_rate: int = 16000
    extra_args: list[str] = field(default_factory=list)


@dataclass
class WatchCfg:
    poll_s: float = 2.0
    start_after_polls: int = 3
    stop_after_s: float = 20.0
    min_duration_s: float = 30.0
    max_duration_s: float = 4 * 3600.0
    auto_record: bool = True
    auto_process: bool = True
    level_check_after_s: float = 45.0
    # захват завис: файл дорожки не растёт столько секунд при живом рекордере — запись перезапускается; 0 — не следить
    hang_after_s: float = 15.0
    defer_processing_while_recording: bool = True


DEFAULT_HALLUCINATIONS = [
    "субтитры сделал",
    "субтитры создавал",
    "субтитры подогнал",
    "редактор субтитров",
    "корректор а.",
    "продолжение следует",
    "спасибо за просмотр",
    "подписывайтесь на канал",
    "dimatorzok",
]


@dataclass
class AsrCfg:
    backend: str = "whisper_mlx"
    model: str = "mlx-community/whisper-large-v3-turbo"
    language: str = "ru"
    min_track_db: float = -55.0
    glossary: list[str] = field(default_factory=list)
    # замены после распознавания, для любой модели: [{"to": "8Wave", "from": ["эйт-вейв", "эйтвэйв"]}] (replacements.py)
    replacements: list[dict] = field(default_factory=list)
    hallucination_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_HALLUCINATIONS))


@dataclass
class DiarCfg:
    model: str = "pyannote/speaker-diarization-community-1"
    device: str = "mps"
    num_speakers: int = 0
    min_speakers: int = 0
    max_speakers: int = 0


@dataclass
class SpeakersCfg:
    self_name: str = "Я"
    match_threshold: float = 0.65
    uncertain_threshold: float = 0.50
    min_enroll_speech_s: float = 15.0
    min_person_speech_s: float = 10.0
    # фрагмент спикера с малой речью ближе этого к реплике другого — её часть (merge.absorb_low_speech); 0 — не трогать
    glue_low_speech_s: float = 1.0
    max_samples_per_person: int = 20


@dataclass
class OutputCfg:
    mp3_bitrate: str = "96k"
    delete_raw: bool = False
    # через сколько суток после готовой стенограммы удалять mic.wav/system.wav (retention.py); 0 — хранить всегда
    raw_keep_days: int = 0
    utterance_gap_s: float = 2.5
    dedupe_bleed: bool = True


@dataclass
class Config:
    root: Path
    paths: PathsCfg = field(default_factory=PathsCfg)
    app: AppCfg = field(default_factory=AppCfg)
    recorder: RecorderCfg = field(default_factory=RecorderCfg)
    watch: WatchCfg = field(default_factory=WatchCfg)
    asr: AsrCfg = field(default_factory=AsrCfg)
    diarization: DiarCfg = field(default_factory=DiarCfg)
    speakers: SpeakersCfg = field(default_factory=SpeakersCfg)
    output: OutputCfg = field(default_factory=OutputCfg)

    @property
    def recordings_dir(self) -> Path:
        return (self.root / self.paths.recordings).resolve()

    @property
    def voices_path(self) -> Path:
        return (self.root / self.paths.voices).resolve()

    @property
    def models_state_path(self) -> Path:
        """Какие модели распознавания прошли проверочный прогон (`meetscribe compare`)."""
        return self.root / "models_checked.json"


_SECTIONS = {
    "paths": PathsCfg,
    "app": AppCfg,
    "recorder": RecorderCfg,
    "watch": WatchCfg,
    "asr": AsrCfg,
    "diarization": DiarCfg,
    "speakers": SpeakersCfg,
    "output": OutputCfg,
}


def _build(cls: type, data: dict[str, Any], where: str, files: str = "config.toml"):
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"{files}: неизвестные ключи в [{where}]: {sorted(unknown)}")
    return cls(**data)


def local_config_path(path: Path) -> Path:
    """Личный файл рядом с конфигом: config.toml -> config.local.toml.

    В нём то, что не должно попадать в git: приложение для встреч, термины, словарь замен, своё имя.
    Его значения перекрывают config.toml по ключам. Образец — config.local.example.toml.
    """
    path = Path(path)
    return path.with_name(f"{path.stem}.local{path.suffix}")


def _read_toml(path: Path) -> dict[str, Any]:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    unknown = set(raw) - set(_SECTIONS)
    if unknown:
        raise ValueError(f"{path.name}: неизвестные секции {sorted(unknown)}")
    return raw


def default_config_path() -> Path:
    env = os.environ.get("MEETSCRIBE_CONFIG")
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parents[2] / "config.toml"


def load_config(path: Path | None = None) -> Config:
    path = Path(path) if path else default_config_path()
    raw: dict[str, Any] = _read_toml(path) if path.exists() else {}
    files = path.name
    local = local_config_path(path)
    if local.exists():                                   # личные настройки перекрывают общие по ключам
        files = f"{path.name} / {local.name}"
        for section, values in _read_toml(local).items():
            raw[section] = {**raw.get(section, {}), **values}
    kwargs = {name: _build(cls, raw.get(name, {}), name, files) for name, cls in _SECTIONS.items()}
    return Config(root=path.resolve().parent, **kwargs)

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
    # глоссарий — термины, варианты «как слышится», имена (glossary.py); личный, лежит рядом с базой голосов
    glossary: str = "../voices/glossary.yaml"


@dataclass
class AppCfg:
    """Одно приложение для встреч: таблица [apps.<key>] — как его узнать и какое окно считать встречей."""
    key: str = ""                 # имя таблицы; в самой таблице не пишется
    name: str = ""                # как называть в настройках, стенограмме и списке встреч; пусто — owner_name
    owner_name: str = ""          # имя приложения, как в списке окон
    bundle_id: str = ""           # по нему рекордер берёт звук только этого приложения
    title_regex: str = ""
    exclude_title_regex: str = ""
    min_width: int = 300
    min_height: int = 200
    require_on_screen: bool = False
    layer: int = 0
    enabled: bool = True          # выключенное приложение автозапись не запускает

    @property
    def title(self) -> str:
        return self.name or self.owner_name or self.key

    @property
    def configured(self) -> bool:
        return bool(self.owner_name and self.bundle_id)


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
    hang_after_s: float = 5.0
    # обе дорожки в тишине столько секунд (окно встречи при этом может оставаться) — запись останавливается; 0 — не следить
    silence_stop_s: float = 600.0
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
    backend: str = "gigaam"          # Whisper — только для сравнения моделей (config_edit.BENCH_ONLY)
    model: str = "mlx-community/whisper-large-v3-turbo"
    language: str = "ru"
    min_track_db: float = -55.0
    # выравнивание громкости в копии звука для распознавания: off | loudnorm | dynaudnorm (audio.NORMALIZE).
    # Диаризация и отпечатки голосов считаются по невыровненному звуку — как у образцов в базе голосов
    normalize: str = "off"
    # подсветка терминов глоссария при распознавании (только GigaAM, asr/bias.py): off | canonical | aliases | both;
    # вес — прибавка к оценке термина целиком (логарифм вероятности). Включать — по бенчмарку (`bench`, gigaam+bias)
    bias: str = "off"
    bias_weight: float = 3.0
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
    # спикер опознан, но близость голоса ниже этого — «не уверен»: отметка в отчёте о качестве, в итогах
    # исполнитель пишется как «вероятно Имя» (quality.py, minutes_v2.py). На стенограмму не влияет
    weak_voice_threshold: float = 0.70


@dataclass
class OutputCfg:
    mp3_bitrate: str = "96k"
    delete_raw: bool = False
    # через сколько суток после готовой стенограммы удалять mic.wav/system.wav (retention.py); 0 — хранить всегда
    raw_keep_days: int = 0
    # рядом со стенограммой — <имя>.quality.json: в каких репликах программа не уверена (quality.py)
    quality_report: bool = True
    utterance_gap_s: float = 2.5
    dedupe_bleed: bool = True


@dataclass
class SummaryCfg:
    """Итоги встречи отдельным файлом (minutes.py)."""
    enabled: bool = False             # писать итоги сами после каждой готовой стенограммы
    # кто пишет: "local" — модель на этом Mac; "claude" — внешняя программа, "openai" и "deepseek" — внешние
    # службы (у всех трёх текст стенограммы уходит наружу)
    backend: str = "local"
    claude_binary: str = "claude"     # имя или путь программы
    claude_model: str = "sonnet"      # пусто — модель, выбранная в самой программе
    # Службы: модель и адрес; ключ доступа — в связке ключей macOS (keys.py), в файлах настроек его нет.
    # Имена моделей — из документации служб на 08.12.2026; они меняются, поэтому правятся в настройках.
    openai_model: str = "gpt-6.2-sol"
    openai_base_url: str = "https://api.openai.com/v1"
    deepseek_model: str = "deepseek-v4-pro"
    deepseek_base_url: str = "https://api.deepseek.com"
    timeout_s: float = 900.0
    min_words: int = 40               # в стенограмме меньше слов — итоги писать не из чего
    # Как пишутся итоги: "classic" — модель пересказывает стенограмму сама (minutes.compose);
    # "v2" — модель выписывает пункты с цитатами, код проверяет их по тексту и собирает разделы (minutes_v2.py).
    # Сбой режима v2 возвращает обычные итоги.
    mode: str = "classic"
    chunk_words: int = 1200           # v2: часть стенограммы для одного запроса, слов (около 6 минут разговора)
    overlap: int = 3                  # v2: сколько реплик предыдущей части показывается для понимания
    quote_score: float = 0.85         # v2: цитата найдена, если сходство с текстом части не ниже
    duplicate_score: float = 0.80     # v2: пункты с таким сходством формулировок — один и тот же пункт
    # v2: у повторяющейся встречи (то же название) показывать задачи и вопросы прошлого раза
    continuity: bool = False
    # Модель на этом Mac поменьше — на случай, когда основной не хватает памяти (имя из каталога моделей или
    # путь к папке). Пусто — запасной нет. Сама не скачивается: только `meetscribe models download`
    local_fallback_model: str = ""
    # Отдавать ли внешнему способу (программе или службе) термины и имена из глоссария: в нём настоящие рабочие
    # названия и имена коллег — решает владелец. Модели на этом Mac список отдаётся всегда.
    share_glossary: bool = False


@dataclass
class LlmFixCfg:
    """Проход локальной языковой модели по готовой стенограмме: она возвращает только список правок
    «слово -> термин из глоссария» (postprocess/llm_fix.py). Таблица [postprocess.llm]."""
    enabled: bool = False
    backend: str = "mlx"              # mlx — модель на этом Mac (mlx-lm); server — локальный сервер на этом же Mac
    model: str = ""                   # пусто — модель, которой пишутся итоги (modelstore.SUMMARY_MODEL)
    base_url: str = "http://127.0.0.1:11434/v1"   # для backend = "server"; адрес — только этого Mac
    block_s: float = 300.0            # реплики отдаются модели блоками примерно такой длины, секунд
    overlap: int = 3                  # сколько реплик предыдущего блока показывается для контекста
    min_words: int = 4                # реплики короче в модель не отправляются
    min_score: float = 0.5            # правка, где слово совсем не похоже на термин по звучанию, отклоняется
    timeout_s: float = 600.0


@dataclass
class PostprocessCfg:
    """Правка терминов в готовых репликах по глоссарию (postprocess/). Таблица [postprocess]."""
    glossary_enabled: bool = True     # точные варианты и созвучие; выключено — текст остаётся как распознан
    fuzzy_threshold: float = 0.84     # созвучие с термином не ниже — заменяем сами; 1 — только точные варианты
    ask_threshold: float = 0.70       # от этого и до fuzzy_threshold — не заменяем, а спрашиваем владельца
    fuzzy_min_len: int = 5            # термины короче по созвучию не ищутся (слишком много совпадений)
    # правила второй очереди: короткий вариант — только точно, обычное слово вариантом не считается, имена
    # участников встречи не трогаются и подсказываются языковой модели. Сбой — правка по прежним правилам
    glossary_v2: bool = False
    llm: LlmFixCfg = field(default_factory=LlmFixCfg)


@dataclass
class QueueCfg:
    """Очередь тяжёлых шагов обработки: память и идущая встреча (stages.py, daemon.py). Таблица [queue]."""
    # чего ждут тяжёлые шаги: "meeting" — пока идёт встреча (запись или окно встречи);
    # "apps" — пока у приложений для встреч вообще есть окна
    wait_for: str = "meeting"
    # встреча началась посреди шага: "interrupt" — шаг прерывается и повторится после встречи (готовые шаги
    # сохранены); "finish" — шаг дорабатывает, следующий ждёт
    on_meeting: str = "interrupt"
    reserve_gb: float = 0.5           # столько памяти должно остаться свободной сверх нужного шагу
    # сколько минут ждать свободной памяти; потом шаг запускается с записью в журнале. 0 — ждать сколько угодно
    max_wait_min: float = 30.0
    isolate: bool = True              # распознавание и диаризация — отдельными процессами: память возвращается системе


@dataclass
class Config:
    root: Path
    paths: PathsCfg = field(default_factory=PathsCfg)
    apps: list[AppCfg] = field(default_factory=list)
    recorder: RecorderCfg = field(default_factory=RecorderCfg)
    watch: WatchCfg = field(default_factory=WatchCfg)
    asr: AsrCfg = field(default_factory=AsrCfg)
    diarization: DiarCfg = field(default_factory=DiarCfg)
    speakers: SpeakersCfg = field(default_factory=SpeakersCfg)
    output: OutputCfg = field(default_factory=OutputCfg)
    summary: SummaryCfg = field(default_factory=SummaryCfg)
    postprocess: PostprocessCfg = field(default_factory=PostprocessCfg)
    queue: QueueCfg = field(default_factory=QueueCfg)

    @property
    def recordings_dir(self) -> Path:
        return (self.root / self.paths.recordings).resolve()

    @property
    def voices_path(self) -> Path:
        return (self.root / self.paths.voices).resolve()

    @property
    def glossary_path(self) -> Path:
        return (self.root / Path(self.paths.glossary).expanduser()).resolve()

    @property
    def active_apps(self) -> list[AppCfg]:
        """Приложения, по окнам которых начинается запись: включённые и с заданными owner_name и bundle_id."""
        return [a for a in self.apps if a.enabled and a.configured]

    def app_by_key(self, key: str) -> AppCfg | None:
        return next((a for a in self.apps if a.key == key), None)

    @property
    def models_state_path(self) -> Path:
        """Какие модели распознавания прошли проверочный прогон (`meetscribe compare`)."""
        return self.root / "models_checked.json"


LEGACY_APP_KEY = "main"       # под этим именем читается старая секция [app] (один формат до списка приложений)

_SECTIONS = {
    "paths": PathsCfg,
    "recorder": RecorderCfg,
    "watch": WatchCfg,
    "asr": AsrCfg,
    "diarization": DiarCfg,
    "speakers": SpeakersCfg,
    "output": OutputCfg,
    "summary": SummaryCfg,
    "postprocess": PostprocessCfg,
    "queue": QueueCfg,
}
# вложенные таблицы: [postprocess.llm] -> PostprocessCfg.llm
_NESTED = {("postprocess", "llm"): LlmFixCfg}


def _build(cls: type, data: dict[str, Any], where: str, files: str = "config.toml"):
    known = {f.name for f in fields(cls)} - ({"key"} if cls is AppCfg else set())
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"{files}: неизвестные ключи в [{where}]: {sorted(unknown)}")
    data = dict(data)
    for (section, key), sub in _NESTED.items():
        if section == where and key in data:
            if not isinstance(data[key], dict):
                raise ValueError(f"{files}: [{where}.{key}] должна быть таблицей")
            data[key] = _build(sub, data[key], f"{where}.{key}", files)
    return cls(**data)


def local_config_path(path: Path) -> Path:
    """Личный файл рядом с конфигом: config.toml -> config.local.toml.

    В нём то, что не должно попадать в git: приложения для встреч, термины, словарь замен, своё имя.
    Его значения перекрывают config.toml по ключам (у приложений — по ключам каждой таблицы [apps.<имя>]).
    Образец — config.local.example.toml.
    """
    path = Path(path)
    return path.with_name(f"{path.stem}.local{path.suffix}")


def _read_toml(path: Path) -> dict[str, Any]:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    unknown = set(raw) - set(_SECTIONS) - {"app", "apps"}
    if unknown:
        raise ValueError(f"{path.name}: неизвестные секции {sorted(unknown)}")
    return raw


def _merge(raw: dict[str, Any], over: dict[str, Any]) -> None:
    """Накладывает личный файл на общий: по ключам секций, а у [apps.<имя>] — по ключам каждой таблицы."""
    for section, values in over.items():
        base = dict(raw.get(section, {}))
        if section == "apps":
            for key, table in values.items():
                old = base.get(key, {})
                base[key] = {**old, **table} if isinstance(old, dict) and isinstance(table, dict) else table
        else:
            for key, value in values.items():
                old = base.get(key)                   # вложенная таблица ([postprocess.llm]) — тоже по ключам
                base[key] = {**old, **value} if isinstance(old, dict) and isinstance(value, dict) else value
        raw[section] = base


def _build_apps(raw: dict[str, Any], files: str) -> list[AppCfg]:
    """Таблицы [apps.<имя>] в порядке файла. Старая секция [app] читается как одно приложение (миграция формата)."""
    tables = raw.get("apps", {})
    if not isinstance(tables, dict):
        raise ValueError(f"{files}: [apps] — это таблицы [apps.<имя>], а не {type(tables).__name__}")
    tables = dict(tables)
    legacy = raw.get("app") or {}
    _build(AppCfg, legacy, "app", files)                             # опечатка в ключе — ошибка и в старой секции
    if legacy.get("owner_name") or legacy.get("bundle_id"):          # пустая [app] — «приложение не задано»
        if LEGACY_APP_KEY in tables:
            raise ValueError(f"{files}: есть и старая секция [app], и [apps.{LEGACY_APP_KEY}] — оставьте одну")
        tables = {LEGACY_APP_KEY: legacy, **tables}
    out = []
    for key, data in tables.items():
        if not isinstance(data, dict):
            raise ValueError(f"{files}: [apps.{key}] должна быть таблицей")
        app = _build(AppCfg, data, f"apps.{key}", files)
        app.key = key
        out.append(app)
    return out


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
        _merge(raw, _read_toml(local))
    kwargs = {name: _build(cls, raw.get(name, {}), name, files) for name, cls in _SECTIONS.items()}
    q = kwargs["queue"]
    if q.wait_for not in ("meeting", "apps") or q.on_meeting not in ("interrupt", "finish"):
        raise ValueError(f"{files}: [queue] wait_for — meeting или apps, on_meeting — interrupt или finish")
    if kwargs["asr"].normalize not in ("off", "loudnorm", "dynaudnorm"):
        raise ValueError(f"{files}: [asr] normalize — off, loudnorm или dynaudnorm")
    sm, sp = kwargs["summary"], kwargs["speakers"]
    if sm.mode not in ("classic", "v2"):
        raise ValueError(f"{files}: [summary] mode — classic или v2")
    if not (200 <= sm.chunk_words <= 3000) or not (0 <= sm.overlap <= 10):
        raise ValueError(f"{files}: [summary] chunk_words — от 200 до 3000 слов, overlap — от 0 до 10 реплик")
    for key in ("quote_score", "duplicate_score"):
        if not (0.5 <= getattr(sm, key) <= 1.0):
            raise ValueError(f"{files}: [summary] {key} — от 0.5 до 1")
    if not (0.0 <= sp.weak_voice_threshold <= 1.0):
        raise ValueError(f"{files}: [speakers] weak_voice_threshold — от 0 до 1")
    return Config(root=path.resolve().parent, apps=_build_apps(raw, files), **kwargs)

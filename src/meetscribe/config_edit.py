"""Правка отдельных ключей config.toml с сохранением комментариев. Только стандартная библиотека
(кроме tomli на Python 3.10).

Настройки приложения пишут конфиг через `meetscribe config set`. Менять можно только ключи из EDITABLE
и выключатель приложения для встреч (`apps.<имя>.enabled`), и каждое значение проверяется: bundle ID
приложения встреч и правило окна подбираются вручную и проверяются на звонке, их окно настроек только показывает.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore

from . import replacements as repl
from .config import LEGACY_APP_KEY, local_config_path
from .util import nfc, write_text_atomic

# Whisper берёт из подсказки только последние ~224 токена: длинный список терминов молча обрезается с начала.
GLOSSARY_MAX_TERMS = 60
GLOSSARY_MAX_TERM_LEN = 40
GLOSSARY_MAX_CHARS = 600
ASR_BACKENDS = ("whisper_mlx", "parakeet", "gigaam")        # те же, что в modelstore.MODELS (сверяет тест)
BENCH_ONLY = ("whisper_mlx",)        # только для сравнения моделей: для встреч не выбирается (modelstore, selectable)


class ConfigEditError(Exception):
    pass


def _check_text(dotted: str, value) -> str:
    if not isinstance(value, str):
        raise ConfigEditError(f"{dotted}: ожидается строка")
    value = nfc(value.strip())                              # из приложения «й» и «ё» приходят разложенными
    if not value:
        raise ConfigEditError(f"{dotted}: пустое значение")
    if any(ord(c) < 32 for c in value):
        raise ConfigEditError(f"{dotted}: в значении есть управляющие символы")
    return value


def _check_bool(dotted: str, value) -> bool:
    if not isinstance(value, bool):
        raise ConfigEditError(f"{dotted}: ожидается true или false")
    return value


RAW_KEEP_MAX_DAYS = 3650


SUMMARY_MODES = ("classic", "v2")


def _check_summary_mode(dotted: str, value) -> str:
    value = _check_text(dotted, value)
    if value not in SUMMARY_MODES:
        raise ConfigEditError(f"{dotted}: можно classic (обычные итоги) или v2 (каждый пункт проверяется цитатой)")
    return value


NORMALIZE_MODES = ("off", "loudnorm", "dynaudnorm")           # те же, что в audio.NORMALIZE, и «выключено»


def _check_bias(dotted: str, value) -> str:
    from .asr.bias import MODES

    if isinstance(value, bool):                            # выключатель в окне настроек: «вкл» — правильные написания
        return "canonical" if value else "off"
    value = _check_text(dotted, value)
    if value.lower() in ("true", "false"):                 # то же из командной строки (так шлёт и окно настроек)
        return "canonical" if value.lower() == "true" else "off"
    if value not in MODES:
        raise ConfigEditError(f"{dotted}: можно {', '.join(MODES)}")
    return value


def _check_bias_weight(dotted: str, value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ConfigEditError(f"{dotted}: нужно число") from None
    if isinstance(value, bool) or not 0.5 <= number <= 10:
        raise ConfigEditError(f"{dotted}: от 0.5 до 10")
    return number


def _check_normalize(dotted: str, value) -> str:
    if isinstance(value, bool):                            # выключатель в окне настроек: «вкл» — способ по умолчанию
        return "dynaudnorm" if value else "off"
    value = _check_text(dotted, value)
    if value.lower() in ("true", "false"):                 # то же из командной строки
        return "dynaudnorm" if value.lower() == "true" else "off"
    if value not in NORMALIZE_MODES:
        raise ConfigEditError(f"{dotted}: можно {', '.join(NORMALIZE_MODES)}")
    return value


def _check_share(dotted: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigEditError(f"{dotted}: ожидается число от 0 до 1")
    if not 0 <= value <= 1:
        raise ConfigEditError(f"{dotted}: от 0 до 1 (0,7 — это 70%)")
    return round(float(value), 3)


def _check_optional_model(dotted: str, value) -> str:
    """Имя модели или пустая строка («не задано»)."""
    if isinstance(value, str) and not value.strip():
        return ""
    return _check_model_name(dotted, value)


def _check_days(dotted: str, value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigEditError(f"{dotted}: ожидается целое число дней")
    if not 0 <= value <= RAW_KEEP_MAX_DAYS:
        raise ConfigEditError(f"{dotted}: от 0 (хранить всегда) до {RAW_KEEP_MAX_DAYS} дней")
    return value


def _check_backend(dotted: str, value) -> str:
    value = _check_text(dotted, value)
    if value not in ASR_BACKENDS:
        raise ConfigEditError(f"{dotted}: неизвестная модель {value!r}. Можно: {', '.join(ASR_BACKENDS)}")
    if value in BENCH_ONLY:
        usable = ", ".join(b for b in ASR_BACKENDS if b not in BENCH_ONLY)
        raise ConfigEditError(f"{dotted}: {value} — только для сравнения моделей (meetscribe bench, compare); "
                              f"для встреч: {usable}")
    return value


SUMMARY_BACKENDS = ("claude", "openai", "deepseek", "local")   # те же, что в minutes.BACKENDS (сверяет тест)
MODEL_NAME = re.compile(r"[A-Za-z0-9._:/@\[\]-]{1,100}")      # имя модели у службы: без пробелов и кавычек


def _check_summary_backend(dotted: str, value) -> str:
    value = _check_text(dotted, value)
    if value not in SUMMARY_BACKENDS:
        raise ConfigEditError(f"{dotted}: неизвестный способ {value!r}. Можно: {', '.join(SUMMARY_BACKENDS)}")
    return value


def _check_model_name(dotted: str, value) -> str:
    if not isinstance(value, str):
        raise ConfigEditError(f"{dotted}: ожидается строка")
    value = value.strip()
    if not value and dotted == "summary.claude_model":      # пусто — модель, выбранная в самой программе
        return ""
    if not MODEL_NAME.fullmatch(value):
        raise ConfigEditError(f"{dotted}: имя модели — латинские буквы, цифры и знаки ._:/@[]- без пробелов, "
                              "до 100 знаков")
    return value


def _check_base_url(dotted: str, value) -> str:
    from .minutes import MinutesError, base_url

    try:
        return base_url(_check_text(dotted, value))
    except MinutesError as e:
        raise ConfigEditError(f"{dotted}: {e}") from e


def _check_glossary(dotted: str, value) -> list[str]:
    if not isinstance(value, list):
        raise ConfigEditError(f"{dotted}: ожидается список терминов")
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ConfigEditError(f"{dotted}: термин должен быть строкой, а не {type(item).__name__}")
        term = nfc(" ".join(item.split()))                  # лишние пробелы и переводы строк — в один пробел
        if not term:
            continue
        if any(ord(c) < 32 for c in term):
            raise ConfigEditError(f"{dotted}: в термине {term!r} есть управляющие символы")
        if len(term) > GLOSSARY_MAX_TERM_LEN:
            raise ConfigEditError(f"{dotted}: термин «{term[:20]}…» длиннее {GLOSSARY_MAX_TERM_LEN} знаков — "
                                  "это список слов, а не фраз")
        if term.casefold() in seen:                         # «melon» и «Melon» — один термин, оставляем первый
            continue
        seen.add(term.casefold())
        out.append(term)
    if len(out) > GLOSSARY_MAX_TERMS:
        raise ConfigEditError(f"{dotted}: терминов {len(out)}, а можно не больше {GLOSSARY_MAX_TERMS}")
    if sum(len(t) + 2 for t in out) > GLOSSARY_MAX_CHARS:
        raise ConfigEditError(f"{dotted}: список длиннее {GLOSSARY_MAX_CHARS} знаков — Whisper его обрежет, "
                              "уберите редкие термины")
    return out


def _check_replacements(dotted: str, value) -> list[dict]:
    try:
        return repl.normalize(value)
    except repl.ReplacementError as e:
        raise ConfigEditError(f"{dotted}: {e}") from e


LLM_FIX_BACKENDS = ("mlx", "server")                          # те же, что понимает postprocess/llm_fix.get_backend


def _check_llm_backend(dotted: str, value) -> str:
    value = _check_text(dotted, value)
    if value not in LLM_FIX_BACKENDS:
        raise ConfigEditError(f"{dotted}: неизвестный способ {value!r}. Можно: {', '.join(LLM_FIX_BACKENDS)}")
    return value


def _check_llm_model(dotted: str, value) -> str:
    if not isinstance(value, str):
        raise ConfigEditError(f"{dotted}: ожидается строка")
    value = nfc(value.strip())
    if value and not MODEL_NAME.fullmatch(value) and not Path(value).expanduser().is_dir():
        raise ConfigEditError(f"{dotted}: имя модели (латинские буквы, цифры и знаки ._:/@[]- без пробелов) "
                              "или папка модели на диске; пусто — модель, которой пишутся итоги")
    return value


def _check_local_url(dotted: str, value) -> str:
    from .postprocess.llm_fix import LlmFixError, base_url

    try:
        return base_url(_check_text(dotted, value))
    except LlmFixError as e:
        raise ConfigEditError(f"{dotted}: {e}") from e


# ключ -> (тип для разбора текста из командной строки, проверка значения)
EDITABLE: dict[str, tuple[type, object]] = {
    "paths.recordings": (str, _check_text),
    "paths.glossary": (str, _check_text),
    "postprocess.glossary_enabled": (bool, _check_bool),
    "postprocess.glossary_v2": (bool, _check_bool),
    "postprocess.llm.enabled": (bool, _check_bool),
    "postprocess.llm.backend": (str, _check_llm_backend),
    "postprocess.llm.model": (str, _check_llm_model),
    "postprocess.llm.base_url": (str, _check_local_url),
    "speakers.self_name": (str, _check_text),
    "speakers.weak_voice_threshold": (float, _check_share),
    "watch.auto_record": (bool, _check_bool),
    "watch.auto_process": (bool, _check_bool),
    "output.delete_raw": (bool, _check_bool),
    "output.raw_keep_days": (int, _check_days),
    "asr.backend": (str, _check_backend),
    "asr.normalize": (str, _check_normalize),
    "asr.bias": (str, _check_bias),
    "asr.bias_weight": (float, _check_bias_weight),
    "asr.glossary": (list, _check_glossary),
    "asr.replacements": (list, _check_replacements),
    "summary.enabled": (bool, _check_bool),
    "summary.backend": (str, _check_summary_backend),
    "summary.mode": (str, _check_summary_mode),
    "summary.continuity": (bool, _check_bool),
    "summary.share_glossary": (bool, _check_bool),
    "summary.local_fallback_model": (str, _check_optional_model),
    "summary.claude_model": (str, _check_model_name),
    "summary.openai_model": (str, _check_model_name),
    "summary.openai_base_url": (str, _check_base_url),
    "summary.deepseek_model": (str, _check_model_name),
    "summary.deepseek_base_url": (str, _check_base_url),
}
# Термины и словарь замен у каждого свои, self_name — имя владельца: их место в личном файле
# config.local.toml, которого нет в git. Запись этих ключей всегда идёт туда, даже если в config.toml
# осталось старое значение.
# Папка записей — тоже личное: путь к ней содержит имя пользователя, а config.toml лежит в git.
# Итоги встречи — выбор владельца этого Mac (в том числе — отдавать ли текст встреч внешней программе или
# службе и по какому адресу): в общем файле они выключены, включение, способ и подключение записываются в личный.
# Глоссарий и правка терминов — тоже: путь к файлу содержит имя пользователя, а включать ли проход языковой
# модели и какой моделью — решает владелец этого Mac.
LOCAL_KEYS = frozenset({"asr.glossary", "asr.replacements", "speakers.self_name", "paths.recordings",
                        "paths.glossary", "postprocess.glossary_enabled", "postprocess.glossary_v2",
                        "postprocess.llm.enabled", "speakers.weak_voice_threshold", "asr.normalize",
                        "asr.bias", "asr.bias_weight",
                        "summary.mode", "summary.continuity", "summary.local_fallback_model", "summary.share_glossary",
                        "postprocess.llm.backend", "postprocess.llm.model", "postprocess.llm.base_url",
                        "summary.enabled", "summary.backend", "summary.claude_model",
                        "summary.openai_model", "summary.openai_base_url",
                        "summary.deepseek_model", "summary.deepseek_base_url"})
LOCAL_HEADER = ("# Личные настройки этого Mac: перекрывают config.toml по ключам. В git не попадают (.gitignore).\n"
                "# Термины лежат в глоссарии — отдельном файле ([paths] glossary). Образец — config.local.example.toml.\n")
_JSON_EXAMPLE = {"asr.replacements": '[{"to": "8Wave", "from": ["эйт-вейв", "эйтвэйв"]}]'}
READONLY = ("paths.voices",)
# Выключатель «записывать встречи в этом приложении»: apps.<имя таблицы>.enabled. Остальное в [apps.<имя>]
# (bundle ID, правило окна) правится только руками.
APP_ENABLED = re.compile(r"apps\.([A-Za-z0-9_-]+)\.enabled")

_VALUE = r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|[^#\n]*?'
_WRAP = 96


def _spec(dotted: str) -> tuple[type, object]:
    if dotted in EDITABLE:
        return EDITABLE[dotted]
    if APP_ENABLED.fullmatch(dotted):
        return bool, _check_bool
    raise ConfigEditError(f"ключ {dotted} менять нельзя. Можно: {', '.join(sorted(EDITABLE))}, apps.<имя>.enabled")


def _split(dotted: str) -> tuple[str, str]:
    """«asr.backend» -> («asr», «backend»); «apps.calls.enabled» -> («apps.calls», «enabled»)."""
    section, key = dotted.rsplit(".", 1)                    # и «postprocess.llm.enabled» -> («postprocess.llm», …)
    return section, key


def _table(data: dict, section: str) -> dict:
    for part in section.split("."):
        data = data.get(part, {}) if isinstance(data, dict) else {}
    return data if isinstance(data, dict) else {}


def validate(dotted: str, value):
    """Проверяет и приводит значение ключа; ConfigEditError, если ключ менять нельзя или значение не годится."""
    return _spec(dotted)[1](dotted, value)


def parse_value(dotted: str, text: str):
    """Значение из текста командной строки: true/false, строка или JSON-массив строк (для списков)."""
    kind = _spec(dotted)[0]
    if kind is bool:
        low = text.strip().lower()
        if low in ("true", "1", "yes", "on", "да"):
            return True
        if low in ("false", "0", "no", "off", "нет"):
            return False
        raise ConfigEditError(f"{dotted}: нужно true или false, а не {text!r}")
    if kind is int:
        try:
            return validate(dotted, int(text.strip()))
        except ValueError as e:
            raise ConfigEditError(f"{dotted}: нужно целое число, а не {text!r}") from e
    if kind is float:
        try:
            return validate(dotted, float(text.strip().replace(",", ".")))
        except ValueError as e:
            raise ConfigEditError(f"{dotted}: нужно число, а не {text!r}") from e
    if kind is list:
        try:
            value = json.loads(text)
        except ValueError as e:
            example = _JSON_EXAMPLE.get(dotted, '["Melon", "UFO"]')
            raise ConfigEditError(f"{dotted}: нужен JSON-массив, например {example} ({e})") from e
        return validate(dotted, value)
    return validate(dotted, text)


def _fmt_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)   # базовая строка TOML экранируется так же, как JSON


def _fmt_inline(value) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_fmt_str(v) for v in value) + "]"
    return _fmt_str(str(value))


def _fmt(value, indent: str = "") -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(round(value, 3))
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        # список замен: по строке на замену; встроенная таблица TOML обязана уместиться в одну строку
        rows = ["{ " + ", ".join(f"{k} = {_fmt_inline(v[k])}" for k in v) + " }" for v in value]
        return "[\n" + "".join(f"    {row},\n" for row in rows) + "]"
    if isinstance(value, list):
        items = [_fmt_str(v) for v in value]
        one = "[" + ", ".join(items) + "]"
        if len(indent) + len(one) <= _WRAP:
            return one
        lines, cur = [], "["
        for i, item in enumerate(items):
            piece = item + ("," if i < len(items) - 1 else "]")
            if len(cur) > 1 and len(indent) + len(cur) + 1 + len(piece) > _WRAP:
                lines.append(cur)
                cur = " " + piece
            else:
                cur += ("" if cur == "[" else " ") + piece
        lines.append(cur)
        return ("\n" + indent).join(lines)
    return _fmt_str(str(value))


def _array_end(lines: list[str], i: int, col: int) -> tuple[int, int]:
    """Где кончается массив, открытый в lines[i][col] == '[': (номер строки, позиция сразу за ']')."""
    depth, quote = 0, ""
    while i < len(lines):
        line = lines[i]
        while col < len(line):
            c = line[col]
            if quote:
                if quote == '"' and c == "\\":
                    col += 1
                elif c == quote:
                    quote = ""
            elif c in "\"'":
                quote = c
            elif c == "#":
                break                                   # комментарий до конца строки
            elif c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    return i, col + 1
            col += 1
        i, col, quote = i + 1, 0, ""                    # строки TOML в кавычках на новую строку не переходят
    raise ConfigEditError("в config.toml не закрыт массив — правьте файл вручную")


def _defined_in(path: Path, dotted: str) -> bool:
    if not path.exists():
        return False
    section, key = _split(dotted)
    try:
        return key in _table(tomllib.loads(path.read_text(encoding="utf-8")), section)
    except (tomllib.TOMLDecodeError, AttributeError) as e:
        raise ConfigEditError(f"{path.name} не читается: {e}") from e


def target_file(path: Path, dotted: str) -> Path:
    """В какой файл писать ключ: личные списки и всё, что уже перекрыто в config.local.toml, — туда."""
    local = local_config_path(path)
    personal = dotted in LOCAL_KEYS or dotted.startswith("apps.")      # какие приложения для встреч — тоже личное
    return local if personal or _defined_in(local, dotted) else Path(path)


def migrate_app_section(path: Path) -> bool:
    """Старый формат -> новый в одном файле: заголовок [app] становится [apps.main], строки и комментарии
    остаются. Пустую [app] (приложение не задано) не трогает. True — файл переписан."""
    path = Path(path)
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    try:
        old = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigEditError(f"{path.name} не читается: {e}") from e
    legacy = old.get("app")
    if not isinstance(legacy, dict) or not (legacy.get("owner_name") or legacy.get("bundle_id")):
        return False
    if LEGACY_APP_KEY in old.get("apps", {}):
        raise ConfigEditError(f"{path.name}: есть и старая секция [app], и [apps.{LEGACY_APP_KEY}] — оставьте одну")
    new_text, n = re.subn(r"(?m)^(\s*)\[app\]", rf"\1[apps.{LEGACY_APP_KEY}]", text, count=1)
    try:
        new = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigEditError(f"после переноса [app] {path.name} не читается: {e}") from e
    if n != 1 or "app" in new or new.get("apps", {}).get(LEGACY_APP_KEY) != legacy:
        raise ConfigEditError(f"не удалось перенести [app] в [apps.{LEGACY_APP_KEY}] в {path.name} — правьте файл вручную")
    write_text_atomic(path, new_text)
    return True


def check_recordings_dir(path: Path, value: str) -> Path:
    """Папка записей должна создаваться и принимать файлы: в недоступную движок не может даже запуститься."""
    target = (Path(path).resolve().parent / value).resolve()        # так же её читает Config.recordings_dir
    try:
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target, prefix=".meetscribe-check-"):
            pass
    except OSError as e:
        raise ConfigEditError(f"paths.recordings: в папку {target} нельзя писать ({e.strerror or e}) — "
                              "выберите другую") from e
    return target


def check_glossary_file(path: Path, value: str) -> Path:
    """Файл глоссария: если он уже есть, должен читаться — иначе правка терминов молча перестала бы работать."""
    from . import glossary as gloss

    target = (Path(path).resolve().parent / Path(value).expanduser()).resolve()     # так же его читает Config.glossary_path
    if target.is_dir():
        raise ConfigEditError(f"paths.glossary: {target} — это папка, а нужен файл (например {target / 'glossary.yaml'})")
    if target.exists():
        try:
            gloss.read(target)
        except gloss.GlossaryError as e:
            raise ConfigEditError(f"paths.glossary: {e}") from e
    return target


def _legacy_terms_guard(path: Path, dotted: str) -> None:
    """Пока файла глоссария нет, термины читаются из настроек; когда он есть, запись в настройки ничего бы не дала."""
    from .config import load_config

    target = load_config(path).glossary_path
    if target.exists():
        raise ConfigEditError(f"{dotted}: термины теперь лежат в глоссарии {target} — правьте его "
                              "(meetscribe glossary add --term … --alias …)")


def set_value(path: Path, dotted: str, value) -> None:
    """Меняет section.key настроек. path — основной config.toml; личные ключи уходят в config.local.toml."""
    value = validate(dotted, value)
    if dotted == "paths.recordings":
        check_recordings_dir(path, value)
    if dotted == "paths.glossary":
        check_glossary_file(path, value)
    if dotted in ("asr.glossary", "asr.replacements"):
        _legacy_terms_guard(path, dotted)
    m = APP_ENABLED.fullmatch(dotted)
    if m:
        from .config import load_config

        if load_config(path).app_by_key(m.group(1)) is None:
            raise ConfigEditError(f"{dotted}: приложения «{m.group(1)}» в настройках нет (таблица [apps.{m.group(1)}])")
        # старая секция [app] и таблицы [apps.*] вместе не читаются — сначала переводим файлы в новый формат
        for f in (Path(path), local_config_path(path)):
            migrate_app_section(f)
    target = target_file(path, dotted)
    if target != Path(path) and not target.exists():
        write_text_atomic(target, LOCAL_HEADER)
    set_in_file(target, dotted, value)


def set_in_file(path: Path, dotted: str, value) -> None:
    """Меняет section.key именно в этом файле; комментарии и остальные строки остаются как были."""
    value = validate(dotted, value)
    section, key = _split(dotted)
    path = Path(path)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.exists() else []
    start_re = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*)")
    scalar_re = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*)({_VALUE})(\s*(?:#.*)?)$")
    current, header_at, done = None, None, False
    for i, line in enumerate(lines):
        m = re.match(r"^\s*\[([^\[\]]+)\]", line)
        if m:
            current = m.group(1).strip()
            if current == section and header_at is None:
                header_at = i
            continue
        if current != section:
            continue
        m = start_re.match(line)
        if not m:
            continue
        prefix = m.group(1)
        eol = "\n" if line.endswith("\n") else ""
        if line[m.end():].startswith("["):              # старое значение — массив, возможно на несколько строк
            j, end = _array_end(lines, i, m.end())
            tail = lines[j][end:].rstrip("\n")
            lines[i:j + 1] = [f"{prefix}{_fmt(value, ' ' * len(prefix))}{tail}" + ("\n" if lines[j].endswith("\n") else "")]
        else:
            sm = scalar_re.match(line.rstrip("\n"))
            if not sm:
                continue
            lines[i] = f"{prefix}{_fmt(value, ' ' * len(prefix))}{sm.group(3)}{eol}"
        done = True
        break
    if not done:
        new = f"{key} = {_fmt(value, ' ' * (len(key) + 3))}\n"
        if header_at is None:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines += ["\n", f"[{section}]\n", new]
        else:
            lines.insert(header_at + 1, new)
    text = "".join(lines)
    try:
        got = _table(tomllib.loads(text), section).get(key)
    except tomllib.TOMLDecodeError as e:
        raise ConfigEditError(f"после правки {path.name} не читается: {e}") from e
    if got != value:
        raise ConfigEditError(f"не удалось записать {dotted}: в файле {got!r}")
    write_text_atomic(path, text)


def snapshot(path: Path) -> dict:
    """Значения, которые показывает окно настроек: {"values": {...}, "editable": [...]}."""
    from .config import load_config

    cfg = load_config(path)
    values = {}
    for dotted in list(EDITABLE) + list(READONLY):
        obj = cfg
        for part in dotted.split("."):
            obj = getattr(obj, part)
        values[dotted] = obj
    values["recordings_dir"] = str(cfg.recordings_dir)
    values["voices_path"] = str(cfg.voices_path)
    # глоссарий: где лежит, читается ли и сколько в нём всего; языковая модель для прохода — есть ли она на диске
    from . import glossary as gloss
    from . import modelstore
    from .postprocess.llm_fix import find_mlx_model

    values["glossary"] = gloss.info(cfg)
    llm = cfg.postprocess.llm
    values["llm_fix"] = {
        "default_model": modelstore.SUMMARY_MODEL.title, "default_model_id": modelstore.SUMMARY_MODEL.id,
        "default_ready": modelstore.is_downloaded(modelstore.SUMMARY_MODEL),
        "model_ready": (find_mlx_model(llm.model) is not None) if llm.model and llm.backend == "mlx" else None,
    }
    # приложения для встреч: окно настроек показывает их и переключает только enabled
    values["apps"] = [{"key": a.key, "name": a.title, "owner_name": a.owner_name, "bundle_id": a.bundle_id,
                       "title_regex": a.title_regex, "exclude_title_regex": a.exclude_title_regex,
                       "min_width": a.min_width, "min_height": a.min_height, "layer": a.layer,
                       "require_on_screen": a.require_on_screen, "enabled": a.enabled, "configured": a.configured}
                      for a in cfg.apps]
    return {"config": str(Path(path).resolve()), "local_config": str(local_config_path(Path(path).resolve())),
            "values": values, "editable": sorted(EDITABLE) + [f"apps.{a.key}.enabled" for a in cfg.apps],
            "limits": {"glossary_max_terms": GLOSSARY_MAX_TERMS, "glossary_max_term_len": GLOSSARY_MAX_TERM_LEN,
                       "glossary_max_chars": GLOSSARY_MAX_CHARS, "replacements_max_rules": repl.MAX_RULES,
                       "replacements_max_variants": repl.MAX_VARIANTS, "replacements_max_len": repl.MAX_LEN}}

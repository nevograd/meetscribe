"""Имя папки встречи: «2026-12-08 11.02 — Тема». Только стандартная библиотека.

Решение владельца 12.12.2026: по одной дате не понять, что за встреча, поэтому в имени папки — дата, время и тема.
Тема берётся из календаря (событие, которое идёт, когда началась запись: снимок событий пишет приложение в
`.calendar.json` в папке записей), а если доступа к календарю нет или события на это время нет — из итогов встречи
(модель пишет строку «Название: …», `minutes.extract_title`). Двоеточие в именах файлов macOS не допускает — время
через точку.

Имя папки — это и имя сессии: им подписаны файлы внутри (<имя>.txt, .mp3, .json, _итоги.md), его знают меню
приложения, команды движка и Claude в чате. Поэтому переименование (`rename`) переименовывает и эти файлы, правит
поле `session` в <имя>.json, перерисовывает .txt и записывает старое имя в `.renamed.json`: команды со старым
именем (окно «Кто это?», открытое до переименования) находят встречу по нему (`resolve`).
Старые имена «2026-12-08_1102» и «2026-12-08_1102_2» читаются как раньше.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

from .status import busy_reason
from .util import nfc, read_json, write_json_atomic, write_text_atomic

STAMP_FMT = "%Y-%m-%d %H.%M"
SEP = " — "
CALENDAR_FILE = ".calendar.json"
RENAMED_FILE = ".renamed.json"
TITLE_MAX = 60
# Запись могла начаться чуть раньше события: подключились заранее.
CALENDAR_LEAD = timedelta(minutes=10)
# Длинное событие (учебный или рабочий день, конференция целиком) стоит фоном под настоящими встречами: на проверке
# 12.12.2026 событие на 7,6 ч досталось двум встречам, у которых своего события не было. Такое событие считается,
# только если запись началась вскоре после его начала.
LONG_EVENT = timedelta(hours=4)
LONG_EVENT_START = timedelta(minutes=15)

_NEW = re.compile(r"^(\d{4}-\d\d-\d\d) (\d\d)\.(\d\d)(?=$| )")
_OLD = re.compile(r"^(\d{4}-\d\d-\d\d)_(\d\d)(\d\d)(?:_\d+)?$")
_COPY = re.compile(r" \(\d+\)$")
# Что нельзя или неудобно держать в имени папки: разделители путей, двоеточие (Finder показывает его как «/»),
# знаки, которые ломают команды в терминале, и невидимые управляющие.
_BAD = re.compile(r"[/\\:*?\"<>|\x00-\x1f\x7f]")


class RenameError(Exception):
    pass


# -- разбор имени -------------------------------------------------------------------------------------

def session_time(name: str) -> datetime | None:
    """Время начала встречи по имени папки (местное, без пояса) или None, если имя не по образцу."""
    for rx in (_NEW, _OLD):
        m = rx.match(name)
        if m:
            try:
                return datetime.strptime(f"{m.group(1)} {m.group(2)}.{m.group(3)}", STAMP_FMT)
            except ValueError:
                return None
    return None


def stamp(name: str) -> str | None:
    """«2026-12-08 11.02» из имени нового или старого вида."""
    t = session_time(name)
    return t.strftime(STAMP_FMT) if t else None


def title_of(name: str) -> str:
    """Тема из имени папки; пустая строка — темы в имени нет (или имя старого вида)."""
    if not _NEW.match(name) or SEP not in name:
        return ""
    return _COPY.sub("", name.split(SEP, 1)[1]).strip()


def clean_title(text: str | None, max_len: int = TITLE_MAX) -> str:
    """Тема, пригодная для имени папки: одна строка без запретных знаков и кавычек, не длиннее max_len."""
    t = nfc(str(text or ""))
    t = _BAD.sub(" ", t.replace("\n", " "))
    t = re.sub(r"\s+", " ", t).strip()
    prev = None
    while prev != t:                               # «Тема».  **Тема.** — кавычки и точки вперемешку
        prev = t
        t = t.strip("«»\"'“”„`*_ ").rstrip(".,;!— -").strip()
    while t.startswith("."):                       # имя с точки macOS прячет
        t = t[1:].lstrip()
    if len(t) > max_len:
        cut = t[:max_len + 1].rsplit(" ", 1)[0] if " " in t[:max_len + 1] else t[:max_len]
        t = cut.rstrip(".,;:!— -") + "…"
    return t


def compose(stamp_text: str, title: str = "") -> str:
    return f"{stamp_text}{SEP}{title}" if title else stamp_text


def unique(recordings_dir: Path, name: str) -> str:
    """name, а если такая папка уже есть — «name (2)», «name (3)»…"""
    root = Path(recordings_dir)
    out, n = name, 2
    while (root / out).exists():
        out = f"{name} ({n})"
        n += 1
    return out


def new_session_name(recordings_dir: Path, when: datetime, title: str = "") -> str:
    """Имя папки для новой записи."""
    return unique(recordings_dir, compose(when.strftime(STAMP_FMT), clean_title(title)))


# -- календарь ----------------------------------------------------------------------------------------

def _aware(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.astimezone()
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.astimezone()


def calendar_title(recordings_dir: Path, when: datetime) -> str:
    """Тема события календаря, которое идёт в момент when (началось не позже чем через 10 минут после него и ещё
    не кончилось; событие длиннее 4 часов — только если запись началась в первые 15 минут после его начала).
    Из нескольких — то, что началось ближе всего к when. Пустая строка — доступа к календарю нет, снимок не покрывает
    это время или события нет. Ошибки чтения не мешают записи: тогда тоже пустая строка."""
    try:
        snap = read_json(Path(recordings_dir) / CALENDAR_FILE, None)
        if not isinstance(snap, dict) or snap.get("access") != "full":
            return ""
        t = _aware(when)
        lo, hi = _aware(snap.get("from")), _aware(snap.get("to"))
        if t is None or lo is None or hi is None or not lo <= t <= hi:
            return ""
        best: tuple[float, str] | None = None
        for ev in snap.get("events") or []:
            if not isinstance(ev, dict) or ev.get("all_day") or ev.get("declined") or ev.get("canceled"):
                continue
            start, end = _aware(ev.get("start")), _aware(ev.get("end"))
            title = clean_title(ev.get("title"))
            if start is None or end is None or not title or not (start - CALENDAR_LEAD <= t < end):
                continue
            if end - start > LONG_EVENT and t - start > LONG_EVENT_START:
                continue
            score = abs((start - t).total_seconds())
            if best is None or score < best[0]:
                best = (score, title)
        return best[1] if best else ""
    except Exception:  # noqa: BLE001 - календарь — подсказка, а не условие записи
        return ""


def find_title(recordings_dir: Path, session_dir: Path) -> tuple[str, str]:
    """Тема для встречи без темы в имени: (тема, откуда — calendar | summary) или ("", "")."""
    when = session_time(Path(session_dir).name)
    if when is not None:
        t = calendar_title(recordings_dir, when)
        if t:
            return t, "calendar"
    st = read_json(Path(session_dir) / ".summary.json", {}) or {}
    t = clean_title(st.get("title")) if st.get("state") == "done" else ""
    return (t, "summary") if t else ("", "")


# -- переименование -----------------------------------------------------------------------------------

def resolve(recordings_dir: Path, session: str) -> str:
    """Нынешнее имя встречи: если папки с таким именем нет, а встречу переименовали — её новое имя."""
    root = Path(recordings_dir)
    name = nfc(session)
    if (root / name).is_dir():
        return name
    renamed = read_json(root / RENAMED_FILE, {}) or {}
    seen = {name}
    while name in renamed and isinstance(renamed[name], str):
        name = renamed[name]
        if name in seen:
            break
        seen.add(name)
    return name if (root / name).is_dir() else nfc(session)


def _remember(root: Path, old: str, new: str) -> None:
    path = root / RENAMED_FILE
    renamed = read_json(path, {}) or {}
    if not isinstance(renamed, dict):
        renamed = {}
    for k, v in list(renamed.items()):          # цепочки сжимаем: со всех прежних имён — сразу на нынешнее
        if v == old:
            renamed[k] = new
    renamed[old] = new
    renamed.pop(new, None)
    write_json_atomic(path, renamed)


def target_name(recordings_dir: Path, session: str, title: str | None = None) -> str:
    """Каким станет имя встречи после rename (с теми же title)."""
    st = stamp(session)
    if st is None:
        raise RenameError(f"имя папки не похоже на дату и время: {session}")
    want = compose(st, clean_title(title_of(session) if title is None else title))
    if _COPY.sub("", session) == want:           # «… (2)» — та же встреча, вторая за ту же минуту
        return session
    return unique(recordings_dir, want)


def rename(recordings_dir: Path, session: str, title: str | None = None, low_speech_s: float | None = None) -> str:
    """Переименовывает встречу в «<дата время> — <тема>». title=None — оставить тему, какая есть (имя старого вида
    станет новым), "" — убрать тему. Возвращает новое имя (то же, если менять нечего). Пока встреча пишется,
    обрабатывается или по ней пишутся итоги — RenameError."""
    root = Path(recordings_dir)
    session = nfc(session)
    if not session or session.startswith((".", "_")) or "/" in session or "\\" in session:
        raise RenameError(f"нет такой встречи: {session}")
    d = root / session
    if not d.is_dir() or d.is_symlink():
        raise RenameError(f"нет такой встречи: {session} (искал в {root})")
    why = busy_reason(d)
    if why:
        raise RenameError(f"{why} — переименовать можно, когда закончится")
    new = target_name(root, session, title)
    if new == session:
        return session

    moved: list[tuple[Path, Path]] = []
    try:
        for p in sorted(d.iterdir()):
            rest = p.name[len(session):]
            if p.is_file() and p.name.startswith(session) and rest[:1] in (".", "_"):
                dst = d / (new + rest)
                p.rename(dst)
                moved.append((dst, p))
        d.rename(root / new)
    except OSError as e:
        for dst, src in reversed(moved):          # папку не переименовали — возвращаем файлы как были
            try:
                dst.rename(src)
            except OSError:
                pass
        raise RenameError(f"не удалось переименовать {session}: {e}") from e

    nd = root / new
    _remember(root, session, new)
    meeting_path = nd / f"{new}.json"
    meeting = read_json(meeting_path, None)
    if isinstance(meeting, dict):
        meeting["session"] = new
        write_json_atomic(meeting_path, meeting)
        from .render import LOW_SPEECH_S, render_txt
        write_text_atomic(nd / f"{new}.txt", render_txt(meeting, LOW_SPEECH_S if low_speech_s is None else low_speech_s))
    for extra in (nd / f"{new}.quality.json", nd / f"{new}.report.debug.json"):
        data = read_json(extra, None)            # отчёты о качестве и об итогах помнят имя встречи
        if isinstance(data, dict) and data.get("session") == session:
            data["session"] = new
            write_json_atomic(extra, data)
    for md in (nd / f"{new}_итоги.md", nd / f"{new}_итоги.md.bak"):
        if md.exists():                          # в подписи итогов — имя файла стенограммы
            text = md.read_text(encoding="utf-8")
            fixed = text.replace(f"по стенограмме {session}.txt", f"по стенограмме {new}.txt")
            if fixed != text:
                write_text_atomic(md, fixed)
    return new

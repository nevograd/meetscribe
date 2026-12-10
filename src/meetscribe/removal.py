"""Убрать встречу или её аудио в Корзину — по команде владельца из меню приложения (решение 10.12.2026:
освобождать место на диске). Только стандартная библиотека.

Безвозвратно здесь ничего не удаляется: всё уходит в Корзину macOS (`util.move_to_trash`), достать можно оттуда,
а место на диске освобождается, когда Корзину очистят. Аудио встречи — сырые дорожки, общий mp3, фрагменты речи
для «Кто это?» и рабочая папка обработки; стенограмма, итоги, speakers.json и голоса в базе остаются.
"""
from __future__ import annotations

from pathlib import Path

from .status import audio_paths, disk_bytes, read_status, summary_info
from .util import move_to_trash


class RemovalError(Exception):
    pass


def session_dir(recordings_dir: Path, session: str) -> Path:
    """Папка встречи по имени — только прямо в папке записей: команда не должна уметь убрать любую папку на диске."""
    root = Path(recordings_dir)
    if not session or session.startswith((".", "_")) or "/" in session or "\\" in session:
        raise RemovalError(f"нет такой встречи: {session}")
    d = root / session
    if not d.is_dir() or d.is_symlink():
        raise RemovalError(f"нет такой встречи: {session} (искал в {root})")
    return d


def _busy(d: Path) -> str | None:
    state = read_status(d).get("state")
    if state == "recording":
        return "идёт запись этой встречи"
    if state == "running":
        return "встреча сейчас обрабатывается"
    if summary_info(d)["state"] == "running":
        return "пишутся итоги этой встречи"
    return None


def trash_meeting(recordings_dir: Path, session: str) -> dict:
    """Папку встречи целиком — в Корзину."""
    d = session_dir(recordings_dir, session)
    why = _busy(d)
    if why:
        raise RemovalError(f"{why} — дождитесь конца и повторите")
    size = disk_bytes([d])
    try:
        dst = move_to_trash(d)
    except OSError as e:
        raise RemovalError(str(e)) from e
    return {"session": d.name, "what": "meeting", "trash": str(dst), "bytes": size}


def trash_audio(recordings_dir: Path, session: str) -> dict:
    """Аудио встречи — в Корзину одной папкой «<сессия> — аудио». Только у обработанной встречи: пока стенограммы
    нет, звук — единственное, что от встречи есть (правило 5), и такую встречу убирают целиком."""
    d = session_dir(recordings_dir, session)
    why = _busy(d)
    if why:
        raise RemovalError(f"{why} — дождитесь конца и повторите")
    if read_status(d).get("state") != "done" or not (d / f"{d.name}.json").exists():
        raise RemovalError("у встречи ещё нет стенограммы, без аудио от неё ничего не останется; "
                           "если она не нужна, удалите встречу целиком")
    paths = audio_paths(d)
    if not paths:
        raise RemovalError("аудио у этой встречи уже нет")
    size = disk_bytes(paths)
    holder = d / f"{d.name} — аудио"
    holder.mkdir(exist_ok=True)
    moved: list[Path] = []
    try:
        for p in paths:
            p.rename(holder / p.name)
            moved.append(p)
        dst = move_to_trash(holder)
    except OSError as e:
        for p in moved:                     # вернуть на место всё, что успели переложить
            try:
                (holder / p.name).rename(p)
            except OSError:
                pass
        try:
            holder.rmdir()
        except OSError:
            pass
        raise RemovalError(f"не удалось убрать аудио в Корзину: {e}") from e
    return {"session": d.name, "what": "audio", "trash": str(dst), "bytes": size,
            "files": sorted(p.name for p in paths)}

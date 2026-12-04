"""Мелкие общие функции. Только стандартная библиотека."""
from __future__ import annotations

import json
import os
import shutil
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any


def nfc(text: str) -> str:
    """Текст в обычной форме Юникода: «й» и «ё» одним знаком.

    macOS, запуская дочерний процесс, раскладывает такие буквы в аргументах на букву и отдельный значок.
    Имя «Сергей», пришедшее из приложения, выглядит так же, но это другая строка: его не найти ни поиском,
    ни в базе голосов. Поэтому всё, что приходит снаружи как имя или значение, приводим к одной форме.
    """
    return unicodedata.normalize("NFC", text)


def write_text_atomic(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_json_atomic(path: Path, obj: Any, indent: int | None = 2) -> None:
    write_text_atomic(Path(path), json.dumps(obj, ensure_ascii=False, indent=indent))


def read_json(path: Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def move_to_trash(path: Path) -> Path:
    """Убирает файл или папку в Корзину macOS (если её нет — в .trash рядом). Возвращает новое место.

    Это единственный способ, которым meetscribe «удаляет» запись, и только по явной команде владельца
    («Не записывать эту встречу»): из Корзины её можно достать.
    """
    path = Path(path)
    stamp = datetime.now().strftime("%Y-%m-%d %H.%M.%S")
    errors = []
    for base in (Path.home() / ".Trash", path.parent / ".trash"):
        try:
            if base.name == ".trash":
                base.mkdir(exist_ok=True)
            elif not base.is_dir():        # иначе shutil.move сам создал бы «корзину» копированием
                continue
            dst = base / f"{path.name} (meetscribe {stamp})"
            shutil.move(str(path), str(dst))
            return dst
        except OSError as e:
            errors.append(f"{base}: {e}")
    raise OSError(f"не удалось убрать {path} в корзину ({'; '.join(errors)})")

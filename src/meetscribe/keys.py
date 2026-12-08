"""Ключи доступа к внешним службам, которые пишут итоги встречи. Только стандартная библиотека.

Ключ лежит в связке ключей macOS (её программа — /usr/bin/security), а не в файлах настроек: папка проекта с
config.local.toml может синхронизироваться с облаком. Запись идёт через stdin программы — в аргументах процесса
ключ был бы виден в списке процессов. Если в связке ключа нет, берётся переменная окружения (запуск из Терминала,
не macOS). Сам ключ не печатается и не попадает ни в журнал, ни в сообщения об ошибках.
"""
from __future__ import annotations

import os
import re
import subprocess

SERVICE = "meetscribe.summary"          # «служба» записи в связке; учётная запись — имя способа (openai, deepseek)
ENV = {"openai": "OPENAI_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}
NOT_FOUND = 44                          # код программы связки: записи нет
TIMEOUT_S = 15.0
# Без пробелов, кавычек и обратной косой черты: ключ уходит строкой команды в stdin программы связки.
_KEY = re.compile(r"[A-Za-z0-9._~+/=:-]{8,400}")


class KeyStoreError(Exception):
    """Ключ не сохранён или не прочитан; текст — причина для человека (самого ключа в нём нет)."""


def program() -> str:
    """Программа связки ключей. Тесты подставляют свою через MEETSCRIBE_SECURITY — в настоящую связку не ходят."""
    return os.environ.get("MEETSCRIBE_SECURITY") or "/usr/bin/security"


def _run(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess | None:
    """None — связки нет (не macOS) или она не ответила: тогда остаётся только переменная окружения."""
    try:
        return subprocess.run([program(), *args], input=stdin, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _check_account(account: str) -> str:
    if account not in ENV:
        raise KeyStoreError(f"ключ хранится только для способов: {', '.join(ENV)}")
    return account


def get(account: str) -> tuple[str | None, str | None]:
    """(ключ, откуда он: "keychain" | "env") или (None, None)."""
    _check_account(account)
    p = _run(["find-generic-password", "-s", SERVICE, "-a", account, "-w"])
    if p is not None and p.returncode == 0 and p.stdout.strip():
        return p.stdout.strip(), "keychain"
    value = (os.environ.get(ENV[account]) or "").strip()
    return (value, "env") if value else (None, None)


def source(account: str) -> str | None:
    return get(account)[1]


def put(account: str, key: str) -> None:
    _check_account(account)
    key = (key or "").strip()
    if not key:
        raise KeyStoreError("ключ пустой")
    if not _KEY.fullmatch(key):
        raise KeyStoreError("ключ не похож на ключ API: в нём должны быть только латинские буквы, цифры и знаки "
                            "._~+/=:- (от 8 до 400 знаков, без пробелов)")
    # -U — заменить, если запись уже есть. Команда уходит в stdin (режим -i), а не в аргументы процесса.
    p = _run(["-i"], stdin=f"add-generic-password -U -s {SERVICE} -a {account} -l Meetscribe-{account} -w {key}\n")
    if p is None:
        raise KeyStoreError("связка ключей macOS не ответила (возможно, она ждёт вашего разрешения на экране)")
    # Режим -i возвращает 0, даже если команда внутри не удалась, — проверяем чтением.
    saved = _run(["find-generic-password", "-s", SERVICE, "-a", account, "-w"])
    if saved is None or saved.returncode != 0 or saved.stdout.strip() != key:
        raise KeyStoreError("связка ключей macOS не сохранила ключ (заперта или отказала в доступе)")


def remove(account: str) -> bool:
    """True — ключ убран из связки; False — его там и не было."""
    _check_account(account)
    p = _run(["delete-generic-password", "-s", SERVICE, "-a", account])
    if p is None:
        raise KeyStoreError("связка ключей macOS не ответила")
    if p.returncode == 0:
        return True
    if p.returncode == NOT_FOUND:
        return False
    raise KeyStoreError(f"связка ключей macOS не убрала ключ (код {p.returncode})")

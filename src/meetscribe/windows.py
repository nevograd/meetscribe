"""Список окон macOS и правило «идёт встреча».

Заголовки чужих окон macOS отдаёт только при выданном разрешении «Запись экрана»
процессу, который запрашивает список. Без него title будет пустым.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from .config import AppCfg


class WindowListError(RuntimeError):
    pass


@dataclass
class WinInfo:
    owner: str
    title: str
    width: int
    height: int
    layer: int
    pid: int
    on_screen: bool

    def to_dict(self) -> dict:
        return asdict(self)


def list_windows() -> list[WinInfo]:
    try:
        import Quartz  # type: ignore
    except ImportError as e:  # pragma: no cover - только macOS
        raise WindowListError("нет pyobjc-framework-Quartz (uv sync --extra mac) или это не macOS") from e
    infos = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    out = []
    for i in infos or []:
        b = i.get("kCGWindowBounds") or {}
        out.append(
            WinInfo(
                owner=str(i.get("kCGWindowOwnerName", "") or ""),
                title=str(i.get("kCGWindowName", "") or ""),
                width=int(b.get("Width", 0)),
                height=int(b.get("Height", 0)),
                layer=int(i.get("kCGWindowLayer", 0)),
                pid=int(i.get("kCGWindowOwnerPID", 0)),
                on_screen=bool(i.get("kCGWindowIsOnscreen", False)),
            )
        )
    return out


def screen_capture_allowed() -> bool | None:
    """Есть ли у процесса разрешение «Запись экрана» (без него заголовки чужих окон пустые).

    Разрешение выдаётся «ответственному» приложению: Терминалу или Meetscribe.app, из которого запущен
    python. None — узнать не удалось (не macOS, нет pyobjc).
    """
    try:
        import Quartz  # type: ignore
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:  # noqa: BLE001
        return None


def window_matches(w: WinInfo, app: AppCfg, need_title: bool = True) -> bool:
    """Окно встречи по правилу приложения. Окно без заголовка встречей не бывает (need_title): у приложений на
    Chromium есть скрытые служебные окна без заголовка (например, 500x500 на слое 0), и с правилом «всё, кроме
    главного окна» такое окно начинало запись без звонка и не давало ей кончиться. need_title=False — только
    для проверки «заголовки не видны» (нет «Записи экрана»)."""
    if app.owner_name and app.owner_name.lower() not in w.owner.lower():
        return False
    if need_title and not w.title.strip():
        return False
    if app.layer >= 0 and w.layer != app.layer:
        return False
    if w.width < app.min_width or w.height < app.min_height:
        return False
    if app.require_on_screen and not w.on_screen:
        return False
    if app.title_regex and not re.search(app.title_regex, w.title, re.IGNORECASE):
        return False
    if app.exclude_title_regex and re.search(app.exclude_title_regex, w.title, re.IGNORECASE):
        return False
    return True


def diff_windows(before: list[WinInfo], after: list[WinInfo], owner: str = "") -> list[WinInfo]:
    """Окна, которых не было «до» (по заголовку и размеру) — кандидаты в «окно встречи»."""
    seen = {(w.owner, w.title, w.width, w.height) for w in before}
    out = []
    for w in after:
        if owner and owner.lower() not in w.owner.lower():
            continue
        if (w.owner, w.title, w.width, w.height) not in seen:
            out.append(w)
    return out

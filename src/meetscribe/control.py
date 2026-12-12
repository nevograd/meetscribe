"""Управление работающим демоном через файлы в recordings/.control/. Только стандартная библиотека.

Почему файлы, а не сигналы: команду может положить кто угодно (приложение, `meetscribe control`,
Claude в чате), её видно глазами, она не теряется, если демон как раз перезапускается, а пауза
переживает перезапуск и самого демона, и приложения.

  record-now, stop, discard — одноразовые команды: файл с таким именем. Демон забирает его на
      ближайшем опросе (раз в [watch] poll_s секунд) и удаляет. В файле stop/discard может стоять имя
      сессии: тогда команда относится только к ней (кнопка в старом уведомлении не должна остановить
      или удалить запись другой встречи).
  pause — состояние, а не команда: в файле момент окончания паузы (ISO) или слово forever. Пока файл
      есть и срок не вышел, автозапись не начинается; идущую запись пауза не трогает.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from .util import nfc, write_text_atomic

COMMANDS = ("record-now", "stop", "discard")
_PRIORITY = ("discard", "stop", "record-now")   # если накопилось несколько — выполняем самую «сильную»
FOREVER = "forever"


class Control:
    def __init__(self, recordings_dir: Path):
        self.dir = Path(recordings_dir) / ".control"
        self.target: str | None = None      # сессия, к которой относилась последняя взятая команда

    # -- одноразовые команды --------------------------------------------------------
    def send(self, command: str, session: str | None = None) -> Path:
        if command not in COMMANDS:
            raise ValueError(f"неизвестная команда: {command}")
        path = self.dir / command
        write_text_atomic(path, (session or "").strip() + "\n")
        return path

    def take(self) -> str | None:
        """Забирает самую «сильную» из накопившихся команд; её сессия (если указана) — в self.target."""
        found = [c for c in _PRIORITY if (self.dir / c).exists()]
        self.target = None
        if found:
            try:
                self.target = nfc((self.dir / found[0]).read_text(encoding="utf-8").strip()) or None   # имя с «й» из приложения
            except OSError:
                pass
        for c in found:
            (self.dir / c).unlink(missing_ok=True)
        return found[0] if found else None

    # -- пауза автозаписи -----------------------------------------------------------
    def pause(self, until: datetime | None) -> str:
        """until=None — пауза без срока. Возвращает то, что записано в файл."""
        value = FOREVER if until is None else until.astimezone().isoformat(timespec="seconds")
        write_text_atomic(self.dir / "pause", value + "\n")
        return value

    def resume(self) -> None:
        (self.dir / "pause").unlink(missing_ok=True)

    def paused_until(self, now: datetime | None = None) -> str | None:
        """«forever», момент окончания (ISO) или None, если паузы нет. Истёкшую паузу снимает."""
        path = self.dir / "pause"
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if value == FOREVER:
            return FOREVER
        try:
            until = datetime.fromisoformat(value)
        except ValueError:
            path.unlink(missing_ok=True)       # мусор в файле — паузой не считаем
            return None
        now = now or datetime.now().astimezone()
        if until.tzinfo is None:
            until = until.astimezone()
        if now.tzinfo is None:
            now = now.astimezone()
        if now >= until:
            path.unlink(missing_ok=True)
            return None
        return until.isoformat(timespec="seconds")


def end_of_day(now: datetime | None = None) -> datetime:
    now = now or datetime.now().astimezone()
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

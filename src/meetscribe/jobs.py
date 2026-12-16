"""Запуск тяжёлой обработки отдельным процессом (по одной за раз)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .util import now_iso


def default_cmd(session_dir: Path) -> list[str]:
    # Конфиг дочернему процессу передаётся через MEETSCRIBE_CONFIG (его выставляет cli.main).
    return [sys.executable, "-m", "meetscribe", "process", str(session_dir)]


def summary_cmd(session_dir: Path) -> list[str]:
    """Итоги встречи — тоже отдельным процессом: модель не делит память с распознаванием и диаризацией."""
    return [sys.executable, "-m", "meetscribe", "summary", str(session_dir)]


class JobRunner:
    def __init__(self, cmd_for: Callable[[Path], list[str]] = default_cmd, log: Callable[[str], None] = print,
                 stdout=None, what: tuple[str, str] = ("обработку", "обработка")):
        self.cmd_for = cmd_for
        self.log = log
        self.what = what                      # как называть работу в журнале: «запускаю …», «… завершилась»
        self.stdout = stdout                  # куда пишет дочерний процесс (None — туда же, куда демон)
        self.proc: subprocess.Popen | None = None
        self.current: Path | None = None
        self.started_at: str | None = None
        self._finished: tuple[Path, int] | None = None

    def busy(self) -> bool:
        if self.proc is not None and self.proc.poll() is not None:
            self.log(f"{self.what[1]} {self.current.name if self.current else '?'} завершилась, код {self.proc.returncode}")
            if self.current is not None:
                self._finished = (self.current, self.proc.returncode)
            self.proc = None
            self.current = None
            self.started_at = None
        return self.proc is not None

    def take_finished(self) -> tuple[Path, int] | None:
        """(папка сессии, код возврата) только что завершившейся обработки — один раз."""
        fin, self._finished = self._finished, None
        return fin

    def start(self, session_dir: Path) -> None:
        self.log(f"запускаю {self.what[0]} {session_dir.name}")
        self.current = session_dir
        self.started_at = now_iso()
        # Своя группа процессов: работа запускает тяжёлые шаги дочерними процессами, и остановить её нужно
        # вместе с ними (terminate).
        self.proc = subprocess.Popen(self.cmd_for(session_dir), stdin=subprocess.DEVNULL,
                                     stdout=self.stdout, stderr=self.stdout, start_new_session=True)

    def terminate(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except (OSError, AttributeError):
                self.proc.terminate()

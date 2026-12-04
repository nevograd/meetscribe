"""Обёртка над рекордером: запись микрофона и звука приложения раздельными дорожками."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from .config import Config


class RecorderError(RuntimeError):
    pass


def build_command(cfg: Config, out_dir: Path, session_name: str, bundle_id: str) -> list[str]:
    cmd = [
        cfg.recorder.binary,
        "record",
        "-o", str(out_dir),
        "--session-name", session_name,
        "--sample-rate", str(cfg.recorder.sample_rate),
    ]
    if bundle_id:
        cmd += ["--include-app", bundle_id]
    cmd += list(cfg.recorder.extra_args)
    return cmd


class Recorder:
    def __init__(self, cfg: Config, startup_check_s: float = 2.0, dir_wait_s: float = 5.0):
        self.cfg = cfg
        self.startup_check_s = startup_check_s
        self.dir_wait_s = dir_wait_s
        self.proc: subprocess.Popen | None = None
        self.session_dir: Path | None = None
        self._log_path: Path | None = None
        self._log_fh = None

    @property
    def returncode(self) -> int | None:
        return self.proc.returncode if self.proc else None

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, session_name: str, bundle_id: str) -> Path:
        """Начинает запись: микрофон и звук одного приложения (того, где идёт встреча)."""
        if not bundle_id:
            raise RecorderError(
                "не задан bundle_id приложения встреч ([apps.<имя>] в config.local.toml) — без него записалось бы "
                "звучание всей системы. Узнать: osascript -e 'id of app \"<имя приложения>\"'"
            )
        if shutil.which(self.cfg.recorder.binary) is None:
            raise RecorderError(f"не найден {self.cfg.recorder.binary} (brew install pmoust/audiorec/audiorec)")
        out_dir = self.cfg.recordings_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        log_dir = out_dir / ".logs"
        log_dir.mkdir(exist_ok=True)
        self._log_path = log_dir / f"{session_name}.log"
        self._log_fh = open(self._log_path, "ab")
        cmd = build_command(self.cfg, out_dir, session_name, bundle_id)
        self.proc = subprocess.Popen(
            cmd, stdout=self._log_fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.session_dir = out_dir / session_name
        deadline = time.monotonic() + self.dir_wait_s
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RecorderError(f"рекордер завершился сразу (код {self.proc.returncode}): {self._tail()}")
            if self.session_dir.exists():
                break
            time.sleep(0.1)
        time.sleep(self.startup_check_s)
        if self.proc.poll() is not None:
            raise RecorderError(f"рекордер завершился сразу (код {self.proc.returncode}): {self._tail()}")
        return self.session_dir

    def _tail(self, n: int = 400) -> str:
        try:
            return self._log_path.read_text(errors="replace")[-n:].strip()  # type: ignore[union-attr]
        except (OSError, AttributeError):
            return ""

    def stop(self, timeout: float = 15.0) -> int | None:
        p = self.proc
        if p is None:
            return None
        if p.poll() is None:
            # SIGINT — обычная остановка (рекордер дописывает заголовки и manifest.json). Зависшему процессу
            # Watcher даёт короткий timeout: тогда и SIGTERM ждём не дольше, и быстрее доходим до SIGKILL.
            for sig, wait in ((signal.SIGINT, timeout), (signal.SIGTERM, min(5.0, timeout)), (signal.SIGKILL, 5.0)):
                try:
                    os.kill(p.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    p.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
        if self._log_fh:
            self._log_fh.close()
            self._log_fh = None
        return p.returncode

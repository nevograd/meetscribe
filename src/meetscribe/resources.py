"""Память этого Mac: сколько свободно сейчас и сколько занял процесс на пике. Только стандартная библиотека.

На Mac с 16 ГБ тяжёлые шаги обработки (распознавание, диаризация, языковая модель) идут по одному, и перед
каждым проверяется, хватит ли свободной памяти (stages.py, daemon.py). Свободная память берётся у ядра —
тот же показатель, что печатает системная программа memory_pressure («System-wide memory free percentage»);
пик процесса — его «след в памяти» (phys footprint): в отличие от resident size в него входит и память
графического ускорителя, где лежат веса моделей.
"""
from __future__ import annotations

import ctypes
import gc
import os
import subprocess
import sys
from pathlib import Path

GB = 1024 ** 3


def _sysctl(name: str) -> int | None:
    try:
        out = subprocess.run(["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True, timeout=5).stdout
        return int(out.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


_total: int | None = None


def total_bytes() -> int:
    """Сколько памяти в машине."""
    global _total
    if _total is None:
        _total = _sysctl("hw.memsize") if sys.platform == "darwin" else None
        if _total is None:
            try:
                _total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            except (ValueError, OSError, AttributeError):
                _total = 0
    return _total


def _vm_stat_free() -> int | None:
    """Запасной путь на macOS: свободные, неактивные и вытесняемые страницы из vm_stat."""
    try:
        out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    page, pages = 4096, 0
    for line in out.splitlines():
        if "page size of" in line:
            try:
                page = int(line.split("page size of")[1].split()[0])
            except (IndexError, ValueError):
                pass
            continue
        name, _, value = line.partition(":")
        if name.strip() in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"):
            try:
                pages += int(value.strip().rstrip("."))
            except ValueError:
                pass
    return pages * page if pages else None


def free_bytes() -> int | None:
    """Сколько памяти система может отдать прямо сейчас; None — узнать не удалось (тогда шаги не ждут).

    MEETSCRIBE_FREE_GB подставляет своё значение — для тестов: они не должны зависеть от того, чем занята
    машина, на которой их запускают."""
    forced = os.environ.get("MEETSCRIBE_FREE_GB")
    if forced:
        try:
            return int(float(forced) * GB)
        except ValueError:
            pass
    if sys.platform == "darwin":
        level = _sysctl("kern.memorystatus_level")           # процент свободной памяти по счёту ядра
        if level is not None and 0 <= level <= 100 and total_bytes():
            return total_bytes() * level // 100
        return _vm_stat_free()
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class _RusageInfo(ctypes.Structure):
    """rusage_info_v4 из <sys/resource.h>: нужны только след в памяти и его наибольшее значение за жизнь процесса."""
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size", "resident_size",
        "phys_footprint", "proc_start_abstime", "proc_exit_abstime", "child_user_time", "child_system_time",
        "child_pkg_idle_wkups", "child_interrupt_wkups", "child_pageins", "child_elapsed_abstime",
        "diskio_bytesread", "diskio_byteswritten", "qos_default", "qos_maintenance", "qos_background",
        "qos_utility", "qos_legacy", "qos_user_initiated", "qos_user_interactive", "billed_system_time",
        "serviced_system_time", "logical_writes", "lifetime_max_phys_footprint", "instructions", "cycles",
        "billed_energy", "serviced_energy", "interval_max_phys_footprint", "runnable_time")]


_libproc = None


def _rusage(pid: int) -> _RusageInfo | None:
    global _libproc
    if sys.platform != "darwin":
        return None
    try:
        if _libproc is None:
            _libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        info = _RusageInfo()
        if _libproc.proc_pid_rusage(int(pid), 4, ctypes.byref(info)) != 0:
            return None
        return info
    except (OSError, AttributeError):
        return None


def footprint_bytes(pid: int | None = None) -> int | None:
    """Сколько памяти процесс занимает сейчас."""
    info = _rusage(os.getpid() if pid is None else pid)
    return int(info.phys_footprint) if info is not None else None


def peak_bytes(pid: int | None = None) -> int | None:
    """Наибольший след процесса в памяти за всё время его работы."""
    info = _rusage(os.getpid() if pid is None else pid)
    if info is not None:
        return int(info.lifetime_max_phys_footprint) or int(info.phys_footprint)
    if pid is not None and pid != os.getpid():
        return None
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak if sys.platform == "darwin" else peak * 1024)
    except (ImportError, OSError, ValueError):
        return None


def gb(value: int | float | None) -> float | None:
    return None if value is None else round(value / GB, 2)


def fmt_gb(value: int | float | None) -> str:
    """«3,4 ГБ» — для журнала и причин ожидания."""
    return "?" if value is None else f"{value / GB:.1f}".replace(".", ",") + " ГБ"


def release() -> None:
    """Возвращает системе память выгруженных моделей: сборка мусора и кэши ускорителя (MLX, MPS).

    Модули ускорителей трогаются, только если они уже загружены этим процессом."""
    gc.collect()
    mx = sys.modules.get("mlx.core")
    try:
        if mx is not None:
            mx.clear_cache()
    except Exception:  # noqa: BLE001 - чистка кэша не должна ронять обработку
        pass
    torch = sys.modules.get("torch")
    try:
        if torch is not None and torch.backends.mps.is_available():
            torch.mps.empty_cache()
    except Exception:  # noqa: BLE001
        pass
    gc.collect()

"""How busy the server really is, measured every second: processor, memory and disk.

Nothing here counts people. New heavy work (another video, another recording) starts only while the machine has
room, waits in line for a moment when it is nearly full, and is let through the second it frees up again. That is
what keeps a rush from slowing everyone down or crashing the server."""

from __future__ import annotations

import logging
import os
import shutil
import sys
import threading
import time
from typing import Any

from . import config

logger = logging.getLogger(__name__)

# Optional, preferred backends. The built-in ones (ctypes/Mach//proc) work too, but psutil and NVML are
# more accurate and give us the GPU too. Missing is fine: we fall back silently.
_psutil: Any = None
try:
    import psutil as _psutil_mod  # pyright: ignore[reportMissingModuleSource]

    _psutil = _psutil_mod
except ImportError:
    pass

_pynvml: Any = None
try:
    import pynvml as _pynvml_mod  # pyright: ignore[reportMissingImports]

    _pynvml = _pynvml_mod
except ImportError:
    pass

BUSY_CPU = float(
    config.env("CLIPGRID_BUSY_CPU", "82")
)  # percent: above this, no extra videos are started
MIN_FREE_RAM_GB = float(config.env("CLIPGRID_MIN_FREE_RAM_GB", "1.5"))
MIN_FREE_DISK_GB = float(config.env("CLIPGRID_MIN_FREE_DISK_GB", "3"))
BUSY_GPU = float(
    config.env("CLIPGRID_BUSY_GPU", "85")
)  # percent: above this, renders are deferred

_state: dict[str, Any] = {
    "cpu": 0.0,
    "ram_free": 99.0,
    "disk_free": 99.0,
    "gpu": 0.0,
    "gpu_name": "",
    "at": 0.0,
}
_force = None  # tests only: pretend the server is busy (True) or free (False)
_started = False
_lock = threading.Lock()
_mach = None  # macOS: libSystem and this machine's Mach host port, looked up once


def _mach_numbers(flavor: int, words: int, call: str) -> Any:
    """macOS: one of the kernel's statistics records, as `words` 32-bit numbers.

    macOS has no /proc, so the numbers come from the Mach kernel instead. It checks the length it is handed and
    refuses anything short, so `words` has to be the record's full width even when only the first few are wanted.
    Raises OSError if the kernel will not answer."""
    global _mach
    if _mach is None:
        import ctypes

        lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
        lib.mach_host_self.restype = ctypes.c_uint
        _mach = (ctypes, lib, lib.mach_host_self())
    ctypes, lib, host = _mach
    got = (ctypes.c_uint * words)()
    n = ctypes.c_uint(words)
    if (
        getattr(lib, call)(host, flavor, ctypes.byref(got), ctypes.byref(n)) != 0
    ):  # 0 is KERN_SUCCESS
        raise OSError(f"the Mach kernel refused {call}, flavor {flavor}")
    return got


def _cpu_times() -> tuple[int, int]:
    """(busy, total) processor time so far, in any unit."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        idle, kernel, user = (
            wintypes.FILETIME(),
            wintypes.FILETIME(),
            wintypes.FILETIME(),
        )
        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            )

        def n(f: Any) -> int:
            return int((f.dwHighDateTime << 32) | f.dwLowDateTime)

        total = n(kernel) + n(user)  # kernel time includes idle time
        return total - n(idle), total
    if sys.platform == "darwin":
        # HOST_CPU_LOAD_INFO: four running tick counts, in the order user, system, idle, nice
        c = _mach_numbers(3, 4, "host_statistics")
        total = c[0] + c[1] + c[2] + c[3]
        return total - c[2], total
    with open("/proc/stat", encoding="ascii") as f:
        v = [int(x) for x in f.readline().split()[1:9]]
    return sum(v) - v[3] - v[4], sum(v)  # everything except idle and waiting on disk


def _ram_free_gb() -> float:
    if sys.platform == "win32":
        import ctypes

        class M(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
            ] + [
                (n, ctypes.c_ulonglong)
                for n in ("total", "avail", "tpf", "apf", "tv", "av", "aev")
            ]

        m = M()
        m.dwLength = ctypes.sizeof(M)
        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return float(m.avail) / 1e9
    if sys.platform == "darwin":
        # HOST_VM_INFO64 is 38 numbers wide; the 1st is pages free and the 3rd pages inactive. Inactive pages
        # hold cached file data the kernel takes back the moment something needs the room, so free + inactive is
        # what can be handed out without swapping: the same thing Linux means by MemAvailable.
        v = _mach_numbers(4, 38, "host_statistics64")
        return (v[0] + v[2]) * os.sysconf("SC_PAGESIZE") / 1e9
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1e6
    return 99.0


def _gpu_info() -> tuple[float, str]:
    """Return (util_percent, name) for the first GPU, or (0.0, '') if none/unsupported."""
    if _pynvml is None:
        return 0.0, ""
    try:
        _pynvml.nvmlInit()
        handle = _pynvml.nvmlDeviceGetHandleByIndex(0)
        name = _pynvml.nvmlDeviceGetName(handle)
        if isinstance(name, bytes):
            name = name.decode("utf-8", "replace")
        util = _pynvml.nvmlDeviceGetUtilizationRates(handle)
        return float(util.gpu), str(name)
    except Exception:  # noqa: BLE001
        return 0.0, ""


def _watch() -> None:
    # psutil gives a cleaner, cross-platform CPU reading when available.
    if _psutil is not None:
        try:
            _psutil.cpu_percent(interval=None)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignored exception at app/load.py:163: %s", exc)
    try:
        last = _cpu_times()
    except Exception:  # noqa: BLE001 - a system whose processor we cannot measure (a Mac): leave that out, keep the rest
        last = None
    gpu_name = ""
    while True:
        time.sleep(1)
        if _psutil is not None:
            try:
                _state["cpu"] = 0.55 * _state["cpu"] + 0.45 * _psutil.cpu_percent(
                    interval=None
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception at app/load.py:177: %s", exc)
        elif last is not None:
            try:
                now = _cpu_times()
                used, total = now[0] - last[0], now[1] - last[1]
                last = now
                if total > 0:
                    # smoothed over a few seconds, so one short spike neither holds people up nor lets too much in
                    _state["cpu"] = 0.55 * _state["cpu"] + 0.45 * (100.0 * used / total)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception at app/load.py:187: %s", exc)
        try:
            _state["ram_free"] = _ram_free_gb()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignored exception at app/load.py:191: %s", exc)
        try:
            gpu, name = _gpu_info()
            _state["gpu"] = 0.55 * _state["gpu"] + 0.45 * gpu
            if name:
                gpu_name = name
            _state["gpu_name"] = gpu_name
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignored exception at app/load.py:199: %s", exc)
        try:
            if time.time() - _state["at"] > 15:
                _state["disk_free"] = shutil.disk_usage(config.DATA_DIR).free / 1e9
                _state["at"] = time.time()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignored exception at app/load.py:205: %s", exc)


def start() -> None:
    global _started
    with _lock:
        if not _started:
            _started = True
            threading.Thread(target=_watch, daemon=True, name="load").start()


def busy() -> bool:
    """True while the machine is close to full: nothing extra should start right now."""
    if _force is not None:
        return _force
    start()
    return (
        _state["cpu"] >= BUSY_CPU
        or _state["ram_free"] < MIN_FREE_RAM_GB
        or (_pynvml is not None and _state["gpu"] >= BUSY_GPU)
    )


def disk_full() -> bool:
    start()
    return float(_state["disk_free"]) < MIN_FREE_DISK_GB


def gpu_busy() -> bool:
    """True when the GPU is too hot to render right now."""
    if _force is not None:
        return _force
    start()
    return _pynvml is not None and _state["gpu"] >= BUSY_GPU


def state() -> dict[str, Any]:
    start()
    return {
        "cpu": round(_state["cpu"]),
        "ram_free_gb": round(_state["ram_free"], 1),
        "disk_free_gb": round(_state["disk_free"], 1),
        "gpu": round(_state["gpu"]),
        "gpu_name": _state["gpu_name"],
        "gpu_busy": gpu_busy(),
        "busy": busy(),
        "busy_cpu": BUSY_CPU,
        "busy_gpu": BUSY_GPU,
    }

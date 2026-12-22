"""CPU, memory, swap, disk, load and network usage of this machine."""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys
import time
from typing import Callable, Dict, Optional

import psutil

# On macOS, "/" is a small read-only system snapshot; files live on the data volume.
# Measuring "/" there shows ~50 % on a nearly full disk.
MACOS_DATA_VOLUME = "/System/Volumes/Data"


def default_disk_path() -> str:
    if sys.platform == "darwin" and os.path.isdir(MACOS_DATA_VOLUME):
        return MACOS_DATA_VOLUME
    return os.path.abspath(os.sep)


def _sysctl_reader() -> Optional[Callable[[str], Optional[int]]]:
    """macOS only: read an integer kernel value by name, e.g. "kern.memorystatus_level"."""
    if sys.platform != "darwin":
        return None
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        call = libc.sysctlbyname
    except (OSError, AttributeError, TypeError):
        return None

    def read(name: str) -> Optional[int]:
        value = ctypes.c_int64(0)
        size = ctypes.c_size_t(ctypes.sizeof(value))
        if call(name.encode(), ctypes.byref(value), ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
            return None
        return value.value & 0xFFFFFFFF if size.value == 4 else value.value

    return read


def memory_pressure(read: Callable[[str], Optional[int]]) -> Dict[str, float]:
    """macOS's own view of memory, which "used %" misses: macOS keeps memory nearly full on purpose
    and compresses instead. Pressure is 100 - the kernel's free percentage; the level is what Activity
    Monitor colours its graph by (1 normal, 2 warning, 4 critical)."""
    free = read("kern.memorystatus_level")
    level = read("kern.memorystatus_vm_pressure_level")
    if free is None or level is None or not 0 <= free <= 100:
        return {}
    return {"mem.pressure": 100.0 - free, "mem.pressure_level": float(level)}


class SystemSampler:
    def __init__(self, disk_path: Optional[str] = None) -> None:
        self.disk_path = disk_path or default_disk_path()
        self._sysctl = _sysctl_reader()
        psutil.cpu_percent(None)  # the first reading is always 0, so take it now
        self._last_net = psutil.net_io_counters()
        self._last_ts = time.time()

    def sample(self, ts: Optional[float] = None) -> Dict[str, float]:
        now = ts if ts is not None else time.time()
        vm = psutil.virtual_memory()
        net = psutil.net_io_counters()
        disk = psutil.disk_usage(self.disk_path)
        elapsed = max(now - self._last_ts, 1e-6)
        values = {
            "cpu.percent": psutil.cpu_percent(None),
            "mem.percent": vm.percent,
            "mem.available_mb": vm.available / 1024 ** 2,
            "swap.percent": psutil.swap_memory().percent,
            "disk.percent": disk.percent,
            "disk.used_gb": disk.used / 1024 ** 3,
            "disk.total_gb": disk.total / 1024 ** 3,
            "net.sent_kbps": max(net.bytes_sent - self._last_net.bytes_sent, 0) / 1024 / elapsed,
            "net.recv_kbps": max(net.bytes_recv - self._last_net.bytes_recv, 0) / 1024 / elapsed,
        }
        if hasattr(os, "getloadavg"):  # not on Windows
            values["load.1m"] = os.getloadavg()[0]
        if self._sysctl is not None:
            values.update(memory_pressure(self._sysctl))
        self._last_net, self._last_ts = net, now
        return values

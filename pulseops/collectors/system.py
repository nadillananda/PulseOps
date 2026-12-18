"""CPU, memory, swap, disk, load and network usage of this machine."""
from __future__ import annotations

import os
import sys
import time
from typing import Dict, Optional

import psutil

# On macOS, "/" is a small read-only system snapshot; files live on the data volume.
# Measuring "/" there shows ~50 % on a nearly full disk.
MACOS_DATA_VOLUME = "/System/Volumes/Data"


def default_disk_path() -> str:
    if sys.platform == "darwin" and os.path.isdir(MACOS_DATA_VOLUME):
        return MACOS_DATA_VOLUME
    return os.path.abspath(os.sep)


class SystemSampler:
    def __init__(self, disk_path: Optional[str] = None) -> None:
        self.disk_path = disk_path or default_disk_path()
        psutil.cpu_percent(None)  # the first reading is always 0, so take it now
        self._last_net = psutil.net_io_counters()
        self._last_ts = time.time()

    def sample(self, ts: Optional[float] = None) -> Dict[str, float]:
        now = ts if ts is not None else time.time()
        vm = psutil.virtual_memory()
        net = psutil.net_io_counters()
        elapsed = max(now - self._last_ts, 1e-6)
        values = {
            "cpu.percent": psutil.cpu_percent(None),
            "mem.percent": vm.percent,
            "mem.available_mb": vm.available / 1024 ** 2,
            "swap.percent": psutil.swap_memory().percent,
            "disk.percent": psutil.disk_usage(self.disk_path).percent,
            "net.sent_kbps": max(net.bytes_sent - self._last_net.bytes_sent, 0) / 1024 / elapsed,
            "net.recv_kbps": max(net.bytes_recv - self._last_net.bytes_recv, 0) / 1024 / elapsed,
        }
        if hasattr(os, "getloadavg"):  # not on Windows
            values["load.1m"] = os.getloadavg()[0]
        self._last_net, self._last_ts = net, now
        return values

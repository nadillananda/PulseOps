"""Per-app memory and CPU: every process, grouped into apps, with growth over time.

Only a process's name, executable file name and numbers are kept. Command lines are read for
interpreters only, and only the file name of the script survives (the rest can hold secrets).
Nothing here signals, kills or re-prioritises a process.
"""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import psutil

from pulseops.forecast import linear_fit

log = logging.getLogger("pulseops.collectors.processes")

MB = 1024 ** 2
MAX_NAME = 80
UNKNOWN = "unknown"

HISTORY_S = 30 * 60  # kept in memory: the memory incident's attribution window
GROWTH_WINDOW_S = 15 * 60
GROWTH_MIN_SPAN_S = 5 * 60  # shorter histories give wild slopes (a tab opening reads as +500 MB/min)
GROWING_MIN_MB_PER_MIN = 5.0
GROWING_MIN_UP = 0.7  # share of intervals that went up
GROWING_MIN_SPAN_S = 10 * 60
# A leak this fast is obvious long before 10 minutes; waiting would hide it until it's too late.
FAST_MB_PER_MIN = 50.0
FAST_MIN_SPAN_S = 3 * 60

STORE_TOP_MEMORY = 25
STORE_TOP_CPU = 10

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_BUNDLE = re.compile(r"/([^/]+)\.app/")
_INTERPRETER = re.compile(r"^(python|node|nodejs|java|ruby|php|dotnet)(?:[\d.]*)(?:\.exe)?$", re.IGNORECASE)

# Per interpreter: options followed by inline code (no script to name), options followed by a value
# to skip, and options followed by the thing being run.
_ARG_RULES: Dict[str, Tuple[Set[str], Set[str], Set[str]]] = {
    "python": ({"-c"}, {"-W", "-X", "-Q"}, {"-m"}),
    "node": ({"-e", "--eval", "-p", "--print"},
             {"-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions"}, set()),
    "java": (set(), {"-cp", "-classpath", "--class-path", "-p", "--module-path", "--add-modules",
                     "--add-opens", "--add-exports"}, {"-jar", "-m", "--module"}),
    "ruby": ({"-e"}, {"-I", "-r", "-C", "-E"}, set()),
    "php": ({"-r"}, {"-d", "-c", "-z"}, {"-f"}),
    "dotnet": (set(), set(), set()),
}


# ------------------------------------------------------------------ grouping (PRD 5.4)

def clean_name(text: Optional[str]) -> str:
    """Any program can pick its own name: drop control characters and cap the length."""
    cleaned = _CONTROL.sub("", text or "").strip()[:MAX_NAME].strip()
    return cleaned or UNKNOWN


def interpreter(name: str) -> Optional[str]:
    match = _INTERPRETER.match(name or "")
    if not match:
        return None
    word = match.group(1).lower()
    return "node" if word == "nodejs" else word


def script_name(kind: str, args: Sequence[str]) -> Optional[str]:
    """File name of the first non-option argument, e.g. ["node", "--inspect", "src/api.js"] -> "api.js"."""
    code_flags, value_flags, target_flags = _ARG_RULES.get(kind, (set(), set(), set()))
    skip = False
    take = False
    for arg in args[1:]:
        if take:
            return _basename(arg)
        if skip:
            skip = False
            continue
        if arg in code_flags:
            return None
        if arg in value_flags:
            skip = True
        elif arg in target_flags:
            take = True
        elif arg == "--":
            take = True
        elif not arg.startswith("-"):
            return _basename(arg)
    return None


def _basename(arg: str) -> Optional[str]:
    base = arg.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return base or None


def bundle_name(exe: Optional[str]) -> Optional[str]:
    """Outermost macOS .app bundle in the executable path."""
    match = _BUNDLE.search(exe or "")
    return match.group(1) if match else None


def systemd_unit(cgroup: str) -> Optional[str]:
    """The service a process runs under, from the text of /proc/<pid>/cgroup."""
    for line in cgroup.splitlines():
        path = line.rsplit(":", 1)[-1]
        units = [part for part in path.split("/") if part.endswith(".service") and not part.startswith("user@")]
        if units:
            return units[-1]
    return None


def app_for(name: str, exe: Optional[str], cmdline: Callable[[], Sequence[str]],
            cgroup: Callable[[], Optional[str]]) -> str:
    """Group a process into an app; the first rule that matches wins.

    `cmdline` and `cgroup` are only called when needed, so most processes are never asked for them.
    """
    exe_name = _basename(exe) if exe else None
    kind = interpreter(name) or interpreter(exe_name or "")
    bundle = bundle_name(exe)
    # macOS ships Python inside Python.app (itself inside Xcode.app): a script run by it is its own
    # app, not "Xcode". So an interpreter's bundle doesn't name the app; its script does.
    if bundle and not kind:
        return clean_name(bundle)
    unit = cgroup()
    if unit:
        return clean_name(unit)
    if kind:
        try:
            script = script_name(kind, cmdline())
        except (psutil.Error, OSError):
            script = None
        return clean_name(f"{kind} {script}" if script else kind)
    return clean_name(name or exe_name)


# ------------------------------------------------------------------ scanning

class _RusageInfoV0(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size",
        "resident_size", "phys_footprint", "proc_start_abstime", "proc_exit_abstime")]


def _footprint_reader() -> Optional[Callable[[int], Optional[int]]]:
    """macOS only: a process's physical footprint, the "Memory" column of Activity Monitor.

    Under memory pressure macOS compresses pages, and RSS leaves those out: a leaking app can show
    38 MB of RSS while it holds 380 MB. The footprint counts them. Readable without root for this
    user's processes; returns None where it can't be read, and RSS is used instead.
    """
    if sys.platform != "darwin":
        return None
    try:
        libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib", use_errno=True)
        call = libproc.proc_pid_rusage
        call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(_RusageInfoV0)]
        call.restype = ctypes.c_int
    except (OSError, AttributeError):
        return None

    def read(pid: int) -> Optional[int]:
        info = _RusageInfoV0()
        return info.phys_footprint if call(pid, 0, ctypes.byref(info)) == 0 else None  # 0 = RUSAGE_INFO_V0

    return read

@dataclass(frozen=True)
class Proc:
    pid: int
    name: str
    app: str
    rss_mb: float
    cpu_percent: float  # share of the whole machine, 0-100
    started_ts: Optional[float]
    user: Optional[str]


@dataclass(frozen=True)
class Scan:
    ts: float
    total_mb: float
    used_mb: float
    cpu_percent: Optional[float]  # whole machine; None until there are two readings
    processes: List[Proc]
    unreadable: int


class ProcessSampler:
    """Reads every process this user is allowed to see. Runs without root."""

    ATTRS = ["pid", "name", "exe", "memory_info", "cpu_times", "create_time", "username"]

    def __init__(self) -> None:
        self._cpu: Dict[Tuple[int, float], float] = {}  # (pid, start) -> cpu seconds at the last scan
        self._machine = psutil.cpu_times()
        self._last = time.monotonic()
        self._cores = psutil.cpu_count() or 1
        self._busy = threading.Lock()
        self._slow_warned = False
        self._footprint = _footprint_reader()

    def scan(self, ts: Optional[float] = None) -> Optional[Scan]:
        if not self._busy.acquire(blocking=False):
            return None  # the previous scan is still running: skip this one
        try:
            return self._scan(time.time() if ts is None else ts)
        finally:
            self._busy.release()

    def _scan(self, now: float) -> Scan:
        started = time.monotonic()
        elapsed = max(started - self._last, 1e-6)
        machine = psutil.cpu_times()
        machine_pct = _busy_percent(self._machine, machine)
        self._machine, self._last = machine, started
        cpu_scale = 100.0 / (elapsed * self._cores)

        procs: List[Proc] = []
        seen: Dict[Tuple[int, float], float] = {}
        unreadable = 0
        for p in psutil.process_iter(self.ATTRS, ad_value=None):
            info = p.info
            mem = info.get("memory_info")
            if mem is None:
                unreadable += 1
                continue
            if mem.rss == 0:
                continue  # kernel threads
            resident = mem.rss
            if self._footprint is not None:
                resident = self._footprint(info["pid"]) or resident
            name = clean_name(info.get("name"))
            app = app_for(name, info.get("exe"), p.cmdline, lambda pid=info["pid"]: _read_cgroup(pid))
            created = info.get("create_time")
            cpu_pct = 0.0
            times = info.get("cpu_times")
            if times is not None:
                key = (info["pid"], created or 0.0)
                total = times.user + times.system
                seen[key] = total
                if key in self._cpu:
                    cpu_pct = max(0.0, total - self._cpu[key]) * cpu_scale
            procs.append(Proc(info["pid"], name, app, resident / MB, min(cpu_pct, 100.0), created, info.get("username")))
        self._cpu = seen

        vm = psutil.virtual_memory()
        took = time.monotonic() - started
        if took > 1.0 and not self._slow_warned:
            self._slow_warned = True
            log.warning("process scan took %.1fs for %d processes", took, len(procs))
        return Scan(now, vm.total / MB, (vm.total - vm.available) / MB, machine_pct, procs, unreadable)


def _busy_percent(before, after) -> Optional[float]:
    idle = lambda t: t.idle + getattr(t, "iowait", 0.0)  # noqa: E731
    total = sum(after) - sum(before)
    if total <= 0:
        return None
    return max(0.0, min(100.0, 100.0 * (1 - (idle(after) - idle(before)) / total)))


def _read_cgroup(pid: int) -> Optional[str]:
    if not sys.platform.startswith("linux"):
        return None
    try:
        with open(f"/proc/{pid}/cgroup", encoding="utf-8", errors="replace") as f:
            return systemd_unit(f.read(4096))
    except OSError:
        return None


# ------------------------------------------------------------------ apps, growth and history

@dataclass(frozen=True)
class AppStat:
    app: str
    processes: int
    rss_mb: float
    cpu_percent: float
    started_ts: Optional[float]  # oldest process
    growth_mb_per_min: Optional[float]
    growing: bool


@dataclass(frozen=True)
class Snapshot:
    ts: float
    total_mb: float
    used_mb: float
    cpu_percent: Optional[float]
    unreadable: int
    apps: List[AppStat]  # biggest first
    processes: List[Proc]


def group(processes: Iterable[Proc]) -> Dict[str, Tuple[int, float, float, Optional[float]]]:
    """app -> (process count, rss MB, cpu %, oldest start)."""
    out: Dict[str, Tuple[int, float, float, Optional[float]]] = {}
    for p in processes:
        n, rss, cpu, start = out.get(p.app, (0, 0.0, 0.0, None))
        if p.started_ts is not None:
            start = p.started_ts if start is None else min(start, p.started_ts)
        out[p.app] = (n + 1, rss + p.rss_mb, cpu + p.cpu_percent, start)
    return out


def growth_points(points: Sequence[Tuple[float, float]], now: float, started_ts: Optional[float]) -> List[Tuple[float, float]]:
    """The part of an app's history its trend is measured on: the last 15 min since it (re)started."""
    since = now - GROWTH_WINDOW_S
    if started_ts is not None:
        since = max(since, started_ts)
    return [p for p in points if p[0] >= since]


def growth_per_min(points: Sequence[Tuple[float, float]], min_span_s: float = GROWTH_MIN_SPAN_S) -> Optional[float]:
    """Slope of memory over time in MB/min, or None with too little history."""
    if len(points) < 4 or points[-1][0] - points[0][0] < min_span_s:
        return None
    try:
        return linear_fit(points).slope * 60.0
    except ValueError:
        return None


def is_growing(points: Sequence[Tuple[float, float]]) -> bool:
    """A steady climb: fast enough, mostly upward steps, and long enough to not be a blip."""
    growth = growth_per_min(points, min_span_s=FAST_MIN_SPAN_S)
    if growth is None or growth < GROWING_MIN_MB_PER_MIN:
        return False
    steps = [b[1] - a[1] for a, b in zip(points, points[1:])]
    if sum(1 for d in steps if d > 0) < GROWING_MIN_UP * len(steps):
        return False
    span = points[-1][0] - points[0][0]
    return span >= GROWING_MIN_SPAN_S or (growth >= FAST_MB_PER_MIN and span >= FAST_MIN_SPAN_S)


class AppTracker:
    """Recent per-app history (in memory) and the latest snapshot of every app.

    Every scan adds one total and one point per app present, all at the same timestamp, so
    attribution can compare an app with the machine at exactly the same moments.
    """

    def __init__(self, history_s: float = HISTORY_S) -> None:
        self.history_s = history_s
        self._lock = threading.Lock()
        self._apps: Dict[str, Deque[Tuple[float, float, float]]] = {}  # app -> (ts, rss MB, cpu %)
        self._totals: Deque[Tuple[float, float, Optional[float]]] = deque()  # (ts, used MB, cpu %)
        self.latest: Optional[Snapshot] = None

    def add(self, scan: Scan) -> Snapshot:
        now = scan.ts
        grouped = group(scan.processes)
        with self._lock:
            self._totals.append((now, scan.used_mb, scan.cpu_percent))
            for app, (_, rss, cpu, _) in grouped.items():
                self._apps.setdefault(app, deque()).append((now, rss, cpu))
            self._prune(now - self.history_s)
            stats = []
            for app, (n, rss, cpu, start) in grouped.items():
                points = growth_points([(t, v) for t, v, _ in self._apps[app]], now, start)
                growing = is_growing(points)
                # A fast leak is flagged after 3 minutes; show its rate then too, not "–" until 5.
                growth = growth_per_min(points, FAST_MIN_SPAN_S if growing else GROWTH_MIN_SPAN_S)
                stats.append(AppStat(app, n, rss, cpu, start, growth, growing))
            stats.sort(key=lambda s: s.rss_mb, reverse=True)
            self.latest = Snapshot(now, scan.total_mb, scan.used_mb, scan.cpu_percent, scan.unreadable,
                                   stats, list(scan.processes))
            return self.latest

    def _prune(self, cutoff: float) -> None:
        while self._totals and self._totals[0][0] < cutoff:
            self._totals.popleft()
        for app in list(self._apps):
            points = self._apps[app]
            while points and points[0][0] < cutoff:
                points.popleft()
            if not points:
                del self._apps[app]

    def window(self, since: float) -> Tuple[List[Tuple[float, float, Optional[float]]], Dict[str, List[Tuple[float, float, float]]]]:
        """Totals and per-app points from `since` on (copies, safe to use without the lock)."""
        with self._lock:
            totals = [t for t in self._totals if t[0] >= since]
            apps = {app: [p for p in pts if p[0] >= since] for app, pts in self._apps.items()}
        return totals, {app: pts for app, pts in apps.items() if pts}

    def points(self, app: str, since: float) -> List[Tuple[float, float, float]]:
        with self._lock:
            return [p for p in self._apps.get(app, ()) if p[0] >= since]


def rows_to_store(snapshot: Snapshot) -> List[Tuple[str, int, float, float, Optional[float]]]:
    """Only the apps worth keeping history for: top 25 by memory, top 10 by CPU and any growing app."""
    keep = {s.app for s in snapshot.apps[:STORE_TOP_MEMORY]}
    keep |= {s.app for s in sorted(snapshot.apps, key=lambda s: s.cpu_percent, reverse=True)[:STORE_TOP_CPU]}
    keep |= {s.app for s in snapshot.apps if s.growing}
    return [(s.app, s.processes, s.rss_mb, s.cpu_percent, s.started_ts) for s in snapshot.apps if s.app in keep]


async def process_loop(store, sampler, tracker: AppTracker, interval: float) -> None:
    """Scan every `interval` seconds. A scan that overruns its slot makes the next one wait for the
    following slot rather than run back to back."""
    while True:
        started = time.monotonic()
        try:
            scan = await asyncio.to_thread(sampler.scan)
            if scan is not None:
                snapshot = tracker.add(scan)
                store.insert_app_samples(snapshot.ts, rows_to_store(snapshot))
        except Exception:
            log.exception("%s failed", type(sampler).__name__)
        await asyncio.sleep(interval - (time.monotonic() - started) % interval)

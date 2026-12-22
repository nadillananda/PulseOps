"""Which folders use the disk, and which ones are growing.

Every 30 minutes the folders in the home folder (and the temp folder) are measured. The walk is done
in small time slices so it never hogs the disk or CPU, and it can stop and resume. It never follows
symbolic links, never crosses onto another disk, and counts a hard-linked file once.

On macOS some folders are behind privacy prompts (Desktop, Documents, Downloads, other apps' data,
iCloud). Reading them would make macOS ask the person at the screen, so they are skipped unless listed
in PULSEOPS_DISK_FOLDERS.
"""
from __future__ import annotations

import asyncio
import logging
import os
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Set, Tuple

log = logging.getLogger("pulseops.collectors.folders")

# Folders whose subfolders are measured one by one: apps keep their data there, so "~/Library/Developer"
# says more than "~/Library". Relative to the home folder.
EXPAND = frozenset({"Library", "Library/Application Support", ".cache", ".local", ".local/share"})

# macOS: reading these asks for permission, or reads another app's private data. Relative to the home folder.
MACOS_PROTECTED = frozenset({
    "Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music",
    "Library/Containers", "Library/Group Containers", "Library/Daemon Containers", "Library/Mobile Documents",
    "Library/CloudStorage", "Library/Mail", "Library/Messages", "Library/Safari", "Library/Calendars",
    "Library/Reminders", "Library/HomeKit", "Library/Cookies", "Library/Suggestions", "Library/Biome",
    "Library/Accounts", "Library/IdentityServices", "Library/Sharing", "Library/PersonalizationPortrait",
    "Library/Trial", "Library/DuetExpertCenter", "Library/Assistant", "Library/Shortcuts", "Library/Photos",
    "Library/Application Support/AddressBook", "Library/Application Support/CallHistoryDB",
    "Library/Application Support/CallHistoryTransactions", "Library/Application Support/com.apple.TCC",
    "Library/Application Support/FileProvider", "Library/Application Support/Knowledge",
    "Library/Application Support/MobileSync", "Library/Application Support/com.apple.sharedfilelist",
})

MIN_SHOWN_BYTES = 1024 * 1024  # folders smaller than 1 MB are left out of the results


@dataclass(frozen=True)
class Target:
    label: str  # "~/Library/Developer"
    path: str
    loose: bool = False  # only the files directly inside, not its subfolders


@dataclass(frozen=True)
class FolderSize:
    label: str
    bytes: int
    files: int


def home_label(path: str, home: str) -> str:
    rel = os.path.relpath(path, home)
    return "~" if rel == "." else ("~/" + rel if not rel.startswith("..") else path)


def allocated(st: os.stat_result) -> int:
    """Space taken on disk: sparse files (like a VM's disk image) count what they really use."""
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


@dataclass
class _Walk:
    target: Target
    stack: List[str]
    bytes: int = 0
    files: int = 0
    seen: Set[Tuple[int, int]] = field(default_factory=set)  # hard links: count each file once


class FolderScanner:
    def __init__(self, home: Optional[str] = None, extra: Sequence[str] = (), include_temp: bool = True,
                 protected: Optional[Sequence[str]] = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.home = os.path.abspath(os.path.expanduser(home or "~"))
        self.extra = [os.path.abspath(os.path.expanduser(p)) for p in extra]
        self.include_temp = include_temp
        self.protected = frozenset(MACOS_PROTECTED if protected is None and sys.platform == "darwin"
                                   else (protected or ()))
        self.clock = clock
        self._dev = os.stat(self.home).st_dev
        self._queue: List[Target] = []
        self._walk: Optional[_Walk] = None
        self.skipped: List[str] = []  # protected folders that exist and were left out
        self.unreadable = 0
        self.cycle_started: Optional[float] = None
        self.cycle_finished: Optional[float] = None

    @property
    def running(self) -> bool:
        return self._walk is not None or bool(self._queue)

    def remaining(self) -> int:
        return len(self._queue) + (1 if self._walk else 0)

    def targets(self) -> List[Target]:
        """What one cycle measures. Folders that can't be listed are skipped and counted."""
        out: List[Target] = []
        skipped: List[str] = []
        extra = set(self.extra)

        def add(path: str) -> None:
            for entry in self._entries(path):
                if not self._is_dir(entry):
                    continue
                rel = os.path.relpath(entry.path, self.home)
                if rel in self.protected and entry.path not in extra:
                    skipped.append(rel)
                elif rel in EXPAND:
                    add(entry.path)
                    out.append(Target(home_label(entry.path, self.home) + " (loose files)", entry.path, loose=True))
                else:
                    out.append(Target(home_label(entry.path, self.home), entry.path))

        add(self.home)
        out.append(Target("~ (loose files)", self.home, loose=True))
        covered = {t.path for t in out if not t.loose}
        for path in self.extra:
            if path not in covered and os.path.isdir(path):
                out.append(Target(home_label(path, self.home), path))
        temp = os.path.realpath(tempfile.gettempdir())
        if self.include_temp and not temp.startswith(self.home + os.sep):
            out.append(Target("Temporary files", temp))
        self.skipped = sorted(skipped)
        return out

    def start_cycle(self) -> None:
        self._queue = list(reversed(self.targets()))
        self._walk = None
        self.unreadable = 0
        self.cycle_started = time.time()

    def step(self, budget_s: float) -> List[FolderSize]:
        """Walk for about `budget_s` seconds. Returns the folders finished in this slice.

        The clock is checked between directories, so one huge directory can run a little over.
        """
        deadline = self.clock() + budget_s
        done: List[FolderSize] = []
        while self.running and self.clock() < deadline:
            if self._walk is None:
                target = self._queue.pop()
                self._walk = _Walk(target, [target.path])
            walk = self._walk
            while walk.stack and self.clock() < deadline:
                self._list(walk, walk.stack.pop())
            if walk.stack:
                break  # out of time; carry on next slice
            if walk.bytes >= MIN_SHOWN_BYTES:
                done.append(FolderSize(walk.target.label, walk.bytes, walk.files))
            self._walk = None
            if not self._queue:
                self.cycle_finished = time.time()
        return done

    def _list(self, walk: _Walk, path: str) -> None:
        for entry in self._entries(path):
            try:
                st = entry.stat(follow_symlinks=False)  # a link is counted as itself, never followed
            except OSError:
                self.unreadable += 1
                continue
            if stat.S_ISDIR(st.st_mode):
                rel = os.path.relpath(entry.path, self.home)
                if not (walk.target.loose or st.st_dev != self._dev or rel in self.protected):
                    walk.stack.append(entry.path)
                continue
            if st.st_nlink > 1:
                key = (st.st_dev, st.st_ino)
                if key in walk.seen:
                    continue
                walk.seen.add(key)
            walk.bytes += allocated(st)
            walk.files += 1

    def _entries(self, path: str) -> List[os.DirEntry]:
        try:
            with os.scandir(path) as it:
                return list(it)
        except OSError:
            self.unreadable += 1
            return []

    @staticmethod
    def _is_dir(entry: os.DirEntry) -> bool:
        try:
            return entry.is_dir(follow_symlinks=False)
        except OSError:
            return False


async def folder_loop(store, scanner, interval: float, slice_s: float = 1.0, pause_s: float = 4.0) -> None:
    """Measure every folder each `interval` seconds, one short slice at a time so the disk stays quiet."""
    while True:
        started = time.monotonic()
        scanner.start_cycle()
        measured = 0
        try:
            while scanner.running:
                sizes = await asyncio.to_thread(scanner.step, slice_s)
                if sizes:
                    store.insert_folder_sizes(time.time(), [(f.label, f.bytes, f.files) for f in sizes])
                    measured += len(sizes)
                await asyncio.sleep(pause_s)
            log.info("measured %d folders in %.0f s", measured, time.monotonic() - started)
        except Exception:
            log.exception("folder scan failed")
        await asyncio.sleep(max(60.0, interval - (time.monotonic() - started)))

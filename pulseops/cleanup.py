"""Cleanup: find caches, old logs, old downloads and screenshots, and move chosen ones to the Trash.

Scanning only reads, and only fixed folders in the home of the user PulseOps runs as. Nothing is
ever deleted: chosen items are moved to the Trash, where they can be restored. The browser only
sends ids from the last scan, never paths, and each item is checked again just before it moves:
still inside its folder, not a symlink, and (for files) unchanged since the scan.
"""
from __future__ import annotations

import hashlib
import logging
import os
import plistlib
import shutil
import stat
import struct
import sys
import threading
import time
import zlib
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

log = logging.getLogger("pulseops.cleanup")

DAY = 86400
LOGS_OLDER_THAN_S = 30 * DAY
DOWNLOADS_UNUSED_S = 90 * DAY
MAX_FILES_PER_ITEM = 200_000  # sizes of bigger folders are shown as "at least"
MAX_ITEMS_PER_CATEGORY = 2000
SCAN_BUDGET_S = 120.0
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".heic": "image/heic",
               ".gif": "image/gif"}
VIDEO_TYPES = {".mov", ".mp4"}
SCREENSHOT_PREFIXES = ("screenshot", "screen shot", "screen recording", "bildschirmfoto", "capture d",
                       "captura de pantalla", "schermata", "スクリーンショット")


@dataclass(frozen=True)
class Category:
    id: str
    label: str
    description: str
    select_all: bool = True  # False: items are ticked one by one
    gallery: bool = False


CATEGORIES = (
    Category("caches", "App & browser caches",
             "Files apps keep to load faster. Apps rebuild them; quit an app before removing its cache."),
    Category("developer", "Developer caches",
             "Build output and package downloads (Xcode, npm, pip, Homebrew…). Rebuilt when needed."),
    Category("logs", "Old logs", "Log files that haven't changed for 30 days."),
    Category("downloads", "Old downloads",
             "Files in Downloads not opened or changed for 90 days. Check each one before removing it.",
             select_all=False),
    Category("screenshots", "Screenshots", "Screenshots and screen recordings.", gallery=True),
)
CATEGORY_IDS = {c.id for c in CATEGORIES}

# Developer caches: (path under home, label). Each is one item, or one item per entry for "*".
_DEV_CACHES = {
    "darwin": (("Library/Developer/Xcode/DerivedData/*", "Xcode build data"),
               ("Library/Caches/Homebrew", "Homebrew downloads"), ("Library/Caches/pip", "pip downloads"),
               ("Library/Caches/Yarn", "Yarn cache"), ("Library/Caches/CocoaPods", "CocoaPods cache"),
               ("Library/Caches/go-build", "Go build cache"), (".npm/_cacache", "npm cache"),
               (".gradle/caches", "Gradle cache")),
    "linux": ((".cache/Homebrew", "Homebrew downloads"), (".cache/pip", "pip downloads"),
              (".cache/yarn", "Yarn cache"), (".cache/go-build", "Go build cache"),
              (".npm/_cacache", "npm cache"), (".gradle/caches", "Gradle cache")),
}


@dataclass
class Item:
    id: str
    category: str
    path: str
    name: str
    size: int  # bytes
    files: int
    modified_ts: float
    used_ts: float  # last opened or changed
    approx: bool = False  # the folder was too big to count fully
    is_dir: bool = False
    image: bool = False
    video: bool = False
    root: str = ""  # the folder it was found in; it must still be inside it when moved
    note: str = ""

    def public(self, home: Path) -> dict:
        data = asdict(self)
        data.pop("root")
        data["where"] = home_relative(self.path, home)
        return data


@dataclass
class ScanState:
    status: str = "idle"  # idle | scanning | done | failed
    started_ts: Optional[float] = None
    finished_ts: Optional[float] = None
    items: Dict[str, Item] = field(default_factory=dict)
    skipped: int = 0  # entries that couldn't be read


class CleanupError(Exception):
    pass


# ------------------------------------------------------------------ where to look

def _item_id(path: str) -> str:
    return hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def screenshot_folder(home: Path, platform: str) -> List[Path]:
    if platform == "darwin":
        plist = home / "Library/Preferences/com.apple.screencapture.plist"
        try:
            with open(plist, "rb") as f:
                location = plistlib.load(f).get("location")
            if isinstance(location, str) and location:
                custom = Path(os.path.expanduser(location))
                if custom.is_dir():
                    return [custom]
        except (OSError, plistlib.InvalidFileException, ValueError):
            pass
        return [home / "Desktop"]
    return [home / "Pictures/Screenshots", home / "Pictures"]


def is_screenshot(name: str) -> bool:
    lower = name.lower()
    ext = os.path.splitext(lower)[1]
    return lower.startswith(SCREENSHOT_PREFIXES) and (ext in IMAGE_TYPES or ext in VIDEO_TYPES)


# ------------------------------------------------------------------ the trash

class Trash:
    """Moves items into the user's Trash. Same-disk moves only: nothing is copied or deleted."""

    def __init__(self, folder: Path, freedesktop: bool = False) -> None:
        self.folder = folder
        self.freedesktop = freedesktop  # Linux: files/ + info/*.trashinfo, so file managers can restore

    @classmethod
    def for_platform(cls, home: Path, platform: str) -> "Trash":
        if platform == "darwin":
            return cls(home / ".Trash")
        data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
        return cls(data / "Trash", freedesktop=True)

    def files_dir(self) -> Path:
        return self.folder / "files" if self.freedesktop else self.folder

    def move(self, path: Path) -> Path:
        target_dir = self.files_dir()
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.lstat(path).st_dev != os.stat(target_dir).st_dev:
            raise CleanupError("it is on another disk than the Trash")
        target = _free_name(target_dir, path.name)
        if self.freedesktop:
            info_dir = self.folder / "info"
            info_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            info = info_dir / (target.name + ".trashinfo")
            fd = os.open(info, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(f"[Trash Info]\nPath={quote(str(path))}\n"
                        f"DeletionDate={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n")
        os.rename(path, target)
        return target


def _free_name(folder: Path, name: str) -> Path:
    stem, ext = os.path.splitext(name)
    candidate = folder / name
    n = 2
    while os.path.lexists(candidate):
        candidate = folder / f"{stem} {n}{ext}"
        n += 1
    return candidate


# ------------------------------------------------------------------ scanning

def _measure(path: Path, deadline: float) -> Tuple[int, int, float, bool]:
    """(bytes, files, newest change, approx) of a file or folder, without following symlinks."""
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size, 1, st.st_mtime, False
    total, files, newest = 0, 0, st.st_mtime
    stack = [str(path)]
    while stack:
        if files >= MAX_FILES_PER_ITEM or time.monotonic() > deadline:
            return total, files, newest, True
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(est.st_mode):
                        stack.append(entry.path)
                    elif stat.S_ISREG(est.st_mode):
                        total += est.st_size
                        files += 1
                        newest = max(newest, est.st_mtime)
        except OSError:
            continue
    return total, files, newest, False


class Cleanup:
    def __init__(self, home: Path, platform: str = sys.platform, trash: Optional[Trash] = None,
                 now: Callable[[], float] = time.time) -> None:
        self.home = home
        self.platform = "darwin" if platform == "darwin" else "linux"
        self.trash = trash or Trash.for_platform(home, self.platform)
        self.now = now
        self.state = ScanState()
        self._lock = threading.Lock()

    # Scanning

    def start_scan(self) -> bool:
        """Scan in a background thread. False when a scan is already running."""
        with self._lock:
            if self.state.status == "scanning":
                return False
            self.state = ScanState(status="scanning", started_ts=self.now(), items=self.state.items)
        threading.Thread(target=self._scan_safely, name="pulseops-cleanup-scan", daemon=True).start()
        return True

    def _scan_safely(self) -> None:
        try:
            items, skipped = self.scan()
            with self._lock:
                self.state = ScanState("done", self.state.started_ts, self.now(), items, skipped)
        except Exception:
            log.exception("cleanup scan failed")
            with self._lock:
                self.state.status = "failed"
                self.state.finished_ts = self.now()

    def scan(self) -> Tuple[Dict[str, Item], int]:
        deadline = time.monotonic() + SCAN_BUDGET_S
        found: List[Item] = []
        skipped = 0
        dev_paths = set()
        for pattern, label in _DEV_CACHES[self.platform]:
            for path in self._expand(pattern):
                dev_paths.add(str(path))
                item = self._item("developer", path, path.parent, deadline,
                                  name=f"{label}: {path.name}" if pattern.endswith("*") else label)
                if item:
                    found.append(item)
        cache_root = self.home / ("Library/Caches" if self.platform == "darwin" else ".cache")
        for path in self._entries(cache_root):
            # macOS manages its own caches; developer caches are listed on their own.
            if path.name.startswith(("com.apple.", ".")) or str(path) in dev_paths:
                continue
            item = self._item("caches", path, cache_root, deadline)
            if item:
                found.append(item)
        found += self._old_logs(deadline)
        found += self._old_downloads(deadline)
        found += self._screenshots(deadline)

        items: Dict[str, Item] = {}
        per_category: Dict[str, int] = {}
        for item in sorted(found, key=lambda i: i.size, reverse=True):
            if per_category.get(item.category, 0) >= MAX_ITEMS_PER_CATEGORY:
                skipped += 1
                continue
            per_category[item.category] = per_category.get(item.category, 0) + 1
            items[item.id] = item
        return items, skipped

    def _expand(self, pattern: str) -> List[Path]:
        if pattern.endswith("/*"):
            return self._entries(self.home / pattern[:-2])
        path = self.home / pattern
        return [path] if _is_real_dir(path) else []

    def _entries(self, folder: Path) -> List[Path]:
        if not _is_real_dir(folder):
            return []
        try:
            with os.scandir(folder) as entries:
                return [Path(e.path) for e in entries if not e.is_symlink()]
        except OSError:
            return []

    def _item(self, category: str, path: Path, root: Path, deadline: float, name: Optional[str] = None,
              used_ts: Optional[float] = None) -> Optional[Item]:
        try:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                return None
            size, files, newest, approx = _measure(path, deadline)
        except OSError:
            return None
        if size == 0:
            return None
        ext = os.path.splitext(path.name)[1].lower()
        return Item(
            id=_item_id(str(path)), category=category, path=str(path), name=name or path.name, size=size,
            files=files, modified_ts=st.st_mtime if not stat.S_ISDIR(st.st_mode) else newest,
            used_ts=used_ts if used_ts is not None else max(st.st_mtime, newest), approx=approx,
            is_dir=stat.S_ISDIR(st.st_mode), image=ext in IMAGE_TYPES and not stat.S_ISDIR(st.st_mode),
            video=ext in VIDEO_TYPES, root=str(root),
        )

    def _old_logs(self, deadline: float) -> List[Item]:
        root = self.home / ("Library/Logs" if self.platform == "darwin" else ".local/state")
        if not _is_real_dir(root):
            return []
        cutoff = self.now() - LOGS_OLDER_THAN_S
        out = []
        for folder, dirs, files in os.walk(root):  # os.walk doesn't follow symlinked folders
            if time.monotonic() > deadline:
                break
            for name in files:
                if self.platform != "darwin" and not name.endswith((".log", ".log.gz", ".old")):
                    continue
                path = Path(folder) / name
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff and st.st_size:
                    item = self._item("logs", path, root, deadline)
                    if item:
                        item.name = str(path.relative_to(root))
                        out.append(item)
        return out

    def _old_downloads(self, deadline: float) -> List[Item]:
        root = self.home / "Downloads"
        cutoff = self.now() - DOWNLOADS_UNUSED_S
        out = []
        for path in self._entries(root):
            if path.name.startswith("."):
                continue
            try:
                st = os.lstat(path)
            except OSError:
                continue
            used = max(st.st_atime, st.st_mtime)
            if used >= cutoff:
                continue
            item = self._item("downloads", path, root, deadline, used_ts=used)
            # A folder counts as used if anything inside it changed recently.
            if item and max(item.used_ts, item.modified_ts) < cutoff:
                out.append(item)
        return out

    def _screenshots(self, deadline: float) -> List[Item]:
        out = []
        for root in screenshot_folder(self.home, self.platform):
            for path in self._entries(root):
                if is_screenshot(path.name) and os.path.isfile(path):
                    item = self._item("screenshots", path, root, deadline)
                    if item:
                        out.append(item)
        return out

    # Results

    def summary(self, details: bool) -> dict:
        """Totals for everyone; the items themselves (paths, screenshots) only when `details`."""
        state = self.state
        categories = []
        for c in CATEGORIES:
            items = [i for i in state.items.values() if i.category == c.id]
            categories.append({"id": c.id, "label": c.label, "description": c.description,
                               "select_all": c.select_all, "gallery": c.gallery,
                               "count": len(items), "size": sum(i.size for i in items)})
        out = {"status": state.status, "started_ts": state.started_ts, "finished_ts": state.finished_ts,
               "skipped": state.skipped, "categories": categories,
               "total_size": sum(i.size for i in state.items.values())}
        if details:
            out["items"] = [i.public(self.home) for i in sorted(state.items.values(), key=lambda i: i.size, reverse=True)]
        return out

    def image_path(self, item_id: str) -> Optional[Path]:
        """The file behind a screenshot thumbnail, re-checked like a move would be."""
        item = self.state.items.get(item_id)
        if item is None or not item.image:
            return None
        try:
            self._check(item)
        except CleanupError:
            return None
        return Path(item.path)

    # Moving to the Trash

    def move_to_trash(self, ids: Sequence[str]) -> Tuple[List[Item], List[Tuple[str, str]]]:
        """Returns (moved items, [(id, why not)])."""
        moved, failed = [], []
        with self._lock:
            if self.state.status == "scanning":
                raise CleanupError("A scan is running. Wait for it to finish.")
            for item_id in dict.fromkeys(ids):
                item = self.state.items.get(item_id)
                if item is None:
                    failed.append((item_id, "Not in the last scan. Scan again."))
                    continue
                try:
                    self._check(item)
                    self.trash.move(Path(item.path))
                except CleanupError as exc:
                    failed.append((item_id, f"Not moved: {exc}."))
                    continue
                except OSError as exc:
                    failed.append((item_id, f"Not moved: {exc.strerror or type(exc).__name__}."))
                    continue
                del self.state.items[item_id]
                moved.append(item)
        return moved, failed

    def _check(self, item: Item) -> None:
        path, root = Path(item.path), Path(item.root)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            raise CleanupError("it no longer exists") from None
        if stat.S_ISLNK(st.st_mode):
            raise CleanupError("it is a link")
        real, real_root = os.path.realpath(path), os.path.realpath(root)
        # realpath == the path itself means no folder on the way is a symlink to somewhere else.
        if real != os.path.abspath(path) or os.path.commonpath([real, real_root]) != real_root or real == real_root:
            raise CleanupError("it is no longer inside the folder it was found in")
        if not self._allowed_root(real_root):
            raise CleanupError("that folder is not one PulseOps cleans")
        if not stat.S_ISDIR(st.st_mode) and (st.st_size != item.size or st.st_mtime != item.modified_ts):
            raise CleanupError("it changed since the scan; scan again")

    def _allowed_root(self, real_root: str) -> bool:
        home = os.path.realpath(self.home)
        allowed = {self.home / "Library/Caches", self.home / ".cache", self.home / "Library/Logs",
                   self.home / ".local/state", self.home / "Downloads", self.home / "Desktop",
                   self.home / "Pictures", self.home / "Pictures/Screenshots",
                   self.home / "Library/Developer/Xcode/DerivedData", self.home / ".npm", self.home / ".gradle"}
        allowed |= set(screenshot_folder(self.home, self.platform))
        allowed_real = {os.path.realpath(p) for p in allowed}
        # Logs are found anywhere below their folder.
        under_logs = any(os.path.commonpath([real_root, os.path.realpath(p)]) == os.path.realpath(p)
                         for p in (self.home / "Library/Logs", self.home / ".local/state"))
        return (real_root in allowed_real or under_logs) and real_root.startswith(home + os.sep)


def home_relative(path: str, home: Path) -> str:
    """/Users/me/Library/Caches/x -> ~/Library/Caches/x, for display."""
    prefix = str(home).rstrip(os.sep) + os.sep
    return "~/" + path[len(prefix):] if path.startswith(prefix) else path


def _is_real_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


# ------------------------------------------------------------------ demo home

DEMO_MARKER = ".pulseops-demo"


def seed_demo_home(base: Path, now: Optional[float] = None) -> Path:
    """A fake home folder for --simulate, so cleanup can be tried without touching real files.

    Big caches are sparse files: they look large but take no disk space.
    """
    now = time.time() if now is None else now
    if base.exists():
        if not (base / DEMO_MARKER).exists():
            raise CleanupError(f"{base} exists and is not a PulseOps demo folder")
        shutil.rmtree(base)
    base.mkdir(parents=True, mode=0o700)
    (base / DEMO_MARKER).write_text("Created by pulseops run --simulate. Safe to delete.\n")
    mb = 1024 * 1024

    def sparse(path: str, size: int, age_days: float = 0) -> None:
        p = base / path
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as f:
            f.truncate(size)
        t = now - age_days * DAY
        os.utime(p, (t, t))

    for app, size, files in (("com.google.Chrome", 1450, 12), ("com.spotify.client", 890, 6),
                             ("com.tinyspeck.slackmacgap", 420, 5), ("org.mozilla.firefox", 310, 4),
                             ("com.microsoft.VSCode", 180, 3), ("com.apple.Safari", 90, 2)):
        for i in range(files):
            sparse(f"Library/Caches/{app}/Cache_Data/f_{i:04d}", size * mb // files)
    sparse("Library/Caches/Homebrew/downloads/node--22.tar.gz", 960 * mb)
    sparse("Library/Caches/pip/http/wheels.bin", 610 * mb)
    for project, size in (("MyApp-ahfkqzu", 2300), ("Widgets-bxcdeqp", 740)):
        sparse(f"Library/Developer/Xcode/DerivedData/{project}/Build/Intermediates.noindex/app.o", size * mb)
    sparse(".npm/_cacache/content-v2/sha512/blob", 380 * mb)
    for name, size, age in (("Slack/old-session.log", 24, 75), ("DiagnosticReports/Mail_2026-08-02.ips", 2, 140),
                            ("Homebrew/install-2026-06.log", 6, 190), ("Slack/today.log", 3, 0)):
        sparse(f"Library/Logs/{name}", size * mb, age)
    for name, size, age in (("Xcode_15.4.xip", 3400, 210), ("old-installer.dmg", 640, 160),
                            ("tax-form-2025.pdf", 2, 120), ("holiday-video.mp4", 1200, 300),
                            ("report-draft.docx", 1, 5)):
        sparse(f"Downloads/{name}", size * mb, age)
    colours = ((56, 189, 248), (167, 139, 250), (245, 158, 11), (45, 212, 191), (244, 63, 94), (34, 197, 94))
    for i, colour in enumerate(colours):
        day = datetime.fromtimestamp(now - (i * 9 + 1) * DAY)
        name = f"Screenshot {day:%Y-%m-%d} at {10 + i}.{(i * 7) % 60:02d}.{(i * 13) % 60:02d}.png"
        path = base / "Desktop" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_demo_png(colour, i))
        os.utime(path, (day.timestamp(), day.timestamp()))
    sparse(f"Desktop/Screen Recording {datetime.fromtimestamp(now - 30 * DAY):%Y-%m-%d} at 09.12.44.mov", 85 * mb, 30)
    return base


def _demo_png(colour: Tuple[int, int, int], seed: int, width: int = 320, height: int = 200) -> bytes:
    """A small fake screenshot: a window with a title bar and some "text" lines."""
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            if 20 <= x < width - 20 and 18 <= y < height - 14:
                if y < 34:
                    px = (225, 228, 235)
                elif 30 <= x < width - 60 and (y - 46) % 18 < 6 and y > 44 and (x + seed * 31) % 97 < 80:
                    px = (200, 206, 216)
                else:
                    px = (250, 250, 252)
            else:
                px = colour
            row += bytes(px)
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


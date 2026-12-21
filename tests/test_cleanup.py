import os
import time
from pathlib import Path

import pytest

from pulseops.cleanup import DAY, Cleanup, CleanupError, Trash, is_screenshot, seed_demo_home

NOW = time.time()


def make(home: Path, rel: str, size: int = 1000, age_days: float = 0) -> Path:
    path = home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    t = NOW - age_days * DAY
    os.utime(path, (t, t))
    return path


@pytest.fixture
def mac(tmp_path):
    home = tmp_path / "home"
    make(home, "Library/Caches/com.google.Chrome/Cache/a", 5000)
    make(home, "Library/Caches/com.apple.Safari/x", 5000)  # macOS's own: left alone
    make(home, "Library/Caches/Homebrew/node.tar.gz", 9000)  # developer cache, listed there
    make(home, "Library/Developer/Xcode/DerivedData/App-x/Build/o", 7000)
    make(home, "Library/Logs/Slack/old.log", 300, age_days=40)
    make(home, "Library/Logs/Slack/new.log", 300, age_days=1)
    make(home, "Downloads/old.dmg", 4000, age_days=120)
    make(home, "Downloads/new.pdf", 4000, age_days=3)
    make(home, "Desktop/Screenshot 2026-12-01 at 10.00.00.png", 2000, age_days=20)
    make(home, "Desktop/notes.png", 2000)  # not a screenshot
    cleanup = Cleanup(home, "darwin", Trash(home / ".Trash"), now=lambda: NOW)
    cleanup.state.items, _ = cleanup.scan()
    return cleanup


def names(cleanup, category):
    return sorted(i.name for i in cleanup.state.items.values() if i.category == category)


def find(cleanup, name):
    return next(i for i in cleanup.state.items.values() if i.name == name)


def test_scan_finds_each_category(mac):
    assert names(mac, "caches") == ["com.google.Chrome"]
    assert names(mac, "developer") == ["Homebrew downloads", "Xcode build data: App-x"]
    assert names(mac, "logs") == ["Slack/old.log"]
    assert names(mac, "downloads") == ["old.dmg"]
    assert names(mac, "screenshots") == ["Screenshot 2026-12-01 at 10.00.00.png"]
    assert find(mac, "Screenshot 2026-12-01 at 10.00.00.png").image


def test_scan_only_reads(mac):
    assert (mac.home / "Library/Caches/com.google.Chrome/Cache/a").exists()
    assert not (mac.home / ".Trash").exists()


def test_move_to_trash(mac):
    item = find(mac, "com.google.Chrome")
    moved, failed = mac.move_to_trash([item.id])
    assert [m.id for m in moved] == [item.id] and failed == []
    assert not Path(item.path).exists()
    assert (mac.home / ".Trash/com.google.Chrome/Cache/a").exists()
    assert item.id not in mac.state.items


def test_name_clash_in_trash_gets_a_number(mac):
    (mac.home / ".Trash/old.dmg").parent.mkdir(parents=True)
    (mac.home / ".Trash/old.dmg").write_bytes(b"older")
    mac.move_to_trash([find(mac, "old.dmg").id])
    assert (mac.home / ".Trash/old 2.dmg").stat().st_size == 4000
    assert (mac.home / ".Trash/old.dmg").read_bytes() == b"older"


def test_unknown_id_is_refused(mac):
    moved, failed = mac.move_to_trash(["0" * 16])
    assert not moved and "Scan again" in failed[0][1]


def test_changed_file_is_not_moved(mac):
    item = find(mac, "old.dmg")
    Path(item.path).write_bytes(b"new contents")
    moved, failed = mac.move_to_trash([item.id])
    assert not moved and "changed since the scan" in failed[0][1]
    assert Path(item.path).exists()


def test_swapped_for_a_symlink_is_not_followed(mac, tmp_path):
    item = find(mac, "old.dmg")
    precious = tmp_path / "precious.txt"
    precious.write_text("keep me")
    os.remove(item.path)
    os.symlink(precious, item.path)
    moved, failed = mac.move_to_trash([item.id])
    assert not moved and "link" in failed[0][1]
    assert precious.read_text() == "keep me"


def test_folder_swapped_for_a_symlink_is_refused(mac, tmp_path):
    item = find(mac, "Slack/old.log")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "old.log").write_bytes(b"x" * 300)
    os.utime(elsewhere / "old.log", (os.stat(item.path).st_atime, os.stat(item.path).st_mtime))
    slack = Path(item.path).parent
    os.rename(slack, mac.home / "slack-moved")
    os.symlink(elsewhere, slack)
    moved, failed = mac.move_to_trash([item.id])
    assert not moved and "no longer inside" in failed[0][1]
    assert (elsewhere / "old.log").exists()


def test_tampered_item_outside_allowed_folders_is_refused(mac, tmp_path):
    item = find(mac, "old.dmg")
    outside = tmp_path / "Documents"
    target = make(outside, "taxes.pdf", 10)
    item.path, item.root = str(target), str(outside)
    item.size, item.modified_ts = 10, os.stat(target).st_mtime
    moved, failed = mac.move_to_trash([item.id])
    assert not moved and "not one PulseOps cleans" in failed[0][1]
    assert target.exists()


def test_no_moves_while_scanning(mac):
    mac.state.status = "scanning"
    with pytest.raises(CleanupError):
        mac.move_to_trash([find(mac, "old.dmg").id])


def test_linux_layout_and_restorable_trash(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    home = tmp_path / "home"
    make(home, ".cache/mozilla/firefox/a", 3000)
    make(home, ".cache/pip/http/w", 3000)
    make(home, "Pictures/Screenshots/Screenshot from 2026-12-01 10-00-00.png", 500)
    cleanup = Cleanup(home, "linux", now=lambda: NOW)
    cleanup.state.items, _ = cleanup.scan()
    assert names(cleanup, "caches") == ["mozilla"] and names(cleanup, "developer") == ["pip downloads"]
    assert names(cleanup, "screenshots") == ["Screenshot from 2026-12-01 10-00-00.png"]
    cleanup.move_to_trash([find(cleanup, "mozilla").id])
    trash = home / ".local/share/Trash"
    assert (trash / "files/mozilla/firefox/a").exists()
    info = (trash / "info/mozilla.trashinfo").read_text()
    assert info.startswith("[Trash Info]\nPath=") and "%2F.cache%2Fmozilla" not in info and "/.cache/mozilla" in info


def test_screenshot_names():
    assert is_screenshot("Screenshot 2026-12-01 at 10.00.00.png")
    assert is_screenshot("Screen Recording 2026-12-01 at 10.00.00.mov")
    assert is_screenshot("Bildschirmfoto 2026-12-01 um 10.00.00.png")
    assert not is_screenshot("Screenshot ideas.txt") and not is_screenshot("photo.png")


def test_demo_home_is_recreated_and_never_overwrites_a_real_folder(tmp_path):
    home = seed_demo_home(tmp_path / "demo-home")
    cleanup = Cleanup(home, "darwin", Trash(home / ".Trash"))
    cleanup.state.items, _ = cleanup.scan()
    assert {i.category for i in cleanup.state.items.values()} == {"caches", "developer", "logs", "downloads", "screenshots"}
    seed_demo_home(tmp_path / "demo-home")  # again: replaced, fine
    real = tmp_path / "someone-elses"
    real.mkdir()
    (real / "file").write_text("x")
    with pytest.raises(CleanupError):
        seed_demo_home(real)
    assert (real / "file").exists()

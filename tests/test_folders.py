import os
import time

import pytest

from pulseops.attribution import Attributor, disk_causes
from pulseops.collectors.folders import FolderScanner
from pulseops.collectors.simulated import SimulatedFolderScanner, SimulatedSampler

MB = 1024 * 1024
GB = 1024 * MB


def write(path, mb):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * int(mb * MB))  # real data: a sparse file would take no space


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    write(h / "Library/Developer/DerivedData/build.o", 3)
    write(h / "Library/Caches/com.example/cache.bin", 2)
    write(h / "Library/Application Support/Slack/data.db", 1.5)
    write(h / "Library/Containers/com.apple.mail/private.db", 5)  # protected
    write(h / "Documents/secret.pdf", 4)  # protected
    write(h / ".cache/pip/wheel.whl", 1.2)
    write(h / "Projects/app/node_modules/big.js", 2.5)
    write(h / "notes.txt", 1.1)
    outside = tmp_path / "outside"
    write(outside / "huge.iso", 6)
    os.symlink(outside, h / "Projects/link-to-outside")
    os.link(h / "Projects/app/node_modules/big.js", h / "Projects/app/hardlink.js")
    return h


def scan_all(scanner, budget=60.0):
    scanner.start_cycle()
    results = []
    while scanner.running:
        results += scanner.step(budget)
    return {r.label: r for r in results}


def test_measures_folders_and_skips_protected_ones(home):
    scanner = FolderScanner(str(home), include_temp=False, protected=["Documents", "Library/Containers"])
    sizes = scan_all(scanner)
    assert set(sizes) == {"~/Library/Developer", "~/Library/Caches", "~/Library/Application Support/Slack",
                          "~/.cache/pip", "~/Projects", "~ (loose files)"}
    assert sizes["~/Library/Developer"].bytes == pytest.approx(3 * MB, rel=0.01)
    assert scanner.skipped == ["Documents", "Library/Containers"]


def test_links_are_not_followed_and_hard_links_count_once(home):
    sizes = scan_all(FolderScanner(str(home), include_temp=False, protected=[]))
    projects = sizes["~/Projects"]
    assert projects.bytes == pytest.approx(2.5 * MB, rel=0.01)  # not the 6 MB behind the link, not twice 2.5 MB
    assert projects.files == 2  # the file and the link itself


def test_protected_folder_can_be_added_on_purpose(home):
    scanner = FolderScanner(str(home), extra=[str(home / "Documents")], include_temp=False, protected=["Documents"])
    sizes = scan_all(scanner)
    assert sizes["~/Documents"].bytes == pytest.approx(4 * MB, rel=0.01)
    assert scanner.skipped == []


def test_small_slices_give_the_same_answer(home):
    ticks = iter(range(10**6))
    scanner = FolderScanner(str(home), include_temp=False, protected=[], clock=lambda: next(ticks) * 0.4)
    scanner.start_cycle()
    results, steps = [], 0
    while scanner.running:
        results += scanner.step(1.0)  # the fake clock runs out after a couple of directories
        steps += 1
    whole = scan_all(FolderScanner(str(home), include_temp=False, protected=[]))
    assert steps > 5
    assert {r.label: r.bytes for r in results} == {k: v.bytes for k, v in whole.items()}


def test_unreadable_folder_is_counted_not_fatal(home):
    locked = home / "Projects/locked"
    write(locked / "x.bin", 1)
    locked.chmod(0)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("running as root: permissions don't apply")
        scanner = FolderScanner(str(home), include_temp=False, protected=[])
        assert "~/Projects" in scan_all(scanner) and scanner.unreadable >= 1
    finally:
        locked.chmod(0o700)


# Which folders filled the disk


def test_disk_causes_share_of_the_rise():
    folders = {"~/Library/Developer": [(0, 9 * GB), (1800, 10 * GB), (3600, 11 * GB)],
               "~/go": [(0, 3 * GB), (3600, 3 * GB)],
               "~/new": [(3600, 1 * GB)]}  # no size from the start of the rise: can't be compared
    causes = disk_causes(folders, [(0, 400.0), (1800, 401.0), (3600, 402.5)])
    assert [(c.app, round(c.share, 2)) for c in causes] == [("~/Library/Developer", 0.8), (None, 0.2)]
    assert causes[0].metric == "disk" and causes[0].increase == pytest.approx(2048)


def test_disk_causes_need_a_rise():
    assert disk_causes({"a": [(0, GB), (60, 2 * GB)]}, [(0, 400.0)]) == []


def test_demo_disk_incident_names_xcode_builds(store):
    now = time.time()
    system = SimulatedSampler(anchor=now - 900)
    system.backfill(store, 900, 5, now=now)
    folders = SimulatedFolderScanner(system)
    folders.backfill(store, 2 * 3600, 300, now=now)
    causes = Attributor(store)("disk_full", now)
    assert causes[0].app == "~/Library/Developer" and causes[0].share > 0.7


# The API


def test_folders_api(app, viewer, anon):
    assert anon.get("/api/disk/folders").status_code == 401
    assert viewer.get("/api/disk/folders").json()["enabled"] is False  # no background scan in tests
    now = time.time()
    store = app.state.store
    store.insert_folder_sizes(now - 7200, [("~/Library/Developer", 9 * GB, 100)])
    store.insert_folder_sizes(now - 3600, [("~/old", GB, 1)])
    store.insert_folder_sizes(now - 60, [("~/Library/Developer", 11 * GB, 120)])
    store.insert_folder_sizes(now - 5 * 3600, [("~/gone", GB, 1)])  # not measured for hours: left out
    items = {i["folder"]: i for i in viewer.get("/api/disk/folders").json()["items"]}
    assert items["~/Library/Developer"]["bytes"] == 11 * GB
    assert items["~/Library/Developer"]["growth_bytes"] == 2 * GB
    assert items["~/old"]["growth_bytes"] is None  # a single measurement
    assert "~/gone" not in items

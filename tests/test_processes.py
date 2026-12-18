import random
import sys
import time

import pytest

from pulseops.collectors.processes import (
    AppTracker, Proc, ProcessSampler, Scan, app_for, clean_name, group, growth_per_min, is_growing, rows_to_store,
    script_name, systemd_unit,
)

NOW = 100_000.0


def grouped(name, exe=None, cmdline=(), cgroup=None):
    def read_cmdline():
        if cmdline is None:
            raise AssertionError("command line read for a non-interpreter")
        return list(cmdline)

    return app_for(name, exe, read_cmdline, lambda: cgroup)


# ------------------------------------------------------------------ grouping rules (PRD 5.4)

def test_macos_bundle_uses_outermost_app():
    exe = ("/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework/Versions/1/"
           "Helpers/Google Chrome Helper (Renderer).app/Contents/MacOS/Google Chrome Helper (Renderer)")
    assert grouped("Google Chrome Helper (Renderer)", exe, cmdline=None) == "Google Chrome"


def test_bundle_beats_systemd_unit():
    assert grouped("Slack Helper", "/Applications/Slack.app/Contents/MacOS/Slack Helper", None,
                   cgroup="ignored.service") == "Slack"


def test_linux_service_from_cgroup():
    assert systemd_unit("0::/system.slice/nginx.service\n") == "nginx.service"
    assert systemd_unit("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-x.scope") is None
    assert systemd_unit("12:pids:/system.slice/api.service/worker\n0::/system.slice/api.service") == "api.service"
    assert grouped("nginx", "/usr/sbin/nginx", None, cgroup="nginx.service") == "nginx.service"


def test_interpreters_use_script_file_name_only():
    assert grouped("node", "/usr/bin/node", ["node", "--inspect", "/srv/app/api-server.js", "--token=abc"]) \
        == "node api-server.js"
    assert grouped("python3.11", "/usr/bin/python3.11", ["python3", "-u", "/opt/worker.py", "--password", "x"]) \
        == "python worker.py"
    assert grouped("java", "/usr/bin/java", ["java", "-Xmx2g", "-cp", "lib/*", "-jar", "/opt/app.jar"]) == "java app.jar"
    assert grouped("python3", "/usr/bin/python3", ["python3", "-m", "http.server", "8000"]) == "python http.server"
    assert grouped("ruby", "/usr/bin/ruby", ["ruby", "-I", "lib", "bin/rails", "server"]) == "ruby rails"


def test_inline_code_is_never_taken_as_a_script():
    # The code (and anything after it) can contain secrets; only the interpreter name is kept.
    assert grouped("python3", "/usr/bin/python3", ["python3", "-c", "connect('postgres://u:secret@db')"]) == "python"
    assert grouped("node", "/usr/bin/node", ["node", "-e", "require('x')", "token"]) == "node"
    assert script_name("php", ["php", "-r", "echo 1;", "x.php"]) is None


def test_macos_python_inside_xcode_is_grouped_by_script():
    exe = ("/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/"
           "Resources/Python.app/Contents/MacOS/Python")
    assert grouped("Python", exe, ["/usr/bin/python3", "scripts/leak.py"]) == "python leak.py"


def test_other_processes_use_their_name():
    assert grouped("postgres", "/usr/lib/postgresql/16/bin/postgres", None) == "postgres"
    assert grouped("", None, None) == "unknown"


def test_unreadable_command_line_falls_back_to_interpreter():
    import psutil

    def denied():
        raise psutil.AccessDenied(1)

    assert app_for("node", "/usr/bin/node", denied, lambda: None) == "node"


def test_names_are_cleaned():
    assert clean_name("evil\x1b[31mred\x00\n") == "evil[31mred"
    assert len(clean_name("x" * 500)) == 80
    assert clean_name("<script>alert(1)</script>") == "<script>alert(1)</script>"  # kept as text; the UI never renders HTML


def test_group_counts_processes_and_keeps_oldest_start():
    procs = [Proc(i, "Google Chrome Helper", "Google Chrome", 100.0, 1.0, 50.0 + i, "me") for i in range(41)]
    procs.append(Proc(99, "postgres", "postgres", 800.0, 0.5, None, "pg"))
    apps = group(procs)
    assert apps["Google Chrome"] == (41, pytest.approx(4100.0), pytest.approx(41.0), 50.0)
    assert apps["postgres"][0] == 1 and apps["postgres"][3] is None


# ------------------------------------------------------------------ growth and Growing (PRD 5.5)

def series(rate_mb_per_min, minutes, noise=0.0, step=15.0, start=500.0, seed=0):
    rng = random.Random(seed)
    n = int(minutes * 60 / step) + 1
    return [(NOW - (n - 1 - i) * step, start + rate_mb_per_min * i * step / 60 + rng.gauss(0, noise)) for i in range(n)]


def test_growth_is_slope_in_mb_per_min():
    assert growth_per_min(series(38, 15)) == pytest.approx(38)
    assert growth_per_min(series(38, 4)) is None  # too little history to trust a slope


def test_steady_leak_is_growing():
    assert is_growing(series(8, 12, noise=1))


def test_needs_ten_minutes_of_growth():
    assert not is_growing(series(8, 8))


def test_slow_growth_is_not_growing():
    assert not is_growing(series(3, 15))


def test_big_but_flat_app_is_not_growing():
    assert not is_growing(series(0, 15, noise=30, start=2300))


def test_noisy_climb_with_few_rising_steps_is_not_growing():
    # Rises 6 MB/min overall, but only by jumps: most intervals are flat.
    points = [(NOW - (60 - i) * 15, 500 + 90 * (i // 15)) for i in range(61)]
    assert growth_per_min(points) > 5
    assert not is_growing(points)


def test_fast_leak_is_growing_within_minutes():
    # 2 GB over 5 minutes: ~400 MB/min. Flagged after 3 minutes instead of waiting 10.
    assert is_growing(series(400, 3.5, noise=5))
    assert not is_growing(series(400, 2))


def scan(ts, apps, used=8000.0, cpu=30.0, unreadable=0):
    procs = []
    for app, rss, start in apps:
        procs.append(Proc(len(procs) + 1, app, app, rss, 1.0, start, "me"))
    return Scan(ts, 16000.0, used, cpu, procs, unreadable)


def test_fast_leak_shows_its_rate_as_soon_as_it_is_flagged():
    tracker = AppTracker()
    for i in range(15):  # 3.5 minutes at 200 MB/min
        tracker.add(scan(NOW - (14 - i) * 15, [("python leak.py", 100 + 50 * i, NOW - 300)]))
    stat = tracker.latest.apps[0]
    assert stat.growing and stat.growth_mb_per_min == pytest.approx(200, rel=0.02)


def test_restart_starts_the_trend_again():
    tracker = AppTracker()
    for i in range(61):  # grows 20 MB/min for 15 min, but restarted 6 min ago
        t = NOW - 900 + i * 15
        started = NOW - 360 if t >= NOW - 360 else NOW - 3600
        rss = 300 + 20 * (t - started) / 60
        tracker.add(scan(t, [("node api.js", rss, started)]))
    stat = tracker.latest.apps[0]
    assert stat.growth_mb_per_min == pytest.approx(20, rel=0.05)  # measured since the restart only
    assert not stat.growing  # only 6 minutes since the restart


def test_tracker_marks_leaking_app_and_prunes_old_history():
    tracker = AppTracker(history_s=1800)
    for i in range(200):
        t = NOW - 3000 + i * 15
        tracker.add(scan(t, [("leaky", 100 + 10 * i, 0.0), ("steady", 900.0, 0.0)]))
    by_app = {s.app: s for s in tracker.latest.apps}
    assert by_app["leaky"].growing and not by_app["steady"].growing
    totals, apps = tracker.window(0)
    assert totals[0][0] >= tracker.latest.ts - 1800
    assert min(p[0] for p in apps["leaky"]) >= tracker.latest.ts - 1800


def test_only_top_apps_are_stored():
    apps = [(f"app{i}", 1000.0 - i, 0.0) for i in range(40)]
    snap = AppTracker().add(scan(NOW, apps))
    stored = {row[0] for row in rows_to_store(snap)}
    assert len(stored) == 25  # every app has the same CPU, so the top 10 by CPU are already in the top 25
    assert "app0" in stored and "app39" not in stored


# ------------------------------------------------------------------ the real sampler

def test_real_scan_runs_without_root_and_is_fast():
    sampler = ProcessSampler()
    sampler.scan()
    started = time.perf_counter()
    result = sampler.scan()
    took = time.perf_counter() - started
    assert result.processes and result.total_mb > 0 and 0 < result.used_mb <= result.total_mb
    assert result.unreadable >= 0
    assert all(p.app and len(p.app) <= 80 for p in result.processes)
    assert took < 0.2 * max(1, len(result.processes) / 500) + 0.3  # PRD: under 200 ms for 500 processes


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_macos_counts_compressed_memory():
    import os
    from pulseops.collectors.processes import _footprint_reader

    read = _footprint_reader()
    assert read is not None and read(os.getpid()) > 0
    assert read(1) is None  # launchd belongs to root: unreadable, RSS is used instead


def test_overlapping_scan_is_skipped():
    sampler = ProcessSampler()
    sampler._busy.acquire()
    try:
        assert sampler.scan() is None
    finally:
        sampler._busy.release()

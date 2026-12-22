import csv
import io
import time

from pulseops.collectors.processes import Proc, Scan
from pulseops.web.csvexport import filename, safe_cell


def rows(response):
    return list(csv.reader(io.StringIO(response.text)))


def test_chart_export_lines_up_metrics_by_sample_time(app, viewer):
    now = time.time()
    app.state.store.insert_metrics(now - 2, {"mem.percent": 50.0, "swap.percent": 1.0})
    app.state.store.insert_metrics(now - 1, {"mem.percent": 51.5})
    r = viewer.get("/api/metrics/export?name=mem.percent&name=swap.percent&minutes=10&label=Memory")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'attachment; filename="pulseops-memory-' in r.headers["content-disposition"]
    table = rows(r)
    assert table[0] == ["time_utc", "unix_time", "mem.percent", "swap.percent"]
    assert [row[2:] for row in table[1:]] == [["50.0", "1.0"], ["51.5", ""]]


def test_chart_export_validation(viewer, anon):
    assert anon.get("/api/metrics/export?name=cpu.percent").status_code == 401
    assert viewer.get("/api/metrics/export?name=cpu.percent&minutes=99999").status_code == 422
    assert viewer.get("/api/metrics/export?name=bad%0Aname").status_code == 422
    too_many = "&".join(f"name=m{i}" for i in range(25))
    assert viewer.get(f"/api/metrics/export?{too_many}").status_code == 422


def test_apps_export_follows_filters_and_defuses_formulas(app, viewer):
    now = time.time()
    procs = [
        Proc(1, "node", "node api-server.js", 900.0, 4.0, now - 999, "deploy"),
        Proc(2, "evil", "=HYPERLINK(\"http://x\")", 10.0, 0.0, now - 999, "mallory"),
    ]
    app.state.apps.add(Scan(now, 8192.0, 2000.0, 10.0, procs, 0))
    table = rows(viewer.get("/api/apps/export"))
    assert table[0][:3] == ["app", "processes", "memory_mb"]
    names = [row[0] for row in table[1:]]
    assert names == ["node api-server.js", "'=HYPERLINK(\"http://x\")", "System & other"]
    only_node = rows(viewer.get("/api/apps/export?q=node"))
    assert [row[0] for row in only_node[1:]] == ["node api-server.js"]  # no System & other row when filtered


def test_apps_export_before_first_scan(viewer):
    assert rows(viewer.get("/api/apps/export")) == [
        ["app", "processes", "memory_mb", "memory_percent", "cpu_percent", "growth_mb_per_min", "growing",
         "running_since_utc"]]


def test_safe_cell_and_filename():
    assert safe_cell("=1+1") == "'=1+1"
    assert safe_cell("@SUM(A1)") == "'@SUM(A1)"
    assert safe_cell("-5") == "'-5"
    assert safe_cell(-5.0) == -5.0  # real numbers stay numbers
    assert safe_cell("Google Chrome") == "Google Chrome"
    assert filename("API latency / p95").startswith("pulseops-api-latency-p95-")
    assert filename("../../etc").startswith("pulseops-etc-")

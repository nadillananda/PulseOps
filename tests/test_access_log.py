import os

import pytest

from pulseops.collectors.access_log import (LatencyAggregator, LogTailer, Request, normalize_path, parse_line,
                              percentile)


# ------------------------------------------------------------------ parsing
def test_json_with_ms_suffix_field():
    r = parse_line('{"method":"get","path":"/users/42?x=1","status":200,"duration_ms":41.5}')
    assert r == Request(41.5, 200, "GET /users/:id")


def test_json_unsuffixed_field_uses_default_unit():
    line = '{"method":"GET","path":"/a","status":"503","duration":0.25}'
    assert parse_line(line, default_unit="s").latency_ms == pytest.approx(250)
    assert parse_line(line, default_unit="ms").latency_ms == pytest.approx(0.25)
    assert parse_line(line, default_unit="s").status == 503


def test_json_request_line_field():
    r = parse_line('{"request":"POST /orders/9 HTTP/1.1","status":201,"latency_ms":12}')
    assert r.route == "POST /orders/:id"


def test_logfmt_go_style_durations():
    assert parse_line("method=GET path=/health status=200 duration=230ms").latency_ms == pytest.approx(230)
    assert parse_line("method=GET path=/health status=200 duration=1.5s").latency_ms == pytest.approx(1500)
    assert parse_line('level=info path="/x" latency=450µs').latency_ms == pytest.approx(0.45)


def test_nginx_trailing_request_time():
    line = ('127.0.0.1 - - [18/Dec/2026:11:14:00 +0000] "GET /search?q=a HTTP/1.1" 200 512 '
            '"-" "curl/8.0" 0.082')
    r = parse_line(line, default_unit="s")
    assert r.latency_ms == pytest.approx(82)
    assert r.route == "GET /search" and r.status == 200


def test_access_kv_latency():
    line = '10.0.0.1 - - [x] "GET /a/123 HTTP/1.1" 502 0 "-" "ua" rt=0.250 urt=0.2'
    assert parse_line(line, default_unit="s").latency_ms == pytest.approx(250)  # nginx $request_time is seconds
    assert parse_line(line).latency_ms == pytest.approx(0.25)  # default unit is ms


def test_common_log_bytes_not_mistaken_for_latency():
    line = '127.0.0.1 - - [18/Dec/2026:11:14:00 +0000] "GET /x HTTP/1.1" 200 2326'
    assert parse_line(line) is None


@pytest.mark.parametrize("line", ["", "   ", "not a log line", "{broken json", "[1,2,3]",
                                  '{"path":"/x","status":200}'])
def test_unparseable_lines_return_none(line):
    assert parse_line(line) is None


def test_normalize_path():
    assert normalize_path("/users/42/orders/7") == "/users/:id/orders/:id"
    assert normalize_path("/items/3f2b8c1e-0a4d-4c55-9d27-1e2f3a4b5c6d") == "/items/:id"
    assert normalize_path("http://svc.local:8080/v1/users/5?x=1#top") == "/v1/users/:id"
    assert normalize_path("/") == "/"


# ------------------------------------------------------------------ aggregation
def test_percentile():
    vals = list(range(1, 101))
    assert percentile(vals, 50) == pytest.approx(50.5)
    assert percentile(vals, 95) == pytest.approx(95.05)
    assert percentile([7], 99) == 7


def test_aggregator_metrics_and_window():
    agg = LatencyAggregator(window_s=30, min_samples=5, max_routes=2)
    for i in range(100):
        agg.add(Request(float(i + 1), 500 if i < 10 else 200, "GET /a" if i % 2 else "GET /b"), ts=100.0)
    out = agg.flush(now=110.0)
    assert out["api.requests_per_s"] == pytest.approx(100 / 30)
    assert out["api.latency_p50_ms"] == pytest.approx(50.5)
    assert out["api.error_percent"] == pytest.approx(10.0)
    assert {k for k in out if k.startswith("api.route_p95_ms:")} == {
        "api.route_p95_ms:GET /a", "api.route_p95_ms:GET /b"}
    # all requests age out of the window
    out = agg.flush(now=200.0)
    assert out == {"api.requests_per_s": 0.0}


def test_aggregator_needs_min_samples_for_latency():
    agg = LatencyAggregator(min_samples=5)
    for _ in range(3):
        agg.add(Request(10.0, 200, "GET /"), ts=0.0)
    assert set(agg.flush(1.0)) == {"api.requests_per_s"}


# ------------------------------------------------------------------ tailing
def append(path, text):
    with open(path, "ab") as f:
        f.write(text.encode())


def test_tailer_skips_history_and_follows_appends(tmp_path):
    p = tmp_path / "access.log"
    p.write_text("old1\nold2\n")
    t = LogTailer(str(p))
    assert t.poll() == []  # existing content is not replayed
    append(p, "new1\nnew2\n")
    assert t.poll() == ["new1", "new2"]
    assert t.poll() == []


def test_tailer_buffers_partial_lines(tmp_path):
    p = tmp_path / "access.log"
    p.write_text("")
    t = LogTailer(str(p))
    t.poll()
    append(p, "half")
    assert t.poll() == []
    append(p, "-done\nnext")
    assert t.poll() == ["half-done"]
    append(p, "\n")
    assert t.poll() == ["next"]


def test_tailer_waits_for_missing_file_then_reads_from_start(tmp_path):
    p = tmp_path / "later.log"
    t = LogTailer(str(p))
    assert t.poll() == []
    p.write_text("a\nb\n")
    assert t.poll() == ["a", "b"]


def test_tailer_handles_rotation(tmp_path):
    p = tmp_path / "access.log"
    p.write_text("")
    t = LogTailer(str(p))
    t.poll()
    append(p, "before-rotate\n")
    os.rename(p, tmp_path / "access.log.1")
    p.write_text("after-rotate\n")
    assert t.poll() == ["before-rotate", "after-rotate"]


def test_tailer_handles_truncation(tmp_path):
    p = tmp_path / "access.log"
    p.write_text("")
    t = LogTailer(str(p))
    t.poll()
    append(p, "aaaaaaaaaa\n")
    assert t.poll() == ["aaaaaaaaaa"]
    p.write_text("b\n")  # truncate + rewrite, shorter than before
    assert t.poll() == ["b"]

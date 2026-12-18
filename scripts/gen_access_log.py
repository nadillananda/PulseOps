#!/usr/bin/env python3
"""Write a realistic fake API access log, for trying out the PulseOps log tailer.

    python scripts/gen_access_log.py data/access.log --rate 25 --slow-after 60 --slow-for 40
    pulseops run --access-log data/access.log          # in another terminal

Latencies are log-normal around ~80ms. After --slow-after seconds a slow period begins
(latency x --slow-factor, a few 5xx) and lasts --slow-for seconds; it repeats every
--slow-every seconds if given.
"""
import argparse
import json
import random
import sys
import time
from datetime import datetime, timezone

ROUTES = [  # (method, path template, weight, typical ms)
    ("GET", "/users/{id}", 30, 60), ("GET", "/orders", 20, 90), ("POST", "/orders", 10, 140),
    ("GET", "/orders/{id}", 20, 70), ("GET", "/search?q=term{id}", 10, 180), ("GET", "/health", 10, 3),
]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path")
    ap.add_argument("--format", choices=["json", "nginx"], default="json")
    ap.add_argument("--rate", type=float, default=20.0, help="requests per second")
    ap.add_argument("--slow-after", type=float, default=60.0)
    ap.add_argument("--slow-for", type=float, default=40.0)
    ap.add_argument("--slow-every", type=float, default=0.0, help="repeat the slow period (0 = once)")
    ap.add_argument("--slow-factor", type=float, default=6.0)
    ap.add_argument("--duration", type=float, default=0.0, help="stop after N seconds (0 = forever)")
    args = ap.parse_args()

    rng = random.Random()
    weights = [r[2] for r in ROUTES]
    start = time.time()
    with open(args.path, "a", buffering=1) as out:
        while True:
            now = time.time()
            elapsed = now - start
            if args.duration and elapsed > args.duration:
                return
            slow = elapsed >= args.slow_after and (
                (elapsed - args.slow_after) % args.slow_every < args.slow_for if args.slow_every
                else elapsed < args.slow_after + args.slow_for)
            method, tmpl, _, typical = rng.choices(ROUTES, weights)[0]
            path = tmpl.format(id=rng.randint(1, 9999))
            ms = typical * rng.lognormvariate(0, 0.35) * (args.slow_factor if slow else 1.0)
            status = 500 if rng.random() < (0.03 if slow else 0.004) else (404 if rng.random() < 0.01 else 200)
            if args.format == "json":
                line = json.dumps({"ts": round(now, 3), "method": method, "path": path,
                                   "status": status, "duration_ms": round(ms, 2)})
            else:  # nginx combined + $request_time (seconds)
                stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%d/%b/%Y:%H:%M:%S +0000")
                line = (f'127.0.0.1 - - [{stamp}] "{method} {path} HTTP/1.1" {status} '
                        f'{rng.randint(200, 5000)} "-" "gen/1.0" {ms / 1000:.3f}')
            out.write(line + "\n")
            time.sleep(rng.expovariate(args.rate))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)

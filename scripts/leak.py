"""Allocate memory steadily, like a leak, to try out the Apps page and memory attribution.

    python scripts/leak.py              # 2 GB over 5 minutes, then hold it until Ctrl-C
    python scripts/leak.py --mb 500 --minutes 2

It should show up as "python leak.py", marked Growing within a few minutes.
"""
import argparse
import time

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--mb", type=int, default=2048, help="total to allocate (default 2048)")
parser.add_argument("--minutes", type=float, default=5, help="spread over this long (default 5)")
args = parser.parse_args()

chunks = []
steps = max(1, int(args.minutes * 60))
per_step = args.mb * 1024 * 1024 // steps
for i in range(steps):
    chunks.append(bytearray(b"\x01" * per_step))  # filled, so the pages are really resident
    if i % 30 == 0:
        print(f"{(i + 1) * per_step / 1024 ** 2:,.0f} MB held", flush=True)
    time.sleep(1)
print(f"Holding {args.mb:,} MB. Ctrl-C to release.", flush=True)
try:
    while True:
        time.sleep(60)
except KeyboardInterrupt:
    pass

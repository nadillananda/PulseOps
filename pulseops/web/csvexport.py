"""CSV downloads for charts and the Apps list."""
import csv
import io
import re
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Sequence

from fastapi.responses import Response

# A spreadsheet runs a cell starting with one of these as a formula. App and route names come from
# other programs, so such cells get a leading quote ("CSV injection").
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
LABEL = re.compile(r"[^a-z0-9]+")


def safe_cell(value):
    if isinstance(value, str) and value.startswith(FORMULA_START):
        return "'" + value
    return value


def utc(ts: Optional[float]) -> str:
    if ts is None:
        return ""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def filename(label: str) -> str:
    """pulseops-<label>-<UTC time>.csv, with the label reduced to [a-z0-9-]."""
    slug = LABEL.sub("-", label.lower()).strip("-")[:40] or "export"
    return f"pulseops-{slug}-{time.strftime('%Y%m%d-%H%M', time.gmtime())}.csv"


def csv_response(name: str, header: Sequence[str], rows: Iterable[Sequence]) -> Response:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename(name)}"'})

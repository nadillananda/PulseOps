"""Metric samples and incidents."""
from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from pulseops.db import Database

Point = Tuple[float, float]


class Store:
    def __init__(self, db: Database) -> None:
        self.db = db

    # Metrics

    def insert_metrics(self, ts: float, values: Mapping[str, float]) -> None:
        self.insert_many([(ts, name, float(v)) for name, v in values.items()])

    def insert_many(self, rows: Sequence[Tuple[float, str, float]]) -> None:
        self.db.executemany("INSERT INTO metrics (ts, name, value) VALUES (?, ?, ?)", rows)

    def series(self, name: str, since: float, until: Optional[float] = None) -> List[Point]:
        sql = "SELECT ts, value FROM metrics WHERE name = ? AND ts >= ?"
        args: list = [name, since]
        if until is not None:
            sql += " AND ts <= ?"
            args.append(until)
        rows = self.db.all(sql + " ORDER BY ts", args)
        return [(r["ts"], r["value"]) for r in rows]

    def latest(self) -> Dict[str, Dict[str, float]]:
        rows = self.db.all(
            """
            SELECT m.name, m.ts, m.value FROM metrics m
            JOIN (SELECT name, MAX(ts) AS ts FROM metrics GROUP BY name) l
              ON l.name = m.name AND l.ts = m.ts
            """
        )
        return {r["name"]: {"ts": r["ts"], "value": r["value"]} for r in rows}

    def prune(self, older_than: float) -> int:
        return self.db.execute("DELETE FROM metrics WHERE ts < ?", (older_than,)).rowcount

    # Incidents

    def open_incident(self, kind: str) -> Optional[dict]:
        return self.db.one(
            "SELECT * FROM incidents WHERE kind = ? AND resolved_ts IS NULL ORDER BY id DESC LIMIT 1", (kind,)
        )

    def create_incident(
        self, kind: str, source: str, severity: str, title: str, message: str,
        eta_seconds: Optional[float], value: Optional[float], now: float,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO incidents (kind, source, severity, title, message, eta_seconds, value, created_ts, updated_ts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, source, severity, title, message, eta_seconds, value, now, now),
        )
        return int(cur.lastrowid)

    def update_incident(
        self, incident_id: int, severity: str, message: str,
        eta_seconds: Optional[float], value: Optional[float], now: float,
    ) -> None:
        self.db.execute(
            "UPDATE incidents SET severity = ?, message = ?, eta_seconds = ?, value = ?, updated_ts = ? WHERE id = ?",
            (severity, message, eta_seconds, value, now, incident_id),
        )

    def resolve_incident(self, incident_id: int, now: float) -> None:
        self.db.execute("UPDATE incidents SET resolved_ts = ? WHERE id = ?", (now, incident_id))

    def incidents(
        self,
        status: str = "all",
        severity: Optional[str] = None,
        source: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[dict], int]:
        """Filtered incidents, newest first, plus the total matching count."""
        where, args = [], []
        if status == "open":
            where.append("resolved_ts IS NULL")
        elif status == "resolved":
            where.append("resolved_ts IS NOT NULL")
        if severity:
            where.append("severity = ?")
            args.append(severity)
        if source:
            where.append("source = ?")
            args.append(source)
        if query:
            # Escape LIKE wildcards so the search text is matched literally.
            pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(title LIKE ? ESCAPE '\\' OR message LIKE ? ESCAPE '\\')")
            args += [pattern, pattern]
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = self.db.scalar("SELECT COUNT(*) FROM incidents" + clause, args)
        rows = self.db.all(
            "SELECT * FROM incidents" + clause + " ORDER BY id DESC LIMIT ? OFFSET ?", args + [limit, offset]
        )
        return rows, int(total)

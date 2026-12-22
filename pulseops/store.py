"""Metric samples and incidents."""
from __future__ import annotations

import re
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from pulseops.db import Database

Point = Tuple[float, float]


NOTIFICATION_LOG_KEEP = 500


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

    def series_by_prefix(self, prefix: str, since: float, until: float) -> Dict[str, List[Point]]:
        """Every metric whose name starts with `prefix`, e.g. "db.clients:"."""
        # A range on the name uses the (name, ts) index; the upper bound is the prefix with its last
        # character bumped by one, so "db.clients:" covers names up to "db.clients;".
        upper = prefix[:-1] + chr(ord(prefix[-1]) + 1)
        rows = self.db.all(
            "SELECT name, ts, value FROM metrics WHERE name >= ? AND name < ? AND ts >= ? AND ts <= ? ORDER BY ts",
            (prefix, upper, since, until),
        )
        out: Dict[str, List[Point]] = {}
        for r in rows:
            out.setdefault(r["name"], []).append((r["ts"], r["value"]))
        return out

    def prune(self, older_than: float) -> int:
        return self.db.execute("DELETE FROM metrics WHERE ts < ?", (older_than,)).rowcount

    # Apps

    def insert_app_samples(self, ts: float, rows: Sequence[Tuple[str, int, float, float, Optional[float]]]) -> None:
        """rows: (app, processes, rss_mb, cpu_percent, started_ts)"""
        self.db.executemany(
            "INSERT INTO app_samples (ts, app, processes, rss_mb, cpu_percent, started_ts) VALUES (?, ?, ?, ?, ?, ?)",
            [(ts, *row) for row in rows],
        )

    def app_series(self, app: str, since: float, until: float) -> List[dict]:
        return self.db.all(
            "SELECT ts, rss_mb, cpu_percent FROM app_samples WHERE app = ? AND ts >= ? AND ts <= ? ORDER BY ts",
            (app, since, until),
        )

    def prune_app_samples(self, older_than: float) -> int:
        return self.db.execute("DELETE FROM app_samples WHERE ts < ?", (older_than,)).rowcount

    # Cleanup

    def record_cleanup(self, ts: float, username: str, moved: Sequence[Tuple[str, str, int]]) -> None:
        """moved: (category, path, size in bytes) of each item moved to the Trash."""
        self.db.executemany(
            "INSERT INTO cleanup_actions (ts, username, category, path, size) VALUES (?, ?, ?, ?, ?)",
            [(ts, username, *m) for m in moved],
        )

    def cleanup_history(self, limit: int = 50) -> List[dict]:
        return self.db.all(
            "SELECT ts, username, category, path, size FROM cleanup_actions ORDER BY id DESC LIMIT ?", (limit,))

    # Folder sizes

    def insert_folder_sizes(self, ts: float, rows: Sequence[Tuple[str, int, int]]) -> None:
        self.db.executemany("INSERT INTO folder_sizes (ts, folder, bytes, files) VALUES (?, ?, ?, ?)",
                            [(ts, folder, size, files) for folder, size, files in rows])

    def folder_history(self, since: float) -> Dict[str, List[Point]]:
        """folder -> [(ts, bytes), ...] oldest first."""
        out: Dict[str, List[Point]] = {}
        for row in self.db.all("SELECT ts, folder, bytes FROM folder_sizes WHERE ts >= ? ORDER BY ts", (since,)):
            out.setdefault(row["folder"], []).append((row["ts"], row["bytes"]))
        return out

    def latest_folder_sizes(self) -> List[dict]:
        return self.db.all(
            "SELECT f.folder, f.ts, f.bytes, f.files FROM folder_sizes f"
            " JOIN (SELECT folder, max(ts) AS ts FROM folder_sizes GROUP BY folder) m ON m.folder = f.folder AND m.ts = f.ts"
        )

    def prune_folder_sizes(self, older_than: float) -> int:
        return self.db.execute("DELETE FROM folder_sizes WHERE ts < ?", (older_than,)).rowcount

    # Alert rule settings

    def rule_settings(self) -> Dict[str, dict]:
        return {row["kind"]: row for row in self.db.all("SELECT * FROM rule_settings")}

    def save_rule_setting(self, kind: str, threshold: Optional[float], horizon_s: Optional[float], enabled: bool,
                          by: str, now: float) -> None:
        self.db.execute(
            "INSERT INTO rule_settings (kind, threshold, horizon_s, enabled, updated_ts, updated_by) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (kind) DO UPDATE SET threshold = excluded.threshold, horizon_s = excluded.horizon_s,"
            " enabled = excluded.enabled, updated_ts = excluded.updated_ts, updated_by = excluded.updated_by",
            (kind, threshold, horizon_s, int(enabled), now, by),
        )

    def delete_rule_setting(self, kind: str) -> None:
        self.db.execute("DELETE FROM rule_settings WHERE kind = ?", (kind,))

    # Notifications

    def log_notification(self, ts: float, channel: str, event: str, incident_id: Optional[int], ok: bool,
                         error: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO notification_log (ts, channel, event, incident_id, ok, error) VALUES (?, ?, ?, ?, ?, ?)",
                         (ts, channel, event, incident_id, int(ok), error))
            conn.execute("DELETE FROM notification_log WHERE id <= (SELECT max(id) FROM notification_log) - ?",
                         (NOTIFICATION_LOG_KEEP,))

    def notifications(self, limit: int = 50) -> List[dict]:
        rows = self.db.all("SELECT n.ts, n.channel, n.event, n.incident_id, n.ok, n.error, i.title"
                           " FROM notification_log n LEFT JOIN incidents i ON i.id = n.incident_id"
                           " ORDER BY n.id DESC LIMIT ?", (limit,))
        for row in rows:
            row["ok"] = bool(row["ok"])
        return rows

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

    def incident(self, incident_id: int) -> Optional[dict]:
        row = self.db.one("SELECT * FROM incidents WHERE id = ?", (incident_id,))
        if row:
            row["causes"] = self.incident_causes(incident_id)
        return row

    def set_incident_causes(
        self, incident_id: int, causes: Sequence[Tuple[Optional[str], str, float, float]], now: float,
    ) -> None:
        """Replace the saved causes. causes: (app or None for System & other, metric, increase, share)."""
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM incident_causes WHERE incident_id = ?", (incident_id,))
            conn.executemany(
                "INSERT INTO incident_causes (incident_id, rank, app, metric, increase, share, captured_ts)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(incident_id, rank, *cause, now) for rank, cause in enumerate(causes, 1)],
            )

    def incident_causes(self, incident_id: int) -> List[dict]:
        return self._causes([incident_id]).get(incident_id, [])

    def _causes(self, ids: Sequence[int]) -> Dict[int, List[dict]]:
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self.db.all(
            f"SELECT incident_id, app, metric, increase, share FROM incident_causes"
            f" WHERE incident_id IN ({marks}) ORDER BY incident_id, rank",
            list(ids),
        )
        out: Dict[int, List[dict]] = {}
        for r in rows:
            out.setdefault(r.pop("incident_id"), []).append(r)
        return out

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
        if query and re.fullmatch(r"#\d{1,15}", query.strip()):  # "#12" finds incident 12 (links in notifications)
            where.append("id = ?")
            args.append(int(query.strip()[1:]))
        elif query:
            # Escape LIKE wildcards so the search text is matched literally.
            pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(title LIKE ? ESCAPE '\\' OR message LIKE ? ESCAPE '\\')")
            args += [pattern, pattern]
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = self.db.scalar("SELECT COUNT(*) FROM incidents" + clause, args)
        rows = self.db.all(
            "SELECT * FROM incidents" + clause + " ORDER BY id DESC LIMIT ? OFFSET ?", args + [limit, offset]
        )
        causes = self._causes([r["id"] for r in rows])
        for r in rows:
            r["causes"] = causes.get(r["id"], [])
        return rows, int(total)

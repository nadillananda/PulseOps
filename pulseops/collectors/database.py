"""Connection usage of a PostgreSQL or MySQL server.

The connection URL comes from the PULSEOPS_DB_URL environment variable (or .env),
never from the command line, so the password stays out of shell history and `ps`.
Use a dedicated read-only account; see docs/SECURITY.md for the exact grants.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, Optional
from urllib.parse import unquote, urlsplit, urlunsplit

log = logging.getLogger("pulseops.collectors.database")

POSTGRES_SCHEMES = {"postgres", "postgresql"}
MYSQL_SCHEMES = {"mysql", "mariadb"}

# Other clients only: our own monitoring connection is excluded.
_PG_ACTIVITY = """
SELECT count(*),
       count(*) FILTER (WHERE state = 'active'),
       count(*) FILTER (WHERE state LIKE 'idle in transaction%'),
       count(*) FILTER (WHERE wait_event_type = 'Lock')
FROM pg_stat_activity
WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()
"""
# Reserved superuser slots can't be used by the application, so they don't count as capacity.
_PG_LIMIT = "SELECT current_setting('max_connections')::int - current_setting('superuser_reserved_connections')::int"

# Who holds the connections: grouped by application, user and client host (top 20 groups).
_PG_CLIENTS = """
SELECT coalesce(nullif(application_name, ''), '(no name)'), coalesce(usename, '?'),
       coalesce(host(client_addr), 'local'), count(*)
FROM pg_stat_activity
WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()
GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 20
"""

_MYSQL_STATUS = "SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected', 'Threads_running')"
_MYSQL_LIMIT = "SELECT @@max_connections"
# MySQL has no application name; the database the client uses stands in for it.
_MYSQL_CLIENTS = """
SELECT IFNULL(DB, '(no database)'), USER, SUBSTRING_INDEX(HOST, ':', 1), COUNT(*)
FROM information_schema.PROCESSLIST
WHERE ID <> CONNECTION_ID() AND COMMAND <> 'Daemon'
GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 20
"""

CLIENTS_PREFIX = "db.clients:"
_UNPRINTABLE = re.compile(r"[^\x20-\x7e]")


def client_label(app: Any, user: Any, host: Any) -> str:
    """e.g. "checkout-api - app@10.0.0.5". Printable ASCII only, so it is a valid metric name."""
    clean = lambda v: _UNPRINTABLE.sub("?", str(v)).strip()[:60] or "?"  # noqa: E731
    return f"{clean(app)} - {clean(user)}@{clean(host)}"


def redact_url(url: str) -> str:
    """postgresql://user:secret@host/db -> postgresql://user:***@host/db"""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    netloc = parts.netloc.replace(":" + parts.password + "@", ":***@", 1)
    return urlunsplit(parts._replace(netloc=netloc))


def database_kind(url: str) -> str:
    scheme = urlsplit(url).scheme.split("+")[0].lower()
    if scheme in POSTGRES_SCHEMES:
        return "postgres"
    if scheme in MYSQL_SCHEMES:
        return "mysql"
    raise ValueError("PULSEOPS_DB_URL must start with postgresql:// or mysql://")


class DatabaseSampler:
    def __init__(self, url: str, connect: Optional[Callable[[], Any]] = None, timeout_s: int = 5) -> None:
        self.kind = database_kind(url)
        self.safe_url = redact_url(url)
        self._connect = connect or _driver(self.kind, url, timeout_s)
        self._conn: Any = None
        self._failing = False
        self._clients_failing = False

    def sample(self, ts: Optional[float] = None) -> Dict[str, float]:
        try:
            if self._conn is None:
                self._conn = self._connect()
            values = self._read_postgres() if self.kind == "postgres" else self._read_mysql()
        except Exception as exc:
            self._disconnect()
            if not self._failing:  # log once per outage, not every few seconds
                log.warning("cannot read %s: %s", self.safe_url, type(exc).__name__)
            self._failing = True
            return {"db.up": 0.0, "db.unreachable": 1.0}

        if self._failing:
            log.info("connected to %s again", self.safe_url)
        self._failing = False
        limit = values["db.max_connections"]
        values["db.connections_percent"] = 100.0 * values["db.connections"] / limit if limit > 0 else 0.0
        values.update({"db.up": 1.0, "db.unreachable": 0.0})
        values.update(self._clients())
        return values

    def _clients(self) -> Dict[str, float]:
        """Connections per client group. Optional: without the rights for it, the rest still works."""
        out: Dict[str, float] = {}
        try:
            for app, user, host, count in self._query(_PG_CLIENTS if self.kind == "postgres" else _MYSQL_CLIENTS):
                name = CLIENTS_PREFIX + client_label(app, user, host)
                out[name] = out.get(name, 0.0) + float(count)
        except Exception as exc:
            if not self._clients_failing:
                log.warning("cannot list database clients: %s", type(exc).__name__)
            self._clients_failing = True
            return {}
        self._clients_failing = False
        return out

    def _query(self, sql: str) -> list:
        cur = self._conn.cursor()
        try:
            cur.execute(sql)
            return list(cur.fetchall())
        finally:
            cur.close()

    def _read_postgres(self) -> Dict[str, float]:
        total, active, idle_in_tx, waiting = self._query(_PG_ACTIVITY)[0]
        return {
            "db.connections": float(total),
            "db.connections_active": float(active),
            "db.connections_idle_in_tx": float(idle_in_tx),
            "db.connections_waiting": float(waiting),
            "db.max_connections": float(self._query(_PG_LIMIT)[0][0]),
        }

    def _read_mysql(self) -> Dict[str, float]:
        status = {str(name).lower(): int(value) for name, value in self._query(_MYSQL_STATUS)}
        # Both counters include our own connection, which is running this query.
        total = max(status.get("threads_connected", 0) - 1, 0)
        running = max(status.get("threads_running", 0) - 1, 0)
        return {
            "db.connections": float(total),
            "db.connections_active": float(running),
            "db.max_connections": float(self._query(_MYSQL_LIMIT)[0][0]),
        }

    def _disconnect(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None


def _driver(kind: str, url: str, timeout_s: int) -> Callable[[], Any]:
    """Return a connect() function for the installed driver, failing early if none is."""
    if kind == "postgres":
        try:
            import psycopg
        except ImportError:
            raise RuntimeError("PostgreSQL monitoring needs a driver: pip install 'pulseops[postgres]'") from None
        # Read-only session with a short statement timeout: monitoring must never hold up the database.
        options = "-c default_transaction_read_only=on -c statement_timeout=3000"
        return lambda: psycopg.connect(
            url, connect_timeout=timeout_s, autocommit=True, application_name="pulseops", options=options
        )

    try:
        import pymysql
    except ImportError:
        raise RuntimeError("MySQL monitoring needs a driver: pip install 'pulseops[mysql]'") from None
    parts = urlsplit(url)

    def connect() -> Any:
        conn = pymysql.connect(
            host=parts.hostname or "localhost", port=parts.port or 3306,
            user=unquote(parts.username or ""), password=unquote(parts.password or ""),
            database=parts.path.lstrip("/") or None,
            connect_timeout=timeout_s, read_timeout=timeout_s, autocommit=True,
        )
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
        return conn

    return connect

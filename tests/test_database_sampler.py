import pytest

from pulseops.collectors.database import DatabaseSampler, database_kind, redact_url


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rows = []

    def execute(self, sql):
        self.conn.queries.append(sql)
        if self.conn.fail:
            raise ConnectionError("server closed the connection")
        self.rows = self.conn.answer(sql)

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class FakeConnection:
    def __init__(self, answer):
        self.answer = answer
        self.queries = []
        self.fail = False
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        self.closed = True


def postgres_answer(sql):
    if "pg_stat_activity" in sql:
        return [(45, 12, 3, 2)]
    return [(97,)]  # max_connections - reserved


def mysql_answer(sql):
    if "SHOW GLOBAL STATUS" in sql:
        return [("Threads_connected", "41"), ("Threads_running", "6")]
    return [(151,)]


def test_postgres_metrics():
    conn = FakeConnection(postgres_answer)
    values = DatabaseSampler("postgresql://mon:pw@db/app", connect=lambda: conn).sample()
    assert values["db.connections"] == 45
    assert values["db.connections_active"] == 12
    assert values["db.connections_idle_in_tx"] == 3
    assert values["db.connections_waiting"] == 2
    assert values["db.max_connections"] == 97
    assert values["db.connections_percent"] == pytest.approx(100 * 45 / 97)
    assert values["db.up"] == 1 and values["db.unreachable"] == 0


def test_mysql_excludes_own_connection():
    conn = FakeConnection(mysql_answer)
    values = DatabaseSampler("mysql://mon:pw@db/app", connect=lambda: conn).sample()
    assert values["db.connections"] == 40
    assert values["db.connections_active"] == 5
    assert values["db.max_connections"] == 151


def test_queries_are_read_only():
    conn = FakeConnection(postgres_answer)
    DatabaseSampler("postgresql://mon:pw@db/app", connect=lambda: conn).sample()
    for sql in conn.queries:
        assert sql.lstrip().upper().startswith(("SELECT", "SHOW"))


def test_outage_reports_down_and_reconnects(caplog):
    conns = []

    def connect():
        conns.append(FakeConnection(postgres_answer))
        return conns[-1]

    sampler = DatabaseSampler("postgresql://mon:s3cret@db/app", connect=connect)
    sampler.sample()
    conns[-1].fail = True
    assert sampler.sample() == {"db.up": 0.0, "db.unreachable": 1.0}
    assert conns[0].closed
    assert "s3cret" not in caplog.text  # credentials never logged
    assert sampler.sample()["db.up"] == 1.0  # a fresh connection was opened
    assert len(conns) == 2


def test_connect_failure_is_reported_not_raised():
    def connect():
        raise OSError("connection refused")

    assert DatabaseSampler("mysql://x@db/app", connect=connect).sample()["db.up"] == 0.0


def test_redact_url():
    assert redact_url("postgresql://mon:s3cret@db:5432/app") == "postgresql://mon:***@db:5432/app"
    assert redact_url("postgresql://db/app") == "postgresql://db/app"


def test_database_kind():
    assert database_kind("postgres://h/db") == "postgres"
    assert database_kind("postgresql+psycopg://h/db") == "postgres"
    assert database_kind("mariadb://h/db") == "mysql"
    with pytest.raises(ValueError):
        database_kind("sqlite:///file.db")

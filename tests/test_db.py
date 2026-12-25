"""Database tests. They use temporary tables only, so no stored data is touched."""

import os

import polars as pl
import psycopg
import pytest

from nfl_mcp.loader import db

pytestmark = pytest.mark.skipif(
    "LOADER_DATABASE_URL" not in os.environ, reason="needs a database (.env)"
)


@pytest.fixture
def conn(monkeypatch):
    # information_schema lists temp tables under pg_temp, so supply the columns directly.
    monkeypatch.setattr(db, "table_columns", lambda conn, table: ["season", "name"])
    with psycopg.connect(os.environ["LOADER_DATABASE_URL"], autocommit=True) as conn:
        conn.execute("create temp table demo (season int, name text, unique (season, name))")
        yield conn


def frame(season, names):
    return pl.DataFrame({"season": [season] * len(names), "name": names, "extra": 1})


def rows(conn):
    return conn.execute("select season, name from demo order by 1, 2").fetchall()


def test_replaces_only_its_own_season(conn):
    db.replace_slice(conn, "demo", frame(2025, ["a"]), {"season": 2025})
    db.replace_slice(conn, "demo", frame(2026, ["b"]), {"season": 2026})
    db.replace_slice(conn, "demo", frame(2026, ["c"]), {"season": 2026})
    assert rows(conn) == [(2025, "a"), (2026, "c")]


def test_loading_twice_changes_nothing(conn):
    for _ in range(2):
        db.replace_slice(conn, "demo", frame(2026, ["a", 'q"uo,te', None]), {"season": 2026})
    assert rows(conn) == [(2026, "a"), (2026, 'q"uo,te'), (2026, None)]


def test_truncated_file_is_rejected_and_old_data_kept(conn):
    db.replace_slice(conn, "demo", frame(2026, list("abcdefghij")), {"season": 2026})
    with pytest.raises(db.SuspiciousLoad):
        db.replace_slice(conn, "demo", frame(2026, list("abc")), {"season": 2026})
    assert len(rows(conn)) == 10


def test_failure_part_way_rolls_back(conn):
    db.replace_slice(conn, "demo", frame(2026, ["a"]), {"season": 2026})
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.replace_slice(conn, "demo", frame(2026, ["b", "b"]), {"season": 2026})
    assert rows(conn) == [(2026, "a")]


def test_reader_cannot_write():
    with psycopg.connect(os.environ["MCP_DATABASE_URL"], autocommit=True) as conn:
        assert conn.execute("select count(*) from games").fetchone()
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("delete from load_runs")
        # Switching read-only off still leaves the role without permission.
        with conn.transaction():
            conn.execute("set transaction read write")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():
                    conn.execute("delete from load_runs")


def test_reader_slow_query_times_out():
    with psycopg.connect(os.environ["MCP_DATABASE_URL"], autocommit=True) as conn:
        with pytest.raises(psycopg.errors.QueryCanceled):
            conn.execute("select pg_sleep(8)")

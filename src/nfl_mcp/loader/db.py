"""Safe table refreshes: stage the new rows, check them, then swap them in."""

import io

import polars as pl
import psycopg
from psycopg import sql

# Refuse a refresh that would drop a table slice below this share of its current size.
MIN_KEEP_RATIO = 0.9


class SuspiciousLoad(Exception):
    """The new data looks truncated, so the old data was kept."""


def table_columns(conn: psycopg.Connection, table: str) -> list[str]:
    rows = conn.execute(
        "select column_name from information_schema.columns "
        "where table_schema = 'public' and table_name = %s order by ordinal_position",
        (table,),
    ).fetchall()
    return [r[0] for r in rows]


def replace_slice(
    conn: psycopg.Connection,
    table: str,
    frame: pl.DataFrame,
    where: dict | None = None,
    check_size: bool = True,
) -> int:
    """Replace the rows of `table` that match `where` with `frame`, all or nothing.

    Source columns the table lacks are ignored; table columns the source lacks become null.
    """
    where = where or {}
    columns = [c for c in table_columns(conn, table) if c in frame.columns]
    if not columns:
        raise ValueError(f"no matching columns for {table}")
    target = sql.Identifier(table)
    stage = sql.Identifier(f"stage_{table}")
    names = sql.SQL(", ").join(map(sql.Identifier, columns))
    condition = sql.SQL(" and ").join(
        [sql.SQL("true")]
        + [sql.SQL("{} = {}").format(sql.Identifier(k), sql.Literal(v)) for k, v in where.items()]
    )

    with conn.transaction():
        if check_size:
            old = conn.execute(
                sql.SQL("select count(*) from {} where {}").format(target, condition)
            ).fetchone()[0]
            if frame.height < old * MIN_KEEP_RATIO:
                raise SuspiciousLoad(f"{table}: got {frame.height} rows, had {old}; kept old data")
        conn.execute(
            sql.SQL("create temp table {} on commit drop as select {} from {} with no data").format(
                stage, names, target
            )
        )
        buffer = io.BytesIO()
        frame.select(columns).write_csv(buffer, include_header=False, quote_style="necessary")
        with conn.cursor().copy(
            sql.SQL("copy {} ({}) from stdin with (format csv)").format(stage, names)
        ) as copy:
            copy.write(buffer.getvalue())
        conn.execute(sql.SQL("delete from {} where {}").format(target, condition))
        conn.execute(
            sql.SQL("insert into {} ({}) select {} from {}").format(target, names, names, stage)
        )
    return frame.height

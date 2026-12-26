"""A query log read straight from the database, through the connection given (docs/design/drafts.md, "A log read from
the database"): PostgreSQL's pg_stat_statements, ClickHouse's system.query_log, Snowflake's ACCOUNT_USAGE.QUERY_HISTORY,
DuckDB's own log (`CALL enable_logging('QueryLog')`). One fixed SELECT per database, the only values in it (a day, a
number) written as literals; the texts it returns are data for the draft, parsed there, never run as they stand."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Literal, assert_never

from sqlglot import exp

Source = Literal["duckdb", "postgres", "clickhouse", "snowflake"]
SOURCES: tuple[Source, ...] = ("duckdb", "postgres", "clickhouse", "snowflake")
FORMAT = re.compile(r"(?i)\s+FORMAT\s+\w+\s*;?\s*$")
LIMIT = 10_000                    # statements read at most, the most run first (or the latest where nothing is counted)
NO_TEXT = "<insufficient privilege>"   # pg_stat_statements' text of another role's statement without pg_read_all_stats


def history_sql(source: Source, since: dt.date | None = None, limit: int = LIMIT) -> str:
    """The SELECT that reads the log of `source`: successful SELECTs of the current database, from the day `since`."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1_000_000:
        raise ValueError(f"limit: a whole number of statements from 1 to 1,000,000, not {limit!r}")
    if since is not None and not isinstance(since, dt.date):
        raise ValueError(f"since: a date, not {since!r}")
    if isinstance(since, dt.datetime):
        since = since.date()
    day = exp.Literal.string(since.isoformat()).sql() if since is not None else None
    match source:
        case "duckdb":
            # QueryLog has every statement run, failed ones too, and this one: the draft skips what is not a SELECT it reads
            return ("SELECT message AS query, CAST(timestamp AS VARCHAR) AS start_time, CAST(query_id AS VARCHAR) AS query_id "
                    "FROM duckdb_logs WHERE type = 'QueryLog' AND NOT contains(message, 'duckdb_logs')"
                    + (f" AND timestamp >= CAST({day} AS DATE)" if day else "") + f" ORDER BY timestamp LIMIT {limit}")
        case "postgres":
            if since is not None:
                raise ValueError("since: pg_stat_statements keeps no time of a statement (pg_stat_statements_reset() starts it afresh)")
            return ("SELECT s.query, r.rolname, s.calls, CAST(s.queryid AS text) AS queryid FROM pg_stat_statements s "
                    "LEFT JOIN pg_roles r ON r.oid = s.userid "
                    "WHERE s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) AND s.toplevel "
                    f"AND s.query <> '{NO_TEXT}' ORDER BY s.calls DESC, s.queryid LIMIT {limit}")
        case "clickhouse":
            return ("SELECT query, user, toString(max(event_time)) AS event_time, count() AS executions FROM system.query_log "
                    "WHERE type = 'QueryFinish' AND is_initial_query AND query_kind = 'Select' AND has(databases, currentDatabase())"
                    + (f" AND event_date >= toDate({day})" if day else "")
                    + f" GROUP BY query, user ORDER BY executions DESC, event_time DESC LIMIT {limit}")
        case "snowflake":
            return ("SELECT query_text, user_name, TO_VARCHAR(start_time) AS start_time, query_id, execution_status "
                    "FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY "
                    "WHERE query_type = 'SELECT' AND execution_status = 'SUCCESS' AND database_name = CURRENT_DATABASE()"
                    + (f" AND start_time >= TO_TIMESTAMP_LTZ({day})" if day else "")
                    + f" ORDER BY start_time DESC LIMIT {limit}")
        case _:
            assert_never(source)


def read_history(con: Any, source: Source, *, since: dt.date | None = None, limit: int = LIMIT) -> list[dict[str, Any]]:
    """The log of `source` read through `con` (a DuckDB connection, a DB-API connection such as psycopg's or Snowflake's,
    or a clickhouse-connect client), one mapping per statement with the field names `draft` reads."""
    if source not in SOURCES:
        raise ValueError(f"source: one of {', '.join(SOURCES)}, not {source!r}")
    columns, rows = _fetch(con, history_sql(source, since, limit))
    log = [dict(zip(columns, r, strict=True)) for r in rows]
    if source == "clickhouse":          # its clients ask for the rows in their own form: clickhouse-connect adds FORMAT Native to every statement it sends
        for entry in log:
            entry["query"] = FORMAT.sub("", str(entry["query"]))
    return log


def _fetch(con: Any, sql: str) -> tuple[list[str], list[Any]]:
    if hasattr(con, "query") and hasattr(con, "command"):          # clickhouse-connect client
        result = con.query(sql)
        return [str(c).lower() for c in result.column_names], list(result.result_rows)
    cur = con.cursor()                                              # DuckDB, psycopg, snowflake-connector, any DB-API
    cur.execute(sql)
    columns = [str(d[0]).lower() for d in cur.description]
    return columns, list(cur.fetchall())

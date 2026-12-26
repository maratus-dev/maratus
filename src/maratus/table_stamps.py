"""What a database tells for nothing of whether a table is the one the data profile checked (docs/design/safe-join.md, "An engine that outlives a load").

An engine keeps no state, so it cannot know of a load; but at each answer one statement over the catalog gives a stamp per table, which a load changes:

- DuckDB and DuckLake: the table's number and its rows by the catalog, which count each row written since (a row updated or deleted in place is not seen); a file read
  by its path: its size and time;
- PostgreSQL and pg_duckdb: the counters of rows inserted and updated, and the file node (sent when the
  session that wrote goes idle or ends: a change may show some seconds later);
- ClickHouse: the table's uuid, the largest block of each partition, its last mutation: a merge, which writes nothing, changes none of them;
- SQL Server: the rows and the last update, since the server started;
- Oracle and Trino, a view, a ClickHouse table that is no MergeTree, a file elsewhere: nothing. A check of such a table counts for a day."""
from __future__ import annotations

import datetime as dt
import glob
import os
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .dialect import _texts

FILE = re.compile(r"(?:read_\w+\()?'([^']+)'\)?")               # read_parquet('sales/*.parquet'), 'sales.csv'
NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,2}")
TRUSTED = dt.timedelta(days=1)          # how long a check counts of a table that has no stamp
_DUCKDB = ("SELECT lower(database_name), lower(schema_name), lower(table_name), CAST(table_oid AS VARCHAR) || '|' || estimated_size, "
           "lower(current_database()), lower(current_schema()) FROM duckdb_tables()")


def clickhouse_written(names: list[str]) -> str:
    """(the table's name, what a write to it changes and a merge does not) of ClickHouse's MergeTree tables: the table itself (its uuid, a swapped or a re-created
    one has another), the largest block of each partition, which an insert, an attached and a replaced partition raise and a merge keeps, and its last mutation
    with the number not done yet (ALTER UPDATE, DELETE). The time, the number and the data version of the parts change with every merge."""
    own = f"database = currentDatabase() AND lower(table) IN ({_texts(names)})"
    return ("SELECT lower(t.name), toString(t.uuid), toUnixTimestamp(t.metadata_modification_time), ifNull(p.blocks, 0), ifNull(m.at, 0), ifNull(m.id, ''), ifNull(m.waiting, 0) "
            "FROM system.tables AS t "
            "LEFT JOIN (SELECT table, cityHash64(arraySort(groupArray((partition_id, block)))) AS blocks FROM "
            f"(SELECT table, partition_id, max(max_block_number) AS block FROM system.parts WHERE active AND {own} GROUP BY table, partition_id) GROUP BY table) AS p ON p.table = t.name "
            "LEFT JOIN (SELECT table, max((toUnixTimestamp(create_time), length(mutation_id), mutation_id)) AS last, last.1 AS at, last.3 AS id, countIf(NOT is_done) AS waiting FROM system.mutations "
            f"WHERE {own} GROUP BY table) AS m ON m.table = t.name "
            f"WHERE t.database = currentDatabase() AND t.engine LIKE '%MergeTree' AND lower(t.name) IN ({_texts(names)})")


def _catalog_sql(dialect: str, names: list[str]) -> str | None:
    """(the table's name, what changes with its rows) of the tables of the current schema."""
    given = _texts(names)
    match dialect:
        case "postgres" | "pg_duckdb":
            return ("SELECT lower(relname), n_tup_ins, n_tup_upd, pg_catalog.pg_relation_filenode(relid) FROM pg_catalog.pg_stat_user_tables "
                    f"WHERE schemaname = current_schema() AND lower(relname) IN ({given})")
        case "clickhouse":
            return clickhouse_written(names)
        case "mssql":
            return ("SELECT LOWER(t.name), MAX(p.n), MAX(u.last_user_update) FROM sys.tables t JOIN (SELECT object_id, SUM(rows) AS n FROM sys.partitions WHERE index_id IN (0, 1) "
                    "GROUP BY object_id) p ON p.object_id = t.object_id LEFT JOIN sys.dm_db_index_usage_stats u ON u.object_id = t.object_id AND u.database_id = DB_ID() "
                    f"WHERE t.schema_id = SCHEMA_ID() AND LOWER(t.name) IN ({given}) GROUP BY t.name")
        case _:
            return None


def stamps(dialect: str, tables: Mapping[str, str], rows: Callable[[str], Sequence[Any]]) -> dict[str, str]:
    """Model table -> its stamp now, of the tables (`tables`: what stands in FROM for each) that have one; none is read."""
    out: dict[str, str] = {}
    named: dict[str, str] = {}
    for t, rel in tables.items():
        if NAME.fullmatch(rel):
            named[t] = rel.lower()
        elif dialect == "duckdb" and (m := FILE.fullmatch(rel)) is not None and (stamp := _files(m[1])) is not None:
            out[t] = stamp
    if not named:
        return out
    try:
        if dialect == "duckdb":
            found = {}
            for database, schema, name, stamp, own, current in rows(_DUCKDB):
                found[f"{database}.{schema}.{name}"] = stamp
                if schema == current or database != own:
                    found[f"{database}.{name}"] = stamp
                if database == own:
                    found[f"{schema}.{name}"] = stamp
                    if schema == current:
                        found[name] = stamp
        else:
            sql = _catalog_sql(dialect, sorted({n for n in named.values() if "." not in n}))
            found = {str(name): "|".join(map(str, rest)) for name, *rest in rows(sql)} if sql is not None else {}
    except Exception:  # noqa: BLE001 — a catalog this connection cannot read: no stamp
        return out
    return out | {t: found[n] for t, n in named.items() if n in found}


def _files(path: str) -> str | None:
    """The sizes and times of the files of a path on this machine; None of any other."""
    if "://" in path:
        return None
    try:
        seen = [os.stat(f) for f in sorted(glob.glob(path, recursive=True))]
    except OSError:
        return None
    return "|".join(f"{s.st_size}:{s.st_mtime_ns}" for s in seen) or None


def changed(then: Mapping[str, str], read_at: str, now: Mapping[str, str], tables: Sequence[str], at: dt.datetime | None = None) -> dict[str, str]:
    """The tables that may not be the ones a profile read at `read_at` (stamps `then`), each with why, by the stamps `now`."""
    if not read_at:
        return {}
    said = f"{read_at[:16].replace('T', ' ')} UTC"
    old = (at or dt.datetime.now(dt.UTC)) - dt.datetime.fromisoformat(read_at) > TRUSTED
    out = {}
    for t in tables:
        if t in then and t in now:
            if then[t] != now[t]:
                out[t] = f"{t} was written to since the data profile read it at {said}"
        elif old:
            out[t] = f"the data profile read {t} at {said}, over a day ago, and nothing tells whether it was written to since"
    return out

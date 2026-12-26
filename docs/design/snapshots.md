# Design: answers as of a snapshot of the data

The key is in docs/reference.md (`snapshot` of a request); SEMANTICS.md, section 2; docs/explain.md, "Answers
as of a snapshot".

## How others do it

| system | how a query reads old data | the version's name |
|---|---|---|
| DuckLake (DuckDB extension `ducklake`) | `FROM t AT (VERSION => n)`, `AT (TIMESTAMP => ts)`; `ATTACH ... (SNAPSHOT_VERSION n)` for a whole catalog | a snapshot id, one per committed transaction (`lake.snapshots()`, `lake.current_snapshot()`) |
| Apache Iceberg (Spark, Trino, Athena) | `FOR VERSION AS OF id`, `FOR TIMESTAMP AS OF ts` | a snapshot id |
| Delta Lake | `VERSION AS OF n`, `TIMESTAMP AS OF ts` | a table version |
| Snowflake | `AT (TIMESTAMP => ts)`, `AT (OFFSET => s)`, `AT (STATEMENT => id)` | a time or a query |
| ClickHouse | Iceberg tables only, by settings of a query (`iceberg_snapshot_id`, `iceberg_timestamp_ms`) | an Iceberg snapshot id |
| PostgreSQL | none (old versions are vacuumed away) | — |
| Cube | no time travel; `refresh_key` (a query, `SELECT max(updated_at)`) decides when its cache is stale | the refresh key's value |
| dbt | snapshots are SCD2 tables (`dbt_valid_from`, `dbt_valid_to`), a modelling pattern, not a version of a table to read | — |

## What we took

The request names a snapshot by its number, `"snapshot": 3`, and every table the statement reads is read
`AT (VERSION => 3)`: the facts, the entity, the dimension tables, the second reads of a trim or a totals row. The answer
carries the number (`Result.snapshot`, `"snapshot"` in the JSON, the Parquet metadata), so the SQL text is the whole
key of a cache: the same text on the same snapshot is the same answer.

Decisions:

1. A number, not a time: a time is turned into a snapshot by the database, so it does not name the data the answer
   read, and is no cache key. `AT (TIMESTAMP => ...)` waits for a model that needs it.
2. Per table, not per catalog (`ATTACH ... SNAPSHOT_VERSION`): the engine holds no connection and attaches nothing; the
   caller's connection keeps its catalog attached at the latest snapshot and one statement reads the snapshot asked for.
3. A table is wrapped as `(SELECT * FROM lake.orders AT (VERSION => 3))`: DuckDB takes the clause after the name only, and
   the subquery takes an alias as a table does. A model table mapped to a file or a query (`read_parquet(...)`) cannot be
   read at a snapshot: refused with the reason.
4. No snapshot in the request: the tables as they are, and the answer carries none. To pin the latest, the caller reads
   it first (`SELECT id FROM lake.current_snapshot()`) and passes it.
5. Other databases refuse a snapshot (`CONFLICT`) rather than answer from the latest data: PostgreSQL has no old
   versions, pg_duckdb reads PostgreSQL's own tables, and ClickHouse's snapshots belong to Iceberg tables, set per query
   by a setting the engine does not write yet. A snapshot on ClickHouse's Iceberg tables waits for a model on them.
   Trino (8 Dec 2026) too: `FOR VERSION AS OF` reads its Iceberg and Delta catalogs only, and the dialect does not
   know which catalog a table is in (the tests run on its `memory` catalog, which has no versions).

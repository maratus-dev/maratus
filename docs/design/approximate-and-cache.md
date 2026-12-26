# Design: approximate distinct counts, a result cache

For speed. The keys are in docs/reference.md (`approximate`; `Cache`).
The intervals of an approximate answer, the quantile sketches, the counts a sample cannot scale and `candidates` came later: docs/design/sketches.md.

## How others do it

| tool | approximate distinct count | result cache |
|---|---|---|
| Looker | `approximate: yes` on a `count_distinct` measure (HyperLogLog where the database has it) | a cache in the server, by the SQL text and a datagroup's trigger (`sql_trigger`, `max_cache_age`) |
| Cube | the type `count_distinct_approx` (a measure of its own) | the server's cache by the SQL text and `refresh_key` |
| MetricFlow | none in the spec | none (the warehouse's) |
| DuckDB | `approx_count_distinct` (HyperLogLog) | none |
| ClickHouse | `uniq` (adaptive sampling), `uniqCombined`, `uniqHLL12`; `uniqExact` for the exact one | `use_query_cache`, by the query text, with a TTL |
| PostgreSQL | none built in (the `hll` extension) | none |
| Snowflake | `APPROX_COUNT_DISTINCT` | persisted results 24 h, by the text, dropped when a table changes |

## Decisions: approximate

1. A request key, `approximate: true`, not a measure's: the same `buyers` exact in a report and approximate in an
   exploration of 400 million rows, chosen by who asks (the model owner's choice, a measure type as in Cube or Looker, waits for a model that needs it).
2. `true` changes only the measures' distinct counts (a list, since 22 Dec 2026, their quantiles too), through the dialect: DuckDB and pg_duckdb `approx_count_distinct`,
   ClickHouse `uniq` (exact up to 65 536 values, then about 1 % off), PostgreSQL exact (no built-in one) and the note
   says so. A dimension from a measure (`campaigns_each: {measure: campaigns_used}`) stays exact: it puts an entity in a
   group, and an approximation could move it across a bin's edge.
3. A note `APPROXIMATE` names the measures counted approximately and how; a request without a distinct count has none.
   Windows, nested measures, totals and subtotals count the same way as the cells.
4. Not in the differential test: the reference evaluator counts exactly, and an approximate answer has no exact value to
   compare with; tested against the exact count within a tolerance on every database.

## Decisions: the cache

1. `Cache(version, max_entries=256, max_rows=100_000)`: an object the user creates and passes to the `Engine`
   (`Engine(model, con, cache=cache)`); never a global, so the engine keeps no state of its own and two engines share a
   cache only if given the same one. Off by default.
2. The key is the SQL text and `version()`, a function the user gives that returns the data's version (a DuckLake
   snapshot id, a file's modification time, a load counter). No invalidation logic of our own: a new version makes the
   old entries unreachable, and the least recently used leave first. A request with `snapshot` has the version in its
   text already. The key does not name the connection: one cache serves one database.
3. Bounded by entries and by rows: an answer with more than `max_rows` rows is not kept. A lock around the dictionary;
   two threads that miss the same key both run the statement (no waiting on each other).
4. A hit returns the kept answer with the request of the call; `run`, `rows` and `change_by` go through it; `compile` does
   not run anything. `cache.info()` (hits, misses, entries) and `cache.clear()`.

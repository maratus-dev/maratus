# Design: rollups (pre-aggregated tables)

Averages, windows over dates, shifts, stale rollups completed by the rows after them, dimensions from
measures, the day read from a table's comment and suggestions from a log of requests added 7 Dec 2026 (decisions 8-13).
The rules are in SEMANTICS.md, section 11; the keys in docs/reference.md (`rollups`, "rollup"); the tests in
`tests/test_rollups.py`, `tests/test_rollup_stddev.py`, `tests/test_rollup_keys.py`, `tests/test_rollup_states.py`,
`tests/test_rollup_partitions.py` and `tests/test_suggest_rollups.py`; the numbers in `bench/rollups.py`. States and
partitions were added, and a standard deviation kept as (n, mean, M2) and dimensions answered through a
table's key (decisions 15 and 16).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Cube pre-aggregations (`rollup`, `original_sql`, `partition_granularity`, `refresh_key`, lambda pre-aggregations) | a rollup lists measures, dimensions, a time dimension and a granularity; a query matches when its leaf measures are additive (sum, count, min, max, approximate distinct), its dimensions and filter dimensions are in the rollup, its granularity is the rollup's or coarser and its date range is aligned to it; the first match in the order of definition wins; Cube builds and refreshes them itself; a lambda pre-aggregation unions the rollup with the newest rows | the matching rules: additive leaf measures (a ratio of two sums is answered from the rollup), dimensions and filter dimensions, the granularity, an aligned date range |
| Looker aggregate awareness (`aggregate_table`, `materialization`) | sum, count, min, max and average (from a sum and a count); filter fields must be dimensions of the table; a finer or equal timeframe; distinct counts only on an exact match; the smallest table that fits is used, and the SQL tab says which ("orders::sales_monthly was a better fit") | the smallest rollup that fits; distinct counts from the rows |
| Power BI aggregations ("Manage aggregations": GroupBy, Sum, Count, Min, Max, Count table rows; precedence) | per measure: the aggregation table answers what it can, the detail table the rest, in one query | routing per measure, not all or nothing: `buyers` and `revenue` by country read the rows for one and the rollup for the other in one statement (Cube refuses the whole query when one part does not match) |
| MetricFlow saved queries and exports; dbt's declarative caching | a saved query is written out as a table by a job; the dbt Cloud cache reads it for the same query | the split of work: the library writes the SELECT, a job (dbt) builds it |
| Cube lambda pre-aggregations (`rollup_lambda`, `union_with_source_data`); Looker "unions new data to your aggregate tables" | a rollup built for a time range is read for it, the source's newer rows are queried and unioned in; Cube declares it per pre-aggregation, Looker does it for aggregate tables with a time filter, unasked | Looker's way, unasked: a rollup that fits but was built before the request's last day is read up to its last whole period and the fact's rows after it are added, grouped the same way, in the one statement |
| Looker `type: average` in aggregate tables | "Looker uses sum and count data to accurately derive average values from aggregate tables" | an `avg` is kept as a sum and a count of values, and read as their sums divided |
| Cube, Looker and Power BI pre-aggregation / aggregate-table types | sum, count, average, min, max (a standard deviation is not one of the types their aggregate tables hold) | we keep a standard deviation as its (n, mean, M2) and merge groups by Chan, Golub and LeVeque's formula; the mean under the measure's name, `__n_<measure>` and `__m2_<measure>` |
| Gray et al. 1996 (algebraic aggregates), Chan, Golub and LeVeque 1983; DAX `STDEV.S` | an algebraic aggregate can be merged from a fixed summary; a variance computed from raw sums of squares loses digits on large means; DAX evaluates it on the live rows | `(n, mean, M2)` is the summary and its SQL merge is a weighted grand mean plus centred squares; we differ by keeping no live rows and refusing `stddev` when the summary is not available |
| Pedersen 1999; Hurtado and Mendelzon 2002; Cube and Looker aggregate matching | strict summarizability needs a unique key join; Cube and Looker match only dimensions the aggregate holds | a rollup grouped by a table's key answers its attributes and those of the tables it joins to by joining on that key; strict by the key check, covering by `ORPHAN_ROWS`; a key not checked or repeated is named in `why` and the rollup is not read |
| Cube Playground ("Query was not accelerated with pre-aggregation": a suggested pre-aggregation), Query History; Looker "Get LookML" (aggregate tables of a dashboard's tiles) | a suggestion per query or per dashboard, from its measures, dimensions and time granularity | `suggest-rollups`: per measure of every logged request, the smallest rollup the engine's own rules read it from; the same ones merged, the most used first |

## Decisions

1. **The library does not build or refresh.** `rollup_sql(name, as_of)` returns a SELECT; dbt, an orchestrator or a
   script runs it (`CREATE TABLE ... AS`) after every load. A scheduler is out of scope (Cube Store and the
   orchestrators have one); a rebuild of one month is a statement of its own ("Partitions" below).
2. **What a rollup holds.** One fact of events (a fact of intervals: "Rollups of states" below); base measures whose parts add up again (`sum`, `count`, `min`, `max`;
   their `where` inside the column); dimensions of tables the fact reaches (not a dimension from a measure, whose value
   changes with `as_of`); a `grain`; with `cohort: true` the anchor day of the row's entity. Columns: the grain's name
   (`day`, `month`), `cohort_day`, the dimensions and measures by name (a table people can read too), `__rows` and, for
   a measure with `where`, `__rows_<measure>`, and `__as_of`.
3. **Matching**, per base measure in its context (an instance): Cube's and Looker's rules above. A week is never made of
   months; a monthly rollup answers a `period` only when it starts and ends on months. Anything that needs the entity
   itself reads the rows: a trim (and its ranking measure), a cap, a nested measure. Windows over dates and shifts:
   decision 9.
4. **Life windows.** With the anchor day in the rollup and days as the grain, the day of life is the day minus the
   anchor day, so every condition of a life window (the cohort lived n days, days a..b of life, `DAY30+` up to
   `as_of`), cohort keys, steps of life and stages read the rollup's columns exactly as they read the rows'. A cohort
   rollup has one row per day, anchor day and dimension values: on the shop of 10 million orders, 33 822 rows.
5. **Which one.** Looker's "smallest that fits". We cannot count rows at compile time, so the size is told by the keys:
   a rollup without the anchor day first, then the coarser grain, then fewer dimensions, then the model's order (Cube's
   rule) breaks ties.
6. **Freshness.** Every row carries the day it was built as of. The engine reads it at each call
   (`SELECT __as_of FROM rollup LIMIT 1`; a table that is not there is not built, as Looker falls back to the base
   table) and reads a rollup only for an instance whose last day read (the end of its dates, else `as_of`) is on or
   before it (fresh); else, now, completed by the rows after it (decision 10), else the rows, with no note
   in the answer (the numbers are the same; `docs/design/notes.md`): the compiled query's `rollups` and `check` say
   which rollups were not read and why. A request about January still reads a rollup built in March.
   `Engine(rollups={...})` gives the days instead of the query; without a connection nothing is read from a rollup.
   The days come from the tables' comments in one query now (decision 12).
7. **Routing is visible in the SQL**: a part reads `(SELECT ... FROM orders_by_day AS r)` instead of the fact's CTE,
   and a fact whose measures all come from rollups has no CTE.
8. **Averages** (Looker): an `avg` measure is kept as its sum (the column under its name) and the count of its values
   (`__n_<measure>`), and read as `CAST(sum(sum) AS DOUBLE) / nullif(sum(count), 0)`: the average of a month is not
   the average of its days' averages, and a month without a value is empty. A window over dates adds both up per day.
9. **Windows over dates and shifts.** A window part already sums the rows of a day before it crosses them with the
   windows; a daily rollup's rows are those sums, added up again (`sum` for a count). Only a rollup of days answers a
   window (its edges are days). A shift moves the rollup's dates (and anchor days) as it moves a fact's copy; a
   rollup of months answers a shift by months, quarters or years (a month moved by whole months is a month), not by
   days or weeks.
10. **A stale rollup completed by the rows after it** (Cube's lambda, Looker's union): when no rollup is fresh, one that
   fits and holds a day the instance reads is read for its periods before C, the first day of the period of its grain that
   holds the day after B, the day it was built as of (B + 1 for days; the first of B's month for months), and the fact's rows from C on are added, grouped by the rollup's own
   SELECT (`rollup_select`, the one `rollup_sql` writes), built by a builder of their own that applies no filter of the
   request (the instance's conditions read the columns, as for the rollup). Cutting at C, not at B, makes it exact
   whatever the rollup holds after B (today's rows, there when it was built): a rollup of months built on 19 March
   gives January and February, the rows give March. Of several, the one with the latest C (the fewest rows to add),
   then the smallest. Unasked, as Looker: the numbers are the same; `Compiled.rollups` says "read from orders_by_day up
   to 2026-03-19, and the rows of orders from 2026-03-20". On a database without an index or partitions on the date
   the rows after C cost a scan; DuckDB's and ClickHouse's min-max indexes skip the old row groups.
   Now (`as_of` cuts every dated row, SEMANTICS section 2) the same holds for a rollup built later than
   the request's `as_of`: its periods after `as_of` are not read, and one coarser than a day holds, in the period
   `as_of` cuts, the days after it (the whole of March for a request as of 20 March). It is then read as one built as
   of `as_of`: a fresh daily rollup instead when there is one, else its periods before that one and the fact's rows of
   the cut period up to `as_of`; `Compiled.rollups` says `not_fit`, "its grain is month, and built as of 2026-06-30 it
   holds the days after as_of, 2026-03-20, of the month the request reads up to it". `rollup_sql` builds a rollup
   without the rows after the day it is built as of.
11. **Dimensions from measures** (`orders_d7`): their values change with `as_of`, so a rollup holds them as of B, and an
   instance broken down or cut by one reads it only when the request is as of B (the rows after B would have another
   day's values: no completion either), and under the anchor it was counted from. An instance that does not read the
   dimension sums over it on any day.
12. **The day read from the table's comment.** `rollup_comment_sql` writes `__as_of=2026-03-19` into the table's
   comment (`COMMENT ON TABLE`, ClickHouse `ALTER TABLE ... MODIFY COMMENT`; dbt: a `post_hook`); the engine reads the
   comments of all rollup tables in one query of the catalog (`duckdb_tables()`, `pg_class`, `system.tables`) and the
   column `__as_of` of a table without one, as before. `Engine(rollups={...})` gives the days when an orchestrator
   (dbt) knows them. One query per call instead of one per rollup; still no state between calls. Now it names the keys
   the rollup was built by too (safe-join.md, "A statement kept").
13. **Suggestions from a log** (`suggest_rollups`, `python -m maratus suggest-rollups MODEL LOG`): each
   logged request is resolved as the compiler resolves it; for each base measure in its context a rollup can hold, the
   dimensions it is broken down or cut by, the anchor day if it reads it, and the coarsest grain `misfit` (the
   routing's own rule) accepts. Equal shapes are one rollup holding all their measures; sorted by the requests they
   serve; the suggestions are then checked by compiling every logged request with them.
14. **Weights and folding**. A request weighs the time it took when its line says so (`ms` or `seconds`
    next to `request`), else the mean of those that do (1 when none does); a rollup weighs its requests, and the
    heaviest come first. With `--max N`, pairs of rollups of one fact are folded into one (the union of their
    dimensions and measures, the grain both are made of, the anchor day if either has it) while there are more than N:
    only a union the routing's own `misfit` accepts for every instance of both, the pair whose requests read the least
    wider, weighed, first. The width is told by the keys (an added dimension or a finer grain is a step, the anchor day
    four): at suggestion time there are no rows to count. What no rollup of its fact can take is left out, the lightest
    first, and the output names it.
15. **A standard deviation** (Gray et al. 1996, section 4.1). A base measure `agg: stddev` is kept as its
    count of non-null values `__n_<measure>`, their mean under the measure's name, and the sum of squared deviations
    `__m2_<measure>`; the build computes M2 with the mean already known (a window average over the group's keys), not as
    a raw sum of squares. Reading it merges groups with Chan, Golub and LeVeque's (1983) formula, written as M2 = Σ M2_i
    + Σ n_i (mean_i − μ)² with μ the weighted grand mean of the part's keys (a window over the part's rows): the
    result is `sqrt(M2 / (n - 1))` while n > 1, empty for no rows and one value, as the rows' `stddev` (SEMANTICS
    section 5, the table of aggregates). A window over dates and a stale rollup completed by the rows merge the same
    summary; `min_group` merges small groups after the merge. `var` is not an aggregate of the model and adding one
    (a name, schema, reference evaluator, noise and checks) was not one line; `corr` and `covar` were left too because
    no model of `bench/` needs them (22 Dec 2026).

    `(n, sum, sum of squares)` against `(n, mean, M2)` merged by Chan's formula in DuckDB 2.0.1, relative error of the
    sample standard deviation to Python's `statistics.stdev` over the same values:

    | values | n | reference | raw sums of squares | (n, mean, M2) |
    |---|---|---|---|---|
    | 1e9 + N(0, 1) | 1000 | 0.994236927072 | 0 (error 1.0) | 0.994236924994 (2.09e-9) |
    | 1e9 + U(-0.001, 0.001) | 500 | 0.000578134159873 | 0 (error 1.0) | 0.000578135104511 (1.63e-6) |
    | 1e9 + 0.01·(i mod 7) | 700 | 0.0200142819515 | 19.3656 (error 9.67e2) | 0.0200143102999 (1.42e-6) |
    | money 5..500 | 50 000 | 142.779862837 | 142.779862837 (5.37e-15) | 142.779862837 (7.96e-16) |
    | money, 20 days × 500 | 10 000 | 141.940768798 | 141.940768798 (2.80e-15) | 141.940768798 (2.00e-16) |

    Real money amounts keep all the digits either way; on a large mean with a small spread the raw sum of squares
    loses every digit (a zero standard deviation, or tens when the true one is 0.02) and (n, mean, M2) keeps 6 to 9
    decimal places.
16. **Through a table's key** (Pedersen 1999; Hurtado and Mendelzon 2002). When a rollup holds a model
    dimension whose expression is the key of table T (the key `tables: {T: {key: ...}}` declares), it answers every plain
    dimension of T and of the tables T joins to by a `LEFT JOIN` to T on its key, then along the model's table joins;
    this holds in `by`, in the request's `filters`, in a filter modifier and in `having` or a derived
    measure over rolled measures. A dimension stored in the rollup itself is still read from its column; a key
    dimension itself is joined to T too, so that its rows whose key find no row of T appear in the empty group and
    are counted like the rows' own. T's key must be checked unique by the engine's data profile (`check_keys`): a key
    not checked, or checked and repeating, makes the rollup not fit, and `RollupUse.why` / `check` say so ("it groups
    by the key of customers, and its key was not checked as unique ..."; "... whose key repeats in the data ...").
    With the key unique the answer is the rows' answer: `sum`, `count`, `min`, `max`, `avg` (a sum and a count),
    `stddev` (n, mean, M2) and a formula over them; a distinct count stays read from the rows as before, and a
    dimension reached through a bridge on the way from T is not answered (the rollup is not fit, and the reason names
    the key). A dimension no key of the rollup answers is still named `it has no <dimension> (no key it holds,
    <keys>, answers it)`. Orphan rows are counted in the answer's `ORPHAN_ROWS` as the rows are: the rollup's build
    keeps, for each stored plain dimension (a key dimension's table or a dimension of the fact's rows the rollup
    answers) and each hop from the fact to its table (and for the value, `where` and `per` dimensions its measures
    read), hidden count columns `__orphan_<dimension>_<hop>` (and one per measure with `where`, filtered by it); the
    read sums them for the hops up to T and a flag times the rows count (`__rows` or `__rows_<measure>`) for the hops
    from T to the dimension's table, so the note gives the same numbers and wording as the fact's rows. Every rolled part counts every join the answer reads a dimension
    through (not only its own dimensions; a part of the fact's rows counts them all too), and a join the rollup's keys
    cannot reach is named in `ORPHANS_NOT_COUNTED` ("a rollup answers it"), with the count not known. A stale rollup
    completed by the rows after its day keeps the key dimensions those joins need in the added rows, and a state rollup
    answers the same attributes too. A rollup table built before the
    hidden orphan columns existed must be rebuilt before a read through a key (they are columns of `rollup_sql`; the
    compiler does not inspect a table's columns).
    `bench/rollups.py 1000000 2`: revenue and orders by month and agency from `orders_by_campaign` (30 rows, built in
    45 ms) took 68 ms from the rows and 13 ms from the rollup, 5.1x, on 1,000,000 orders, DuckDB 2.0.1, 2 threads.

## Rollups of states

A fact of intervals (subscriptions, registrations) has no row per day: the states' code reads each
day a row covers. Its rollup is a **daily snapshot**: per day and dimension values, the sum and the count of the rows
in force at the moment the measure reads (the end of the day, or its `at`). It answers `read: closing` and `opening` (the
snapshot's day at either end of a period), `average` (the snapshot's days added up and divided by the days of the
period, as the rows' days are weighed) and `each_day` (added up), of `sum` and `count` measures.

Refused at load, with the reason: `touching` and distinct counts of holders (a holder of two rows on a day, or on two days,
counts once, and a snapshot's counts do not add up to that), other aggregations, `started` and `ended` (events, not states),
a measure that reads `{day}`, a grain other than days, `cohort`, a dimension of a state, a `latest_end` that reads a value
that changes with `as_of`. Read from the rows (`not_fit`, with the reason): a window over a state, days of each
entity's life, a second time axis, a stage, cohorts.

A row open on the day B the snapshot is built as of is in force on every day up to B whatever the request's `as_of`
after it, and `latest_end` is a column of the row. So the days up to B hold for any later `as_of`; the days after B are
expanded from the intervals that reach past B by the rollup's own SELECT and stacked, as a stale rollup of events has
its later rows added (decision 10). A row whose end is written after B with a day before it (late data) is met as a
rollup of events meets late rows: the rollup is built again after every load.

A snapshot multiplies each row by the days it holds, so building it costs what that product costs. DuckDB makes each
row's days with `range` (`numbers_of_each`): the inequality join with a table of numbers the states' code uses took
21 s for one month of a million intervals, `range` 0.4 s. The other databases still join the numbers; not measured.

On a million intervals over ten years, five plans, DuckDB 2.0.1, 4 threads, best of three (other work on the machine):
`mrr` and subscribed days by month 881 ms from the rows, 56 ms from the snapshot; `mrr` by day and plan for a year
126 -> 48 ms; the whole snapshot (18 265 rows) is built in 34 s, one month of it in 0.5 s. A snapshot pays for
reports over long periods of a slowly loaded fact, not for one day.

## Partitions

`partition: month` (days or months as the grain): the table is rebuilt a month at a time, `rollup_sql(name, month=
"2026-03")` (`rollup-sql MODEL NAME --month 2026-03`) giving that month's rows to put in place of the month's rows
(`DELETE`, then `INSERT`). Each month then has its own day. The engine reads them from the column `__as_of` in one
query per partitioned rollup (the newest and the oldest day of each month): a table comment holds one day, so it is not
read for them; `Engine(rollups={"orders_daily": ..., "orders_daily@2026-03": ...})` gives them
instead. A month without a partition of its own is held as of the oldest day. A request reads each month up to the day
it was built as of and the fact's rows for the rest, gaps between months included, in the same statement. Rows without
a date stay those of the last whole build. A dimension that changes with `as_of` is refused: each month would hold the
values of another day.

Prior art: Cube's `partition_granularity`, rebuilt by its `refresh_key`; dbt's incremental models replacing a
partition (`insert_overwrite`, `delete+insert`).

## The SQL

A routed part reads the rollup under the names the conditions and keys of the rows already use (`__date`, `__anchor`,
`"__d_<dimension>"`), so every condition of SEMANTICS section 4 is the same text over either source. The request's
filters, which the fact's CTE applies for the rows, are applied in the part for a rollup. The value column is added up
again (`sum` for a sum and a count, `min`, `max`); a measure with `where` keeps only the rollup's rows where it has rows
(`__rows_<measure> > 0`), so a key with orders and no refund makes no row of `refunds`, as from the rows.

## Numbers

`python bench/rollups.py 10000000 4`: the shop of 10 million orders and a million customers, DuckDB 2.0.1, 4 threads
(other work shared the machine), the best of three runs. Building the five rollups took 1.5 s in all.

| query | rows | rollups | |
|---|---|---|---|
| revenue and average order by month | 299 ms | 12 ms | 24x |
| revenue, spend, roas by month and channel | 264 ms | 12 ms | 21x |
| revenue by day and country, a quarter | 407 ms | 30 ms | 14x |
| cohorts: arpu and orders in the first week | 373 ms | 14 ms | 26x |
| cohort triangle by life_week | 648 ms | 22 ms | 30x |
| distinct buyers by country (buyers from the rows) | 545 ms | 536 ms | 1x |
| cohorts with 1 % trimmed (the trim from the rows) | 655 ms | 624 ms | 1x |

A query that needs the rows still reads them: a distinct count or a trim costs what it cost, and the measures next to
it come from the rollup.

7 Dec 2026, the same bench and conditions (other tests running), for what decisions 8-12 added; "rows" is what
these requests read before (an average, a window, a shift and a stale rollup read the rows), every answer the same:

| query | rows | rollups | |
|---|---|---|---|
| average amount by month and channel (a sum over a count) | 320 ms | 9 ms | 36x |
| revenue of the last 7 days and month to date, by day, a quarter | 204 ms | 43 ms | 5x |
| revenue a month earlier, by month and channel (a shift) | 488 ms | 9 ms | 55x |
| built a week before the last day: revenue and orders by month | 185 ms | 27 ms | 7x |
| built a week before: revenue by month and country | 725 ms | 106 ms | 7x |
| built a week before: cohorts, arpu in the first week | 724 ms | 142 ms | 5x |

The days five rollups were built as of: 4.8 ms from their tables' comments in one query, 10.7 ms from each table's
column `__as_of` (a call of `engine.built()`, best of three runs of a hundred).
`python bench/rees46/rollups.py DATA_DIR` (REES46: 411 million events, 4 threads, DuckDB in-process, the database file
attached read-only, best of three, other tests running): rollups by day and category built as of 30 April 2020
(events 25.7 s, purchases 0.3 s), and again from the rows up to 31 March, read with April's rows added:

| query | rows | rollups | |
|---|---|---|---|
| views, carts and cart rate by month and category | 22 340 ms | 13 ms | 1787x |
| average price by month and category (a sum over a count) | 339 ms | 6 ms | 56x |
| views and carts of the last 7 days, by day, April | 2 397 ms | 34 ms | 70x |
| revenue a month earlier, by month (a shift) | 272 ms | 5 ms | 51x |
| built a month earlier: views, carts by month and category | 20 953 ms | 4 861 ms | 4x |
| built a month earlier: revenue and items by month | 145 ms | 12 ms | 12x |

A month of rows added to a stale rollup costs a scan of that month (DuckDB's min-max index on the date skips the rest).

# Design: SQL Server

See docs/databases.md, "Databases". The dialect: `dialect_mssql.py`; the test
backend: `tests/backends.py` (SQL Server 2022 Developer, pymssql); the bench of its plan choice: `bench/choices.py mssql`.

The statement is written for DuckDB, as for every database, and translated by sqlglot's `tsql` dialect; what sqlglot
leaves as DuckDB wrote it, or translates into T-SQL that SQL Server refuses or reads otherwise, is rewritten by rules of
the dialect on the parsed statement. The SQL the other databases get does not change (`tests/sqldump.py`).

## How others do it

| system | what they do on SQL Server |
|---|---|
| sqlglot (tsql) | LIMIT as TOP, `\|\|` as `+`, a CTE's WITH moved out of a subquery; quantiles as aggregates, a number added to a date, GROUP BY ordinals, a comparison as a value and the NULL order left as they are |
| Looker | a dialect per version (2008+, 2012+, 2016, 2017+); median and percentile where the database has them; `case_sensitive` filters only where the dialect supports it |
| Cube | the `mssql` driver; an approximate distinct count not in pre-aggregations; a pre-aggregation by a simple build strategy |
| dbt (dbt-sqlserver) | cross-database macros (`dateadd`, `datediff`, `date_trunc`) written per adapter; a table built by SELECT INTO |
| SQL Server itself | PERCENTILE_CONT is a window function only; no boolean type in a SELECT (BIT); FLOAT holds no infinity; NULLs sort first ascending; a CTE is inlined at every reference; weekday numbers depend on `SET DATEFIRST` |

## What we took

1. **The answer is DuckDB's.** A comparison read as a value is a BIT (`CASE WHEN p THEN 1 WHEN NOT (p) THEN 0 END`,
   empty when p is); an average of integers is a FLOAT; weeks start on Monday and `isodow` is ISO whatever `DATEFIRST`
   is; empty keys sort last in the answer and in a window's order; a continuous quantile is a DOUBLE (FLOAT).
2. **A quantile of a group** is PERCENTILE_CONT over a window partitioned by the group's keys, computed on the rows
   (a subquery that has the columns the SELECT reads) and taken by max() in the GROUP BY: the same value on every row of
   the group. Looker and Cube leave the median to databases that have it as an aggregate.
3. **Dates move by DATEADD.** DuckDB adds a whole number of days to a date; T-SQL refuses it ("Operand type clash").
   The engine's own date arithmetic goes through the dialect; in a model's SQL, an interval fact's `to` and `latest_end` are
   marked by `dialect.moment` (unchanged elsewhere) and a number added in them is days; next to a date in a comparison,
   coalesce, least or greatest it is days too. Elsewhere the model writes `+ INTERVAL n DAY`, which every database reads.
4. **Joins to a CTE are HASH joins.** SQL Server has no MATERIALIZED and inlines every CTE; joined by nested loops, a
   CTE was computed again for every row of the other side. A join hint on every join to a CTE, or to a subquery of
   one, on an equality or IS NOT DISTINCT FROM, makes each side computed once. Not when a side's key is held to one
   value (a filter `k = 'DE'`, `k IS NULL`, or on a twin of k, the same expression under another name in its source,
   or a constant column of the CTE it comes from, followed through subqueries, CTEs and `*`): with both sides held, SQL Server folds the equality into two constants, the hash join has no key left
   and the hint fails the statement (error 8622; `_hashable`, `_pinned`; where a side is held deeper than they follow, the engine runs the same statement
   without the hints, `SqlServer.unhinted`: no plan was made, nothing was read). Nor on IS NOT DISTINCT FROM with a side read
   from a UNION: the answer's keys are the union of every part's, and a `having` on a part's value makes the outer
   join to that part an inner one, so a part held to one value deep in its own CTEs holds the keys too, past what
   `_pinned` follows (error 8622 on a feature table of the model with watermarks); unless no select above the join
   filters on anything but the answer's keys (`_values_kept`; a key renamed, the constant flags of total rows,
   and a window function of such columns, whatever it is ordered by (the place of a row under `limit` within total
   rows), count as keys, `_key`): then the outer join stays one, and a part held to one value cannot hold the keys. A join hint also keeps every join of the statement in its
   written order: the windows' keys (read from the answer's rows, which read every part) are put on the left of their
   cross join, and the days of the pieces of the calendar are generated for their one row (CROSS APPLY
   GENERATE_SERIES) instead of read from 100 000 numbers at every reference. Totals by GROUPING SETS are not used: SQL
   Server gives no grand-total row over no rows, where SQL (and DuckDB) give one.
5. **Minus infinity**, the lower edge of the first bin, is the lowest FLOAT (FLOAT holds no infinity) and is read back
   as `-inf` by the engine (`Dialect.fetch`).
6. **One thread per statement** (`OPTION (MAXDOP 1)`, `serial`). With every CTE inlined, a statement is hundreds of
   operators, and a parallel plan asks a memory grant for each at every degree of parallelism: 2.3 GB for a request
   of the differential test, over the server's limit (error 8657, no answer); on one thread it runs in 0.8 s.
   `MAX_GRANT_PERCENT` did not help (the grant is refused before it is capped). A server with memory to spare may set
   `serial = False`.
7. **What T-SQL refuses is written otherwise**: a key named twice in an ORDER BY (error 169) once; a subquery in a
   FROM without a name (error 156) named; a comparison of two numbers read as a value (a CASE that nests in another
   CASE in a lookup, past the server's limit of nesting, error 8632) by SIGN of their difference; a key of an ORDER BY
   that is a constant, or names a column that is one (a measure that cannot be computed is `CAST(NULL AS FLOAT)`, and
   a `sort` by it with `limit` and totals ordered by it, error 408), left out: it orders nothing (`_no_constant_order`).
8. **Text compares by the database's collation**, as SQL Server's own queries and Looker's default on dialects without
   `case_sensitive` do: on the default collation (case-insensitive), 'DE' and 'de' are one key. The tests use a binary
   UTF-8 collation for text columns, so that their answers are DuckDB's.

## Numbers

`bench/choices.py mssql hash_ctes=false`: the shop of the differential test, best of 5 on a loaded machine, with the
CPU time and logical reads of the statement's last run (`sys.dm_exec_query_stats`), without the hash joins -> with them
(the keys on the left, the days generated and one thread in both):

| request | wall | CPU | logical reads |
|---|---|---|---|
| a trim in a life window by cohort month | 10.6 s -> 0.065 s | 10 928 -> 69 ms | 2 767 048 -> 7 098 |
| three windows, a trim, subtotals, a week of period | refused (8623: no plan) -> 0.285 s | -> 265 ms | -> 7 963 |
| the same without period | 0.121 -> 0.623 s | 117 -> 618 ms | 636 -> 35 976 |
| windows and a trimmed window by day and country | 0.687 -> 1.112 s | 693 -> 1 165 ms | 125 264 -> 129 067 |
| windows by month with totals; three conditions by amount; revenue with @total | the same | the same | the same |

The hints win where a CTE is read by a large side (seconds to milliseconds, and a plan where there was none) and lose
up to 5x where a nested loop over a few rows was enough; the first is what times a statement out, so the hints stay.

A sample's cut (`docs/design/sampling.md`) is a semi-join of each fact to the sampled keys, `e IN (SELECT __k FROM
keys)`, the keys a CTE that hashes every entity's key (HASHBYTES). SQL Server has no hint for a semi-join and ran it as
a nested loop, the CTE inlined on its inner side: the md5 of each of 300 customers computed again for each of 7 535
rows of the fact, 2.2 M hashes. The dialect writes the cut as a join from the keys, each once, to the fact
(`FROM (SELECT DISTINCT __k FROM keys) __s INNER HASH JOIN fact ON fact.e = __s.__k`, `_sample_joined`): the keys
are hashed once and are the build side, the smaller one. The same rows (a key once, a row without an entity in
none). The differential test's days of DE subscriptions in the last fiscal quarter and days of subscriptions by
country in the last month, by country and channel, half of the customers, with totals and subtotals: 56.0 s (one run)
-> 0.10 s (best of 3); the days of DE subscriptions alone 12.6 s (12 976 ms of CPU, 54 290 logical reads) -> 0.03 s (28 ms,
1 274 reads).

A dimension from a trimmed measure (`kept_orders`, orders@no_whales per customer) is an inner statement by entity,
and its row of each customer says whether the trim leaves the customer out: `CASE WHEN __a.__k IN (SELECT __entity
FROM trim) THEN NULL ...`. A subquery in a CASE is no semi-join SQL Server can hash, and it ran as a nested loop, the
trim (a percentile of every customer's revenue) inlined on its inner side and computed again for each of 400
customers. The dialect joins the trim's entities once (`LEFT HASH JOIN (SELECT DISTINCT __entity AS __v FROM trim)
AS __in0 ON __in0.__v = __a.__k`, the condition `__in0.__v IS NOT NULL`, `_cases_joined`): a WHEN is taken only when
its condition is true, which a match is for both, so the values are the same. A trim per group of the answer's keys
joins its edges to the scores on IS NOT DISTINCT FROM alone, which takes no hash hint safely (above), and ran as a
nested loop that computed the scores again for each group: the edges are windows over the scores (`PERCENTILE_CONT
... OVER (PARTITION BY keys)`, `_edges_as_windows`), no join, the same groups (NULL keys in one, by GROUP BY and
PARTITION BY alike). `bench/choices.py mssql cases_joined=false --only "trimmed measure"` and `edges_as_windows=false`,
best of 3, without -> with:

| request | cases_joined | edges_as_windows |
|---|---|---|
| orders by a dimension from a trimmed measure | 1.137 -> 0.016 s, 1 133 -> 14 ms, 696 230 -> 3 588 reads | the same |
| a trimmed median by it and a channel | 9.198 -> 0.127 s, 9 765 -> 127 ms, 5 579 540 -> 38 368 reads | 3.427 -> 0.136 s, 3 502 -> 127 ms, 682 768 -> 38 368 reads |
| three measures under a condition on two more such dimensions (the differential test's) | past 120 s -> 2.81 s, 2 910 ms, 245 010 reads | 55.7 -> 2.81 s, 53 818 -> 3 023 ms, 3 634 800 -> 244 869 reads |

Requests of the differential test that took over 60 s (one run each, on the test data of the tests): states by
segment and month with totals over 120 s -> 0.6 s (the days generated); a median in a trailing quarter with a trim,
over 120 s -> 14 s (hash joins to the CTEs marked MATERIALIZED only) -> 0.8 s (to every CTE); five windowed measures
by month and country 4.0 s -> 1.9 s. In the test suite the trim in a life window took 43 s of CPU and 5.9 M logical
reads without the hints: past the statement timeout of 30 s.

A fact's last day of data (`watermark:`, the CTE `wm_<fact>` of one row) is read by `(SELECT __wm FROM wm_f)` in the
conditions of a window's join, a life window and the fact's own rows. SQL Server inlines the CTE and computed the
subquery again for each row that read it. The dialect joins each such day once (`FROM wm_f AS __wk0 CROSS JOIN ...`,
the subqueries read `__wk0.__wm`, `_marks_joined`), first in the FROM so that the hints' fixed order reads it once:
the same rows, since the CTE holds one row. `bench/choices.py mssql marks_joined=false --only watermark --runs 3`, a
life window and windows by retail week and cohort week (the differential test's): 35.3 s (31 812 ms of CPU, 2 837 880
logical reads) -> 0.37 s (401 ms, 6 151 reads); the same request on the model without watermarks, 0.29 s.

The hint on IS NOT DISTINCT FROM (11 Dec 2026; before, only plain equalities took it) joins a min_group's small
groups to each part by hash: the share of a trimmed measure with the model's min_group `buyers >= 20`,
58.7 s -> 0.17 s. A trim of the top countries under `@de` (both sides held to DE) failed with error 8622 before the
held sides were left without the hint; 0.02 s now. Over 1 280 requests of the differential and metamorphic tests
(their cases and 150 drawn by each strategy), the 279 statements these changes write otherwise, one run each on SQL
Server: 249.6 s -> 50.2 s, two over 30 s -> none, 9 over 5 s -> none (the longest 3.2 s), none slower, no new error.
Hinting the joins of the answer's keys too (tried first) gave 341.7 s -> 110.5 s over 492 statements, but failed
a feature table with error 8622 (above).

A nested measure by cohort retail month, life bracket and hour of the account with totals and subtotals (12 Dec
2026, the differential test's, `@case`) ran past 120 s, in two nested loops that computed a nested measure's parts
again for each key. The brackets of life that a spine fills were a SELECT per bracket, each with the scalar subquery
of the largest bracket found, recomputed for every row; they are one list of VALUES under one condition
(`values_listed`, `Dialect.values_upto`): by cohort month, life bracket and hour, 33.3 s -> 0.45 s. And the answer's
keys (a UNION of the parts') join each part on IS NOT DISTINCT FROM with the HASH hint where no select above the
join filters on a value (`union_keys_hashed`, `_values_kept`): the request, past 120 s -> 1.9 s, best of 3 (either
change alone: 75.8 s, past 120 s; `bench/choices.py mssql values_listed=false --only bracket`, and
`union_keys_hashed=false`). Over 1 317 requests of the differential and metamorphic tests (their cases and those
drawn by each strategy), the 279 statements these changes (and `_key`, `_twins` below) write otherwise, one run each
on a busy machine: 124.0 s -> 99.7 s in all over the 277 that ran both times, two past 30 s -> 2.4 s and 1.2 s, no
new error, the same rows (one statement differs in the seventh digit of a float sum added in another order). Of the
three that looked slower, best of 3: one is, 0.09 -> 0.25 s (the hints' cost on a small request, above). The same hints decide a nested
measure with totals and subtotals, `limit` and `sort` (the differential test's): its
statement's filters above the keys' joins are on a nested measure's entity (`k1 AS __entity`), on the place of each
row within its total (a window) and on the flags of total rows; read as filters on values, they left the joins to
nested loops, 31.8 s on main (past the test's 30 s on the first run) -> 1.6 s, best of 3.

A dimension and a filter can be one column of a fact's CTE under two names (`acq_campaigns__channel`, and
`acq_channel` of `@acq_paid`): the filter `IN ('paid')` holds the dimension to one value on both sides of a join, and
the hint failed the statement with error 8622 (the differential test's windows).
`_pinned` takes a condition on such a twin for one on the column (`_twins`): 0.39 s, the answer the reference's.

## Left

Fabric's warehouse and Azure SQL (the same T-SQL, untested); SUM of an INT column (an INT in T-SQL, overflows past 2^31);
a whole number added to a date elsewhere in a model's SQL; the answer's keys joined to each part on IS NOT DISTINCT
FROM under a filter on a value (a `having`; no hash hint, above) run as a nested loop that computes the part again for each key; parallel plans on large facts, given up
by MAXDOP 1; the hints' cost on small requests (a choice per join by an estimate of its sides, if it matters).

# Design: Oracle Database

See docs/databases.md, "Databases". The dialect is
`src/maratus/dialect_oracle.py`; the test backend `tests/backends.py` (`Oracle`), on Oracle AI Database 26ai
Free (23.26). Oracle 23ai or later: the statement uses BOOLEAN conditions in its select lists (`is_total`, a flag).

The statement is written for DuckDB and translated by sqlglot (`oracle`), as for the other databases. sqlglot's Oracle
is thin: it leaves `date_trunc`, `date_diff`, `range()`, `IS NOT DISTINCT FROM` and a CTE's `MATERIALIZED` as they are,
casts a DOUBLE to `DOUBLE PRECISION` (a NUMBER) and a text to a CLOB, which cannot be grouped. The dialect's rules
below are the rest. None changes the SQL the other databases get (`tests/sqldump.py`).

## Differences of meaning

| | DuckDB (and PostgreSQL, ClickHouse) | Oracle | what we do |
|---|---|---|---|
| empty string | `''` is a value, apart from NULL | `''` is NULL, in the data and in SQL | nothing to do in a request: the engine already refuses `''` as a filter value on every database. A key that is `''` in the data is NULL in Oracle: it is one row with the empty keys (`tests/test_dialect_sql.py`) |
| DATE | a day | a day and a time of day | a cast to DATE is `TRUNC(x)`; the client reads a DATE column back as a day (`Dialect.fetch`) |
| a date plus months | the same day, or the month's last day where it is shorter (31 Jan + 1 month = 28 Feb, 28 Feb + 1 month = 28 Mar) | `ADD_MONTHS` keeps a last day a last day (28 Feb + 1 month = 31 Mar); `+ INTERVAL '1' MONTH` fails on 31 Jan | `LEAST(ADD_MONTHS(x, n), ADD_MONTHS(TRUNC(x, 'MM'), n) + day of x - 1)`: DuckDB's |
| days and smaller | `+ INTERVAL '400 day'` | an INTERVAL literal holds two digits of days | `+ NUMTODSINTERVAL(n, 'DAY')` |
| a week | ISO, from Monday | `TRUNC(x, 'IW')` is ISO; `'WW'` and `'D'` depend on the year's first day and the territory | `IW`; the ISO day of the week as the days from the ISO week's Monday plus one |
| `round(x, n)` of a double | a half away from zero | a half to even for BINARY_DOUBLE, away from zero for NUMBER | through NUMBER and back, as on PostgreSQL |
| null-safe equality | `IS NOT DISTINCT FROM` | not there, 26ai neither (ORA-00908) | `DECODE(a, b, 1, 0) = 1`: DECODE takes two NULLs for equal (Oracle's documentation, "DECODE") |
| a condition as a number | `CAST(a > b AS INTEGER)` | CAST does not take a condition; `TO_NUMBER` takes a BOOLEAN (23ai) | `CAST(TO_NUMBER(c) AS ...)`: 1, 0, NULL for an unknown, written once (a CASE would copy `c` twice) |
| `GROUP BY 1` | a position | refused unless `group_by_position_enabled` (a session setting) | the expression itself |
| a name without quotes | as written, read case aside | upper case; it may not start with `_` nor be a reserved word | see below |
| the longest name | none (DuckDB) | 128 bytes from 12.2, 30 before | `max_name = 128` |
| `concat(a, b)`, `CAST(a AS VARCHAR)` | NULL as ''; a time whole | `CONCAT` takes two arguments; `\|\|` treats NULL as ''; a date is written in the session's NLS format, which leaves out its hours: two times were one key | `a \|\| b`, a column of it by JSON, whose times are ISO's in every session (`whole_text`) |
| `a \|\| b` | NULL when one is | passes over a NULL | `CASE WHEN a IS NULL OR b IS NULL THEN NULL ELSE a \|\| b END` |
| `x <> ''`, `coalesce(x, '') <> 'done'` | a comparison of texts | with NULL: no row | `x IS NOT NULL`; a text no value has in place of `''` |
| a join on a constant both sides have | the rows | over a CTE of an aggregate without groups that two other parts read, 26ai found no row (the probe's row beside the answer: an empty answer) | `ON 1 = 1` (`_one_row`) |
| `sign(0.0)` | 0 | 1 of a BINARY_DOUBLE | a CASE |
| a number of days | `range(1, n + 1)` | none | `SELECT LEVEL FROM DUAL WHERE LEVEL <= n CONNECT BY LEVEL <= n` (a hierarchical query gives its first row whatever CONNECT BY says: the WHERE takes it away) |
| a CTE computed once | `MATERIALIZED` | a hint (`/*+ MATERIALIZE */`; `INLINE` the other way) | the hint, where DuckDB's statement says MATERIALIZED (see Speed) |
| `GROUPING SETS ((k), ())` over no rows | the totals row (SQL's rule) | no row at all (`GROUP BY ()` alone gives one) | a statement per level of total rows (`one_scan = False`, as on SQL Server), as for a distinct count |
| `greatest(a, b)`, `least` | empty values left out, empty when all are (PostgreSQL too) | NULL when one value is | each value that may be empty as `COALESCE(it, a literal among them)`, or `COALESCE(it, the others)` |
| `NULLIF(a, b)` | | refused (ORA-00932) when `a` is a typed NULL Oracle folded from a part with no rows | `CASE WHEN a = b THEN NULL ELSE a END` |
| an OR in an outer join's condition | allowed | allowed, but refused (ORA-25556) once the optimizer merges the joined view into its own `(+)` form | `CASE WHEN a OR b THEN 1 ELSE 0 END = 1`: the same rows |
| approximate distinct count | `approx_count_distinct` | `APPROX_COUNT_DISTINCT` (HyperLogLog) | the same |
| time travel | DuckLake snapshots | flashback queries read undo, not a catalog's snapshots | refused, as on PostgreSQL |
| a product over a window | `product(x) OVER (...)` | no product aggregate | `exp(sum(ln(x)) OVER (...))`, as on PostgreSQL, SQL Server and Trino (`survival`, `projected`; their signs and zeros are counted apart) |
| a feature table's stack | each date's answer a subquery, the stack in DuckDB's SQL | the stack's own SQL (a text cast to a date, `AS` before a subquery's alias) is not Oracle's (ORA-00907) | the answers stacked in DuckDB's SQL and translated as one statement (`stacks_finished = False`, as on SQL Server) |

## Names

DuckDB reads every name case aside, quoted or not; Oracle reads a quoted name as written and an unquoted one in upper
case. The statement's names are written the way Oracle would read them if they were unquoted: a plain name
(`[A-Za-z][A-Za-z0-9_$#]*`) without quotes, also where the engine quoted it (`"c0"` -> `c0`), so that `orders` finds
ORDERS and a column made without quotes; a reserved word quoted in upper case (`level` -> `"LEVEL"`); any other name
quoted as it is (`__n`, `arpu@D7`). A view or a table `materialize` makes takes the same rule (`by_month` -> BY_MONTH);
its comment is set as a table's (`COMMENT ON TABLE`, which takes a view; a comment holds 4 000 bytes, the rest is cut).
The answer's columns come from the compiled request, not from the cursor, so they keep the model's names.

What others do: dbt-oracle leaves quoting to a project setting (`quoting:`, off by default: unquoted, upper case);
SQLAlchemy's Oracle dialect treats a lower-case name as case-insensitive and quotes only a name that needs it; Cube's
community Oracle driver quotes its aliases. Ours is SQLAlchemy's: a model written in lower case reads tables made the
usual Oracle way (upper case). A table made with quoted lower-case names is reached through `tables:` with its name
quoted in DuckDB's SQL, but its columns are not: the case of such a column is a question below.

## Speed

`numbers_to` (days of a state, moments) joined the 100 000 numbers of the statement's `__n` to every row (`ON n.n <=
k`). A request the differential test drew (days of subscriptions by agency and month, `@total(month)@to_date(week)`,
with totals, on its dirty tables) ran past the client's 120 s on the test data, with Oracle's CPU busy all the time;
the same statement with each row's numbers generated in a LATERAL subquery (`CONNECT BY LEVEL`), as PostgreSQL's
`generate_series`, runs in 0.37 s, best of 3 (`bench/choices.py oracle lateral_numbers=false --only "days of
subscriptions"`; the plan the same size, 229 and 233 lines of EXPLAIN). A plainer request (days of subscriptions by
month) takes 0.09 s either way: the join hurts where Oracle puts it under a nested loop of other rows.

The days of the pieces of the calendar (`Builder.segments`: `FROM __n n CROSS JOIN (piece) b WHERE n.n <= e`) had
the same trouble: Oracle merged the pieces' view into the statement that reads them and crossed the 100 000 numbers
with every row of the state before the cut on `n`. They are generated for each piece in a LATERAL subquery up to its
last day (`_days_lateral`, as SQL Server's CROSS APPLY). `bench/choices.py oracle days_lateral=false
--only earned`, best of 3: earned and a median by orders in a period, 31.8 s -> 0.033 s; earned days to date of a
fiscal year and a median by quarter with subtotals, 87.4 s -> 0.246 s (the differential and metamorphic tests' requests
that ran past 30 s).

A table without statistics is planned blind. The test backend gathers them after loading a table
(`DBMS_STATS.GATHER_TABLE_STATS`, as it runs ANALYZE on PostgreSQL): without them every measure of the shop by
stage_day with totals ran 105 s, the exchange rate of each order looked up again for each of the 5 000 orders (a join
predicate pushed into the lookup's window functions); with them 0.2 s. A real schema has them (Oracle's nightly job).

With statistics, other statements took other plans, each found by the suite and fixed by a rule of the dialect, on the
test data: days of subscriptions on pro by month failed (ORA-25556, an OR in an outer join's condition: the CASE above)
and then ran 13.4 s, its CTEs inlined into each reader, 0.22 s with Oracle's MATERIALIZE hint where DuckDB's statement
has MATERIALIZED (`materialize_held` as on DuckDB); customers by their MRR and their days of subscriptions ran 37 s,
the 100 000 numbers of `__n` (ten rows crossed five times) made for each of 267 subscriptions before the filter on their
days, 0.38 s with `__n` as the rows of a hierarchical query (`CONNECT BY LEVEL`). Every invariant of the shop but those
of the retail calendar (below) now runs under 3 s, most under 1 s.

Oracle's hard parse grows faster than the statement: a select list of nested date functions takes 0.4 s to parse at
23 000 characters, 2.6 s at 47 000, 11 s at 94 000, 42 s at 188 000 (the same expression written 1, 2, 4, 8 times);
a chain of 1 000 nested TRUNC takes 6.6 s on its own, while 1 000 nested `+` take 0.03 s. The second run of the
same statement is read from the library cache. A retail calendar writes each period's start as nested date arithmetic,
and a state measure by retail month writes it nested in itself (the end of a period is the start of the next one): the
days of subscriptions by retail month, 105 000 characters, took 13.3 s to parse and 0.5 s to run. The dialect writes it
shorter (`_shorter`): a cast to DATE of what is already a day (a TRUNC of a TRUNC) is left out, and a month's shift
under a TRUNC to a month, a quarter or a year is ADD_MONTHS alone (the LEAST that keeps DuckDB's day of the month
cannot change the month). The same request is now 34 000 characters, parsed in 5.0 s (first run; 0.5 s after), and
63 000 characters, 7.5 s, since `greatest` leaves empty values out as DuckDB's does (a value written twice; 203 000
characters without the shorter writing). The
invariants of the shop model ask every measure by retail month in one statement: 258 000 characters before, 97 000
after, and still about 30 s to parse.

A retail period by a step of life is worse: the cohort's anchor is a CASE (empty before the anchor), the period's start
copies it a dozen times, its end copies the start, and each measure writes it again. The differential test drew the
median of aov, the average aov and a nested measure by channel, life month and cohort retail month: 200 000
characters, and Oracle's hard parse ran past 70 s, its PGA growing to 1.6 GB, until the instance's
PGA_AGGREGATE_LIMIT stopped it (ORA-04036; the test's client had cut it at 30 s, but the server parses on: a session
killed then is marked, not stopped). The dialect computes a long SELECT's repeated expressions once (`_factored` in
`dialect_factored.py`; Trino uses it too): in a SELECT of one source with no join and no GROUP BY, of 1 000 nodes or more, each row expression of 8 nodes
or more written twice or more (once the larger ones are columns) becomes a column of an inline view around the
source, the smaller ones first, read by the larger ones and by the SELECT. Equal expressions are found in one pass, by
numbering each node by its kind, its values (case kept) and its children's numbers. Oracle merges the views back
(simple view merging) without copying the expressions again, so the plan is the one it had. First runs (hard
parse), on the test data:

| statement | characters | first run |
|---|---|---|
| the differential test's request above | 200 116 -> 15 164 | ORA-04036 after 80 s -> 0.77 s |
| orders by life month and cohort retail month | 64 508 -> 2 914 | 3.77 -> 0.20 s |
| a nested measure (spent_day) with two filters on dimensions from measures, the same keys | 68 693 -> 7 021 | 4.18 -> 0.54 s |
| the invariants by a retail period (30 checks, 70 statements) | | 161.5 -> 77.0 s in all; the slowest 35.6 -> 8.3 s |

So the invariants test checks the retail calendar on Oracle too. Tried and left: a LATERAL view per expression
(`CROSS JOIN LATERAL (SELECT e AS v FROM DUAL)`) is shorter, but each is a table the optimizer orders (29 FAST DUAL
nested loops in the plan): the nested measure above took 10.4 s, more than without it; the inline views with
NO_MERGE kept apart parse slower still. Compiling costs 0.0 to 0.2 s more (3.0 -> 3.2 s for the 200 000 characters).
A calendar's periods computed once in the engine (a lookup of days to periods) would shorten every database's
statement; not built.

The joins on keys that may be empty (`DECODE(...) = 1`) are not hash joins: Oracle nest-loops over them. On the test
data it does not matter; on a large breakdown it will, as it did on PostgreSQL (`docs/design/other-databases.md`).
Left open with the bench it needs.

Two requests of the differential test ran past 30 s (11 Dec 2026), both in execution, not in the parse; both are
`@case`s now (12 Dec 2026), on the test data, alone, best of 3:

- A nested measure with totals and subtotals (`median_aov@capped@aov_band@share(paid)` by two dimensions from
  measures): Oracle's GROUPING SETS give no grand-total row over no rows (`one_scan = False`), so each level of
  totals is a statement of its own, stacked; each repeated the inner statement's CTEs, 21 copies of the same part, a
  plan of 7 800 lines, 37.7 s on the first run and 13.9 s on the next ones. Every CTE of the statement is now in one
  WITH at its top, and equal ones are written once (`dialect_names.shared_ctes`: two CTEs are equal when their SQL is,
  once the CTEs they read are named the same way; it is done only when two are, and not when a CTE reads a column
  of a query around it). 125 CTEs -> 65, 49 700 -> 34 700 characters, 13.9 s -> 0.04 s (`bench/choices.py oracle
  shared_ctes=false --only "nested measure with totals"`).
- Windows of a fiscal quarter by day with totals and subtotals (`orders_each@last(1, fiscal_quarter)`,
  `campaigns_per_customer@...`), 92 416 rows in the answer. The 11 Dec analysis blamed a range join with the keys
  of every level. Timing each CTE alone showed otherwise: every CTE of the full level ran in under 0.5 s except the
  distinct count of campaigns per customer in each window, past 60 s. Its rows (each order's customer and campaign)
  are crossed with the calendar keys of the answer's rows, `(SELECT DISTINCT g.k1 FROM g) w`. Oracle merged that
  view into the join and computed the answer's rows, g, again for each order. With the hint NO_MERGE on the keys'
  view (`_keys_apart`), the CTE takes 0.8 s and the whole statement 1.5 s (past 200 s before; `bench/choices.py
  oracle keys_apart=false --only "fiscal quarter"`). Writing the CTEs once does not help this one (past 200 s), and
  the keys' view alone is enough.

A CTE keeps its name when it is hoisted, unless an earlier one has it: a rule that looks for a CTE by its name (the
numbers `__n`, written as a hierarchical query) still finds it. Over 1 317 requests of the differential and
metamorphic tests (their cases and those drawn by each strategy), the 258 statements the two changes write
otherwise, one run each: 63.9 s -> 26.4 s in all over the 256 that ran both times, two past 30 s -> 0.3 s and 2.4 s,
three over 5 s -> none, none slower (two that looked so on one run, 0.14 -> 0.43 s and 0.49 -> 1.06 s, are 0.06 s
either way best of 3), no new error, the same rows.

## Wrong answers

Oracle computes a CTE that is read more than once into a temporary table (TEMP TABLE TRANSFORMATION, `LOAD AS SELECT
(CURSOR DURATION MEMORY)`), and pushes its readers' filters into the query that fills it. Some hard parses (Oracle AI
Database 26ai Free 23.26.4) pushed one reader's filter as if every reader had it, and the statement
answered from part of the rows, with the same plan hash value as a right parse: the totals by month with intervals
took the filter of the rows without a customer (`DECODE(TO_CHAR(customer_id), NULL, 1, 0) = 1`, or `NULL IS NOT
NULL` where another reader implied the opposite) into the fill of `f_orders`, and every month's revenue was 0; a
share's whole took its part's filter (`channel IN ('paid')`), and the share was 1.0 in every country. The parse that
goes wrong comes at random, more often right after the tables are loaded, and stays with its cursor; nothing in the
data, the statistics or the sessions differs. No bug number for it was found in public sources.

A query block that reads ROWNUM takes no filter from outside it: every CTE read more than once (not hinted INLINE)
gets `ROWNUM >= 1` in its WHERE (`_unpushed`; a UNION in a view that does), so the temporary table holds the CTE's rows
as written and each reader filters them, and the CTE is still computed once. Measured with the tables loaded again
before each of 10 rounds and 10 fresh hard parses (a comment of their own) of each statement per round, against the
rows computed with `_with_subquery = INLINE`: the totals with intervals, 38 wrong in 100 without the rule, 0 in 100
with it; a share, a sample, and main's share and totals, 0 in 100 with it; the time of each the same within a few
milliseconds (totals 64 -> 70 ms, the share 32 -> 31 ms). With `_with_subquery = INLINE` in the session the tests
went right 10 runs in 10 (4 in 10 failed without), and `_in_memory_cdt = OFF` changed nothing (6 in 10 failed).
Main's statements share the shape (135 of the 380 Oracle statements of the controls read a CTE twice or more with
different filters, every reader filtered) though none of them was seen to go wrong; the rule covers them all.
`tests/test_noise.py::test_oracle_gives_the_same_rows_on_every_hard_parse` parses five statements of the noise (a share,
with its interval and without, the totals, a sample, the bootstrap) afresh 30 times each: without the rule it failed in 5
of 6 runs of the Oracle tests (10 to 50 of its 150 parses wrong), with it in none of 6; the whole Oracle suite passes.
ROWNUM makes the CTE's rows serial in a parallel plan: to measure on a big Oracle dataset.

## Open questions

- Quoted lower-case columns in an Oracle schema (made by a tool that quotes every name): read them as written
  (quote every name of the model, as Cube does) or as Oracle's usual upper case (now)? A model key could choose.

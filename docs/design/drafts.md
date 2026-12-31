# Design: a draft of the business rules from a query history

Built in two stages, the second for more of SQL (views, HAVING, ORDER BY and LIMIT, window functions; life windows and cohorts;
roles; a log read from the database). The code is in
`src/maratus/drafts/`, the tests in `tests/test_drafts.py`, the shop's query log in
`examples/shop/queries.jsonl`, the REES46 one in `bench/store/queries.sql`.

In Atlan's test an agent with bare tables answered 32 % of
the questions right, and 83 % with the SQL past analysts had written; about half of the rest needed a definition nobody
had written down. The definitions are in the query history already, one copy per analyst, and they do not always agree.
The engine reads that history and writes a **draft** model: the measures, conditions, dimensions and joins the queries
repeat, each with the queries it came from and how sure the reading is; each query it could read turned into a control
(the query itself is the reference), and where two analysts' versions of one measure disagree, both versions and the
difference between them, computed on the data. A draft for a person to accept, never a model taken silently.

## How others do it

| tool | drafts from | what it drafts | what it does not do |
|---|---|---|---|
| Looker "Create View From Table", Cube "Generate data model", dbt-codegen | the tables' columns | a dimension per column, a `count` measure, joins from foreign keys (Cube) | no measure beyond `count`; nothing of what people actually ask |
| dbt Copilot / dbt Wizard, Snowflake Semantic View Autopilot (from tables and descriptions) | columns, descriptions, an LLM | semantic models, metrics and descriptions | a guess of the meaning, not a reading of a definition in use |
| Snowflake Semantic View Autopilot (example SQL, query history), Cortex Analyst "suggestions" | example queries and the role's query history | relationships, verified queries, up to 10 filters and 10 metrics by frequency and novelty, each to accept, edit or dismiss | no check against the data, no conflict between two definitions of one metric, no record of which query said what |
| Atlan, select.dev, Datafold | query logs | lineage, popularity of tables and columns, cost | no model |

What we take: Snowflake's rule that a suggestion waits for a person (here: a draft file and a report, never a model
loaded for an agent); Cube's and Looker's naming from the tables; the verified query of Cortex Analyst as our control
(`controls:`), which `reconcile` runs. What we add: a draft read from what people actually asked, the definitions that
disagree side by side with the difference between them, every entry naming the queries it came from and its certainty, and
every control run on the data before the draft is handed over.

## Input

1. **The log**, one SQL statement per entry, in any of these files:
   - JSON lines (`.jsonl`, `.ndjson`) or a JSON array (`.json`), one object per query;
   - CSV with a header (`.csv`), as warehouses export their history;
   - plain SQL (`.sql`): statements separated by `;`, a comment `-- author: NAME` (or `-- user:`) before a statement
     names its author.

   The fields are read by the names the common logs use, case ignored:

   | field | names read | Snowflake `QUERY_HISTORY` | BigQuery `INFORMATION_SCHEMA.JOBS` | PostgreSQL `pg_stat_statements` | ClickHouse `system.query_log` |
   |---|---|---|---|---|---|
   | text | `query_text`, `query`, `sql`, `statement`, `text` | `QUERY_TEXT` | `query` | `query` | `query` |
   | author | `user_name`, `user_email`, `user`, `usename`, `rolname`, `author`, `userid` | `USER_NAME` | `user_email` | `userid` (an oid; join `pg_roles` for `rolname`) | `user` |
   | time | `start_time`, `creation_time`, `event_time`, `query_start`, `time`, `timestamp` | `START_TIME` | `creation_time` | — | `event_time` |
   | id | `query_id`, `job_id`, `queryid`, `id` | `QUERY_ID` | `job_id` | `queryid` | `query_id` |
   | weight | `calls`, `count`, `executions` | — | — | `calls` | — |
   | failed | `execution_status` other than `SUCCESS`, `state` other than `DONE` with an `error_result`, `error_code`/`exception_code` not 0, `type` an `Exception…` | yes | yes | — | yes |

   A failed query, a statement that is not a SELECT, a text sqlglot cannot read, and a text seen before (the same
   statement after normalising spaces) are skipped, each counted in the report.
2. **The tables**: a DuckDB connection or file holding the tables the queries read. Column types say which columns are
   dates; counts check every key a join relies on (unique on the side it points to) and how many rows a join loses.
3. **The dialect** of the log (`duckdb` when not given): sqlglot reads it, and a control's query is written back from
   sqlglot's tree in DuckDB's SQL (translated when the log is in another dialect, with a note): a log's text, untrusted,
   is never run as it stands (since 15 Dec 2026; before, a DuckDB log's text was run as written once it was read).

## What a query must look like to be read

One SELECT over tables by name (an alias allowed), joined by equality of columns (`JOIN ... ON a.x = b.y [AND ...]`,
inner or left), with `WHERE`, `GROUP BY` (expressions, aliases or positions), and select items that are either a
grouping expression, arithmetic over aggregates, or arithmetic over window functions of aggregates. A CTE or a
subquery of `FROM` and `JOIN` that only picks rows and columns is written into the query (below, "Views"); `HAVING`,
`ORDER BY` and `LIMIT` are the request's `having`, `sort` and `limit`; window functions are the request's calculations
over the answer's rows where the request has one that computes the same.

Not read, each counted with the reason: a CTE or subquery that aggregates but as a nested measure or the first day of
an entity (below), a subquery in a condition but a semi-join (below), `UNION`, `DISTINCT` on the select list, a window
function the request has nothing for (a frame other than n periods up to the row, `row_number`, `dense_rank`, a rank
of the smallest first), `HAVING` next to a
window function, `LIMIT` without `ORDER BY` on a selected column, `OFFSET`, `QUALIFY`, `GROUPING SETS`/`ROLLUP`/`CUBE`, a
join on anything but equal columns, a join whose key repeats on both sides (it fans rows out), parameters (`$1`, `?`:
pg_stat_statements normalises its literals into them), a column whose table cannot be told, and anything a model file
read untrusted may not hold (the list of `osi/sql.py`: no table function, file, network or setting function). A query
from a log is untrusted text: nothing outside that list is drafted or run.

The reader (`drafts/parse.py`, `read_query`; what it returns is in `drafts/query.py`) reads views, `HAVING`, `ORDER BY` with `LIMIT` and window functions only
when asked (`extended=True`, as the draft does): another reader of a query that does not carry those parts (the
difference's number from outside, docs/design/difference.md) keeps the default and gets such a query refused, never read
without them.

## What becomes what

1. **The fact of a query** is the table every join leads away from: an equality `a.x = b.y` points from `a` to `b` when
   `b.y` is unique in the data (`a` has many rows per `b`). Every other table must be reached that way; else the query
   is not read (two tables with many rows each).
2. **Joins.** Each such equality becomes a join of the model (`facts.F.joins: {T: x}` from a fact's table, its own;
   `tables.S.joins` from a table reached through another), and `tables.T.key: y`; a join of a fact to the entity's
   table by the entity's key is the entity itself. Checked in the data: `y` unique in `T` (else refused) and the
   fact's rows whose `x` finds no row of `T` (orphans): an inner join of the query leaves them out where the model keeps
   them in the empty group, so the join is marked less sure and the report gives their number.
3. **The date of a fact**: the column the queries cut by a period (`d >= '2026-02-01' AND d < '2026-03-01'`, `BETWEEN`,
   `CAST(d AS DATE) = ...`) or group by a calendar grain (`date_trunc('month', d)`, `CAST(d AS DATE)`, a DATE column);
   the most used one (of two used as often, one without empty values: a row without its date is in no period).
   Without any, the table's only DATE or TIMESTAMP column without empty values, marked low; with none or several, the
   table is no fact and its queries are not read.
4. **Dimensions**: every grouping expression but a calendar grain of the fact's date. A column is a dimension on its
   table named after it (`country`), or after the select item's alias when every query that groups by it gives the same
   one; an expression over one table's columns is a dimension with that `expr`. A column a condition reads becomes a
   dimension too (modifiers and filters name dimensions). A calendar grain of the fact's date is the key `day`, `week`,
   `month`, `quarter` or `year`; of another date column, a dimension with its expression (`date_trunc('month',
   first_order_date)` is a cohort month the draft does not guess).
5. **Measures**: each aggregate is a base measure of the query's fact: `sum`, `count(*)`, `count(x)`, `count(DISTINCT
   x)`, `avg`, `min`, `max`, `median`, `quantile_cont`/`percentile_cont`, `stddev`/`stddev_samp`; its `FILTER (WHERE
   ...)` is the measure's `where`. Its argument reads the fact's columns; a column of a joined table that the join makes
   equal to a fact's column is read as that column (`count(DISTINCT c.customer_id)` over orders joined to customers by
   customer_id is `count_distinct customer_id` of orders); any other column of another table is refused. A select item
   of arithmetic over aggregates (`sum(amount) / count(DISTINCT customer_id)`) is a derived measure over them. A base
   measure is named by the alias the queries give it alone, else from its parts (`sum_amount`, `count_orders`,
   `count_distinct_customer_id`).
6. **Conditions** of `WHERE` (split at its top `AND`), other than the period, are of two kinds:
   - a **slice** of the question: an equality (`=`, `IN`) that picks members of a column grouped by somewhere in the
     log (a dimension people break down by) or compared by equality with other values in other queries (`country =
     'DE'`, `country = 'FR'`); or a condition not written in every query of its author that names the same measure (the
     author slices, the definition stays). An exclusion (`<>`, `NOT IN`, `IS NULL`) on a column people group by can
     still be a rule (carol breaks orders down by status, alice leaves refunded ones out of revenue);
   - a **rule** otherwise: an exclusion or a restriction written the same way in every query of an author that names a
     measure (`status <> 'refunded'`, `is_test = false`). A rule is part of that author's definition of the measure.
   A condition becomes a named modifier (`where` over `{dimension}` placeholders, the query's SQL as it is: its NULLs
   behave as they did) when it is a rule, when two queries or more write it (a repeated filter, `channel_paid`), or
   when a control needs it. In a control, a slice that is one column against literals is a filter of the request
   (`<>` and `NOT IN` keep `"empty": false`, so that NULLs stay out as in SQL; a second condition on the same column
   goes through its modifier), any other condition its modifier on each measure; a rule of every measure of the query
   is in their definitions already.
7. **A measure's definition** for an author: its formula over base measures, and the rules of that author's queries
   that name it (queries without an author are one author). A name with one definition is one measure: the base measure
   itself (`revenue`), or a derived one over its base with the rules as modifiers (`revenue: {expr:
   "sum_amount@status_not_refunded"}`).
8. **The entity**: the table the queries' life windows count from ("Life windows and cohorts" below); without any, the
   column counted distinct most often across the log, when it is the unique key of a table the queries join or read,
   and that table has a date column the queries read (its anchor). Otherwise none, with the reason: a life window, a
   cohort or a trim is not guessed.

## Views: WITH and subqueries in FROM

A CTE (`WITH paid AS (SELECT ... FROM orders WHERE status <> 'refunded')`) and a subquery of `FROM` or `JOIN` are read
as **inline views**, as PostgreSQL's planner and sqlglot's `merge_subqueries` pull a simple subquery up into the query
that reads it: a view that only picks rows and columns of tables (no aggregate, no `GROUP BY`, `DISTINCT`, window,
`HAVING`, `LIMIT`) is written into the query: its tables join the query (each under a new alias), its `WHERE` is part of
the query's `WHERE`, and each of its columns the query reads is the expression it stands for (`*` is every column of its
tables; `WITH m(a, b) AS ...` names them). A view reads the views before it. The query is then read as any other: the
view's `WHERE` is a rule or a slice like any condition, so alice's revenue through `paid` is her revenue
(`revenue_alice`), and carol's orders of a subquery of February have that period. A view joined by `LEFT JOIN` with a
`WHERE` of its own is not read (its rows without a match would differ), nor one joined with `USING`, nor one joined
that joins tables itself; a view that aggregates is a measure of measures (`avg` of each customer's `sum`), read as a
nested measure when the query reads it alone ("A view that aggregates" below) or as the first day of an entity, the
entity's anchor ("Life windows" below), and named otherwise. The control's query is the log's query as read (written back by sqlglot), with its `WITH`: the
reference is what the analyst ran.

## HAVING, ORDER BY and LIMIT

- **`HAVING`** (split at its top `AND`) is the request's `having`: each condition is one measure against numbers
  (`count(*) >= 20` is `{"between": [20, null]}`; `=`, `IN`, `<>`, `NOT IN`, `<`, `>`, `<=`, `>=`, `BETWEEN`, `IS [NOT]
  NULL`), the measure a select item's aggregate or alias, or an aggregate the query does not select (a measure of
  `having` need not be in `measures`); that one is the measure its author gives the same aggregate elsewhere (alice's
  `HAVING count(*) >= 1000` is `orders_alice`), else one named from its parts. Two conditions on one measure are read
  when they bound it from both sides; `OR` is not read (the request's `having` holds all its conditions).
- **`ORDER BY`**: its items, selected columns (by position, alias or expression), are the request's `sort` with their
  directions, up to one the query does not select. Rows are compared by their keys, so without `LIMIT` it changes no number.
- **`LIMIT n`** (`FETCH FIRST n ROWS ONLY`, `TOP n`) is the request's `limit`, read only after an `ORDER BY` of a
  selected column (otherwise which rows are kept is the database's choice) and up to the request's 100 000 rows; where
  `ORDER BY` goes on with a column the query does not select, a note says rows tied on the ones before it may be cut otherwise. `OFFSET`, `WITH TIES` and `PERCENT` are not read.

## Window functions

A window function over the groups of a query is a calculation over the rows of its answer, as Looker's measures of
type `running_total` and `percent_of_total`, its table calculations, and Power BI's visual calculations (`RUNNINGSUM`,
`PREVIOUS`, `RANK`), which see only the visual's rows. The request has these over its rows (`formulas`:
`running`, `previous`, `next`, `first`, `rank`) and measures not broken down (`@total`, `@by`); a window is read when one
of them computes the same on the same rows, and becomes a formula of the control's request (named by the select
item's alias), not a measure of the model: it is a calculation of the answer.

| window function in the query | the request's | when |
|---|---|---|
| `sum(x) OVER (ORDER BY d)` (frame to the current row) | `running(x)` | `d` the date the request's calculations go along (the finest calendar, else cohort key of `by`; `PARTITION BY` a longer period too: `running(x, year)`), `PARTITION BY` every other grouping column |
| `lag(x, n) OVER (ORDER BY d)`, `lead(x, n)` | `previous(x, n)`, `next(x, n)` | the same; no default value (the request's is empty where no row is) |
| `first_value(x) OVER (ORDER BY d)` | `first(x)` | the same |
| `rank() OVER (ORDER BY x DESC)` | `rank(x)`; `rank(x, k, ...)`; `rank(x, all)` | `PARTITION BY` the date key, or nothing when there is none or no other key; `PARTITION BY k, ...`; nothing, with a date and another key |
| `sum(x) OVER ()`, `sum(x) OVER (PARTITION BY k)` | `x@total`, `x@by(k)` | x a sum or a count (`min` and `max` over `min` and `max`): the measure over the groups is that measure not broken down |

`x` is any aggregate expression of the query (a select item, or a measure the query does not select, named as `HAVING`'s
is); arithmetic around windows is the formula's (`sum(amount) / sum(sum(amount)) OVER ()` is `revenue_bob /
revenue_bob@total`), a cast to a floating type dropped (the request computes in floating point).

Not read, with the reason (a moving frame is read in the shapes of "A moving frame" below): a number in a window's
`ORDER BY` or `PARTITION BY` (a constant in SQL, not a select position), `row_number`, `dense_rank`,
`ntile`, `percent_rank`, `last_value`, `nth_value`, a rank of the smallest first, `lag` with a default, a running
total ordered by something other than the date or restarting on fewer columns than the others, `count(DISTINCT x)` summed over groups (it is
not the distinct count of all of them), and a window next to `HAVING` (SQL computes the window over the groups `HAVING`
keeps, the request over every group).

## A view that aggregates: nested measures

A query over a view that aggregates (`WITH per_customer AS (SELECT customer_id, sum(amount) AS spent
FROM orders GROUP BY 1) SELECT avg(spent) FROM per_customer`) asks for a measure of measures: the view's measure per
its keys, then the query's aggregate over those values. That is the model's nested measure (`{agg: avg, of:
sum_amount, per: entity}`), as Cube's multi-stage measures (`add_group_by`), Tableau's `{INCLUDE ...}` and DAX's
`AVERAGEX(VALUES(Customer[Id]), [Revenue])` compute it (docs/design/nested.md). The draft reads it when:

- the query reads the view alone (a CTE or a subquery of FROM, no join), and the view is read as a query of its own
  (its tables, joins, conditions and period, its views written in as above);
- each selected column of the query is a key of the view, and each aggregate is over one of the view's measures (`sum`,
  `count`, `min`, `max`, `avg`, `median`, `quantile_cont`, `stddev`; `count(*)` counts the view's groups: the nested
  `count` of the view's `count(*)`, which no group lacks); arithmetic over them is a derived measure as anywhere;
- the keys of the view the query does not keep are the nested measure's `per`: the entity's key is `entity`, a calendar
  grain of the fact's date `day` ... `year`, any other key a dimension; the keys it keeps are the request's `by` (the
  inner statement is broken down by them too, decision 1 of nested.md);
- the query's `WHERE` on the view's keys is a condition on the rows (written as the key's expression), the view's own
  `WHERE` its conditions (rules or slices as any); `ORDER BY` and `LIMIT` are the request's.

A view's measure over a formula (`sum(amount) / count(*)` per customer) is a derived measure of the draft, named after
the view's column, that the nested measure aggregates. Not read, each with the reason: a condition on the view's
measures (a `HAVING` of the view: `WHERE spent > 100`), an aggregate over an expression of the view's columns, a
`FILTER` over them, `count(DISTINCT ...)` over them, a key of the view from a table it joins by `LEFT JOIN`, and a key
with empty values in the data: SQL groups the empty value, a nested measure's empty key is in no group (nested.md:
"a row without a value of one of them in no group"). A view that keeps every key the query keeps has nothing to
aggregate over. The first day of an entity (`min(date)` per key) stays the entity's anchor column (below), and a query
grouped by something computed from the view's aggregate (the month of the first order) is read that way or named.

## A subquery in a condition: semi-joins

`x IN (SELECT y FROM t WHERE c)` and `EXISTS (SELECT 1 FROM t WHERE t.y = x AND c)` keep the rows
whose x has a row of `t` where `c` holds: a semi-join, which PostgreSQL's and DuckDB's planners turn into a join that
stops at the first match. The model says the same with a join and a filter on `t`'s dimensions: `t` joined by `x` (the
query's column; a table of the model keyed by `y`, or a **bridge** by `y` when `y` repeats in `t`, as
`customer_segments` has several rows per customer), and each condition of `c` a condition of the request on `t`'s
columns. Through a bridge a row passes when one of its rows of `t` passes, every condition read on the same row of `t`
(SEMANTICS section 1): `EXISTS` exactly. Without `c`, or with a condition an empty value passes, the request also asks
for a row of `t` (`{t_y: {empty: false}}`).

`NOT IN` and `NOT EXISTS` keep the rows none of whose rows of `t` passes `c`: the filter `{not: [values], every: true}`
(Mixpanel's "none of", SEMANTICS section 2; `every` makes "none of the rows", where `not` alone is "one row that is
not") on the column of `c`, read only when `c` is one column equal to values (or IN values), or nothing (`{empty:
true}`: no row of `t`); any other `c` is named, its negation through a bridge no filter of the model. Two traps of SQL
are kept: `x NOT IN (...)` is never true for an empty x, so the filter also asks for x (`{x: {empty: false}}`), and a
list with an empty `y` makes `NOT IN` keep no row at all, which the draft counts in the data and refuses with the
reason (`NOT EXISTS` has neither trap).

A semi-join is one condition of `WHERE` joined to the others by `AND`, its subquery one table by name, no join,
aggregate, `GROUP BY`, `LIMIT` or subquery of its own; `EXISTS` is linked to the query by one equality of columns, its
other conditions over its own table. Anything else (a subquery in `SELECT`, in an aggregate's `FILTER`, under `OR`,
correlated by an inequality: a row against other rows) is named. A condition read from a semi-join becomes a modifier
with `filters:` (not `where`), named after it (`segment_not_b2b`, `no_customer_segments`), when it is a rule or
repeated, else the control's filters, as any condition.

## The fact's table joined to itself

A join of the fact's table to itself by its own key (`orders o JOIN orders p ON p.order_id =
o.parent_id`, a row and the row it points to) is a role of the table (below): `parent_orders: {table: orders, key:
order_id}`, joined by `parent_id`, the rows counted keeping the table's name. A self-join by another column, or by an
inequality (`p.customer_id = o.customer_id AND p.order_date < o.order_date`: each order against the customer's earlier
ones) relates a row to other rows, which a model does not: it relates a row to its entity's dates (a life window: an
order after the customer's first is `@DAY1+`) and to another row only through a key. It is named with that reason, as
is `EXISTS` correlated by an inequality.

## A moving frame

A window function over the groups with a frame of n periods up to the current row is the model's
window over dates (`@last(n, unit)`), which counts the periods up to each row of the answer:

| the query | the request's formula |
|---|---|
| `sum(count(*)) OVER (ORDER BY d RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW)` | `orders@last(7, day)` |
| `avg(sum(amount)) OVER (ORDER BY d RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW)` | `avg_sum_amount_per_day@last(7, day)`, `avg_sum_amount_per_day: {agg: avg, of: revenue, per: day}` |
| `max(count(*)) OVER (PARTITION BY status ORDER BY month ROWS 2 PRECEDING)` | `max_orders_per_month@last(3, month)`, by `[month, status]` |

A sum of a sum or a count is that measure over the window; any other (an average, a minimum, a maximum, a sum of a
ratio) is a nested measure per the key's period, which `@last` reads over the periods of each row's window (the groups
of the window: nested.md), as SQL's frame reads the query's rows of those periods. It goes along the date key of the
query (a calendar grain of the fact's date), restarting on every other grouping column, as `running`. Three differences
of SQL's frame are checked, not assumed:

- **Rows are not periods.** `ROWS 6 PRECEDING` reads the 7 rows up to the current one, which are 7 days only where no
  day is missing between them. A frame of rows is read only when the query's rows are consecutive periods in each of
  its groups, counted in the data (the query run as read); otherwise it is named with the number of rows after a gap
  (`RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW` says days). A `RANGE` of days is read over a day key only.
- **The days before the period.** The query's frame reads only its own rows, so its first rows have fewer days when it
  starts its period on a day; the model's window reads the days before the period. Such a query is named.
- **A period without rows of its own**. The model's window has a row there while it holds rows (`window-rows.md`), SQL's frame has none. The
  control asks for `having` the query's `count(*)` above 0; a query that does not count its rows is named.

## Life windows and cohorts

A query that counts the days from a date of the entity to the row's date is a **life window** of the model (`@D7`,
`@life(7, 13)`), as Amplitude's and Mixpanel's retention count from a start event: the anchor is the entity's date
(`customers.first_order_date`), the days are the fact's date minus it, day 0 the anchor's own day, as the model
counts them (day of life = date − anchor). Read in `WHERE` (every measure of the query) or in an aggregate's
`FILTER` (that measure only):

| the query | days since the anchor | the model's |
|---|---|---|
| `date_diff('day', c.first_order_date, o.order_date) <= 6` (also `datediff`, and `<`, `BETWEEN`, `=`, `>=`) | ..6 | `@D7` (when no row comes before the anchor, below) |
| `date_diff('day', a, d) BETWEEN 0 AND 6`, `d - a BETWEEN 0 AND 6` (two DATEs) | 0..6 | `@D7` |
| `date_diff('day', a, d) BETWEEN 7 AND 13` | 7..13 | `@life(7, 13)` |
| `date_diff('day', a, d) BETWEEN 1 AND 30` | 1..30 | `@life(1, 30)` |
| `d >= a AND d < a + INTERVAL 7 DAY` (or `a + 7`) | 0..6 | `@D7` |
| `date_diff('day', a, d) >= 30` | 30.. | `@DAY30+` |

`date_diff('day', ...)` counts the day boundaries crossed (DuckDB, Snowflake): the days between the two dates, also of
timestamps, as the model's day of life. `d - a` is read over two DATEs only (over timestamps it is an interval of hours);
`d < a + n days` is read over a DATE anchor, and against a timestamp `d` only with `>=` and `<` (`d <= a + 6` keeps the
first moment of a day only). A window without a first day (`<= 6` alone) counts the rows before the anchor too, which a
life window leaves out: the draft counts them in the data (the fact's rows joined to their entity whose day comes
before the anchor) and reads `@D7` only when there are none (an anchor that is the first order: no order comes before
it); otherwise the query is not read, with their number. A window from days before the anchor is not read.

- **The entity**: when queries have life windows, the entity is the table of their anchors, joined from the fact by its
  key (`facts.F.entity` is the fact's column of that join), its `anchor` the date they count from most, every other date
  they count from one of its `anchors` (`signup_date` is `signup`), and a measure counted from it takes `@anchor(signup)`.
  The life window must count to the fact's date (the one its queries cut by), and the anchor's table must be joined by
  the entity's key; otherwise the query is not read.
- **Cohorts**: a calendar grain of the anchor in `GROUP BY` (`date_trunc('month', c.first_order_date)`) is the cohort
  key `cohort_month`; a bound of whole days of the anchor is the request's `cohort`. A bound of the fact's own date next
  to a life window is not read: the request's `period` picks cohort days there, not the rows' days. `anchor IS NOT NULL`
  is the request's already when every measure has a life window or the query groups by a cohort key.
- **The first day of an entity in the query** (`WITH firsts AS (SELECT customer_id, min(order_date) AS first_day FROM
  orders GROUP BY 1)`, joined back or read alone): a view that aggregates, read only as this: the model's anchor is a
  column of the entity's table (the engine does not find the first event itself), so the draft looks in the data for a
  date column of a table keyed by the view's key (unique) that holds the view's day for every key and nothing for the
  keys the view has not (`customers.first_order_date`), and reads the view as that table's rows with the column not
  empty. A view of moments (`min(event_time)`) held as days (`users.first_purchase`, a DATE) is read only by its day
  (`date_trunc`, a cast to `DATE`, `date_diff` in days, a bound of whole days), not as a column of its own or by its
  hour. When no column holds it (the first completed order), the query is not read, and the reason says which column
  to add (as dbt would).
- **The control** of a query with life windows runs as of the day the youngest cohort of the data has lived the longest
  window of the query (the latest anchor day + the window's last day − 1), and not before the fact's last day: the query
  counts every cohort, the young ones on what they have lived, where the model counts a cohort once it has lived its
  window (empty, not partial, before). A note says so.

## Roles of a table

A table reached by two different columns (an order's campaign by `orders.campaign_id`, the campaign that brought the
customer by `customers.acq_campaign_id`) is two tables to a model: a fact that reaches both must tell them apart, and the
model refuses a table reached in two ways. Kimball calls them role-playing dimensions; Looker joins a view twice under
another name (`from:`), Cube and the engine declare the same table under a second name, Power BI imports the table again
(DAX's `USERELATIONSHIP` switches one inactive relationship on per measure instead). The draft writes roles the
engine's way: `acq_campaigns: {table: campaigns, key: campaign_id}`.

- **What a role is**: the column a table is joined by (`acq_campaign_id`), and the role of the table it is joined from
  when that is a role itself (the agencies of `acq_campaigns` are `acq_agencies`). Joined by its own key's column from
  different tables (`orders.campaign_id`, `ad_spend.campaign_id`), a table plays one role: each fact reaches it once.
- **Names**: when a table plays one role, it keeps its name. Of several, the one the most queries join keeps the name
  (then the one joined by a column named as its key), the others are named by their column without the key's name
  (`acq_campaign_id` -> `acq_campaigns`, `referrer_id` -> `referrer_customers`), or by the role they are reached from
  (`acq_agencies`). A dimension of a role takes the same word (`acq_channel`) unless the queries alias it.
- **The same table twice in one query** (`JOIN campaigns k ON k.campaign_id = o.campaign_id ... JOIN campaigns a ON
  a.campaign_id = c.acq_campaign_id`) is read the same way, each alias its role; twice in the same role (the same
  column from the same role) is not read: the query joins one row twice. A self-join of the fact's own table is not
  read either (a row of the fact against another row: no model join).
- **The joins of the entity's table** (`customers.acq_campaign_id`) are the table's own `joins`, which every fact
  reaching the customer follows, not the joins of the fact on that table only.

## A log read from the database

`read_history(con, source, since=None, limit=10000)` (`drafts/history.py`) reads the log through the connection given,
and its rows are the entries `draft` reads (the field names of the table under "Input"):

| source | what is read | author | weight | time |
|---|---|---|---|---|
| `postgres` | `pg_stat_statements` of the current database, top-level statements, the most called first | `pg_roles.rolname` | `calls` | — (`since` refused: it keeps none) |
| `clickhouse` | `system.query_log`: `type = 'QueryFinish'`, `is_initial_query`, `query_kind = 'Select'`, the current database among `databases`, from `event_date >= since`; one row per text and user | `user` | `count()` | the latest `event_time` |
| `snowflake` | `SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY`: `query_type = 'SELECT'`, `execution_status = 'SUCCESS'`, the current database (the view lags up to 45 minutes, and keeps a year) | `user_name` | — | `start_time` |
| `duckdb` | `duckdb_logs`, type `QueryLog` (after `CALL enable_logging('QueryLog')`), without the reads of the log itself | — | — | `timestamp` |

- **One fixed SELECT per database.** Its only values, the day `since` and the number `limit`, are checked (a date; a
  whole number from 1 to 1,000,000) and written as literals; nothing of the log reaches SQL. The texts that come back
  are data: parsed by sqlglot like a file's, never run as they stand (a control runs the query read back from its
  tree, as for a file).
- **The connection**: a clickhouse-connect client (`query`), or any DB-API connection (`cursor()`: DuckDB, psycopg,
  the Snowflake connector). Rights are the database's: pg_stat_statements shows another role's text only to a role
  with `pg_read_all_stats` (the rows `<insufficient privilege>` are left out), Snowflake's view needs the
  `SNOWFLAKE` database's role, ClickHouse's `system.query_log` the `SELECT` on it.
- **pg_stat_statements normalises its texts**: every constant is `$1`, `$2` ... (`WHERE status = $1`, `date_trunc($1,
  order_date)`), so only queries without constants are read; the others are refused with the reason (a parameter:
  its value is not known). For those, a log of the statements themselves (`log_min_duration_statement = 0`, pgAudit)
  exported as a file is read as any file.
- DuckDB's `QueryLog` has every statement, failed ones too: those are skipped as any statement that does not read.
  It is the in-process log (tests, a session); a file log (`enable_logging(storage = 'file')`) is read as a table.

## Disagreements and their differences

A name with two definitions or more is a **disagreement**: each definition is a measure of its own, named after its
author (`revenue_alice`) when every query of it has the same one author, else `revenue_a`, `revenue_b` (the most used
first). Nothing is named `revenue` then: which one is revenue is the person's call.

The difference between each version and the first (`engine.difference`, docs/design/difference.md) is run on the data over the
whole history (no period): in all, then by the calendar grain the queries of both versions group by when there is
one (`customers` of carol, buyers of a month, and of dan, new customers of a month, agree in all, 400, and part by
month; a difference of more than 40 rows is folded in the report), the measures written out as their base and rules (`sum_amount@status_not_refunded` against
`sum_amount`), so that each rule added or removed is a part of its own, and a different formula one part. Its parts go
into the report as the difference prints them; a difference the engine refuses (a count against a value) is reported with the
refusal. The two analysts' own controls stay as they are: each version passes against its author's queries.

## Other readings of one query

A disagreement needs two analysts. One query can be ambiguous alone: `sum(amount) WHERE status <> 'refunded'` is net
revenue, and someone may mean gross; `WHERE order_date BETWEEN ...` counts the orders created in the period, and
finance counts the ones paid in it. Snowflake's Semantic View Autopilot and Motley's bootstrap skill ask a person which
one they mean; a person answers better with the numbers in front of them.

1. **What varies.** For each control of the draft (its request without `by`, the whole of its period):
   - each rule of its measures left out (decision 6: a condition the author always writes): the gross of a net
     (`sum_amount` against `sum_amount@status_not_refunded`);
   - each other date column of the fact's table (a DATE or TIMESTAMP column the queries do not date the fact by): the
     same request with the fact dated by it, created against paid against shipped.
   Nothing else: a meaning is never guessed from a column's name (`net_amount`), only from what the query wrote and
   the dates the table holds.
2. **The numbers.** Each variant is a request on the data, as the controls are: the reading's number and each
   variant's, one line per variant, under "Other readings" in the report (`q01 revenue: 12,345.67 as read; 13,001.00
   without status_not_refunded; 12,100.50 dated by paid_date`). A variant that cannot be asked (a fact dated by a
   column with empty values the period cuts) is listed with the engine's reason.
3. **Never verified.** The variants go into the report only: not into the model, not as controls (a control is the
   analyst's own query, the reference). The model's author picks; a number known to be right becomes a golden control
   (docs/design/difference.md, "Golden numbers").

Choices: which variants (recommended, built: the rules and the dates, what the query and the table
show; a guess from column names was rejected), and the whole period rather than each row of `by` (built: one number
per variant to compare; a breakdown is a request away).

## What is easily missed

SQL that runs and gives a number its reader may not expect is named in the report ("Easily missed in the queries") and in
the note of `difference_sql`, with the rows it is true of, counted in the data (`drafts/missed.py`); where there are none,
nothing is said. Whether it was meant, only the author knows: the draft counts as the query does.

- A `LEFT JOIN` whose rows without a match are all left out later, by `WHERE` on the joined table or by an inner join on
  one of its columns: it counts as an `INNER JOIN`. `... OR c.country IS NULL` and `c.id IS NULL` keep them, and are not named.
- `count(column)` over a column with empty values, where rows may be meant. Not where the query gives `count(*)` too, not `count(CASE ...)`, which
  says itself what it counts, nor the count of a left-joined table's column, the right way to count its rows; there `count(*)` is named, one for each row
  without a match.
- `sum(DISTINCT x)` and `avg(DISTINCT x)` where two rows have one value, and a `SELECT DISTINCT` in a view that is summed
  over where it takes rows out. `count(DISTINCT x)` is a count of its own and not named.

A query the draft refuses is looked at too (`sum(DISTINCT x)` always is refused). It must pass the reader's list, its
DISTINCTs aside, before a count of it runs, and a join without an equality of columns is never run. `count(1)` is `count(*)`.

## Controls

Every query read becomes a control (`q01_revenue`, `q04_revenue_orders`: its number in the log and its aliases): the request (its measures in the order of the
select list, its grouping as `by`, its period, its slices as `filters` or modifiers, `"fill": false` because a GROUP BY
gives only the groups with rows) and the query itself, wrapped so that its columns come in the request's order
(`SELECT CAST(q.c1 AS DATE), q.c2, q.c3 FROM (<the query as read>) AS q(c1, c2, c3)`: a calendar key is a DATE in
the engine's answer). An open period (`d >= '2026-02-01'` alone) ends on the data's last day, with a note. The draft
runs every control (`engine.reconcile`) before it is handed over: the result is in the report and lowers the certainty
of each measure a control of which differs.

## Certainty

Every entry has `sure: high`, `medium` or `low`, with the reasons, in a comment above it and in the report:

| entry | high | medium | low |
|---|---|---|---|
| measure | in 2 queries or more by 2 authors or more (3 queries when the log names none), no other version, its controls pass | fewer queries or authors, its controls pass | in a disagreement, a control of it differs or fails, or its fact's date was guessed |
| modifier | in 2 queries or more by 2 authors or more | in 2 queries or more of one author | in one query (a rule of one definition, or a condition a control needs) |
| dimension | grouped by in 2 queries or more | in one query, or drafted for a condition | — |
| join | key unique, no fact row loses its row | key unique, some fact rows have no row (the queries' inner join drops them) | — |
| date of a fact | the queries cut or group by it | — | the table's only date column |
| entity | — | read from the distinct counts and a date the queries use | — |

## What is never guessed

- Which of two disagreeing definitions is right: both are kept, neither under the plain name.
- A condition or a join the draft cannot express exactly: the query is left out (with the reason), not drafted
  without it. A measure is never drafted from part of a query's definition.
- Trims, states, funnels: left out, listed with the reason. A nested measure, a semi-join, a moving frame and a role
  of the fact's own table are read only in the shapes above; any other form of them is left out with the reason.
- A meaning of a name (labels): a label says only where the entry came from.

## The draft must load

The draft is built with `build` and kept only when it loads. A `ModelError` that names an entry (`measure x: ...`)
drops that entry, records the error in the report, and the build is tried again; entries that need a dropped one go
with it the same way.

## Output and API

`draft(log, con, dialect="duckdb") -> Draft` in `maratus.drafts`: `Draft.model` (the mapping), `.yaml()`
(the model file, a comment with the sources and certainty above each entry), `.report()` (markdown), `.reconciliation`,
`.disagreements`, `.skipped`, `.readings` (the other readings, with their numbers). The command `python -m maratus draft LOG TABLES [--out DIR] [--dialect D]` writes
`DIR/model.yaml` and `DIR/report.md` (to stdout when `--out` is absent, the report only on stderr) and exits with 1 when
a control differs. `--history SOURCE[=CONNECTION]` reads the log from a database instead of a file (`LOG` left out):
`duckdb` reads the log of DATABASE itself, `postgres=DSN`, `clickhouse=HOST:PORT/DB`, `snowflake=NAME` (a connection
of the Snowflake connector's `connections.toml`), with `--since DATE` and `--limit N` as `read_history` takes them; DATABASE
is opened read-only, and an error of the log (no rights, no extension) exits with 2.

## Choices left open

- **Slice or rule.** The rule of decision 6 reads a condition as part of a definition when an author always writes it
  with that measure and its column is never a breakdown. Other ways: frequency alone (Snowflake's suggestions; a
  repeated slice `country = 'DE'` would then become part of revenue), or every condition a slice (no disagreement from
  conditions at all; the refund rule would be lost). Recommended, built: decision 6.
- **Names of the versions**: by author when one author holds a version, else `_a`, `_b`. A person renames the one they
  keep. Recommended, built.
- **No measure under the plain name when versions disagree.** The alternative, the most used version as `revenue`,
  takes a definition silently. Recommended, built: none.

## Not built

- A view of views (a view that reads another aggregating view), a nested measure over an expression of the view's
  measures, `count(DISTINCT ...)` over a view: refused, named.
- A self-join that relates a row to other rows (a row against the rows before it): a life window or a previous value
  could say it, but which one is the person's call; refused, named.
- A moving frame of rows over days where a day has no rows, a frame that starts at the query's period: refused, named.

## The real case: REES46

`bench/store/queries.sql`: 26 statements of four made-up analysts of the store (mia, marketing; fred, finance; pat,
product; gus, growth) over the tables of `bench/store/prepare.py` (`purchases`, `events`, `users`, `products`), on the
full data (Oct 2019 - Apr 2020, 411.7 million events, 6.8 million purchases, 15.6 million users), DuckDB 2.0.1, 12
threads, 14 Dec 2026, one run through the queue (`draft(log, con)`, then `d.yaml()` and `d.report()`):

- 23 queries read; 3 not read, each with its reason (`WITH`, `LIMIT`, a window function).
- Drafted: 3 facts (`purchases` and `events` dated by `event_time`, `users` by `first_seen`), the entity `users` by
  `user_id` living from `first_seen`, joins to `products` and `users` (keys unique in the data, no orphans), 10
  dimensions, 20 measures, 5 modifiers, 23 controls.
- **23 of 23 controls equal**: each query's own rows are the engine's.
- 15 Dec 2026, stage 2 (the same data and setup), 31 statements: the three refused before, and five more (buyers of
  the first 7 days by the week first seen, revenue of the first 30 days of the 2019 cohorts, a share of revenue by a
  window function, brands by `HAVING`, buyers by the category of the product first seen). 30 read, one not (a moving
  average over rows); the first-purchase CTE is `users.first_purchase` (checked in the data, read by its day), so the
  `users` fact is dated by `first_purchase`, which two of its three queries group by; `products` plays a second role,
  `first_products`, joined by `users.first_product_id` (the entity's `joins`). 12 dimensions, 22 measures, 5
  modifiers, **30 of 30 controls equal**, the same three disagreements and differences. 30.2 s in all, the controls 13.7 s
  in the engine and 10.8 s by hand.
- Three disagreements, each with its difference on the data:
  - `revenue`: fred counts only purchases with a session (`user_session IS NOT NULL` in all his queries of it), mia
    every purchase. In all 2,057,447,227.86 vs 2,057,446,277.80: `@user_session_not_empty added` -950.06, four
    purchases without a session, the same as `bench/store/difference.py` found by hand (13 Dec); by week (the grain both
    group by), folded in the report.
  - `orders`: fred's orders are sessions with a purchase (5,449,933), mia's purchase events (6,848,824): the measure
    changed +1,398,889, the dropped condition +2 (Shapley parts of the two differences).
  - `users`: pat's users are distinct users of events, gus's rows of `users`: 15,639,803 both in all, apart day by
    day (a user counted on each day seen vs on the first day).
- Time: 36.7 s in all, of which the controls 13.3 s in the engine and 10.6 s by hand (each query once each way; the
  slowest, distinct users of 411 million events by day, 5.2 s and 3.6 s); the rest are the checks of the data
  (uniqueness of keys, rows without a match, NULLs, the first and last days) and the three differences.

# Checking the numbers

A model against its tables, controls, invariants, contracts, rules worth knowing. [Back to the README](../README.md).

## When the engine is made

An engine made with a connection asks the database, without reading a row, whether it has what the model reads, and warns
(`ModelWarning`) of what it has not, each with its cure:

```python
engine = Engine.from_file("model.yaml", con=con)
# ModelWarning: the model does not fit the database, and a request that reads this fails:
# - table sales: column amont, read by measure revenue, is not there: ... did you mean amount?
```

It tells of a table or a column that is not there, a sum or an average of text, a date kept as text. A request that runs
into one is refused with `MODEL_MISFIT` in the same words. `check_keys=False` or `profile_seconds=0` skips this.

A column named in `private` of a table but not found in it hides nothing: the engine warns of it, and `check` reports it as a problem
([columns no request may read](tables.md#columns-no-request-may-read)).

## Keys

A key written twice would count every row joined to it twice. An engine made with a connection counts the repeats of
every key it joins by, whatever `profile_seconds` says, for tables up to 20 million rows (2 million on databases that
keep rows); a larger table nobody counted is read one row per key too. So the budget decides how fast an answer is, never
what it says ([why](design/safe-join.md)).

- A repeated key is read one row per value: nothing is counted twice, a column has the value all the rows of the key
  have and is empty where they differ (DAX's `SELECTEDVALUE`). The note is `KEY_READ_ONCE`, and names those columns.
- Where a request reads such a column (a filter, a condition, `by`, a cohort), the first note is `KEY_ROWS_DIFFER`:
  which column, and for how many keys. A filter leaves those rows out, a breakdown has them in the empty group. The rows
  left out are not counted, the keys are.
- A key is unique as the join compares it: store ids kept as text, `'1'` and `'01'`, joined with a number, are one
  store, read once; `check` calls it a problem.
- A store is Moscow in one row and Kazan in another, filtered to Kazan:

```python
engine.show({"measures": ["revenue"], "filters": {"city": ["Kazan"]}, "as_of": "2026-03-31"})
# revenue 50, not 150, and first: note: city reads stores.city, which has more than one value for 1 key (store_id) ...
```

A table joined after it was written to is read as unchecked: each answer asks the database's catalog, in one
statement, whether a table it joins by its key has changed since the profile ([what each database tells](databases.md#a-load-after-the-engine-was-made)),
and says `KEYS_NOT_CHECKED` with why. The numbers are those of a checked key, slower over a large table. A process that
lives for days answers with `engine = engine.renewed()`, which reads the profile again once a table was written to (the
MCP server and `serve` do). The profile's other notes (the last day of data, the values of dimensions) are of the day it
was read. An engine without a connection checks nothing and joins the rows as they are; `engine.sql()` then starts with a
comment naming the keys it relies on.

## Checking a model against the tables

While the model is written, an editor checks its shape against the model's JSON Schema, which ships with the package
(`python -m maratus model-schema > model.schema.json`; with VS Code's YAML extension the first line of the
file, `# yaml-language-server: $schema=model.schema.json`, is enough): keys are completed and explained, a misspelt key or
an aggregate that does not exist is underlined. Loading a model checks it against itself, and an error says where:
`model.yaml:46: measure aov: unknown measure nope (a formula refers only to measures)`.

`engine.check()` checks it against the database: every table can be read, every column the model reads is there, every
expression binds, and keys do not repeat (a repeated key is read once, its differing values empty; without a data profile it would count
each fact row joined to it more than once). It also notes fact rows whose key has no row in the joined table: they form the
empty group of its dimensions, or belong to no cohort; rows of a fact of intervals that end before they start (they hold
on no day); a fact that declares no `entity` though its table has the entity's key (`entity: null` says it is meant);
and rows of an `until_next` key that start at the same moment (which of them holds after it the data does not say), as rows of one moment under `row_number`, `previous` and `next`; an answer that reads
their order has the note `ROWS_UNORDERED`.
Columns that look private by their names (an email, a phone, a token) in a table without a `private` list are named, with the line to write; nothing is hidden by it
([columns no request may read](tables.md#columns-no-request-may-read)).
A hint is a note too: a `count_distinct` of a state (`closing`, `opening`, `each_day`) whose value never has two rows in force at
once in the data (HR: one assignment per employee at a time) is the same number as a `count`, which is much faster
("use count: same number, faster"); nothing is changed.
A sum over a value that is the same on every row of one key, the freight of an order on each of its lines, is told with both sums: by the rows and once per
key, and how to count it once ([why](design/repeated-sums.md)); an answer that reads it has the note `SUM_REPEATED`.
With rollups, it says which of them the saved requests and controls read and why the others are not read (not built,
built for an earlier day, a dimension they lack), and names a rollup none of them reads.

```python
print(engine.check())      # problem: table campaigns: 2 rows repeat a value of the key campaign_id; ...
```

## Controls: the engine against SQL written by hand

A number is trusted once it agrees with a query someone wrote by hand. A **control** keeps that query in the model,
next to the request it checks, in DuckDB's SQL (translated for the other databases); `{orders}` stands for a
model table, so a control reads what the engine reads:

```yaml
controls:
  revenue_per_buyer_by_day:
    request: {measures: [buyers, arppu], by: [day]}
    sql: |
      SELECT order_date, count(DISTINCT customer_id),
             CASE WHEN count(DISTINCT customer_id) >= 20 THEN sum(amount) / count(DISTINCT customer_id) END
      FROM {orders} GROUP BY 1
```

`engine.reconcile(con)` runs every control on the database and compares the rows by the breakdown: missing and extra
rows, values that differ (numbers within `tolerance`, 1e-9 relative by default; empty only where the other is empty),
with the time of both queries. From the command line, with the exit code 1 when a control differs (2 when the model
cannot be loaded: the error alone, `model.yaml:12: measure aov: ...`, on stderr):

```text
$ python -m maratus reconcile model.yaml shop.duckdb      # the hand-written query skips 10 January
ok      arpu_of_the_first_week_by_cohort       3 rows  engine 0.02 s  by hand 0.00 s
DIFFERS revenue_per_buyer_by_day             127 rows  engine 0.03 s  by hand 0.01 s
    extra row (2026-01-10, False): engine (9, NULL)
    note: arppu: shown only where buyers >= 20 (the model's guard)
```

The engine's notes are shown next to each control; they are not counted as a difference.

The same tables in PostgreSQL or ClickHouse are checked against the hand-written queries run in DuckDB, as they are
written, never translated: `--on` runs the requests there, each query runs once on the DuckDB file, and every
database gets a line per control (in Python, `engine.reconcile(pg_con, reference=duckdb_engine)`, or
`duckdb_engine.reconcile_on({"postgres": (pg_engine, pg_con), ...})` for several at once):

```text
$ python -m maratus reconcile model.yaml rees46.duckdb --on clickhouse=127.0.0.1:8123/rees46 \
      --on postgres="host=127.0.0.1 dbname=rees46 user=bench" --on duckdb
ok      clickhouse orders_by_month       7 rows  engine 1.24 s  by hand 0.83 s
ok      postgres   orders_by_month       7 rows  engine 14.62 s  by hand 0.83 s
ok      duckdb     orders_by_month       7 rows  engine 0.76 s  by hand 0.83 s
```

A control is checked when the model is loaded: its request must compile and its query must be valid SQL. The REES46
model carries eighteen controls (`bench/rees46/model.yaml`).

Numbers known from elsewhere (last year's report, a figure finance signed off) need no query: `expect` gives the rows
themselves, in the same order as a query would, and they are compared the same way; one number for a request that
answers one (a golden number), with `source`, where it comes from, and `description`, the question it answers. When the
engine misses it, `reconcile` asks the variants of the measure that differ in one definition (a modifier left out or
added, another measure of the same fact and aggregation: net and gross, paid and created) and names those that meet
it, the difference between the two being that one difference:

```text
DIFFERS revenue_q1    1 rows  engine 0.00 s  by hand 0.00 s
    row (): engine (672362.5900000007), by hand (614625.37)
    source: Stripe export, Q1
    met by revenue@completed: with @completed
```

```yaml
  revenue_of_the_first_quarter:
    request: {measures: [revenue], by: [month], period: [2026-01-01, 2026-03-31]}
    expect: [[2026-01-01, 73023.32], [2026-02-01, 264751.79], [2026-03-01, 334587.48]]
    tolerance: 0.000001
```

## Invariants: checks with no SQL written by hand

Some answers must agree with each other whatever the data. `engine.invariants(con)` (or `python -m maratus
invariants model.yaml shop.duckdb`, exit code 1 on a difference) asks the engine pairs of requests the model implies
and compares them:

- **total = groups**: every additive measure (sum, count) by every dimension, calendar grain and stage adds up to the
  measure without a breakdown and to the totals row. A key repeated in a dimension table shows here as groups that add
  up to more than the whole;
- **coarse = fine**: by week, month, quarter and year, the sum of the days; by cohort month, of the cohort days; by
  cohort month and week (month) of life, the sum of the days of life of every cell lived through, which cells are
  lived counted from the dates rather than taken from the engine; the cohort and life ones again for every other
  anchor of the entity (`life_week = sum of life_day (anchor signup)`);
- **window = calendar**: a measure (sum, count, count of distinct) with `@last(1, month)` by month equals the measure by
  month in every month inside `period` and up to `as_of`; weeks, quarters and years too;
- **a state = its day**: a state read on the last (first) day of each month equals the state by day on that day;
- **share of all = 1**: the same measures' shares of all, `revenue / nullif(revenue@total(channel), 0)`, by each dimension
  add up to 1 (the groups against the whole through `@total`);
- **D7 ≤ D30**: a count or a distinct count in the first 7 days of life is at most the same in the first 30, in every
  cohort month whose cohorts have all lived 30 days (`complete(m@D30)`): in a month lived in part, `@D30` counts the
  cohorts old enough for 30 days and `@D7` more of them, other customers, not a shorter window above a longer one;
- **opening + starts − ends = closing**: for every fact of intervals, by day and by month, the rows held at the end of
  the day before, plus those that start, minus those that end, are those held at the end of the last day, in every row,
  the one `as_of` cuts too (counted over all the fact's rows, with measures the check adds itself);
- **formula**: every derived measure, as it is and with each modifier of the model (and `@D7`), equals its formula
  computed over its measures asked on their own in the same context, its guard included. A trim on a formula whose
  measures carry their own modifiers is left out: there the outer trim ranks entities in the outer context, by design.
  A modifier of the model that no measure can be asked with is a problem, not a check skipped.

```text
$ python -m maratus invariants model.yaml shop.duckdb --request '{"as_of": "2026-06-30"}'
ok      total = groups by channel                2 rows  0.02 s
...
ok      life_week = sum of life_day             59 rows  0.03 s
ok      formula @no_whales                       8 rows  0.02 s
```

`--request` (`request=` in Python) adds keys to every request: a `period` for a fact that needs one, `as_of`, `filters`.
On a big model every additive measure by every dimension is a long run (63 measures by 136 dimensions are 8,568 checks); cut it
with `--only` (the checks whose name contains a text; several texts separated by commas, or `--only` again),
`--measures revenue,orders` (only these measures) and `--sample 10` ("total = groups" by ten of the model's
dimensions spread over them, the same ten every run, and by every calendar grain); in Python `only=[...]`,
`measures=[...]`, `sample=10`. `reconcile` and `materialize` take `--only` the same way.
A breakdown by cohort or by step of life is no partition (a row before the anchor has no cohort, a step not lived
through is not shown), so its totals row counts more than its rows show; the engine says so in a note.

With `measures` in `--request` (`request=` in Python) the checks are the properties of that one request instead, as
SQLancer checks a database without a reference answer (Rigger and Su, 2020): the request is asked again changed in a way
whose answer is known from the first one.

- **totals = the request without by**: the totals row is the request asked without `by`, each subtotal row the request
  with `by` cut after its dimension (every measure but `running`, `rank` and the other calculations over the rows);
- **groups = totals**: the rows of an additive measure add up to its totals and subtotal rows;
- **filter on d = its parts**: a filter of the request, the rows it leaves out and the rows without a value of `d` add
  up to the request without it (`["DE"]`, `{"not": ["DE"], "empty": false}` and `{"empty": true}`; through a bridge, a
  value in the list and `{"not": [...], "every": true}`);
- **filter on d keeping every row = none**: the filter replaced by one that leaves out no row (`{"not": [a value no
  row has]}`; not through a bridge) answers what the request without it does, for every measure: the join it adds
  drops no row and repeats none (a key written twice in the dimension's table would);
- **period = its halves**: `period` cut in two adds up to the whole;
- **limit = the first rows**: a request with `limit` is the first rows of the same request without it;
- **alone = together**: each measure asked alone has the values it has next to the others;
- **month = sum of its days**: by a calendar key (week, month, quarter, year, a fiscal or retail period) the request is
  the same request by `day` with the days added up; by a cohort key, by `cohort_day` (not by a step of life, whose
  cells are shown once lived);
- **shift(n, unit) = the period before**: `orders@shift(-1, month)` in March is `orders` in February, asked over
  `period` moved back a month (by the shift's unit only, in the rows whole in `period` up to `as_of`);
- **a comparison = its two columns**: `revenue@delta(-1, month)` is `revenue - revenue@shift(-1, month)`, each asked as
  a measure;
- **share = part over whole**: `revenue@share(paid)` is `revenue@paid` over `revenue`, each asked as a measure;
- **having = the rows that hold**: the request with `having` is the request without it with the rows whose values fail
  it left out;
- **NoREC on d** (Rigger and Su, 2020: the filter as a flag of each row, not a WHERE): a filter (or the `or` and `and` of `filters`) is the
  request without it broken down by its dimensions, with the rows whose keys pass it added up in Python.

An additive measure here is a sum, a count, a minimum or a maximum of one base measure (the parts added up, or the least
or the greatest of them), with filters, a life window, `@before`, `@after` or `@anchor`; a trim, a window, a shift,
`@total`, `@by`, `@ignore`, a guard, a distinct count or a quantile does not combine over parts of its rows, and is left
out of the sums (not of "totals" and "alone"). `tests/test_metamorphic.py` runs them on requests
the differential test's generator draws, on every database.

```text
$ python -m maratus invariants model.yaml shop.duckdb --request '{"measures": ["revenue", "orders", "aov"],
    "by": ["country", "month"], "period": ["2026-01-01", "2026-02-28"], "filters": {"channel": ["paid"]}, "totals": true,
    "sort": "revenue", "limit": 3, "as_of": "2026-03-01"}'
ok      totals = the request without by       1 rows  0.07 s
ok      groups = totals                       8 rows  0.07 s
ok      filter on channel = its parts         9 rows  0.31 s
ok      filter on channel keeping every row = none   9 rows  0.12 s
ok      period = its halves                   9 rows  0.19 s
ok      limit = the first rows                4 rows  0.10 s
ok      alone = together                      9 rows  0.17 s
ok      a comparison = its two columns       27 rows  0.30 s
ok      month = sum of its days               8 rows  0.15 s
ok      NoREC on channel                      8 rows  0.11 s
```

## Contracts on live data

`check`, controls and invariants are for the model; contracts are for the data under it, every night. dbt tests, Great
Expectations and Monte Carlo watch tables and columns ("orders.order_id has 1 duplicate"); a contract watches what that
does to a measure ("revenue of 2 January counts order 159 twice: 48.80 too much"). `engine.contracts(con, request,
previous)` (or `python -m maratus contracts model.yaml shop.duckdb`) checks five kinds:

- **a key is unique** (`key of orders is unique`, fail): every table with a `key`, the tables of facts too
  (`tables: {orders: {key: order_id}}` declares the key of the orders' rows). A fact's row loaded twice is counted twice
  by every measure of the fact; a dimension's key with two rows counts every row that joins it twice in any answer by
  a dimension on it (a fan-out);
- **a reference finds its row** (`rows of spend find campaigns`, warn): rows whose key has no row in a table on their
  way; by the model's rules they form the empty group of its dimensions, so this warns, not fails, unless the table
  says otherwise (`campaigns: {key: campaign_id, orphans: fail}`, or `accept`: expected, the contract passes);
- **no rows in the future** (`no rows of orders in the future`, warn): rows dated after today;
- **reported days unchanged** (`reported days of orders unchanged`, fail): each fact's measures by day, against the
  numbers of the previous run's report: a day once reported (up to its as_of) that has changed since is late data,
  rows deleted, or rows changed, which the counts of the fact's rows then and now tell apart; with the time a row was
  loaded (a fact's `loaded_at`, dbt's `loaded_at_field`), the rows loaded after the last run are the late rows
  themselves: their number, their part of each cell, the rows shown behind it;
- **the invariants** (above), each a contract of its own.

Two more when asked: **a fact is fresh** (`rows of orders are fresh`), with `freshness: {warn_after: {count: 12,
period: hour}, error_after: {count: 1, period: day}}` on the fact, as dbt writes it: its latest `loaded_at` (else the
end of its last day with rows) against the run's start; and **a fact's volume as learnt** (`volume of orders as
learnt`, warn) once the reports of earlier runs are given (`--previous` given again: the history): each new day's rows
against the same weekday of the 8 weeks before, a robust score past 3.5 (about 0.3 % false alarms a day on generated
data; a day without its load is the plainest case).

A contract that is not kept names the measures and the cells it changes, with the part due to it (counted by the
engine over just the rows it touches), the rows behind it (the keys repeated, the values without a row, the first rows
behind a changed cell) and a diagnosis. An invariant no contract of the data explains is said to be the engine's. The shop
with the key of its orders declared, then an order loaded twice, a campaign given a second row, a row of ad spend whose
campaign is gone, an order dated in a day already reported and one dated next year:

```text
$ python -m maratus contracts model.yaml shop.duckdb --request '{"as_of": "2026-06-30"}' \
      --previous contracts.json --out contracts.json
fail    key of campaigns is unique          0.00 s  rows 7, keys repeated 1, extra rows 1
    diagnosis: 1 key of campaigns has several rows: a row of a fact that joins one is counted once, with the values every
               row of the key has; a value on which they differ is empty
    row campaign_id 2, copies 2
fail    key of orders is unique             0.08 s  rows 5,002, keys repeated 1, extra rows 1
    diagnosis: 1 key of orders repeats (1 row too many): every measure of orders counts such a row once per copy
    cell revenue (day 2026-01-02): 732.2, 48.8 of it counted again (without: 683.4)
    row order_id 159, copies 2, first day 2026-01-02
warn    rows of spend find campaigns        0.02 s  rows 390, without a row 1, share 0.002564
    diagnosis: 1 row of spend (0.26 %) has a campaign_id with no row in campaigns: they form the empty group of channel
    cell spend (day 2026-01-01): 255, 58 of it in the empty group of campaigns
fail    reported days of orders unchanged   0.05 s  days 127, rows 5,002, days changed 2, compared to 2026-06-30
    diagnosis: 2026-03-10: 1 row more than at the last run (as of 2026-06-30): late data
    cell revenue (day 2026-03-10): 6274.56, 77.7 of it changed since the last run (then: 6196.86)
...
fail: 8 skipped, 225 pass, 3 warn, 3 fail in 77.27 s
```

An engine with a data profile reads a repeated key once, so the groups still add up to the whole. One made without
(`check_keys=False`) joins the rows as they stand: `total = groups by channel` then fails too and names the repeated key.

It is made to run unattended. The engine keeps no state and runs no scheduler: cron, Dagster or Airflow run the
command, read its exit code (1 when a contract fails or cannot run, 0 with warnings) and keep the JSON report (`--out`;
`report.to_dict()` in Python), whose `reported` part is what the next run compares with (`--previous`; a file not there
yet is a first run). Its cost is bounded: `period` in the request is the days checked (the facts' rows dated in it, the
invariants asked in it; a dimension's table is read whole), `--measures` and `--sample` cut the measures and the
dimensions, `--budget SECONDS` skips the contracts not started by then, each bound said in the report's notes. Values of
reported days are compared within a relative 1e-9, so a sum of the same doubles in another order is no change; a
measure whose definition changed since the last run is not compared, and a note says so. The design and the choices:
[docs/design/contracts.md](design/contracts.md).

## Rules worth knowing

- Facts of different grain are projected separately and aggregated by one `GROUP BY`; they never multiply each other's rows.
- A measure is empty (with a note) when its fact has no link to a dimension used in the breakdown, a filter or a modifier;
  for a dimension of the breakdown, only in the rows broken down by it: a total or subtotal row that adds it up has a value.
  A fact with `unlinked: whole` (a calendar table) is taken whole instead, by the breakdown and the filters it cannot
  reach: `revenue / calendar_days` is the average revenue per day of the row's period by product or country too.
- Values from a request reach SQL only as escaped literals, written by each database's rules (ClickHouse doubles a
  backslash); names are checked against the model, and a formula of a request is rebuilt from a short list of
  operators and functions. A text value cannot hold the character NUL (PostgreSQL's text holds none, SQL Server's
  clients end the statement there) or be longer than 4 000 bytes (Oracle's longest literal); a number is finite
  (NaN would reach SQL as a column `nan`) and a whole one has at most 38 digits: each is refused with the reason.
  A request is held to limits (500 measures, 10 000 values, formulas, `or` and `and` 32 deep, `limit` 100 000), each with
  its number in `docs/reference.md`; a hostile caller, what was tried and what holds: `docs/design/security.md`.
- The text table of an answer (`print(result)`) writes a character that is not printable as its escape (`\n`,
  `\u202e`), so a value cannot start a line of its own that reads like a note.
- A dimension whose values are dates says so with `type: date` (`signup_day: {expr: "CAST(signup_date AS DATE)",
  type: date}`), as Cube's and MetricFlow's time dimensions do: its filters and the cell of `rows` then take
  `"2026-03-01"` as a date, written as a DATE literal, and refuse text that is not YYYY-MM-DD. Without it the value is
  text: DuckDB, PostgreSQL, ClickHouse and SQL Server read it as a date next to a date column, Trino refuses the
  comparison (TYPE_MISMATCH) and Oracle reads it by `NLS_DATE_FORMAT` (ORA-01861).
- A model is checked when it is loaded, and a key it does not read is refused with the keys it takes (`filters`
  written on a measure would otherwise filter nothing). Measures, dimensions and modifiers take a `description`.
- A row of a fact of intervals holds on every day it touches (a stay from 23:00 to 01:00 holds on two days); `read:
  closing` reads the rows that still hold at the end of the day, `opening` those at the end of the day before.
- A fact's `date` column holds dates or timestamps. The dates a query can need are compared with the column itself,
  so an index, a partition or a row group outside them is skipped.
- The engine keeps no state between calls and holds no connection.
- A huge table can be read only for a period: `events: {table: events, date: event_time, needs_period: 92}` refuses a
  request that reads it without `period`, or with one longer than 92 days (`true`: any length), and says why.
- `round(x, n)` in a formula rounds as a measure's `round: n` does, the same on every database: a half away from zero, also
  a double that stands a last digit off one (2.715 is stored as 2.71499…: 2.72). `floor`, `ceil` and `trunc` of a model's
  formula read such a value as the whole number it stands for. In the SQL of a column they are the database's.
- Without `as_of` a request is answered as of yesterday: today is not complete. A model whose data arrives later
  says so with `as_of_lag: 2` (days).
- A fact that loads later than the others says so with `watermark` (Rill's watermark, SQLBI's `DatesWithSales`):
  `ad_spend: {date: day, watermark: true}` (the day of its latest row) or SQL over its table
  (`watermark: "max(loaded_at) - INTERVAL 1 DAY"`), read in the same statement. Where that day comes before `as_of`,
  it is what `as_of` is for the fact, in every rule: its windows, states, shifts and life windows stop there, the
  cells of a cohort triangle are lived by it (so `survival`, `projected` and `complete` do not take the days not
  loaded for customers lost), `{as_of}` in a condition is that day, a forecast starts after it and a series ends on
  the last period whole by it; and its measures are empty after it, not 0: ROAS on a day whose spend has not loaded
  yet is empty, while revenue there has its value (note `WATERMARK`). `watermark: true` at the top of a model does it
  for every fact: "as of the end of the data".

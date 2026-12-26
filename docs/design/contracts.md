# Design: contracts of metrics on live data

The code is `src/maratus/contracts/`,
run by `engine.contracts(...)` and the command `contracts`; the tests are `tests/test_contracts.py`.

The engine already checks a model in three ways: `check` (the tables against the model: columns, types, keys repeated,
references without a row), `reconcile` (controls written by hand) and `invariants` (two requests whose answers must
agree). The item asks for something else: run against production data, unattended, and when something fails, say which
measure, which cells, which rows, and why.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| dbt data tests | `unique`, `not_null`, `relationships`, `accepted_values` on a model's columns; `severity: warn \| error`, `warn_if` / `error_if`; a test's result is `pass`, `warn`, `fail` or `error`; `store_failures` keeps the failing rows; `where` narrows a test to recent rows | the vocabulary: the statuses, warn against fail, the failing rows kept in the report, a bound on the rows read |
| dbt source freshness | `loaded_at_field`, `warn_after` / `error_after` | built later (below: "After the contracts") |
| MetricFlow validations | parsing, semantic and data-platform validations: the model's objects exist in the warehouse | what `check` already does when a model is loaded and against the tables |
| Dagster asset checks | a check returns `passed`, a `severity` (`WARN`, `ERROR`) and metadata (numbers); a blocking check stops what depends on the asset | the report's shape: per check a status, its numbers, its time; an orchestrator calls the command and reads the exit code |
| Snowflake data metric functions | `DUPLICATE_COUNT`, `NULL_COUNT`, `FRESHNESS`, `ROW_COUNT` on a schedule, results in a table | a duplicate count per key, bounded by the dates checked |
| Great Expectations, Soda | expectations / checks per column and table, `row_count`, `duplicate_count`, `missing_count`, reference checks | the same checks of a table's keys and references, named by what they protect |
| Monte Carlo, Metaplane | monitors learnt from history: freshness, volume, schema, field distributions | no state is kept: the previous runs' reports are the history the caller keeps; the volumes learnt from them (15 Dec 2026, below) |

They all watch tables and columns: a key that repeats, a column with nulls, a table that stopped growing. None says what
that does to a number someone reads. Here every contract is named by a measure's meaning, and a failure is reported in
the measure's cells: "revenue of 2 March counts the order 159 twice: 41.50 too much", not "orders.order_id: 1 duplicate".

## Which contracts there are

Five kinds. The first three are the model's assumptions about the data (what its measures take for granted); the last
two are about the measures' numbers.

| kind | name | status when broken | what it reads |
|---|---|---|---|
| `key` | `key of T is unique` | fail | every table with a `key` in `tables` (a fact's table too: `orders: {key: order_id}`) and the entity's table, bridges left out. A table only facts are on (nothing joins to it) is read in the days checked; a table something joins to, whole |
| `references` | `rows of F find T` | warn | every fact (not one of intervals) and every table on its way to a dimension, not through a bridge: the rows whose column finds no row of T, in the days checked |
| `future` | `no rows of F after D` | warn | every fact of dated rows (not of intervals): rows dated after today (the model's zone) |
| `reported` | `reported days of F unchanged` | fail | each fact's base measures by day, in the days checked, against the numbers of a previous run's report; needs that report |
| `invariant` | the names of `invariants` (`total = groups by channel`, `month = sum of day` ...) | fail | the model-wide invariants, as `invariants` runs them, with the two the item names: `share of all = 1 by d` and `D7 <= D30` |

Why these statuses:

- A key that repeats counts rows twice: in a fact's table, every measure of the fact; in a table facts join to, every
  answer by a dimension on it (a fan-out). The numbers are wrong: fail.
- A reference that finds no row is what the model says happens (SEMANTICS: such rows form the empty group of the
  dimensions on that table, `check` notes them): the numbers are right by the model's rules, and worth a look: warn.
- A row dated in the future may be a typo of a year, a time zone read wrong, or a plan made in advance (a budget's
  rows): warn. Rows dated between as_of and today are the lag the model expects (`as_of_lag`), not checked.
- A day that was reported and has changed since: late rows, deleted rows, a reload. The numbers someone read and
  wrote down are not the numbers now: fail.
- An invariant that does not hold is two answers of the engine that disagree: fail.

Which are contracts and which are diagnoses (the brief's question): the four causes are each a contract of their own,
because each can be broken without breaking any invariant: a repeated fact row adds up the same way in every breakdown,
an orphan lands in the empty group and the groups still add up, late rows change a day consistently. Only a repeated key
of a joined table also breaks an invariant (`total = groups by channel`: the groups add up to more than the whole), and only
for an engine without a data profile: one that knows of the repeat reads the table one row per key (safe-join.md), and the key's
contract fails without a cell.
What runs only after a failure is the diagnosis: the cells and the amounts (below), which cost one or two requests each,
and the link from a failed invariant to the broken assumption that explains it.

The two new invariants check the engine, not the data: `share of all = 1 by d` asks each additive measure's
`m / nullif(m@total(d), 0)` by d and adds the shares up (a fan-out does not break it: `@total` reads the same joined rows,
so the shares of a fanned-out breakdown still add up to 1; `total = groups` is the one that sees it); `D7 <= D30` asks
each count and distinct count `@D7` and `@D30` by cohort month (a sum may hold negative values, so it is not checked),
in the months where `complete(m@D30)` is true: a month lived in part counts in `@D30` only the cohorts old enough for
30 days and in `@D7` more of them (PARTLY_LIVED), so it would compare other customers. The first run on REES46 compared
April 2020 as of 30 April that way and failed (`@D7` 188 796 items against `@D30` 9 455, the cohorts of 1 April only);
the invariant was wrong, not the engine, and the test of a month lived in part came from it.

## What a failure says

Every contract reports its numbers (`numbers`), and when it is not `pass`:

- `cells`: the measures and the cells of their answers that the cause changes, each with its value now, the part of it
  due to the cause, and the value without the cause where one is defined. The parts are counted by the engine itself,
  on the same model, over the rows the cause touches (the fact's table read as a subquery of those rows): the same
  dates, zones, conditions and joins as every answer. Only measures whose cells add up (a sum, a count) get cells; a
  distinct count, a minimum and a maximum are not changed by a repeated row, the others (an average, a quantile) are
  changed by an amount not given: a note says so.
  - `key` of a fact's table: per measure of the fact, per day, the part counted by the copies beyond the first of each key;
  - `key` of a joined table: per measure of a fact that reaches it, per value of each dimension on the table, the part
    read through a repeated key (a row counted once per copy), and how much more than once in all;
  - `references`: per measure of the fact, per day, the part in the empty group;
  - `reported`: per measure, per day changed, the value then, now, and the rows of the fact that day then and now.
- `rows`: the rows behind it: the keys repeated (with their copies and first date), the values that find no row (with
  their rows), the days in the future (with their rows), and for a changed day the first rows behind the cell
  (`drill.py`, as `engine.rows` gives them).
- `diagnosis`: plain sentences. A changed day: "3 rows more than at the last run: late data", "2 rows fewer: rows
  deleted", "as many rows, other values: rows changed, or a table its value reads". A failed invariant `total = groups
  by D`: the broken `key` contracts on the way from the measure's fact to D's table, the cells by D, and whether the
  repeated keys explain the whole difference ("explain 41.5 of 41.5"). An invariant no broken assumption explains:
  "no contract of the data explains it: the engine's two answers disagree; report it with the two requests".

## The surface

- Python: `engine.contracts(con=None, request=None, previous=None, only=None, measures=None, sample=None,
  budget=None, today=None, shown=10)` returns a `Contracts` report: `ok`, `status`, `results`, `str(report)` as text,
  `report.json()` and `report.to_dict()`.
- Command: `python -m maratus contracts MODEL DATABASE [--request JSON] [--previous FILE] [--out FILE]
  [--only TEXT] [--measures M,...] [--sample N] [--budget SECONDS]`. The text on stdout; the JSON report written to
  `--out` (`-`: the JSON on stdout instead of the text). `--previous` names last run's report; a file that does not
  exist yet is the first run (noted, `reported` skipped), so cron runs `--previous r.json --out r.json` every night.
  Given again, it names older reports too: the history the volumes are learnt from (the newest is compared).
- Exit code: 0 when every contract is `pass`, `warn` or `skipped`; 1 when one is `fail` or `error` (a statement that
  failed, a request refused); 2 when the model cannot be loaded or the request is refused, as the other commands.
- The engine keeps no state and runs no scheduler: cron, Dagster or Airflow run the command (or the method) and keep
  the report. In Dagster an asset check returns `AssetCheckResult(passed=report.ok, metadata=report.to_dict())`.

The JSON report (`format: 1`):

```json
{"format": 1, "model": "shop", "database": "duckdb", "engine": "0.0.1",
 "started": "2026-12-14T03:00:00+00:00", "seconds": 4.2, "today": "2026-12-14", "as_of": "2026-12-13",
 "period": ["2026-09-15", "2026-12-13"], "status": "fail", "counts": {"pass": 40, "warn": 1, "fail": 1},
 "notes": ["the rows dated 2026-09-15 to 2026-12-13 only (period)"],
 "contracts": [
   {"name": "key of orders is unique", "kind": "key", "status": "fail", "seconds": 0.02,
    "numbers": {"rows": 1210, "keys repeated": 1, "extra rows": 1},
    "cells": [{"measure": "revenue", "keys": {"day": "2026-11-02"}, "value": 1234.5, "part": 41.5, "cause": "counted again", "expected": 1193.0,
               "rows": null, "behind": []}],
    "rows": [{"order_id": 159, "copies": 2, "first day": "2026-11-02"}],
    "diagnosis": ["1 key of orders repeats (1 row too many): every measure of orders counts such a row once per copy"],
    "notes": [], "problems": []}],
 "reported": {"orders": {"first": "2026-09-15", "last": "2026-12-13", "as_of": "2026-12-13", "fingerprints": {"revenue": "3f2a..."},
              "days": {"2026-11-02": {"rows": 14, "revenue": 1234.5}}}}}
```

`reported` is what the next run compares with: per fact (a fact dated by another of its dates is its own entry,
`orders__refunded`), per day of the days checked up to as_of, the rows and each base measure's value, and a
fingerprint of each measure's definition (its fact, aggregate, value, condition, date and reading).

## Bounds

A run on a big model and big tables must have a known cost. Three bounds, each said in the report's notes when it cuts:

1. **The days checked: the request's `period`** (`--request '{"period": "last 90 days"}'`), up to as_of. The facts'
   keys, references and reported days read only the rows dated in it, and the invariants are asked in it (as
   `invariants --request` does). A table something joins to is read whole (a dimension's keys are all joined). Without
   `period`, all days up to as_of. The recommended nightly run: the last 90 days; a weekly one, everything. An
   invariant of a rolling window (`year = last(1, year) by year`) reads back before the period, as the engine's
   windows do: on REES46 it is the slowest contract (`bench/store/README.md`).
2. **A sample of cells:** `sample` (the invariants' "total = groups" by N of the model's dimensions, the same ones every
   run) and `measures` (only these measures in the invariants and the reported days); `shown` (10) cells and rows per
   contract in the report.
3. **A time budget:** `budget` seconds. The contracts run in a fixed order, the cheap ones first (keys, references,
   future rows, reported days, then the invariants); one that would start after the budget is spent is `skipped`, with
   a note. A statement already running is not cut (the engine holds no connection of its own to cancel it): the
   budget is checked between statements.

## Numbers without false alarms

- Values compared between runs (`reported`) and the parts of a cause: equal within a relative 1e-9 (sums of the same
  doubles in another order), never by their last bit; counts exactly. The invariants keep their 1e-7.
- A day is reported once as_of has passed it: days after the previous run's as_of are not compared (they were not
  complete then), days outside either run's period are not compared.
- A measure whose definition changed between the runs (another fingerprint) is not compared: a note names it.
- The reported days read the rows, never a rollup: a rollup built before late rows came would hide them.
- Not compared: measures of facts of intervals (a row's end is filled in when it ends: a state changes by design), a
  measure whose condition reads `{as_of}`, a funnel's steps, nested and derived measures (their base measures are).

## Refused or noted

- The request takes `period` and `as_of` only: a filter, a breakdown or measures narrow an answer, not the data's
  contracts; refused with that reason.
- A previous report of another model or another format: noted, `reported` skipped. A first run without one: `reported`
  skipped with a note, and its numbers saved for the next.
- A cause whose part cannot be counted (a measure the engine cannot ask by day, a fact read through a role of its own
  table): the contract keeps its status and numbers, and a note says which cells are not given.

## After the contracts

The four items the first version left out, each asked by a model's key or by
the reports the caller keeps; a model without those keys runs as before.

| tool | what it has | what we took |
|---|---|---|
| dbt source freshness | `loaded_at_field` (a timestamp column, UTC); `freshness: {warn_after: {count, period}, error_after: ...}`, `period` minute, hour or day; `max(loaded_at_field)` against the current time; no `loaded_at_field`, no freshness | the keys and their values as dbt writes them, on a fact; the age from the run's start |
| dbt `relationships` test | per column, `severity: error` by default, `warn` to soften | a key per table: `orphans: warn` (the default, as before), `fail`, or `accept` |
| Monte Carlo volume monitors, Elementary's `volume_anomalies` | thresholds learnt from the table's own history; Elementary: a z-score over a training period, `anomaly_sensitivity` 3, `seasonality: day_of_week` | the history is the daily rows the caller's previous reports hold; a robust score against the same weekday (below) |
| statistics | the modified z-score (Iglewicz and Hoaglin), 3.5; a seasonal naive forecast (the same weekday a week before) | the threshold, and the level of a day |

### Late rows (`loaded_at`)

A fact's `loaded_at` is the time its rows were loaded: a column of its table, or SQL over it (dbt's
`loaded_at_field`), a timestamp in UTC (dbt's convention; a column of `zoned` is an instant and is read as one). With
it, `reported` tells the rows that came late from the others: a day changed since the last run is looked at again
through the rows loaded after that run started (the previous report's `started`). The cells get the part of each
measure those rows make (counted by the engine over just those rows, as the other causes) and their number; the rows
shown behind a cell are the late rows themselves; the diagnosis says "N rows of D were loaded after the last run (…):
late data". A day that changed with no row loaded since is a change of rows already there (or a deletion), and says so.

"After the last run" is `loaded_at >= ` the second the run started, written by the dialect (`wall_clock` for a time
without a zone, `instant` for an instant): a TIMESTAMP literal on DuckDB, PostgreSQL, Trino and SQL Server; on Oracle
`TO_TIMESTAMP` with its format (a cast would read the session's NLS format; the Oracle rule that writes a text cast to
a time as a literal missed DuckDB's TIMESTAMP, which sqlglot reads as TIMESTAMPNTZ, and takes it now); on ClickHouse a
`DateTime64` in UTC, the type a time without a zone is held in there (a cast to `DateTime` would read it in the
server's zone). A row loaded within that second, before the run started, counts as late: a second is the precision
every database's literal shares.

### Freshness (`freshness`)

`freshness: {warn_after: {count: 12, period: hour}, error_after: {count: 1, period: day}}` on a fact, one or both
limits. The contract `rows of F are fresh` (kind `freshness`) reads the time of the fact's latest row: `max(loaded_at)`
with `loaded_at`, else the end of the last day with rows up to today (the fact's date; a row of a day is all one knows
of that day's load, and the day is taken as loaded by its end, in the model's zone). Its age is the run's start minus
that time: past `error_after` the contract fails, past `warn_after` it warns, else it passes; no row at all fails. The
numbers: the latest time, the age in hours, the limits. Not bounded by `period`: the latest row is the table's.
dbt computes no freshness without `loaded_at_field`; here the date stands in, so a model with only dates can say
"no orders for 3 days" (the choice below).

### Orphans (`orphans`)

`tables: {agencies: {key: agency_id, orphans: fail}}`: what the contract `rows of F find agencies` says when rows
point to a key the table does not have: `warn` (the default: the model's rule puts them in the empty group, SEMANTICS),
`fail` (they must not happen: the measures' empty group is a bug of the load), `accept` (they are expected: the
contract passes, with its numbers and a note saying the model accepts them). On the table the rows point to, so every
fact reaching it is judged alike; a role (`acq_agencies`) is an entry of its own and says its own.

### Thresholds learnt from previous reports (`volume`)

`previous` takes several reports (the command: `--previous` given again), the newest compared by `reported` as before.
The history of a fact is the rows per day the reports hold (`reported[F].days`; a day in a report's days checked with no
entry had no rows; the newest report's number of a day wins). The contract `volume of F as learnt` (kind `volume`)
judges each day checked now that no report had complete (after the newest previous as_of) against the 8 weeks of
history before it:

- the level is the median of the same weekday in those weeks (a seasonal naive forecast, robust to one bad week);
- the spread is 1.4826 times the median absolute deviation of every history day's distance from the median of its
  own weekday's other days (the residuals of the same forecast in the history: a weekend's lower volume is the level,
  not noise);
- the score is (rows − level) / spread; above 3.5 or below −3.5 (Iglewicz and Hoaglin's modified z-score) the contract
  warns, with the day, its rows, the level and the band (level ± 3.5 spreads). A day with no rows is 0 rows: the most
  common incident (a load that did not run) is the plainest to see, unless the history itself moves a lot: the shop's
  orders (about 50 a day, rising then falling) give a spread of 15 on 15 April, and a day without rows there scores
  -3.3, inside the band.
- Fewer than 4 weeks of history: skipped, with a note (how many days there are); a spread of 0 (the same count every
  day) judges nothing either.

Warn, not fail: an unusual volume is a question (a sale, a holiday), not a wrong number; the other contracts say
whether the numbers are wrong. The false-alarm rate, measured on generated data (`tests/test_contracts_after.py`
holds the generator; 7 000 days per cell, a day of the same distribution as its history judged):

| history | daily rows | weekly pattern | false alarms | a day with 30 % fewer rows caught | 50 % fewer | twice as many |
|---|---|---|---|---|---|---|
| 8 weeks | Poisson 20 | none | 0.27 % | 1.5 % | 4.1 % | 59 % |
| 8 weeks | Poisson 200 | none | 0.27 % | 63 % | 99.9 % | 100 % |
| 8 weeks | Poisson 5 000 | none | 0.24 % | 100 % | 100 % | 100 % |
| 8 weeks | Poisson 200 | weekends 0.6 | 0.43 % | 56 % | 94.5 % | 100 % |
| 4 weeks | Poisson 200 | none | 0.64 % | 51 % | 97 % | 100 % |

A score against all days alike (no weekday) flags every weekend of a shop with a weekly pattern; against the same
weekday alone (its own spread from 8 values) it gives 5 % false alarms: hence the level from the weekday and the spread
from all days. With 4.5 instead of 3.5 the false alarms fall to 0.03-0.3 % and the 30 % drop of 200 rows a day is caught
30 % of the time instead of 63 % (the choice below).

## Not built

- Thresholds of the measures' values (not only of the rows): the reports hold each base measure by day too; the same
  method would apply, with more false alarms (a sum varies more than a count).

## Choices left open

1. Orphans warn, not fail (dbt's `relationships` fails by default). Built: warn, as `check` notes them and SEMANTICS
   defines the empty group. The other option: fail, with a model key to accept them per join.
2. Rows in the future warn. Built: warn (plans and budgets are dated ahead). The other option: fail for facts without a
   model key saying they hold plans.
3. A skipped contract (budget) exits 0. Built: 0 with a note (dbt's `skip`). The other option: exit 3, "incomplete".
4. Freshness without `loaded_at`. Built: the end of the last day with rows stands in. The other option:
   dbt's, no freshness without a load time (a model key refused).
5. Orphans per table. Built: `orphans` on the table pointed to. The other option: per join, as dbt's
   `relationships` is per column (a join's value would become a mapping).
6. The volume threshold. Built: 3.5 (Iglewicz and Hoaglin), about 0.3 % false alarms a day with 8 weeks
   of history. The other options: 4.5 (0.03-0.3 %, half the 30 % drops missed), or a model key per fact.

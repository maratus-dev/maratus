# Design: the previous row, ranks within a group, calculations in subtotal rows

The rules are in SEMANTICS.md (section 1, the previous row of a fact; section 5, "Calculations over
the answer"); the keys in docs/reference.md (`previous` of a fact, `formulas`); docs/formulas.md, "Formulas in a request" and
"States and intervals". It extends docs/design/cumulative-and-payback.md (`running`, `first`,
`rank`, `payback`).

The need: reports that rank within a group, keep running sums per item, compare a month
with the one before and after; the subscriptions pack read `previous_mrr` from a column computed upstream.

## How others do it

Two different things go by "the previous row": a row of the **answer** (the month before in a report) and a row of the
**data** (the customer's subscription before this one).

| source | previous / next row of the answer | rank within a group | previous row of the data |
|---|---|---|---|
| SQL | `lag(x)`, `lead(x)` over the result | `rank() OVER (PARTITION BY ...)` | `lag(x) OVER (PARTITION BY entity ORDER BY date)` on the table |
| DAX visual calculations | `PREVIOUS(x, [steps], [axis], [orderBy], [blanks], [reset])`, `NEXT`, `OFFSET` | `RANK([ties], [axis], [orderBy], [blanks], [reset])`, `reset` = `LOWESTPARENT` ranks among siblings | `OFFSET(-1, ..., PARTITIONBY(entity), ORDERBY(date))` in a calculated column |
| Tableau table calculations | `LOOKUP(x, -1)`, `PREVIOUS_VALUE`, "compute using" a dimension | `RANK(x, 'asc'|'desc')` with "compute using" / "restarting every" | a LOD or prepared upstream |
| Looker table calculations | `offset(col, -1)`, `offset_list` | `rank(value, expression)` | derived tables (SQL) |
| Malloy | `lag(expr, offset, default)`, `lead` in `calculate:` | `rank()` with `partition_by` in `calculate:` | `calculate:` over a nested query |
| dbt mrr-playbook | — | — | `lag(mrr) over (partition by customer order by date_month)` as `previous_month_mrr`, then `case` for new, expansion, contraction, churn, reactivation |
| ChartMogul | — | — | movements of a customer's MRR from the change before: new, expansion, contraction, churn, reactivation (a customer who churned and comes back) |

Every tool computes the answer-row functions after the aggregation over the rows of the result, in the direction of
one axis and separately for the values of the others (DAX's axis and reset, Tableau's compute using and restarting
every). Empty rows count as rows in DAX's matrix only when shown (`blanks`); SQL's LAG sees only the rows present.

## What we took

1. `previous(x)` and `next(x)` over the rows of the answer, along the same key as `running` and `payback` (the step of
   life wherever it stands in `by`, else the finest date, else cohort key: "Along which key" below), separately for each value of the other keys:
   DAX's PREVIOUS / NEXT with the default axis and reset. With filling (the default) every period of `period` has a row,
   so the previous row is the period before; with `"fill": false` it is the previous period with data, as SQL's LAG
   over the result does. One step only: `previous(x, n)`
   waits for a model that needs it.
2. `rank(x, key, ...)`: the rank among the rows with the same values of the named keys of `by`, as `PARTITION BY` and
   DAX's `PARTITIONBY` (a name not in `by` is refused, not ignored). `rank(x)` keeps its meaning (within the date or
   step it goes along). `rank(-x)` ranks the smallest first (Tableau's `'asc'`) without a second keyword. Only `rank`
   takes keys: `running` and the others always go along one key separately for the others, which is what every other
   tool's default is; a `running` that restarts on fewer keys waits for a model.
   Now `rank(x, all)` ranks over every row of the answer, and `rank(x)` by a date alone does too: it
   restarted on its only key, 1 in every row, with no word of it. The same with keys the date tells: by month and its quarter (or its
   number in the year) a month is alone in its month, so the months rank against each other (since the evening of 23 Dec by quarter and month too: "Along which key"). DAX's `RANK` has one partition over the whole
   relation unless `PARTITIONBY` names columns, and its ties `SKIP` by default, as here. `rank(x)` with another key
   beside the date keeps its meaning (the answers of existing requests). `all` with a key is refused: they contradict.
   Rows `fill` adds are ranked by their value (a sum's 0), as a visual's shown rows are; an empty value has no rank,
   as before (DAX ranks a blank, `RANKX` as 0: here an empty value is not known, not small). The word was dropped by
   the SQL parser before (`rank(x, all)` was `rank(x)`, `running(x, all)` was `running(x)`): the others refuse it now.
3. Subtotal rows compute every calculation over the rows of their own level, as Power BI's matrix computes a visual
   calculation at each level of the hierarchy. A rank there leaves out the level's own dimension (the last of the
   level's `by`) and the ones it adds up: a category's subtotal ranks among the other categories (DAX's `LOWESTPARENT`, SQL's `rank() over (partition by grouping(...), case when grouping(class) = 0 then category end)`). `running`, `first`, `previous`, `next` and `payback` are computed
   in a level that still has the key they go along (a month's subtotal over channels), empty with a note in one that
   does not; the totals row stays empty, with a note, as before.
4. A fact's `previous: {name: expr}`: the value of the entity's row before this one among all the fact's rows, by date
   then `time`. It is the data's previous row, not the answer's: it is computed on the whole table before any condition
   (SQL's LAG over the table, the playbook's `previous_mrr`), so a filter of the request never changes which row is the
   previous one, and measures read it as a column. The subscriptions pack reads its movements from it instead of a
   column computed upstream, and gets reactivation (ChartMogul): a row after a gap that follows a row with MRR.

## Decisions

- `previous` and `next` are written as `max(x) OVER (... ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING)`, not `lag(x)`:
  ClickHouse's `lagInFrame` returns the type's default (0) where there is no row, its `max` over no rows is NULL.
- The fact's previous row is computed with the same frame (`max(expr) OVER (PARTITION BY entity ORDER BY date, time
  ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING)`), in the relation every reader of the fact uses (`fact_select`), so no
  other request changes. A row without an entity gets none. Rows of an entity at the same moment are in no defined
  order: `check` says when there are some, and a finer `time` orders them.
- A name of `previous` may not be a column its own expression reads (`mrr: mrr`): a measure reading `mrr` would not
  say which one it means. Give it a name of its own (`previous_mrr`).
- The pack's movements follow ChartMogul: new MRR is the customer's first MRR, so the first paid row after a free trial
  (MRR 0) is new, on the day the trial ends or later, and a trial turning paid on the day it ends is no churned
  customer; reactivation is MRR after a gap that follows a row with MRR. Only the row just before is read: a customer
  who left, came back on a trial and then paid is new again (ChartMogul would say reactivated); reading "had MRR ever
  before" would need a running value of the entity's earlier rows, which no model has asked for.
- CAC payback in the acquisition pack is a saved request (`cac_payback`), not a measure: `payback` goes along the rows of
  an answer, so it needs a breakdown by step of life; a measure that is a payback per cohort whatever `by` is is left open.

## Restarting on fewer keys, n rows away, the next row of a fact

The need: one report keeps a running sum per item over days, another asks a running total per category over
months and items, which goes along the months *and* the items of a category; a year over year compares with the row
twelve months back; a subscription's movement needs the plan it was followed by.

| source | restart on fewer keys | n rows away | the next row of the data |
|---|---|---|---|
| SQL | `PARTITION BY` the keys named, `ORDER BY` the others | `lag(x, n)`, `lead(x, n)` | `lead(x) OVER (PARTITION BY entity ORDER BY date)` |
| DAX visual calculations | `RUNNINGSUM(x, [axis], [orderBy], [blanks], [reset])`: `reset` by a column (or `HIGHESTPARENT`, `LOWESTPARENT`) | `PREVIOUS(x, steps)`, `NEXT(x, steps)`, `OFFSET(n, ...)` | `OFFSET(1, ..., PARTITIONBY(entity))` in a calculated column |
| Tableau | "compute using" several fields, "restarting every" one | `LOOKUP(x, -n)` | prepared upstream |
| Looker | `running_total` over the result's rows (no restart) | `offset(col, -n)` | derived tables |
| Malloy | `partition_by` in `calculate:` | `lag(x, n)`, `lead(x, n)` | `calculate:` over a nested query |

What we took:

1. `running(x, K1, ...)`, `first`, `previous`, `next` with keys of `by` after x restart on those keys only (SQL's PARTITION
   BY, DAX's reset by a column); the rows are ordered by the key they go along, then by the other keys as they stand in
   `by`, empty last (DAX's axis over several columns, SQL's ORDER BY over the rest). Naming the key they go along is
   refused: it would restart on every row. Without keys nothing changes (every other key is a restart).
2. `previous(x, n)` and `next(x, n)`: n rows away in that order (DAX's steps, SQL's `lag(x, n)`), n a whole number from 1
   to 1000, before the keys: `next(x, 2, category)`. Written as `max(x) OVER (... ROWS BETWEEN n PRECEDING AND n
   PRECEDING)`, as one step was (ClickHouse).
3. A fact's `next: {next_plan: plan}`: the entity's next row, as `previous` is the row before (SQL's LEAD over the
   table). The key was called "following" before, since a fact of intervals took `next` (its row holds until
   the next row with the same value); that one is `until_next` now, and the pair is `previous` and `next` everywhere.

With these, the restriction of point 2 above ("only `rank` takes keys") is gone.

## Along which key

The rule was "the first date or cohort key of `by`", so the order of the keys made the number. By `[year, month]` `running(revenue)` went along the
years, each month a series: the month itself, called a running total; `previous`, `next` and `zscore` were empty; a forecast of two months added two years of rows.
By `[month, year]` the same words started again each January. Nothing said so. Found while `streak` was built.

| source | `[Year, Month]` on the rows | restart |
|---|---|---|
| DAX visual calculations | `RUNNINGSUM(x)`, `PREVIOUS(x)` go along the whole axis, over New Year; `RESET` is `NONE` by default | asked: `HIGHESTPARENT`, `LOWESTPARENT`, a column |
| Tableau | "Table (down)" goes over the panes | asked: "Pane (down)", "Restarting every Year" |
| SQL | `ORDER BY month` | asked: `PARTITION BY year` |

1. **The finest key of the date is the one they go along; a key it tells is its label.** Same rows, same numbers: by month, by year and month, by month and
   year, by quarter, year and month. It holds for `running`, `first`, `previous`, `next`, `payback`, `zscore`, `anomaly`, `expected`, the forecasts and backtests, `streak`; for
   `average` (its cohorts' labels) and for `survival` and `projected` (the finest cohort). An hour tells its day, so the running sum of `[day, hour]` goes over
   midnight, where it was refused.
2. **A restart is a word**: `running(x, year)`, `running(x, day)`. It existed; along the first key it was refused for the year itself.
3. `rank(x)` ranks within the date: with labels alone beside it a period would be the only one of itself, so the periods rank against each other, by `[quarter, month]` as by
   `[month, quarter]`. The place in the quarter is `rank(x, quarter)`. (Earlier the same day `[quarter, month]` was left as it was: the order of `by` made the difference.)
4. **The rows' own date before the cohort's.** By `[cohort_month, month]` a running sum goes along the months of each cohort in either order; it went along whichever stood first.
   The rule (a step of life wherever it stands: the order of `by` is about how rows are shown, not what they mean) taken to the other keys.
5. **Week and month cut each other**: neither is the finest. Refused, as a series over pieces of weeks is no series anybody asked for; a `rank` goes within both.
6. **A year and a month number name a month.** By `[year, month_of_year]` everything is as by `[year, month]`: the same rows, the same numbers. So with `day_of_month` in a month or a
   week, `day_of_week` in a week, `hour_of_day` in a day, and with three keys (`year`, `month_of_year`, `day_of_month`): wherever no longer period holds two of the finer ones with one
   number. DAX and Tableau, whose year and month are often such numbers, go from December to January there. Until the evening of 23 Dec 2026 each month number was a series over the
   years: "the same month a year before" has its own word (`x@shift(-1, year)`), and by name it is `previous(x, month_of_year)`. The date is computed from the two (`calcs_along.start_t`) and written into the
   windows. A forecast adds the rows to come by the same two keys, over New Year too. A part that names no period (`day_of_week` by month) is a key of its own: the Mondays of
   the next month, with the note `SERIES_PER_PART`.
7. Whole is asked of the key they go along: July is whole in a year that is not.
8. In the groups of a nested measure they go along the key of `per`, over the answer's longer periods. Under a window over dates on the nested measure, or a shift that cuts the
   groups, they are refused (they were computed over the wrong key).
9. **Two steps of one life** follow the same rule. By `[life_quarter, life_month]` a calculation goes along the months, the quarter a label; the first step of `by` was the key before, so
   `running(orders)` of one cohort gave 1206, 198 for 1206, 1404, and by `[life_month, life_quarter]` the right numbers. Which step tells which is read from the days: 30 days a month and 90
   a quarter, so a month tells its quarter, and a week (7) tells neither. Weeks and months of life cut each other as those of the calendar do: refused. Steps by the calendar are counted from
   the period the life starts in, so a month tells its quarter only beside `cohort_month` (or a finer cohort key). Of an axis the day tells the week; the hour counts from a moment and the day from a
   date, so an hour lies in two days. `fill` crossed the two steps and added rows of 0 no life has (the month 4 of the quarter 0); it adds the pairs a day of life has.
10. SQL read into a request (`difference_sql`, the PostgreSQL endpoint, drafts) follows: `PARTITION BY year ORDER BY month` is `running(x, year)`.

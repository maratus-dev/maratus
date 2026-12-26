# Design: the moment a state is read at

Built for the analysts' second round on states. The rules are in SEMANTICS.md, section 10; the keys in docs/reference.md. The rest
of states is in `docs/design/intervals.md`.

## What others do

| question | DAX / SQLBI | MetricFlow (dbt) | Cube, Looker, Malloy | what we took |
|---|---|---|---|---|
| the state just before an event (the plan a cancellation left) | `LASTNONBLANK` or `CALCULATE(..., Date < t)` by hand | an SCD2 join is `valid_from <= metric_time < valid_to`; nothing for "just before" | none | a key of the dimension, `before: true`: F < t ≤ T, the same pick of a row when several hold |
| the time a row of ends is labelled at | the date a measure is counted on (a relationship to the end date, `USERELATIONSHIP`) | the measure's `agg_time_dimension`: an end counted on its end date joins the SCD2 table at that date | the row's time | an end reads a dimension of a state when the row stops holding (it was read at F) |
| a value that depends on the day read (tenure, age, what is outstanding) | `SUMX(VALUES('Date'[Date]), ...)` with the date of the iteration, or `MAX('Date'[Date])` for the day of the period | none (a daily table upstream) | none (a derived table per day) | `{day}` in a measure's `expr`: the day read, or each day held |
| the start of a row as an expression | a calculated column | a dimension's `expr` may be SQL, `validity_params` on it | `sql` of a dimension | `from` is SQL over the fact's table, as `to` |
| rows a lookup in force finds nothing for | none (a blank) | none | none | `check` counts them per value, as it counts keys with no row in the joined table |
| a shift of a period cut by the end of the data | `DATEADD` moves the dates of the context: 1-3 December a month back is 1-3 November (to the month's end only when its last two days are in it); `PARALLELPERIOD` and `PREVIOUSMONTH` give whole periods | `offset_window` on the metric time | `@shift`-like offsets of a whole period | kept as `DATEADD` |
| rows after the end of the data | blank (any sum over no rows; SQLBI hides future dates with a `DatesWithSales` column) | no row (`fill_nulls_with` only if asked) | no row | not changed |
| a fact's own end of data | `DatesWithSales = Date <= MAX(Sales[Date])`, one per fact | none | Rill: `watermark`, SQL per metrics view (`MAX(__TIME) - INTERVAL 1 DAY`) | not built |

## Decisions

1. **`before: true` on a dimension of a state** reads the value just before the row's time: the span of the
   dimension (in force spans, one value each, the row started latest) with F < t ≤ T instead of F ≤ t < T. On the
   reading of a state at the end of a day nothing changes (the end of a day is already the moment just before
   midnight); at a time of day (`at`) it is the moment just before that time. A music service: cancellations by the plan
   they left, free 21 and paid 31, as the events' own `level` says; upgrades all from free (159).
2. **An end is labelled when it ends.** A row of a fact of intervals read as `ended` reads a dimension of a state at the
   moment it stops holding (the value of `to`, midnight after its `last_day`, the next row's `from`, midnight after the
   day of its `latest_end`, the earlier), not at its start: what ended it. `before` then gives its own value. A filter on such a
   dimension reads the same moment (it moves from the fact's rows to the instance, as for a state). A music service: the paid
   stretches of October end by a downgrade 37 times and by a cancellation 17 times (54 ends). This changes what an
   `ended` by a dimension of a state meant before (its value at the row's start): a model
   that wants the old meaning reads the row's own column, or uses `before` at the end. The SQL: two more columns and
   one more join in the fact's rows, only when an end reads such a dimension (other requests keep their SQL).
3. **`{day}`** in the `expr` of a base measure of a fact of intervals read `closing`, `opening` (the day read, after a
   shift), `each_day` or `average` (each day held, the rows read day by day, as the distinct count of each day is). Such a
   value is not a running total nor a sum of groups (it changes with the day). Refused at load elsewhere (`touching`, `started`,
   `ended`, an ordinary fact, a `where`): no single day to read. HR's average tenure on 31 December needs no snapshot
   table; a bank's outstanding principal is `amount - payments * date_diff('month', granted, {day})` on the loans in force.
   Written with `date_diff`, it runs on ClickHouse too (which subtracts no Date from a Date32).
4. **`from` is SQL** over the fact's table, as `to` and `last_day` are; a plain column gives the same SQL as before. The data
   start is the earliest value of the expression. `date` of an ordinary fact is SQL too now (decision 8).
5. **`check` counts rows with no row in force per value**, for a dimension of a state with `per` that a base measure reads
   (in its value or its condition): one note per fact, the count per value, the most first, ten named. The shop: GBP
   494 orders (no rate at all), EUR 8 (before its first rate). In the engine such a row's value is empty, with the note
   `NOT_IN_FORCE`; `check` says which values and how many before anyone asks.
6. **A shift of a row cut by `as_of`** stays as `DATEADD`: December read on 3 December is, a month back, the state on 3
   November (a music service 111, not 114). The close of the whole previous month in the current month is `PARALLELPERIOD`: a
   modifier of its own, `@parallel(-1, month)` now (docs/design/comparisons.md; a music service 114).
7. **Rows `fill` adds after `as_of`** (0 for sums and counts now): prior art is gathered above. A window and a state are empty there already.
   Decided: empty, as DAX. A row there that another measure's rows made is the same (a sum or
   a count without rows of its own is empty), when `period` or `cohort` reaches past `as_of`. The same without `period` too, one rule everywhere. Checked again against the others for a measure
   without rows in a row another measure made: DAX, BLANK (a sum of no rows; it has no `as_of`, so before it as
   well, where this engine says 0: inside the known days "nothing happened" is a fact); MetricFlow, no value (NULL)
   unless the metric says `fill_nulls_with: 0`, with `join_to_timespine` for the rows; Cube's client puts 0
   (`fillMissingDates`, on by default, `fillWithValue`) in every missing date of the date range, future ones
   too. So DAX and MetricFlow agree after `as_of`; Cube's client differs (0), having no day the data ends on.
   What stays as it was, each for its own reason: a row after `as_of` with rows keeps its values (`as_of` cuts no
   period by itself; a fact with a `watermark` is cut); a value broken down by fewer keys (`@total`) and a window by a
   cohort key keep their value there (they are not counts of that row's days; 9 Dec 2026); a state, a window over
   dates, a life window and a shifted measure were empty there already, by their own rules.
   Since 16 Dec 2026 no measure has a row after `as_of` (SEMANTICS section 2), so a row there is one `fill` adds,
   empty for every measure; a window by a cohort key after `as_of` is empty too.
8. **`date`, `dates` and `time` are SQL**: `date: coalesce(resolved_at, updated_at)`, as `from` is. MetricFlow's time
   dimension has an `expr`, Cube's a `sql`, LookML's `dimension_group` a `sql`: all three take an expression. No derived column of
   the fact's rows was made: every reader of a fact's date already asked `Fact.start` (since `from` is SQL), so `time` asks
   `Fact.moment` the same way, and the few places that named the column themselves (the order of `previous` and `next`, the
   starts of a funnel dated apart from its time) ask `written_at`. The value over columns of instants is a wall clock, as SQL in
   `to` is, but where the SQL is a moment by its form (`coalesce(a, b)` of two of them): that one is an instant (SEMANTICS section 15). SQL is not matched with the entity's anchor nor used by the dormant rows' shortcut,
   which compare names and not meaning. A condition on SQL cannot use partitions or the statistics of a file: the reference says so.
9. **`before` over days is before the day**. Where `from` is SQL of a day (`CAST(started_at AS DATE)`), a row starts at no
   known time, and compared with a time of day it holds from midnight: every prescription of a hospital found its own supply in force
   already, and there were no new users in any year (2, 6, 6, 9 and 4 are right). The moment is then the start of the row's day, for the start and the
   end of the interval alike: one moment, not one per side. DAX and MetricFlow leave it to the author (an SCD2 join compares the columns as
   they are); here `before` is the engine's word, and "just before a day" has one reading. The type of a bare column is not in the model, so it is compared as it
   is, and an engine that read the type says so (`COLUMN_TYPE`), with the SQL that makes it a day.

*Where this page names a bank and a music service without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*

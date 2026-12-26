# Design: hours and minutes as keys

The rules are in SEMANTICS.md, section 5 (the
key and what `fill` adds), section 8 (what is refused) and section 15 (the clocks that change); the words in
docs/reference.md (`by`, the notes). Tests: `tests/test_hours.py` (counted by hand),
`tests/test_hours_differential.py` (drawn, against the reference). `hour_of_day` is another key: 0 .. 23, the hours of
every day together (docs/design/date-parts.md).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| MetricFlow | `granularity: hour` (minute, second) of a time dimension, and a time spine per granularity, a table the user builds, that metrics are joined to | the names; the missing hours filled from a spine, which here is written in the statement |
| Cube | granularities `second`, `minute`, `hour` of a time dimension; only for a column of a timestamp type: "`DATE`-typed columns don't expose sub-day granularities" | the trap: a date by hour is a peak at midnight. The compiler does not see types, so it is said in a note |
| Looker | timeframes `minute`, `hour`, `hour_of_day` of a `dimension_group`, in the query's time zone | an hour is a timestamp, a part of the day is a number |
| DuckDB, PostgreSQL, Snowflake | `date_trunc('hour', t)` of a local time | the value of the key; the hour that comes twice in autumn is one value |
| DuckDB's blog on time zones | "the hour bin is two hours long" when the clocks go back; bins with the offset tell the two apart | the row is one, the note says it is two hours long |

## Decisions

1. **The value** is the start of the hour (minute): a timestamp without a zone, on the clock of the model's zone or the
   request's. Text sorts it, a chart's axis reads it, and cut to its day it is the key `day`.
2. **Whose moment.** The day is the one `day` reads, the hour the one `hour_of_day` reads: the row's `time`, else its
   date. A fact may be booked on another day than its time (a shop open past midnight): an hour cut from `time` alone
   would leave the hours of a day unequal to the day, and the two numbers would be shown side by side in one report.
3. **A date without a time** lies at 00:00. It is not refused: `orders` with a DATE beside `visits` by hour is a fair
   question of the day, and its rows are not lost. The answer says `HOUR_OF_DATE`; an engine with a connection has read
   the type of the column and leaves the note out for a timestamp. `hour_of_day`, in `by` or in a filter, has the same note (23 Dec 2026): 1.5
   million flights stood at hour 0 and the 23 other hours had a 0 that looked measured.
   A row with a date whose `time` is empty (a till that wrote none) is at 00:00 too, with `hour_of_day` 0: an empty hour
   would leave the hours of a day short of the day, and the clock of the date's column is another moment, which would mix
   two columns in one key. Only a row without a date has an empty hour. The same place is read by
   the hours of an axis (`account_hour`) and of a life window (`life(a, b, hour)`, `each(M)`): one rule, `placed_t`.
   **A window in hours is read by the time alone**. SEMANTICS contradicted itself: a row is at its `time`,
   but it had a cohort date only from the anchor's day on, by its `date`, so a sale at 01:30 booked on the day before was
   in the hours of an axis and not in the window. The others read the event's timestamp: Amplitude's retention by default
   ("a rolling 24-hour window ... when a user triggers the starting event"; calendar dates are the other choice, never
   both in one window), Mixpanel's ("Day 1 retention = 24-48 hrs"), Amplitude's funnels ("by rolling window, not by
   calendar date"). MetricFlow has one time column per event (`v.ds <= b.ds and v.ds > b.ds - interval '7 days'`), so
   it cannot meet the question; its conversion window reads that column on both sides. The `date` keeps what days are asked for: `as_of`,
   the fact's last day of data, `period` of the anchors.
   Nothing says how far a `date` is from its `time`, so a range on the date is no bound for such a window: where the two are different
   columns the rows are cut by the days of the `time` (`_Facts.times`), and a funnel's by the times of the rows
   its starts are dated with, from the first to the limit after the last (`near_starts_t`).
4. **The clocks.** 23 rows on the day an hour is skipped, for rows at instants (`zoned`): a 0 at 02:00 would say nobody
   came in an hour that was not. In autumn 24 rows, one of them two hours long, with `HOUR_TWICE`. Two rows with one
   value would break every reader that joins on the key; an offset in the value would make it another type on every
   database. A column without a zone is a clock nobody turns: 24 rows on every day.
5. **What `fill` adds**: every hour of the days of `period` up to the end of `as_of`, made of whole numbers, the days times
   the hours of a day, so no table is read. Up to now when `as_of` is today (`HOURS_SO_FAR`): a request as of today is
   legal, and 0 for the hours to come draws a fall. Above 10 000 rows (seven days of minutes, thirteen months of hours)
   nothing is added and `SPINE_TOO_LONG` says so, as for days: with a dimension beside it, every value has each of them.
6. **What follows from the rule is computed**: additive and distinct counts, ratios, trims, nested measures, funnels (by
   the first step's time), shifts by days or longer (the row moves by days and keeps its hour), `@delta`, `@relative_change`,
   `@before`, `@total(hour)`, totals, `having`, `sort`, `limit`, running, first, previous, next, rank, zscore, anomaly,
   expected; the rows behind a cell.
7. **What is read on days is refused by name.** A state at an hour would be read at the end of the day, 24 equal rows
   that look measured; a life window counts from a day; a window over dates ends at the end of the row's day and would
   count the evening in the row of the morning; `parallel` moves whole periods; a forecast fits seasons of days. Each
   has a meaning one can build (`docs/design/moments.md` already reads a state at an instant), and waits for a model
   that asks.
8. **A dimension of the model named `hour`** stays that dimension: models written before this key had one.
9. **A rollup** holds days: a request by hour reads the rows.

## Cost

20 million rows by hour on DuckDB, 4 threads (22 Dec 2026): `date_trunc` 0.15 to 0.23 s, the form that joins the day and
the hour 0.6 s. The first is written where the two are the same (one column, no shift, DuckDB); the second everywhere
else.

## Not built

- `second`, and steps of 5 or 15 minutes: no model asked. Both are a line in `CLOCK_MINUTES` and a name.
- A filter on `hour` as a range of timestamps (`period` from 09:30): `period` names days, `hour_of_day` the hours.
- Calculations by `[day, hour]` go along the hours, over midnight; `running(x, day)` starts again (refused before).
- A shift by hours (`shift(-1, hour)`): the previous hour is `previous(x)` over the answer's rows.

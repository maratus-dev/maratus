# Design: the time intervals hold

The rules are in SEMANTICS.md, section 10; the keys in docs/reference.md. Six of nine fields
of the survey of 22 Dec 2026 wrote the same SQL by hand for it: hours of stops inside a week, tickets open inside a month, runs of a job.

## What there was and what others have

- `read: each_day` cuts a row to the days of the answer, in whole days; hours were written in `expr` through `{day}` (`epoch(least(ended, {day} + 1) - ...)`),
  and overlaps were added with a note. A measure that subtracted the two columns gave a week 238 hours of a stop that held 39 of them.
- Looker's `dimension_group` of `type: duration` is the length of the whole row, rounded down in each; Snowflake's range relationship joins an event to
  the interval around it. DAX (`DATEDIFF` in an iterator over a filtered table), MetricFlow, Cube and Malloy have no word for the time inside a period or a union.
- Databases do: ClickHouse's `intervalLengthSum` (the length of a union), PostgreSQL's `range_agg` and `range_intersect_agg`. The half-open row
  `[from, to)` is SQL:2011's.

## Decisions

1. **The days are the state's.** A duration reads the same rows on the same days as `each_day` does (a shift, a cohort, days of life, an axis, a dimension of a
   state, `as_of`, a watermark), and only its weight differs: the seconds between the two moments, both cut to the days. So by day it adds up to the
   month, and an open row ends with the last day known, as `each_day` counts that day whole.
2. **`agg` says what is done with the times**: `sum`, or `max` for the longest. An average is refused: a mean of times cut to a week is no mean time to
   repair, which reads whole rows where they end.
3. **`unit` is the measure's unit**, the key a formula is checked by, not a second one. Required: a number of hours that reads as days is a silent error.
4. **`merge_overlaps: K` instead of a union of everything**: whose time is covered must be said (two turbines that stand for the same hour lose two hours).
   It is a distinct count of moments per K, so it is counted again in every row and total, and stored as an aggregate of its own (`covered time`): what the
   engine knows of sums (rollups, splits of a change, scaling a sample) does not take it for one. Per the entity it adds up over entities, so a sample scales
   it and `intervals` reads each entity's.
5. **Rows without a K are left out**, with a note, as the groups of a nested measure without a value of `per`: whether they overlap is not known.
6. **Whole seconds**, as a funnel's time to convert; the total is rounded to 9 places, so that 24 stops of 20 minutes are 8 hours for a guard that asks `>= 8`.
7. **Elapsed time** where `from` or `to` is an instant (section 15), days of 23 and 25 hours included; a `latest_end` and a day's midnight are read in the zone.

## The SQL

The fact's rows carry two whole numbers, the seconds from 1970 to their start and end; the state's CTE cuts them to the first and last day the row holds in its
piece. No date is compared with a moment (ClickHouse reads a date's midnight in the server's zone). A union is one window: in the order of the starts, each row
adds what lies after the latest end before it, so an ordinary `sum` of the rows is the time covered, and the parts, the totals and the noise read it as any sum;
the longest stretch takes a second window for the start of the stretch a row is in. It comes after the trims and the instance's conditions: only the rows counted cover time.

## Not built

A window over dates of a union or of a longest stretch (its rows are read day by day: a union would have to be taken per window); a trim or a cap by a
union; a rollup of a duration (a daily snapshot keeps no moments); the hours of a day (a state is read on days); the rows behind a cell of a union; the
cause of the longest stretch as a value (a breakdown by the cause gives its longest). A row whose clocks on the wall show an end before its start, inside the
hour the clocks repeat, holds on no day, as for the other readings.

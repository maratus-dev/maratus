# Design: what is computed once, and not for each row

The evidence is the questions of `bench/staff` (the US federal workforce: 26 million rows, twelve quarter ends written as text), of
`bench/logistics` (14.6 million flights) and of `bench/taxi`, each with its SQL written by hand. The engine was up to fifty times slower than that SQL, and nearly
always for one of the reasons below. No answer changes; the rows of every question stay those of the SQL by hand.

Times are seconds of DuckDB 2.0.1 with 2 threads and 2 GB on a quiet machine, the best of two runs of `run` with an engine made before; a section's "before" has the
sections above it. All together, the best of the runs, and the SQL by hand beside it:

| | before | after | by hand |
|---|---:|---:|---:|
| staff, 21 questions | 146.7 | 46.0 | |
| ... q17, the bridge of a fiscal year | 15.8 | 4.3 | 0.2 |
| ... q19, turnover of new and settled staff | 24.4 | 8.6 | 4.0 |
| ... q13, employees per supervisor, two years | 11.9 | 2.9 | 0.4 |
| ... q08, twelve quarters and their flows | 5.9 | 1.1 | 0.4 |
| logistics, 20 questions | 26.8 | 15.2 | |
| ... q16, a delay along an aircraft's day | 8.2 | 2.4 | 1.5 |
| ... q09, two years by month | 4.4 | 0.6 | 0.5 |
| taxi, 20 questions | 35.9 | 31.8 | |

## A bound asked of the text

A model writes the date of a month kept as text as `last_day(CAST(strptime(month, '%Y%m') AS DATE))`. The conditions of a period asked that date, up to nine times in
one statement, and DuckDB computes an expression again at each place it stands. The functions such a date is made of never go down as their argument goes
up, so a bound on the date is a bound on the argument (`dialect_days_bounds.py`): `last_day(x) >= 2026-07-15` is `x >= 2026-07-01`. The text is still parsed by
`strptime`, so a text that is no date still stops the statement. DuckDB only: the other databases get the condition as it was.

- "Up to as_of, or without a date" stands once: `coalesce(x, day) <= day` for `x IS NULL OR x <= day`. A plain column keeps the OR, which a scan can use.
- The last day a fact of whole periods (`grain`, no `watermark`) is known on follows from the request's day alone. It was a CTE joined to every row; it is a literal
  now, and one more end of the period. This is on every database.
- A `last_day(...)` is a date by its form (`model/days_only.py`), so the end of an interval written so has no midnight to test. On every database.

## The rows' own days

Under a shift the conditions asked the moved date: each row's date was moved by a quarter to be left out. A shift never turns two days round, so the rows moved
into some days are those of a stretch of their own days, found when the request is compiled (`own_day`, `own_days`). In the same way a filter on a calendar key
(`quarter: [2025-Q3, 2026-Q3]`) is stretches of days (`parts.days_of`), and cuts the rows of the fact as a period does. Both on every database: the condition is on a
plain column.

- A window over dates reads from the first end one of its rows can have (a fiscal year's row ends in September), not from the first day of the period, unless the
  data say the last day known (a `watermark`): then a window may end on any day (`first_end`).
- Where the measures of a statement read days far apart, this quarter and that of a year before, the rows of the fact are asked for in two stretches and not
  from the first to the last (`days_apart`; DuckDB, at most four, and only where that leaves out a quarter of the days).

| staff | before | after both sections |
|---|---:|---:|
| q02, headcount and its change over a year, by department, with a total | 7.4 | 2.1 |
| q08, quarters: the headcount before and after, and the flows | 5.9 | 4.3 |
| q10, two quarters | 4.9 | 0.9 |
| q11, three quarters, a median | 5.8 | 2.1 |
| q13, employees per supervisor, two years | 11.9 | 3.8 |
| q17, the bridge of a fiscal year | 15.8 | 9.0 |

## The day first

A key by month is `date_trunc` of each row. A day is a small number that DuckDB groups by at once, and there are few of them: where every key of a part is made of one
day of the row, the rows are added up by that day and the months are made of the days (`days_first.py`; DuckDB). Only what adds up: counts, sums, the least, the greatest. A
distinct count and a median keep their one pass, and so does a part with another key (a country, a customer): by day it may have as many groups as rows.
Ten million rows by quarter after a shift: 0.52 s, and 0.04 s so.

A nested measure per quarter left out the groups without a quarter, and DuckDB asked that of the quarter of every row. Where no row without a date is counted
it is not asked (every database).

| | before | after |
|---|---:|---:|
| logistics q09, two years of flights by month | 1.4 | 0.6 |
| staff q08 | 4.3 | 1.2 |
| staff q07, the quit rate of two fiscal years | 2.6 | 0.9 |
| staff q18, turnover by quarter over a sliding year | 4.3 | 1.5 |
| taxi q01, trips by month | 1.3 | 0.9 |

## A total and the names

The total row reads the fact without the names of the breakdown, so its CTE differed from the rows' by one join, and the fact was read twice. The join of a table of
groups by its whole key finds one row or none: it adds columns and no rows, so the two CTEs are one (`written_once.py`). A join to a table of the database is left:
that its key is unique is the model's word. DuckDB. Staff q17: 10.3 -> 7.7 s; q13: 3.6 -> 3.0 s; q12: 4.0 -> 3.3 s.

## The probe of a filter's values

The probe looks for each value of a filter in the data. For a dimension that is a CASE over the row it read the same rows once for each fact on the same table, and DuckDB
moved its conditions down to the rows and computed the CASE four times for each. Now equal readings are one (every database), and the conditions stay above the
grouping (DuckDB, a computed dimension). A CASE that names groups is looked for in a list of names, `list_contains`, and not compared with each. Staff q19, new and
settled staff: 18.1 -> 8.6 s (by hand 4.0).

## A snapshot taken as a state

A state is summed from the starts and the ends of its rows. A snapshot (`from: day`, `to: day + 7`) has as many spans as days, so its rows are counted by span first,
and each span is added at its start and taken away at its end (`spans_told`: both days made of one column; DuckDB). Staff q17: 7.7 -> 4.3 s.

## The row before that fits, in one sort

A value of the previous row under a `where` was found by windows that every database has: a place, a count of the rows that fit, the last value of each run, the row before,
and the number of the row, five sorts. DuckDB sorts once for the windows of one order, and has `last_value(... IGNORE NULLS)`: the values of the nearest row that fits, in one
struct (so that an empty value of it stays empty), and the number as a count of the rows that fit so far (`neighbours._in_one_sort`). Logistics q16, two million
legs: 7.1 -> 2.4 s (by hand 1.5); q15: 3.3 -> 1.1 s (by hand 0.6).

## An engine made with a connection

The rows of a fact as FROM reads them were written again for each of its measures when the model is checked against the database (`binds.py`); the pass over a fact dated by a
month in text is made over its months, with their counts. Staff 4.9 -> 2.7 s; logistics 2.9 -> 2.4 s.

## What is left, and what it would take

- **A bound on the text itself.** By hand, `month IN ('202509', '202609')` skips the row groups of the other ten quarters; ours parses 26 million texts. It would halve what is
  left of staff (q12 2.8 -> 1.6, q13 2.3 -> 1.0, q20 2.6 -> 1.6 on a trial). But a text that is no date, outside the bound, would then be left out in silence where the
  statement stops now, and `20259` is a September too. It needs a fact known of the data (every text has six digits), so a check of the profile that decides the form of a statement.
- **The names after the sums.** A breakdown by a table's columns joins and groups texts row by row; by hand the rows are grouped by the key first and the names are joined to
  the groups (taxi q06: 62 million rows by zone, 2.7 s and 0.5). It is right only where the key is known to be unique, and changes how a part is made.
- A table of groups made of the whole fact (the last name of each department) is read as of the request's day: a pass of its own, 0.7 s of every staff question by department.

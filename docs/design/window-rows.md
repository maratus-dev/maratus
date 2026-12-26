# Design: the rows a window over dates makes

`spend@last(7, day)` by campaign for one day gave values to the campaigns that spent on that day and lost the ones that spent
only on the six days before: the rows added up to less than the total under them, and nothing said so. What fell to zero is
what such a report is read for.

## What others do

| Tool | A key with rows only inside the window |
|---|---|
| DAX | a row: `CALCULATE([Spend], DATESINPERIOD(...))` is evaluated for every value of the axis, and a row is left out only when every measure is blank |
| dbt MetricFlow | a row: a cumulative metric's rows are joined to the time spine by the window's range and grouped by the spine's day and the dimensions; without a time constraint the days are the spine's, also after the last row |
| Cube, `rolling_window` | a row: the measure is joined to a series of the query's dates |
| SQL, `SUM(...) OVER (ORDER BY day RANGE 6 DAYS PRECEDING)` | no row: a frame goes over the rows the query has |

## Decisions

1. **A key with rows inside a window is a row of the answer**, for the windows that end in the periods a day of `period` is in; the other
   measures there are 0 or empty by the usual rule. MetricFlow's inner join: a window that holds nothing makes no row.
2. **Without `period`, from the measure's first row up to `as_of`.** The answer over a period that holds everything and the answer without one have the same
   rows of a window. Not after `as_of` or the fact's last day of data (MetricFlow has no such day, and its rows run to the end of the spine).
3. **A window alone has its own rows**, no longer those of the measure without it: a key whose rows are all before the window was a row with 0.
4. **By a calendar key and a part of a date only what a day has**: a window carries the parts of its rows' own days, and by month and
   `day_of_month` the 30 January in the window of February would be a 30th of February. This says which rows the window makes, not what it is worth: a row
   another measure makes (a plan's, of a weekday after `as_of`) has the window's value.
5. **Where `min_group` merges small groups a window makes no rows.** A key only the window has rows for has none that the condition counts, so it is
   small, and in the merged row a window is empty. A row of its own would show the group the model hides.
6. **The row without a date** has no window, but a nested measure over a formula that also reads a measure without one (`revenue@last(7, day) /
   revenue`) has that measure's groups there, so it makes the row and has its value in it.
7. `@ignore(period)` beside a window still makes no rows of an answer (its rows are those of the period), as `@total`, `@by`, `@ignore` of a filter.

## How it is built

`builder/window_ends.py`: the periods a window can end in, written out for `period`, else counted from the first row (its fact's table, or the rows as
the window reads them) to `as_of`. A windowed part of a measure that makes rows joins the fact's rows to those periods and is a part like any other:
its keys are the answer's. So it is written before the answer's rows (`g`), and no longer reads them; one that only gives values does as before. A
nested measure with a window gets the same periods as its frame (`Query.frame`). The fact is scanned once, as before.

3 million orders of a year, 200 values of the key, DuckDB with 4 threads, median of 5, before and after: 7 days by key over one day 19 and 10 ms; by day over a year
63 and 42; by day and key over a quarter 126 and 94; distinct buyers of 28 days by day 3535 and 3081; a trim in the window by month and key 5132 and 4227; a nested measure
by day 29 and 42. The two runs differ by the machine's noise too: no request got clearly slower but the nested one.

Drafts from a query log: SQL's moving frame has a row only where the query has rows, so its control asks for `having` the count of rows above 0, and a query
without `count(*)` is named as not read.

## Every measure lifts `period` (23 Dec 2026)

`patients@ignore(period)` by age group with a `period` gave no rows (nobody was born in it) and no word, beside 990 without `by`; `shots@ignore(period)` by town
lost the towns without a shot in the period. The rows came from the same measures *without* the modifier. Now an answer whose every measure lifts
`period` has the rows of the request without it, so `@ignore(period)` on all of them and no `period` at all are one answer. DAX does so (a
measure under `REMOVEFILTERS` on the dates is not blank for these groups, and SUMMARIZECOLUMNS keeps a group with one measure not blank); MetricFlow and Cube have no such
modifier. Kept as it was: one measure that keeps the period makes the rows for all (a table of the period with a value of the whole history beside
it, the common use, does not grow by the customers of ten years; DAX would add them); a key told from a date (in DAX the axis is
filtered by the slicer too, and only the values are lifted); merged groups, whose sizes are those of the period.

The groups of a nested measure, the same day: `avg_shots@ignore(period)` (per patient) read the whole history of the patients *of the period*, 2 for
1.5, and by a dimension lost the groups without a row in it. Decided as DAX, whose `CALCULATE([average per patient], REMOVEFILTERS('Date'))`
evaluates `VALUES(patient)` in the changed context. One rule for both: what a measure that lifts the period reads, its rows and its groups are made of. A
formula whose every base measure lifts it follows (with a window over dates it already did). Who wants the customers of the period with their whole life writes the
condition: `CASE WHEN orders > 0 THEN revenue@ignore(period) END`.

## The ends of n periods with the opening one

A year's average headcount is the mean of five quarter ends (the leaving rate of the federal staff: 35.6 %, and 38.3 % over the four inside the
year). `{agg: avg, of: headcount, per: quarter}` in `@last(5, quarter)` was refused as adding a stock's days up, which it does not: the window only
chooses which quarters are the groups. Let through where `per` holds the stock's own period (its fact's `grain`, else the day); per an office the window's
quarters would be added up, and it stays refused. DAX writes `AVERAGEX` over the quarters of `DATESINPERIOD`; no word of its own ("including the opening") was added: n + 1 ends say it.

# Design: the totals row of the rows shown

SEMANTICS section 5 ("The totals of the rows shown"); `totals: shown` in docs/reference.md.

The totals row counts every row of the request, also those `having` and `limit` leave out, and a note says so. Under a list of the ten largest agencies
a reader also asks what these ten make together, and cannot add it up: buyers of two agencies, a ratio, a median.

## How others do it

| system | the total beside rows that were cut |
|---|---|
| Looker, Cube | over the data before the measure filter and before the row limit: the default here (`totals: true`) |
| Cube, "Top N" filter | over the members the filter keeps |
| DAX, Power BI | a Top N filter cuts the members before the total is computed ("visual totals", `ALLSELECTED`); `ALL` still reads every row |
| MetricFlow, Snowflake | no totals row |

## Decisions

1. **A word of `totals`, not a key of its own**: `shown` is one more answer to the question that `true` and `false` answer. The default and its note stay.
2. **Computed again from the rows of the keys shown** (DAX's context of the members kept): the facts' rows whose keys are those of a row shown go into one row, by the
   merge `min_group` and `others` have. A row met through a bridge in two of the rows shown counts once.
3. **A trim ranks as in the totals row of every row**: over the whole request. Then with nothing cut the two totals are equal, and `limit` cannot make another customer a
   whale. So the total of a trimmed measure need not be the sum of the rows, whose outliers are each row's own; that is so in `totals: true` too.
4. **`@total` reads every row**: `revenue / revenue@total` in the row is the share the rows shown have of the whole, the number asked for next.
5. **Beside `others: true` it is the totals row of every row**: the rest is a row of the answer, so every row is shown. The same where neither `having` nor `limit` is asked.
6. **The rows shown are one CTE read twice** (`shown`), for the rows and for their keys, so the total is of the rows the reader sees. A database that computes a CTE at each
   reading may order two sums of floats that differ in the last bit otherwise the second time; sums of whole or decimal numbers are not touched by this.
7. **Refused, not guessed**: `subtotals` (whole groups above a total of a part), `intervals`, a cohort or step of life in `by` (a cohort too young for a window has an empty
   value in its row, and its rows so far would be counted), a level (a state, a stock) by a key of time, the model's `min_group` in force, a rank over `all_levels`.
   Empty with a note: a window over dates, a measure by some of the keys only (`@total(country)` by month and country), a measure of another anchor.

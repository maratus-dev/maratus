# The days of a row's period as a measure

## The gap

A retailer's days of supply is the stock at the end of a month over the units sold per day in the month,
by category, by store, by product. The units per day need the days of the row's period: November has 30, a period
from 10 January has 22 in January. A fact over a calendar table (`days: {table: calendar, date: date}`, `agg: count`)
gives them by month, but it reaches no store and no product, so by store it is empty (`NO_LINK`). The bench wrote
`days@total(category)`, which works while category is the one other key: one measure cannot serve two breakdowns.
Replenishment asks the same weekly (average daily sales by store and product).

## Prior art

| tool | how |
|---|---|
| DAX | `DIVIDE([Sales], COUNTROWS('Date'))`: the date table is filtered by the date keys of the visual only; a filter on products or stores does not reach it (the relationships go from the date table to the facts), so the count is the days of the row's period in every row |
| MetricFlow | a time spine table; no measure counts its days by a key the spine has no link to |
| Looker | a dimension a measure's explore cannot join is refused |
| Cube | the same: a measure of a cube not joined to the dimension's cube is refused |

## Decisions

1. **A key of the fact, not a built-in measure**: `unlinked: whole` on a fact. A measure of such a fact is counted with
   every model dimension of `by` its fact cannot reach in its `@total` and every dimension of `filters` and the
   request's `or` and `and` it cannot reach in its `@ignore`: what the engine already does for `days@total(category)` written
   by hand, chosen for every breakdown. That is DAX's date table: a filter that does not reach a table does not cut
   it. A built-in `days` without a table was the other way; it
   would need the days of every period of the model's calendar in SQL on seven databases, and without `period` it has
   no days at all. The key covers any table of that kind (a price list per day, a target per month by region only).
2. **`empty` stays the default.** For an ordinary fact a total repeated in every row of a key it cannot reach is
   DAX's well-known trap (ad spend in every product's row); the note `NO_LINK` is right there. The model author says
   which tables are calendars.
3. **What stays empty**: a dimension the fact cannot reach in the measure's own `where` or in a filter modifier
   (`calendar_days@paid`): the model wrote that condition for the measure, so it cannot hold without the link.
4. **Rows**: an instance taken whole by a key makes no rows of that key, as with `@total` written by hand: the other
   measures make them (a retailer's units, the shop's carts).
5. **Without `period`** the days are every day of the table within the rows' calendar keys, as DAX counts an
   unfiltered date table. A request about daily averages gives a period.

A daily average read without `period` and without a calendar key divides by every day of the calendar up to `as_of`,
the days before the data starts too: the note `WHOLE_TABLE` says so.

## Not built

- Rows of their own by a key the fact cannot reach (DAX's cross join of the dimension's values).

*Where this page names a retailer without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*

# Design: the rows behind a cell, the members that explain a change

From a survey of other tools ("the rows behind one cell of an answer; the
members that explain a change between two periods"). The keys are in docs/reference.md (the Engine methods, the MCP
tools, the commands `rows` and `change_by`); the rules in SEMANTICS.md (section 12).

## How others do it

| tool | the rows behind a number | what explains a change |
|---|---|---|
| Power BI | "See records" / drill-through: the rows of the table behind a visual's data point, with the visual's filters | "Explain the increase/decrease": the members of the other fields that contribute most |
| Looker | `drill_fields` on a measure: a click opens the rows (a field list set in the model), with the cell's filters | none built in |
| Cube | `drill_members` on a measure; an `ungrouped` query: the raw rows, with the query's filters | none built in |
| Tableau Pulse | none | "top contributors": the members of a dimension with the largest part of the change of a metric against the previous period |
| Amplitude | user streams of a chart point | Root Cause Analysis: the segments with the largest change |
| Snowflake Cortex | none | top contributors to a metric change between two periods, by dimension |

What they share: the rows behind a cell are the rows of one table with the cell's filters, cut to a few hundred, with a
short list of columns (the model's or the user's); a change is "this period against the one before" by the members of
one dimension, the largest absolute change first.

## Decisions: the rows behind a cell

1. `engine.rows(request, cell, measure=None, columns=(), limit=100)`: `cell` is the cell's keys as the answer shows them
   (a row of `result.rows` as a dict will do: measure columns are ignored). A key of `by` left out of the cell, or a
   subtotal/total flag set, is added up, as in a subtotal or the totals row. An unknown key is refused; `is_other`
   (the small groups merged) is refused: which groups were merged depends on the other rows.
2. The rows are the fact rows the cell's value aggregates: the same conditions (filters, the measure's own
   `where` and modifiers), life window, cohort age, shift, trim (the trimmed entities are left out; a cap scales their
   rows to the threshold), bridges (a row once per value through a bridge), anchor. They are read from the same CTEs the
   answer's statement builds, so they cannot drift from the cell; the values of the rows add up to the cell (a test for
   13 contexts). One statement, as every answer.
3. Columns: the entity, the row's date (its own date for a shifted measure, not the date it is counted in), the anchor
   when the measure counts from it (a life window, a cohort or life key), the dimensions asked for in `columns` (a
   measure's `drill` list in the model when a request asks for none, as Looker's `drill_fields` and Cube's
   `drill_members`; checked at load; a request's own list wins), then the value of each base measure the cell's measure
   reads (`aov`: `revenue` and `orders`). The fact's own names (`customer_id`, `order_date`), not generic ones, so the
   rows read as the table's.
4. Ordered by date, entity, values; `limit` (default 100, at most 10 000) with a note `ROWS_CUT` when there are more:
   one more row is read to know.
5. Windows over dates (`last`, `to_date`) are answered: the fact's rows on the days of the cell's window, each once,
   with their own dates (a shifted row keeps its own day), the dimensions asked for and each base measure's value
   (a cap scales them; a trim leaves its outliers out). A window over dates of a state is refused by name.
   States are answered from the intervals of the state's own reading: one row per interval and piece of the cell,
   with the interval's start, its value in the cell and the column `days` (the days of the cell it holds; its part
   when a dimension of a state or a stage splits it), scaled by a cap or left out by a trim. They read the instance's
   own conditions (its filters and `where` modifiers), life window and period, and a state broken down by a dimension
   of another state keeps that dimension; an empty cell has no rows (a period that starts after as_of gives none, and a
   fact with no link to a dimension its instance reads is refused with the missing link). Summed they are the cell;
   `count_distinct` counts the rows' values; a state read on `each_day` by `count_distinct`, or reading `{day}` on each
   day, is refused by name.
   A funnel's step is answered with the keys whose best start lies in the cell and reached the step, each once: the
   entity (and the key of a funnel per a dimension when not asked for), the start's date, the dimensions asked for, one
   column per step with the time of the first row of that step on the key's path, and the value 1. A funnel's time to
   convert and a formula over a funnel's step are refused by name.
   A nested measure over a formula (or counted by an inner statement per a calendar grain or several keys) is answered
   with its inner groups: one row per group of `per`, with the inner measure's value, named as `of` writes it; applying
   the outer aggregate to those values is the cell. A nested measure with a window over dates, of another anchor, or a
   formula over a nested measure is refused by name; `columns` is not built for the inner groups.
   Refused, with the reason: a formula over two facts or over rows cut differently (`aov@capped`: revenue's rows are
   scaled, orders' are not), a column with no link to the fact or with several values per row (a bridge), a measure
   whose fact has no link to a dimension its instance reads (an empty cell). A nested measure over one base measure is
   answered with the rows of that base measure.

## Decisions: what explains a change

1. `engine.change_by(request, dimension, shift=None, limit=10)`: one measure, `period` required, a dimension (a plain
   dimension or a stage); the request's filters and context are kept. It is an ordinary request underneath: the measure,
   the same measure `@shift(n, unit)`, their difference, by the dimension, with the totals row; nothing the engine
   cannot already compute, so every rule (notes, empty members, trims) holds.
2. The period before: by default as many whole months back when `period` is whole months, else as many days back
   (Tableau Pulse: "the previous period of the same length"); `shift: [n, unit]` for another (a year back: `[-1, year]`).
3. `change` and, only where the members' changes add up to the whole's, `share` (the member's change divided by the
   whole's): sums and counts, and sums and differences of them, not trimmed (the whales are ranked within each member)
   and not through a bridge (a row in several members). A distinct count or a ratio gets no share and a note
   `CHANGE_NOT_ADDITIVE` (Pulse also attributes only additive metrics). The largest absolute change first, the whole in
   the totals row, at most `limit` members.

## Not built

`columns` on the inner groups of a nested measure; a nested measure with a window over dates or of another anchor; a
state read on `each_day` by `count_distinct` or reading `{day}` on each day; a window over dates of a state; changes over
several dimensions at once (Power BI and Amplitude search all of them and rank the members of each).

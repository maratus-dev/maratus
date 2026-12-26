# Design: nested measures over a formula, and dimensions from any measure

The rules are in SEMANTICS.md, sections 1 (a dimension from a measure, the inner answer) and 5 (a
nested measure); the keys in docs/reference.md (`of`, `per`, `bins`).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Cube, multi-stage measures (`multi_stage: true`, `add_group_by`, `group_by`, `reduce_by`) | a measure over another measure (a `number` formula too) computed at a finer grain (`add_group_by: [customer_id]`), then aggregated by its `type` | `of` a derived measure, `per` the added key; the inner measure computed as in a query broken down by it too |
| Tableau LOD, `{INCLUDE [Customer] : SUM([Sales]) / COUNTD([Order])}` | any aggregate expression at a finer grain, then the outer aggregate | the same: the formula per group, not the formula over the aggregated groups |
| DAX, `AVERAGEX(VALUES(Customer[Id]), [Revenue] / [Orders])`, `AVERAGEX(VALUES('Date'[Date]), [Revenue])` | iterate a column's values, evaluate the measure in each (context transition); a blank value is skipped | a group without rows of any base measure is not a group; a day without orders is not counted by `per: day` |
| MetricFlow | derived metrics only at the query's grain; a metric per entity as a dimension (`Metric('revenue', group_by=['customer'])`), counted in its own context, not the query's | the dimension from any measure, counted per entity in its own context |
| Cube, subquery dimensions (`sub_query: true`) | a measure of a joined cube as a dimension of the cube it is joined to | the same; already the shape of `{measure: ...}` here |
| Looker `type: tier` (`tiers: [0, 10, 20]`), Power BI bins, Tableau bins | a number in buckets; Looker names a tier by its range, Power BI and Tableau by the bin's lower bound | `bins: [0, 1, 100, 500]`, the value is the lower edge: it sorts and filters as a number |
| Looker tiers below the first edge; Power BI, Tableau, pandas, numpy | Looker keeps a tier below the first edge ("Below 0"; `style: interval` names it "(-inf, 0)", `relational` "< 0") and sorts it first, and an empty value apart ("Undefined"); Power BI and Tableau bin by a size, so every value has a bin, an empty one the empty bin; `pandas.cut` leaves a value outside the edges empty, `numpy.digitize` gives it bin 0 | a bin below the first edge, named by its lower edge, −∞: it sorts first and stays a number; an empty value keeps the empty key |
| DAX, `CALCULATE([Revenue], Customer[Country] = "DE")` in a customer's row; `KEEPFILTERS(NOT Customer[Id] IN whales)` | a customer the filters leave out gets BLANK, not 0 (DAX also gives BLANK to a customer without sales; here a sum over no rows is 0, section 6) | a base measure is empty for an entity it leaves out (a trim; a condition on the entity's own dimensions; a life window not lived), its value over no rows for an entity it keeps |
| Rows without a date: MetricFlow, Cube, DAX | a metric with no time constraint counts every row, a NULL time too (MetricFlow, Cube); in DAX such a row is in the blank row of the date table, which `ALL('Date')` keeps, and BLANK compares as the earliest date, so a running total `'Date'[Date] <= MAX(...)` counts it; a MetricFlow cumulative metric joins a time spine and drops it | the rule of the answer: a row without a date counts where no date bounds it (`period`, a life window), as in an answer without `period`, where it is in the empty calendar row; `as_of` alone does not leave it out |

## Decisions

1. **The formula per group is a row of an answer.** A nested measure over a formula is computed by an inner statement,
   the same compiler, broken down by the outer keys and by `per`. So every rule of an answer row holds in a group: a
   sum with no rows of the group is 0, guards apply, a modifier goes down to the base measures (the formula is never
   copied), several facts are stacked, not multiplied. The SQL stays one statement: the inner statement is a subquery,
   as the merged row of `min_group` already was.
2. **A group is a value of `per` with rows of some base measure of the formula** (the rows of an answer), so
   `avg` of `arpu` per customer counts every customer of the cohort (the anchor fact has a row for each), and
   `daily_revenue` counts the days with orders. DAX and Cube agree on skipping blanks; a request that wants quiet days as
   0 can say `sum / days` with a formula.
3. **A trim ranks in the rows of the answer, not in a group.** A group is one customer: ranked there, nobody would be
   above a quantile. The added key is left out of the ranking instance, as a step of life is. For a dimension from a
   measure there are no outer keys: every entity is ranked together, and a whale is left out: `revenue@no_whales` is
   empty for it (decision 7).
4. **A dimension from any measure** (formula, nested, trimmed, shifted) is the measure in an inner statement broken
   down by the entity (or by `per`), on the rows dated up to `as_of` (with a shift, the moved date: the customer as it
   was a month before). An entity without rows gets the formula over no rows, computed from the same expression with
   0 for sums and counts and empty for the rest, so it matches what the row of such an entity would show. A base
   measure with filters and a life window keeps the direct SQL it had (and its speed on REES46).
5. **Bins name the lower edge.** A value below the first edge has a bin of its own, named by its lower edge, −∞
   (before, it had no bin and could not be told from an entity without a value): Looker keeps such
   a tier ("Below 0") and sorts it first; a number key keeps sorting and filtering by number (the bin below 50:
   `{"between": [null, 49]}`). In JSON, which has no infinity, the key is the text `"-Infinity"`, as protobuf's JSON
   mapping writes it; an empty value stays `null`. A count binned from 0 or less is never below the first edge: no −∞
   there, and the key stays a whole number. A label per bin ("50 to 99") is not built: the key is the label.
6. **`per: day`** (and the other grains) is a calendar key of the inner statement; for a life-window measure that key is
   the cohort date, as for any calendar key of a life-window measure.
7. **An entity a measure leaves out has no value** (6 Dec 2026). One rule for every way a measure leaves an entity out:
   a trim (an outlier), a condition on the entity's own dimensions (the customer's country, the channel that brought
   them: the dimensions of the entity table and of the tables reached through it), a life window not lived by
   `as_of`. Each is "not in the measure", DAX's BLANK of a row filtered out of CALCULATE; an entity in the measure
   without rows has the value over none (0 orders), as before. A condition on the rows (the order's status or channel)
   leaves rows out, not the entity: 0. In a formula each base measure is empty for the entities it leaves out, and the
   formula is computed over those values (SQL's rules: `revenue@de - revenue` is empty outside Germany, where DAX
   would read the BLANK as 0). A value of `per` is not an entity: a trim leaves rows out of it. The inner statement of
   such a dimension then has a row for every entity of the entity table; nothing changes when no base measure leaves
   anybody out. A nested measure inside such a formula keeps its own rule (its groups are those with rows).
8. **Rows without a date count**. A dimension from a measure reads the rows up to
   `as_of` and the rows without a date, as an answer without `period` counts them (in the empty calendar row): `as_of`
   alone cuts nothing in an answer, and here it only keeps out what happened after it, which an undated row is not
   known to be. A life window, a step of life, a funnel's step or a state needs a date and leaves such a row out, as in
   an answer.
9. **A note names who is left out**. DAX, MetricFlow and Cube give such an entity BLANK or NULL and say
   nothing; the reader sees an empty row of the dimension and cannot tell "left out by the trim" from "no data". The
   rule of this project is a note instead of a silent change, as for the young entities (`YOUNG_ENTITIES`): a request that
   reads a dimension from a measure whose base measures leave entities out has the note `LEFT_OUT`, which names the
   dimension, its measure and why (the trim `no_whales`, the condition `de`). A cap leaves nobody out and a condition
   on the rows leaves rows out: no note. A dimension `per` a value of a dimension has none either: a value is not an
   entity, nothing leaves it out.

Not built then, each refused with its reason: a window over dates on such a nested measure (and inside its formula), a
nested measure over another, a funnel's step or a state in the formula, the merged row of `min_group` (empty there with
a note; refused when nothing else makes the rows), steps of life as `per`. Built since: a nested measure over another
(`docs/design/period-anchors-and-per.md`), a state, a funnel's step, steps of life as `per`, the merged row and a
window over dates (`docs/design/nested-contexts.md`).

## Speed

Nothing changes for the measures that worked before: a nested measure over a base measure and a dimension from a base
measure with filters and a life window take the same SQL as before. The new shapes add one GROUP BY level (the inner
statement's answer, then the outer aggregate).

REES46 (411 M events, 15.6 M users; DuckDB 2.0.1, 16 threads, as of 2020-04-30, best of 3, each request in a process
of its own; `bench/rees46/nested.py`, 12 Dec 2026). Each new shape next to the nearest request that worked before:

| request | time | rows |
|---|---|---|
| before: `aov` by month | 216 ms | 7 |
| before: `median_aov` (median of `aov` per user) by month | 610 ms | 7 |
| a window: `median_aov@last(28, day)` by month | 1155 ms | 7 |
| a window in the formula: median per user of `revenue@last(28, day) / orders@last(28, day)` by month | 1131 ms | 7 |
| before: `revenue@last(7, day)` by day, January | 16 ms | 31 |
| a window: `daily_revenue@last(7, day)` by day, January (a moving average) | 23 ms | 31 |
| a window: `median_aov@last(7, day)` by day, January | 736 ms | 31 |
| before: the funnel `purchase` (viewed, bought) by `first_category`, January | 18.3 s | 14 |
| a funnel's step: the best category's `bought / viewed` (`per: first_category`), January | 17.9 s | 1 |
| before: `revenue` by `cohort_month` and `life_week` | 270 ms | 89 |
| a step of life: `{agg: max, of: revenue, per: life_week}` by `cohort_month` | 314 ms | 7 |
| before: `median_aov` by brand, January, `min_group: false` | 262 ms | 2895 |
| the row `is_other`: the same with `min_group: buyers >= 1000` | 293 ms | 48 |

A nested measure costs what its inner answer costs: the funnel under one takes the funnel's time, a step of life
the triangle's. A window on a nested measure over a formula reads each purchase once per window it is in (28 days
by month: once; 7 days by day: seven times) and takes about twice the measure without the window.
On Windows the same heavy statement got slower each time it ran in one process (the funnel under a nested measure:
17.7, 54, 72 and 86 s in a row, on a new connection too, and 18 s again in the next process), so the bench runs each
request in a process of its own; in one process the best of three of that request read 87 s.

# Design: trims of orders and sellers, rows a trim does not rank, recency against as_of, the minimum group and the calendar

From four items of a survey of other tools, each met in a real model: a marketplace (the largest 1 %
of orders, the top 10 % of sellers, `min_group: "sellers >= 30"`) and Online Retail (the AOV without the giant orders,
the guests in "the top 10 % of customers", RFM and lapsed customers with dates typed into the model). The keys are in
docs/reference.md (`trim.per`, `trim.empty`, `cap.per`, `{as_of}`, `min_group`), the rules in SEMANTICS.md (sections
4, 5 and 6).

## 1. A trim of something other than the entity: `per`

| tool | how "without the largest 1 % of orders" is written |
|---|---|
| DAX / SQLBI | `CALCULATE([Sales], FILTER(VALUES(Sales[Order]), [Order Value] <= threshold))`: any column's values are ranked, the threshold a `PERCENTILEX.INC` over the same `VALUES` in the filter context of the cell |
| Looker | a derived table ranking orders (or sellers), joined back and filtered on its rank or a yesno; per row of the explore only with a templated filter |
| MetricFlow, Cube | no trim; a metric filtered on a dimension computed elsewhere (a dbt model with the threshold) |
| Tableau | a Top N or a condition filter on any dimension, computed in the view's context |

Taken: DAX's form, a trim of the values of any dimension, in the context of each cell. `trim: {measure: revenue, per:
order, drop_above: 0.99}` scores each order (its `measure` in the row of the breakdown), leaves out the orders above the quantile of
that row, with `period`, filters and everything else of the request as they are; `per: seller` the same for sellers.
What was an entity in the trim's rules (section 6) is now the **unit** the trim ranks. A cap takes `per` too (each
order counted at most at the threshold). The measure ranked by reaches the dimension once per row (load checks it); a
fact that cannot reach it is taken whole with `NOT_TRIMMED`, as a fact without an entity under a trim of entities. A
trim per a dimension leaves no entity out, so a dimension from a measure per entity names only trims of entities in
`LEFT_OUT`. A marketplace's and Online Retail's two requests (a quantile, then a filter with the number copied by hand, the
threshold of the whole period) are one now, and the threshold is each month's.

## 2. Rows a trim does not rank: kept, `unranked: drop`, and a note either way

A guest's order (22 % of Online Retail's lines) has no customer: no trim can say whether it is an outlier.

| tool | a row without a unit under a ranking filter |
|---|---|
| Looker, Tableau, Power BI | a filter "not these values" keeps rows without a value (the null member); Tableau's Top N ranks the null as one member |
| DAX | `VALUES` / `ALL` include the blank row (unmatched keys), ranked as one member; `ALLNOBLANKROW` leaves it out |
| SQL | `NOT IN (outliers)` leaves the null out, `NOT EXISTS` / `LEFT JOIN ... IS NULL` keeps it |
| Eppo, Statsig, Amplitude (winsorization) | only units are counted: every event has a user |

There is no single standard, and each answer is wrong for one question: keeping guests inflates "the top 10 % of
customers" (0.688 for 0.636), leaving them out shrinks "revenue without the whales" by every guest. Taken: the trim is
an exclusion ("not the outliers"), so it keeps a row it cannot rank, as the exclusion filters of Looker, Tableau and
Power BI keep a row without a value, and as before (no answer changes); `unranked: drop` on the trim leaves such rows out,
a word of its own now (it was `empty: false`, which says of a filter that a value is there). The answer cannot know whether such rows exist, so a note
(`NOT_RANKED`) says, for every trimmed measure of a fact that is not the entity's own table (with `per`, of any fact),
whether they are kept or left out; `check` counts them per fact ("how much it kept without ranking": the one place that
reads the data). A cap leaves them as they are, with the same note. Since 31 Dec 2026 `run` counts them in the statement it sends, among the rows the trimmed parts
read, and leaves the note out where there are none (a fact in which the data profile counted no row without an entity is not counted again); the compiled statement alone still carries it as a rule.

## 3. `{as_of}` in a model's conditions

| tool | "bought in the 30 days up to today" in the model |
|---|---|
| DAX | `TODAY()` / `NOW()`: the moment of the query; SQLBI's patterns use a "reference date" measure (the last date with data) instead |
| Rill | `time_range_start('7D as of watermark')`: relative to the metrics view's watermark, the end of complete data |
| Looker | relative filters (`last 30 days`) resolved at query time; in SQL, the database's `CURRENT_DATE` |
| dbt / MetricFlow | `current_date` in SQL, or a Jinja variable at build time |

Taken: Rill's watermark, which here is `as_of` (the last complete day). `{as_of}` in the `where` of a measure or a
modifier is the request's `as_of` as a date literal, so `{last_order} <= {as_of} - 90` gives the lapsed customers of
whatever day the request is answered as of, and the same request as of a past day gives the same answer later
(`CURRENT_DATE` would not). It is the request's day everywhere in the statement, in an inner one and under a shift
too. Only conditions read it (a value, a dimension, a cap or a funnel's step reading it are refused: not built), and a
rollup does not hold a measure that reads it (a rollup is the rows as of the day it was built). A dimension cannot be
named `as_of`. Online Retail's `recent_30`, `lapsed` and `champions` are written with it now.

Since 9 Dec 2026, for a measure of a fact with a `watermark`, `{as_of}` is the fact's last day known (the earlier of
the request's day and the fact's last day of data), as every other rule that reads as_of: docs/design/comparisons.md,
section 4, decision 6. Without a watermark nothing changed.

## Ranking by a measure with a guard (23 Dec 2026)

`regular: {agg: sum, expr: amount, guard: "orders >= 2"}` has no value for a customer of one order. A trim by it ranked that customer by the bare 100 and left her out as the
largest, though no answer shows a value of hers; a dimension from it put her in the bin of 100, while a dimension from a derived measure with the same guard had none. One rule now for
trims, caps, dimensions, bins and quantiles: the score is the value an answer broken down by the entity shows. In DAX the measure is evaluated per customer and returns BLANK, which
its ordering functions put below every value above zero, so it is never among the top while there are others. One difference is kept from our own rule for empty values: an entity without a
score is no outlier at all, also of `drop_largest` with more places than scores and of `drop_below`; a guard says that a value cannot be told, not that it is small. The guard may
read another fact: who has visits and no orders has no row to rank, as before. `"guards": false` ranks by the bare values, since it asks for the measures as they are without guards.

SQL: the scores as before, joined to an inner statement of the guarded measure by the same keys and the entity, only where the measure has a guard. An interval counts the threshold as
given there: which scores the guard shows is not asked again in each replicate.

## 4. The minimum group and the calendar

| tool | small groups merged | which keys |
|---|---|---|
| Snowflake aggregation policies | into a remainder group, every key NULL | every key; only queries that read the protected table |
| Tableau "Other", Looker "Group remaining rows into Other", SQLBI's "Top N and Others" | into a member "Other" | the members of one category dimension; the date axis stays |

A marketplace's model-wide `min_group: "sellers >= 30"` merged September, November and December 2016 of `review_score` by
month (no seller in the request) into one row, and the time series lost its months. Both precedents apply, each to one
half: a calendar key, a cohort key, a step of life or a key of an axis is never merged (the BI tools' "Other" is a
member of a category; a period is not one), so by month and country the small countries of a month merge into that
month's row `is_other` and by month alone nothing merges; and the condition holds only in a request that reads a
fact its measures are on (a policy on a table guards the queries on that table, Snowflake), so the reviews by state
are not merged by a count of sellers.

## Left

- A trim or a cap per a dimension through a bridge (a product's categories): refused at load / not trimmed.
- `{as_of}` in a measure's value (days since the last order as a value), a dimension, a rollup.
- `min_group` naming the dimensions it guards, if a model needs it: the two rules above covered a marketplace.

*Where this page names a marketplace without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*

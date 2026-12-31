# Measures

Nested measures, values read through a dimension, codes of missing answers, guards, rounding. [Back to the README](../README.md).

## Nested measures

A measure over the values of another per entity or per value of a dimension, as Tableau's `{INCLUDE}` and Cube's
`add_group_by` do:

```yaml
median_customer: {agg: median, of: revenue, per: entity}           # revenue of each customer, then the median
campaigns_per_customer: {agg: avg, of: campaigns_used, per: entity}  # an average of a distinct count
order_value_median: {agg: median, of: revenue, per: session}       # REES46: an order is a session's purchases
```

`of` is a base measure, with modifiers if needed (`revenue@D30`); `agg` is one of `sum`, `count`, `min`, `max`, `avg`,
`median`, `quantile(0.9)` (any q), `stddev`; a base measure takes the same and `count_distinct`. Modifiers on the nested measure go down to the measure in `of` (`median_customer@D30@paid`). Entities or values
without rows are not counted (the median customer is a customer who bought), and rows without an entity or a value of
the dimension are in no group. An average of a per-entity sum is the plain ratio (`revenue / buyers`); a nested
measure earns its keep with a median, a maximum, or an average of a distinct count.

`of` may also be a derived measure, and `per` a calendar grain, as Cube's multi-stage measures and Tableau's
`{INCLUDE}` over a ratio do:

```yaml
median_aov: {agg: median, of: aov, per: entity}        # each customer's revenue and orders, their ratio, then the median
daily_revenue: {agg: avg, of: revenue, per: day}       # by month: the average revenue of a day with orders
```

The formula is computed per group exactly as in a row of an answer broken down by `per` as well (a customer with an
order and no refund has 0 refunds there), then `agg` goes over the groups' values. So `median_aov` is the median of
ratios, not the ratio of the medians, and `avg_aov` (an average of ratios, each customer once) is not `aov` (a ratio of
sums, a big customer weighing more). Modifiers still go down to the base measures: `median_aov@D30@no_whales` is each
customer's `revenue@D30@no_whales / orders@D30@no_whales`, the whales ranked in each row of the answer, not within a
customer. A group is a value of `per` with rows of some measure of the formula; a day without orders is not a day of
`daily_revenue` (DAX's `AVERAGEX` skips a blank day too).

`per` may name several keys, and `of` another nested measure (Tableau's `{INCLUDE a, b}` and nested LODs, Cube's
`add_group_by` and stages over stages):

```yaml
country_day_revenue: {agg: avg, of: revenue, per: [country, day]}   # the revenue of each country's day, then the average
best_country_day: {agg: max, of: daily_revenue, per: country}       # the best country's average day
```

The groups are the combinations with rows; a row without a value of one of the keys is in no group. With `@total(country)`
and `country` in `by`, the value is the same on every country's row and its groups are still each country's days (a brand's month against the average month of its class).

Whatever is under `of` is counted per group as in a row of an answer, a state, a funnel's step and a formula of them
too, and `per` may be a step of life ([why](design/nested-contexts.md)):

```yaml
mrr_per_subscriber: {expr: "mrr / nullif(subscribers, 0)"}
median_mrr: {agg: median, of: mrr_per_subscriber, per: entity}       # the MRR each customer holds on the row's last day, then the median
best_conversion: {agg: max, of: purchase_conversion, per: country}   # the funnel of each country, then the best rate
best_week: {agg: max, of: revenue, per: life_week}                   # by cohort_month: the best week of life of each cohort
```

`per` may be a cohort key too, the average cohort (DAX's `AVERAGEX` over the cohorts, a cohort dimension in Cube's
`add_group_by` or Tableau's `{INCLUDE}`):

```yaml
cohort_arpu: {agg: avg, of: arpu@D30, per: cohort_month}   # arpu@D30 of each cohort month, then their average
cohort_curve: {agg: avg, of: arpu, per: cohort_month}      # by life_month: the average cohort's curve
```

`arpu@D30` weighs every customer the same; `cohort_arpu` weighs every cohort the same, a month of 110 customers as one
of 135. A cohort counts once the whole of it has lived the window (or, by `life_month`, the step): as of 20 April the
cohorts of `cohort_arpu` are January and February, not the part of March that has lived 30 days, which a row by
`cohort_month` shows with its note. The answer says which cohorts are left out (the note `YOUNG_COHORTS`), and a
later step of the curve counts fewer cohorts, as the overall row of Amplitude's and Mixpanel's retention leaves
incomplete cells out. The total row of a breakdown is the average over the cohorts, not over the rows.

The weeks of `best_week` are those the row's cohorts have lived through by `as_of`, as the cells of a cohort triangle:
a cohort still arriving has none, and the measure is empty there.

In the row `is_other` of the model's `min_group` such a measure is counted again over the merged groups, as every
measure is: a customer with orders in two small groups is one customer there.

A window over dates on such a measure, or inside its formula, takes the groups of each row's window:

```json
{"measures": ["median_aov@last(28, day)", "daily_revenue@last(7, day)"], "by": ["day"], "period": "this month", "as_of": "2026-04-30"}
```

`median_aov@last(28, day)` is the median, over the customers with an order in the 28 days up to the row's day, of each
one's average order in those days; `daily_revenue@last(7, day)` is a moving average: the revenues of the days with
orders among the seven up to the row's day. The same with the window written in the model
(`aov_28: {expr: "revenue@last(28, day) / nullif(orders@last(28, day), 0)"}`, then `{agg: median, of: aov_28, per: entity}`).

Written inside a measure per day (week, month ...), the window ends at each day instead:
`{agg: avg, of: "revenue@last(7, day)", per: day}` by month is the average, over the month's days, of the 7 days up to
each, the days before the month included. So a run of five late months is a nested measure over a flag that reads
`late@last(5, month)`. A window on such a measure
itself is refused: choose the days by `period` or the keys of `by`.

Beside the month before (`daily_revenue@shift(-1, month)`, `@delta(-1, month)`) an average day is January's average
day: the groups are the days as they were, though February has no 29th to 31st to show them on.

A nested measure that lifts the period (`@ignore(period)`) makes its groups from what it reads as well: the average over
patients goes over everybody who has a row, not only those of the period. A group is a value of `per` that has rows: "organisations without members", written as
`members = 0` per entity, counts none of those that never had one, and the note `NO_ROWS_NO_GROUP` says to add a measure
of the entity's own table (`organisations > 0 AND members = 0`).

## Values read through a dimension

A `{dimension}` in a base measure's `expr` is the dimension's value on each row, as in `where`: a value kept in another
table, a measure per customer, a state at the row's time.

```yaml
measures:
  revenue_usd: {fact: orders, agg: sum, expr: "amount * {usd_rate}"}       # each order at the rate of its day
  item_order_score: {fact: items, agg: max, expr: "{order_score}"}         # a marketplace: an order's review score, on each item
  review_score: {agg: avg, of: item_order_score, per: order}               # ... each order once in each row of the answer
```

The value belongs to the row of the fact, as a measure belongs to its view in Looker or its cube in Cube: an order's
score read on its three items counts three times in `avg` or `sum`, and the answer says so (`VALUE_REPEATED`) when the
value is a row of a table some fact is on (orders, customers) or a measure's value; an attribute of a lookup table no
fact is on (a campaign's channel, a currency) is read without a note, as that is what it is for. To count
each order once in every row of the answer, nest it per order: the order's value, then the aggregate over orders (what
Cube's deduplication by primary key gives; an order with items in two categories counts once in each). A dimension the
fact cannot reach is refused when the model is loaded.

**Currency at the row's date.** The rates are a fact of intervals: a rate holds from its day until the next rate of the
same currency, so gaps (weekends) and monthly rates need no filling. The rate is a dimension of that state looked up by
the row's currency instead of its entity (`per`: a dimension both facts reach, here a table of currencies they join):

```yaml
tables:
  currencies: {key: currency}
facts:
  orders: {table: orders, date: order_date, joins: {currencies: currency}}
  rates: {table: fx_rates, from: day, until_next: currency, joins: {currencies: currency}}
dimensions:
  currency: {table: currencies}
  usd_rate: {fact: rates, expr: usd_per_unit, per: currency}                # the rate of the row's currency on its day
```

An order with no rate in force (a currency without rates, a day before the first one) has no value: a sum leaves it out
and is empty where no order has a rate, never 0, with the note `NOT_IN_FORCE`. Why, and how others do it:
[docs/design/values-through-dimensions.md](design/values-through-dimensions.md).

**A dated price list.** The same for prices that change: `valid_from` is the day a plan's price starts, and it holds
until the plan's next one. The subscriptions and the price list both have a column `plan` and neither is a table of the
plans, so the model makes one from the price list, and both join it:

```yaml
tables:
  plans: {key: plan, sql: "SELECT DISTINCT plan FROM {price_list}"}
facts:
  subscriptions: {table: subscriptions, date: paid_on, joins: {plans: plan}}
  prices: {table: price_list, from: valid_from, until_next: plan, joins: {plans: plan}}
dimensions:
  plan: {table: plans}
  list_price: {fact: prices, expr: price, per: plan}                        # the price of the row's plan on its day
measures:
  list_value: {fact: subscriptions, agg: sum, expr: "seats * {list_price}"}
```

With `basic` at 10 from 1 January and at 12 from 1 February, two seats paid on 10 January are 20 and one paid on
10 February is 12. A plan the price list does not have is in the empty group of `plan`, with a note. A table of the
plans that the database already has takes the place of `sql`: `plans: {key: plan}`.

**The reporting currency chosen by a request.** A parameter of the model is a value a request chooses, not a column
(Looker's `parameter`, SQLBI's report-currency slicer): one value in `filters`, the default when absent. A dimension of
a state reads it as its `per`: the rate of the report currency in force at each row's time, the same for every row,
so any fact reads it (ad spend in US dollars too):

```yaml
parameters:
  report_currency: {of: currency, default: USD}
dimensions:
  report_rate: {fact: rates, expr: usd_per_unit, per: report_currency}      # the report currency's rate on the row's day
measures:
  revenue_report: {fact: orders, agg: sum, expr: "amount * {usd_rate} / {report_rate}"}
```

`{"measures": ["revenue_report"], "by": ["month"], "filters": {"report_currency": "EUR"}}` is the revenue in euros at
each day's rates; the value reaches SQL as a literal, and every measure of the request, a dimension from a measure
too, reads the same one. A rollup holds the default; another value reads the rows. Design: [docs/design/parameters.md](design/parameters.md).

A parameter is read in the model's SQL too, written `{name}` as a dimension is (Looker's `{% parameter %}`): in a base
measure's `expr` and `where`, a filter modifier's `where`, and a dimension's `expr`, where it is the request's value as
an escaped literal. With `values` the request picks one of a list (Looker's `allowed_value`): the catalog and the JSON
Schema of a request show it as an enum, and any other value is refused. A dimension that reads one is Looker's dynamic
dimension: the parameter picks one of the expressions the model writes, never a column the request names.

```yaml
parameters:
  min_amount: {default: 100}                                   # without `of`: a value of the default's kind
  split: {default: status, values: [status, size]}
dimensions:
  order_split: {table: orders, expr: "CASE {split} WHEN 'size' THEN CASE WHEN amount >= {min_amount} THEN 'big' ELSE 'small' END ELSE status END"}
measures:
  big_orders: {fact: orders, agg: count, where: "amount >= {min_amount}"}
```

`{"measures": ["orders"], "by": ["order_split"], "filters": {"split": "size", "min_amount": 150}}` counts the orders
from 150 against the rest; `"split": "country"` is refused (`one of 'status', 'size'`).

A parameter that lists its `values` can also be a key of `by`, a row per value:

```yaml
parameters:
  click_window: {default: 30, values: [1, 7, 14, 30]}
measures:
  early_orders: {expr: "orders@D{click_window}"}
```

`{"measures": ["early_orders"], "by": ["click_window"]}`; `"filters": {"click_window": [1, 7]}` keeps two. The rows are
compared, never added up: totals over them are refused, and the note `PER_VALUE` says it. Such a parameter is read in a
formula (`@D{n}`), a nested measure's `of`, a funnel's `within: "{n} days"`, and as `drop_above`,
`drop_below` and `drop_largest` of a trim and `quantile` of a cap
([why](design/parameters.md)). A parameter that is a day, left at a default other than `as_of`, is noted
(`PARAMETER_DEFAULT`).

## Codes of missing answers

Surveys, forms and sensors write "no answer" as a value: -88, -99, "N/A". Say so once, on the column:

```yaml
tables:
  answers: {missing: {spend: [-88, -99], note: "N/A"}}
```

Every measure, condition and dimension then reads the column as empty on those rows: an average is over those who
answered, a breakdown has a row without a value, `count` of the column is the number of valid answers, and a note says
how many rows had none. A filter that names a code is refused ([why](design/missing-codes.md)).

## Small samples

A ratio over a handful of customers is noise that looks like a number. A measure can carry a **guard**, a condition on
measures: where it does not hold, the measure is empty.

```yaml
  arppu: {expr: "revenue / nullif(buyers, 0)", guard: "buyers >= 20"}
```

The guard is counted in the same context as the measure: `arppu@paid@D7` is shown where `buyers@paid@D7 >= 20`, in each
row of the answer and in the totals row. A measure built on a guarded one is empty where it is (`arppu - aov`). The
measures inside a guard are taken without their own guards. Each answer with a guarded measure says so in `notes`. Any
condition works (`new_customers >= 30 AND buyers >= 10`); it is the `IF([Customers] < 30, BLANK(), …)` of DAX written once
in the model.

A nested measure asks the guard in each of its groups: over a `kwh` guarded by `readings >= 2`,
`{agg: avg, of: kwh, per: meter}` is the average over the meters with two readings or more.

A trim, a cap or a dimension by a guarded measure asks the guard per entity: one it hides is not ranked and is in no bin.

Against noise in a whole breakdown, the model may say how small a row may be: `min_group: "buyers >= 30"`. The rows of a
breakdown where it fails are not dropped but merged into one row, flagged `is_other`, whose measures are counted again
over the merged rows (as Snowflake's aggregation policies keep a remainder group), so every customer stays in some row.
A calendar key, a cohort key or a step of life is never merged: by month and country, the small countries of each
month make that month's row `is_other` (the "Other" of Tableau, Looker and Power BI is a member of a category, the
time axis stays), and a breakdown by month alone merges nothing. The condition holds only in a request that reads a
fact its measures are on (Snowflake's policy guards the queries on its table): `min_group: "sellers >= 30"` merges
the rows of sales, not those of `review_score` by state. `"min_group": false` in a request shows the small rows as they are.

A row in several small groups through a bridge (a sale with two tags) counts once in the row `is_other`.

A request may keep only the rows where a measure's value holds, HAVING of SQL in the words of `filters`:
`"having": {"buyers": {"between": [100, null]}}` keeps the rows with at least 100 buyers, before `sort` and `limit`. The
totals row still counts every row, and a note says so. As SQL's HAVING, it may name a measure the answer does not show
(`"measures": ["revenue"], "having": {"orders": {"between": [10, null]}}`). A formula that compares is a flag, true or
false, kept with `"having": {"big": true}` (`"formulas": {"big": "revenue > 1.2 * revenue@total(customer)"}`); a row
where it has no value (an empty measure) is neither.

`"guards": false` in a request shows the values a guard hides, with a note that the guards are off; a request
cannot change a threshold, which is part of what the measure means.

## Decimal places

`round: 2` on a measure gives it its decimal places: `revenue: {fact: orders, agg: sum, expr: amount, round: 2}` answers
1.01 where the floats add up to 1.00499999999999989, a half away from zero, the same on all seven databases. `sort`,
`limit`, `having` and `rank` read the rounded value, so two rows equal to the cent are equal. Formulas and nested
measures read the value as computed (no profit made of rounded parts), a total is counted and then rounded, and `@share`
and `@relative_change` are not rounded ([why](design/rounding.md)). `round(x, 2)` in a formula gives the same number as the key. `units: {EUR: {round: 2}}` at the top of the model gives every measure in
euros its two places. Where the rounded rows of a sum add up to another number than its total, the note `TOTAL_ROUNDED` says so with both.

# Behaviour as a dimension

A measure per entity as its attribute: bins, quantiles, peers, first and last values. [Back to the README](../README.md).

## Behaviour of an entity as a dimension

"Customers with two orders or more in their first week" is a condition on what a customer did. A dimension can be a
measure counted per entity; it is then an attribute of the entity like its country: a breakdown, a filter of a
request, or a condition of a modifier.

```yaml
dimensions:
  orders_d7: {measure: orders@D7, description: orders in the customer's first 7 days}
modifiers:
  repeat_d7: {where: "{orders_d7} >= 2"}
measures:
  repeat_share: {expr: "new_customers@D7@share(repeat_d7)"}     # share of a cohort with two orders or more in its first week
```

```python
engine.show({"measures": ["new_customers", "revenue"], "by": ["orders_d7"]})          # how many customers made 1, 2, 3… orders
engine.show({"measures": ["repeat_share", "arpu@D30@repeat_d7"], "by": ["cohort_month"]})
```

- The value is counted per entity on its rows up to `as_of`, in the measure's own context (its filters, its life
  window), never in the request's: `period`, `filters` and `by` do not change what a customer did in the first week.
  A row without a date counts too, as it does in an answer without `period` (there it is in the empty month); only a
  life window, which needs a day of life, leaves it out.
- An entity without rows has the measure's value over none (0 orders). An entity the measure leaves out has no value:
  it has not lived the life window by `as_of`, or a condition on the entity's own dimensions does not hold for it
  (`revenue@de` is empty for a customer outside Germany, while `revenue@paid`, a condition on the orders, is 0 for a
  customer without paid orders), as DAX's CALCULATE gives BLANK for a customer its filters leave out. Such an entity
  is in the empty group of a breakdown and fails every condition. For a young entity the answer says so in `notes`,
  unless the measure that reads the dimension has a life window as long (`new_customers@D7@repeat_d7`); for the entities
  a trim or a condition leaves out, a note (`LEFT_OUT`) names it.
- The measure may be of any kind: a base measure with filters and a life window, a formula (`customer_aov: {measure:
  aov}`, each customer's revenue over their orders), a nested measure, a trimmed or a shifted one
  (`revenue@shift(-1, month)`: the rows a month before `as_of`, the customer as it was then). Its facts need the entity.
  A trim ranks every entity together (there is no breakdown) and leaves the outliers out, so `revenue@no_whales` is
  empty for a whale (a cap leaves nobody out). In a formula each base measure is empty for the entities it leaves
  out, and the formula is computed over those values, empty when one of them is (SQL's rule, as in MetricFlow and Cube;
  DAX reads a blank as 0): `revenue@de - revenue` is empty outside Germany. An entity without rows has the formula over none (0 revenue,
  empty `aov`). No window over dates (no row of the answer to end
  on), `@total` or `@ignore`. This is the "metric as a dimension" of dbt MetricFlow and the subquery dimension of Cube.
- A value that may come from adding floats (a `sum`, `avg` or `stddev`, a capped measure, a formula over one) is rounded
  to 6 decimal places, as a trim's score is: the statement reads it in several places, and Trino and ClickHouse
  compute it again each time, adding in another order, so a customer's last bit could differ between two readings and
  its rows split or fall out of a bin. A count, `min`, `max` or median is exact and kept as it is (a count stays a whole
  number; on PostgreSQL a rounded sum of integers is a double).
- Recency is a condition against the request's `as_of`: `{as_of}` in the `where` of a measure or a modifier is that
  day, a date (`lapsed: {where: "{last_order} BETWEEN {as_of} - 364 AND {as_of} - 91"}`, `late: {fact: orders, agg:
  count, where: "order_date > {as_of} - 30"}`), so an RFM segment needs no date written into the model and the same
  request as of another day reads its own (Rill's `as of watermark`; DAX's `TODAY()` is the moment of the query, here
  the answer for a past day stays the same). For a measure of a fact with a `watermark` it is the fact's last day of
  data when that comes before `as_of`: "the last 30 days" of orders loaded up to 9 March end on 9 March, not on days
  the orders have no rows for. A rollup does not hold a measure that reads it.
- `period: request` counts the measure in the request's period instead (with a time shift, in the shifted days), still
  up to `as_of`, as Tableau's `{FIXED}` under a date filter in context: `{measure: orders, period: request}` is how many
  orders a customer placed in the months asked for (customers who bought in store and online in the
  quarter), `{measure: avg_discount, per: item, period: request}` an item's average discount in those days. Only the period: the request's filters and `by` never reach it. Without a period, up to `as_of`. No life window
  with it (a life counts days from the anchor, not those of a period).
- Dates of its own: `period: [2000-01-01, 2003-12-31]` counts the rows of those days (up to `as_of`) whatever the
  request's (items sold five times or more on one day of 2000-2003, in a February report), as a DAX column
  computed with its own dates. Or whole periods around the request's: `period: {unit: year, from: -2, to: 0}` is the
  request's year and the two before (November 2001 reads 1999-2001), `{unit: month, from: -1, to: -1}` the
  month before a month's report, as DAX's PARALLELPERIOD; without a period in the request, up to `as_of`.
- `bins: [0, 50, 100, 200]` puts the value in bins, named by their lower edge: 0, 50, 100 or 200 (200 or more); a value
  below the first edge is in the bin below it, named minus infinity (it sorts first; `"-Infinity"` in JSON, as Looker's
  tier "Below 0", in its interval style "(-inf, 0)"); a customer with no value (too young, or no orders for an average)
  has no bin, the empty key. A count binned from 0 has no bin below and stays a whole number. As Looker's tiers and the
  bins of Power BI and Tableau, a breakdown with a few rows instead of one per value, and a filter by bin
  (`{"customer_aov": [100]}`; the bin below: `{"customer_aov": {"between": [null, -1]}}`). Bins of one width:
  `bins: {width: 50}` makes every multiple of 50 an edge (floor(value / 50) * 50, as the bins of a size of Tableau and
  Power BI); `{width: 50, from: -25}` starts the edges at -25 (-25, 25, 75, ...: round(revenue / 50)), a
  value below `from` in the bin minus infinity.
- `bins` puts a number column into bins as well, not only a dimension from a measure, and listed edges may carry
  `labels`, written or made (`integer`: 0-9, 10-99, 100+; `interval`: `[0, 10)`, `>=100`; made for bins of one width too, `0-499`): `age_band: {table:
  customers, expr: age, bins: [0, 25, 45, 65], labels: integer}`.

**Groups by quantiles**, computed from the data: `spent_quarter: {measure: revenue, bins: {quantiles: 4}}` puts each
customer in a quarter, 1 the lowest; `{quantiles: [0.8, 0.95]}` makes tiers, the third the top 5 %. Every entity with
rows of the measure is ranked, whatever the filters keep (`among` ranks a part); equal values share a group
([why](design/quantile-groups.md)).

**Those most like an entity.** `{measure: revenue, agg: avg, peers: {alike_in: orders_d7, nearest: 40, same:
[country]}}` is, for each customer, the average revenue of the 40 others of the same country nearest in the number of
early orders (all as near as the 40th, never the customer); `within` limits the distance, `among` says who may be a peer
([why](design/peers.md)).

**A window the request chooses.** `define` also makes a value per entity in days of its own, whatever the request's
`period`: customers with an order in January and February and none in March, and their revenue in April:

```json
{"measures": ["revenue"], "period": ["2026-04-01", "2026-04-30"], "as_of": "2026-05-01",
 "define": {"q1": {"measure": "orders", "period": ["2026-01-01", "2026-02-28"]},
            "march": {"measure": "orders", "period": ["2026-03-01", "2026-03-31"]}},
 "filters": {"q1": {"gt": 0}, "march": 0}}
```

`{"of": "last_status", "period": ...}` reads a first or last value of the model in another window. A window `as_of` cuts
has the note `WINDOW_SO_FAR` ([why](design/define-groups.md)).

The same per value of another dimension, for a session or a basket: `per` names the dimension, and the measure is
counted per value of it, up to `as_of`, then is a dimension of every row with that value.

```yaml
dimensions:
  visit: {table: orders, expr: "concat(customer_id, '/', order_date)"}      # REES46: user_session of the events
  visit_orders: {measure: orders, per: visit}
  visit_refunds: {measure: orders@refunded, per: visit}
```

```python
engine.show({"measures": ["revenue"], "by": ["month"], "filters": {"visit_orders": {"between": [2, None]}, "visit_refunds": 0}})
```

A value of `per` without the measure's rows has 0 for a sum or a count; a row without a value of `per` has no value.
A session has no anchor, so no life window; a fact that cannot reach `per` is empty with a note. Only the values the
request's rows can have are counted (those of the fact's rows in the period that pass the request's filters on plain
dimensions), each still over all its rows up to `as_of`: a January question about German sessions groups those
sessions, not every session ever, as `EXISTS` in SQL reads only the lines of the orders that passed. Two such dimensions of the same `per` over the same fact (a visit's orders and refunds, a
session's carts and purchases) are counted by one GROUP BY, each measure's condition inside its own aggregate: the fact
is read once for both.

A session still reads every row up to `as_of`, since nothing in the data says that a session ends. When the model
says how long a value lasts, `longest` on the dimension (a session's events are within that time of each other), a value
met in the period is counted over its rows near the period only, the period with that margin on each side:

```yaml
dimensions:
  session: {table: events, expr: visit_id, longest: 2 days}       # Amplitude closes a session after 24 hours at most
```

It is a promise of the model: a row of a session farther from the period than `longest` is not counted (REES46's
sessions break it, so its model does not make it: 1 % of its 90 million session ids span more than a day).

### The first and the last value

What an entity was at its start (the plan of a user's first event, the category of the first product seen, an
employee's first title) or is now is a value of one of its rows, not an aggregate. A dimension with `take` reads it:

```yaml
dimensions:
  first_plan: {fact: events, expr: level, take: first, ties: event_id}     # the plan of the user's first event
  first_category: {fact: events, table: products, expr: category, take: first}
  first_bought_category: {fact: events, table: products, expr: category, take: first, where: "event_type = 'purchase'"}
  last_status: {fact: orders, expr: status, take: last, ties: [amount desc, order_id]}
```

The value is that of the entity's earliest row of the fact (`last`: latest) up to `as_of`: by date, then `time`, then
`ties`, then the smallest value (the largest for `last`); rows without a value are skipped (DAX's FIRSTNONBLANKVALUE).
With `where` only the rows that meet the condition are read (the category of the first product bought, not the first
viewed; a fact's column, `{dimension}` placeholders of the tables it joins and `{as_of}`), so an entity with no such
row has none. It is the same on every row of every fact of the entity, and works as a breakdown, a filter and in
conditions (`{first_plan} = 'paid'`). `period` and filters do not change it; `as_of` does: a customer whose first order
came after it has none, and the last status is the last one known that day. Unlike a dimension of a state (`plan_then`:
the plan in force at each row's time), it has one value per entity ([why](design/first-last-value.md)).

### A dimension over dimensions

A segment is often a few words over values the model has already: an RFM segment over a customer's orders and spending,
"seller in the customer's state" over two states. A dimension without `table` whose `expr` reads `{dimensions}` is
computed on each row from theirs, so the segments are the rows of one breakdown:

```yaml
dimensions:
  frequency: {measure: orders_placed}
  segment: {expr: "CASE WHEN {frequency} >= 10 THEN 'frequent' WHEN {frequency} >= 2 THEN 'returning' ELSE 'one-off' END"}
  recency: {expr: "CASE WHEN {last_order} > {as_of} - 30 THEN 'recent' ELSE 'lapsed' END"}    # {as_of}: the request's
  same_state: {expr: "CASE WHEN {customer_state} = {seller_state} THEN 'same' ELSE 'other' END"}
```

It may read dimensions of tables, dimensions from measures, first or last values and other dimensions over dimensions,
not a dimension of a state; a circle is refused when the model is read. A fact that does not reach something it reads
has no link to it (empty, with a note). An empty input is NULL in the expression: say what it means
(`WHEN {frequency} IS NULL`) ([why](design/dimension-over-dimensions.md)).

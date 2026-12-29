# From zero to the first cohort report

This guide takes you from an empty folder to a cohort report. The report shows the revenue per new customer in the first
30 days, only for cohorts that have lived 30 days, with and without the largest customers, next to the retention
triangle. You need Python 3.11 or newer and some SQL; you do not need to know the library.

Every block of code below runs as written, in order, from the repository's folder: a test runs this file and checks
that the tables printed here are the ones you will see.

## 1. Install

```bash
pip install -e ".[duckdb]"
```

Before the tour, `python -m maratus demo` asks five questions of a shop it makes in memory, each with the SQL one
writes first, its wrong number and the reason. `demo --write DIR` leaves that shop, its model and a script to change.

## 2. The data

`examples/shop/data.sql` makes a small synthetic shop. It has 5,000 orders of 400 customers from January to May 2026,
and some customers spend forty times more than the others. Installed with `pip` and without the repository? Save [that file](../examples/shop/data.sql) under the same path in your folder first. Put it into a DuckDB file:

```python
import duckdb

duckdb.connect("shop.duckdb").execute(open("examples/shop/data.sql").read()).close()
```

The tables the model below reads:

- `orders`: `order_id`, `customer_id`, `order_date`, `amount`, `status` (`completed` or `refunded`)
- `customers`: `customer_id`, `first_order_date`, `country` (empty for some customers)

## 3. The model

A model says what the tables mean, once, so that a request can be short. Save this as `model.yaml`:

```yaml
# model.yaml
name: shop

tables:
  customers: {key: customer_id}

# whose cohorts we count, and the date each one's life starts
entity: {table: customers, key: customer_id, anchor: first_order_date}

facts:
  orders:    {table: orders, date: order_date, entity: customer_id}
  customers: {table: customers, date: first_order_date, entity: customer_id}   # one row per customer: the size of a cohort

dimensions:
  country: {table: customers, expr: country}
  status:  {table: orders, expr: status}

measures:
  revenue:        {fact: orders, agg: sum, expr: amount}
  orders:         {fact: orders, agg: count}
  buyers:         {fact: orders, agg: count_distinct, expr: customer_id}
  new_customers:  {fact: customers, agg: count}
  arpu:           {expr: "revenue / nullif(new_customers, 0)", description: revenue per new customer}
  retention:      {expr: "buyers / nullif(new_customers, 0)", description: share of a cohort that bought}
  completed_arpu: {expr: "revenue@completed / nullif(new_customers, 0)", description: arpu of completed orders}

modifiers:
  completed: {filters: {status: completed}}
  no_whales: {trim: {measure: revenue, drop_above: 0.99}}      # without the customers above the 99th percentile of revenue
```

- An **entity** is who has a life: here a customer, whose life starts at the first order (the **anchor**).
- A **fact** is a table of rows with a date. `orders` has the customer, so its rows have a day of the customer's life.
- A **measure** is an aggregate over a fact (`sum`, `count`, `count_distinct`, …) or a formula over other measures.
- A **modifier** changes a measure wherever it is used: `revenue@completed`, `arpu@no_whales`.
  Built-in modifiers need no definition. `@D30` is the first 30 days of each customer's life.

Check that the model agrees with the tables: the columns exist, the keys are unique, the types fit the aggregates.

```bash
python -m maratus check model.yaml shop.duckdb
```

## 4. The first request

A request names measures and a breakdown; the engine writes one SQL statement and DuckDB runs it.

```python
from maratus import Engine

engine = Engine.from_file("model.yaml", con="shop.duckdb")
engine.show({"measures": ["revenue", "orders", "buyers"], "by": ["month"]})
```

```text
month          revenue  orders  buyers
----------  ----------  ------  ------
2026-01-01   73,023.32     683     110
2026-02-01  264,751.79   1,509     237
2026-03-01  334,587.48   1,688     271
2026-04-01  243,692.77   1,060     156
2026-05-01   11,085.74      60      23
```

`month` needs no definition: every fact has a date, so `day`, `week`, `month`, `quarter` and `year` are always there.
A modifier goes after the measure's name:

```python
engine.show({"measures": ["revenue", "revenue@completed"], "by": ["month"]})
```

```text
month          revenue  revenue@completed
----------  ----------  -----------------
2026-01-01   73,023.32          65,530.42
2026-02-01  264,751.79         237,942.97
2026-03-01  334,587.48         311,151.98
2026-04-01  243,692.77         232,216.59
2026-05-01   11,085.74          10,452.86
```

In Python the same request can be written shorter, the measures first and every other key by its name; one name needs no
list. Both forms are one request:

```python
engine.show(["revenue", "revenue@completed"], by="month", period=["2026-01-01", "2026-02-28"])
```

```text
month          revenue  revenue@completed
----------  ----------  -----------------
2026-01-01   73,023.32          65,530.42
2026-02-01  264,751.79         237,942.97
```

The model can come without a file too: `Engine.from_text(yaml_text, con=...)` takes the YAML itself, and
`Engine.from_dict(model, con=...)` the same model as a Python dict. Both take the other arguments of `Engine.from_file`.

To see the SQL, call `print(engine.sql(request))`. To keep the answer, call `engine.run(request)`: it has `.rows`,
`.df()`, `.json()` and `.notes`.

## 5. Cohorts and life windows

`cohort_month` groups customers by the month of their anchor. `arpu@D30` is the revenue of each customer's first 30
days, divided by the number of customers. Only cohorts that have lived 30 days by `as_of` count: a customer who came
yesterday has not had 30 days to spend in, and would pull the average down. `as_of` is the last complete day
(yesterday when a request gives none): no measure reads a row dated after it, so a request as of a past day answers as
the tables stood that evening.

```python
engine.show({"measures": ["new_customers", "arpu@D30", "arpu@D30@completed", "completed_arpu@D30"],
             "by": ["cohort_month"], "as_of": "2026-05-31"})
```

```text
cohort_month  new_customers  arpu@D30  arpu@D30@completed  completed_arpu@D30
------------  -------------  --------  ------------------  ------------------
2026-01-01              110  1,148.94  —                             1,041.08
2026-02-01              128  2,569.41  —                             2,326.56
2026-03-01              135  1,852.99  —                             1,729.55
2026-04-01               27  3,302.96  —                             3,134.45
note: new_customers@completed@D30: empty, because customers has no link to status
note: revenue@D30, new_customers@D30, revenue@completed@D30: empty in the rows after 2026-05-02, the last cohort day old enough for D30 by as_of (2026-05-31): a cohort too young for the window has no value yet, not 0
note: revenue@D30, revenue@completed@D30: the data of orders ends on 2026-05-09 (the day of its latest row, by the data profile), before as_of (2026-05-31): the cohorts after 2026-04-10 are shown as if they had lived the whole window, and the days they lived after 2026-05-09 are not loaded: their values are not final; `as_of: data` leaves such cohorts out
```

Read the notes. `arpu@D30@completed` applies the filter to both parts of the formula, and the customers table has no
order status, so that column is empty, and the engine says why instead of dropping the filter. `completed_arpu` puts the
filter where it belongs, on the revenue only. The second note says what a cohort month with no customer old enough
would show: empty, not 0 (here every cohort month has some; with `as_of` on 15 April, April's would be empty). The
third is about the data: the shop's last order is of 9 May, so of the customers who came after 10 April nobody was seen for
30 days, though `as_of` says that they lived them, and April's ARPU is not final. With `as_of` on 9 May the April row counts
its customers of 1 to 10 April alone, and a note says that only a part of that month has lived 30 days yet;
`complete(arpu@D30)` in a request's `formulas` marks such rows, true or false.

## 6. The triangle

Broken down by the cohort and the month of life, the same measures make the retention triangle:

```python
engine.show({"measures": ["retention", "arpu"], "by": ["cohort_month", "life_month"], "as_of": "2026-05-31"})
```

```text
cohort_month  life_month  retention      arpu
------------  ----------  ---------  --------
2026-01-01             0       1.00  1,148.94
2026-01-01             1       0.74    195.59
2026-02-01             0       1.00  2,569.41
2026-02-01             1       0.55    305.29
2026-03-01             0       1.00  1,852.99
2026-03-01             1       0.58    484.62
2026-04-01             0       1.00  3,302.96
note: buyers, revenue by life_month: the data of orders ends on 2026-05-09 (the day of its latest row, by the data profile), before as_of (2026-05-31): the steps of a cohort that reach past 2026-05-09 are 0 or not final because their days are not loaded, not because nothing happened; `as_of: data` shows only the steps the data holds whole
```

`life_month` 0 is days 0 to 29 of each customer's life, 1 is days 30 to 59; day 0 is the day of the first order. A cell is shown once its whole cohort has
lived through it, so the April cohort has no month 1 yet. Retention is 1.00 in month 0 because a
customer's life starts with an order.

## 7. Outliers

A few large customers move an average a lot. `no_whales` removes the customers above the 99th percentile of revenue,
counted in each row of the breakdown separately:

```python
engine.show({"measures": ["arpu@D30", "arpu@D30@no_whales"], "by": ["cohort_month"], "as_of": "2026-05-31"})
print(engine.explain("arpu@D30@no_whales"))
```

```text
cohort_month  arpu@D30  arpu@D30@no_whales
------------  --------  ------------------
2026-01-01    1,148.94            1,131.17
2026-02-01    2,569.41            1,741.93
2026-03-01    1,852.99            1,174.89
2026-04-01    3,302.96            1,363.07
note: revenue: the rows of orders without an entity (customer_id empty) are not ranked by no_whales: they are kept, whole (`unranked: drop` on the trim leaves them out)
note: revenue@D30, revenue@D30@no_whales: the data of orders ends on 2026-05-09 (the day of its latest row, by the data profile), before as_of (2026-05-31): the cohorts after 2026-04-10 are shown as if they had lived the whole window, and the days they lived after 2026-05-09 are not loaded: their values are not final; `as_of: data` leaves such cohorts out
arpu@D30@no_whales = (revenue@D30@no_whales / NULLIF(new_customers@D30@no_whales, 0))
  revenue@D30@no_whales: sum of amount in orders; days 0..29 of each entity's life, cohorts that lived 30 days by as_of; without the entities above the 0.99 quantile of revenue@D30 in each row of the breakdown
  new_customers@D30@no_whales: count of rows in customers; cohorts old enough for 30 days by as_of; without the entities above the 0.99 quantile of revenue@D30 in each row of the breakdown
```

The whales are removed from both the revenue and the number of customers, so the average stays an average. In
February the revenue per customer is a third lower without them. `new_customers@D30@share(no_whales)` is the share of customers
kept. To keep every customer and count a whale as the 99th percentile instead (winsorizing), declare
`capped: {cap: {measure: revenue, quantile: 0.99}}` and ask for `arpu@D30@capped`.
The note says what the trim cannot rank: an order without a customer (a guest's) is no customer's, so it is kept
whole; `unranked: drop` on the trim leaves such orders out. A trim can rank other things than the entity too:
`no_big_orders: {trim: {measure: revenue, per: order, drop_above: 0.99}}`, with a dimension `order` (the order's id), leaves out the
largest 1 % of the orders of each row.

## 8. Check the numbers against your own SQL

A number is trusted once it agrees with a query written by hand. Keep that query in the model as a **control**; add
this at the end of `model.yaml`:

```yaml
# add to model.yaml
controls:
  revenue_by_month:
    request: {measures: [revenue, orders], by: [month]}
    sql: |
      SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount), count(*)
      FROM {orders} GROUP BY 1
```

`{orders}` stands for the table of the fact. Run every control; the exit code is 1 when one of them differs, so this
fits CI:

```bash
python -m maratus reconcile model.yaml shop.duckdb
```

## What next

- Breakdowns by an attribute of the cohort, many-sided filters, shares, time shifts and rolling windows: [requests](requests.md) and [modifiers](modifiers.md).
- What exactly each measure counts in every corner (empty groups, young cohorts, ties at a trim threshold): SEMANTICS.md.
- A fuller model of the same shop, with ad spend, campaigns and their roles: `examples/shop/model.yaml`.
- No model to write at all: `extends: shop` (or `subscriptions`, `acquisition`) and a `map` of your tables and columns
  gives the standard measures of the subject; `python -m maratus pack shop` prints the map to fill in
  ([packs](tables.md#packs-a-model-built-on-another)).
- An AI assistant over your model: [the MCP server](assistants.md).

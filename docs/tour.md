# A tour

One page that builds a model step by step, on three customers and five orders: one table, a join, dates, a request,
modifiers, cohorts, checks, and then where each further feature is described. [Back to the README](../README.md).

Every block of code runs as written, in order: a test runs this page and compares each table with what the code prints.
[The guide](guide.md) does the same on a larger shop, from an empty folder to a cohort report;
[the reference](reference.md) lists every key of a model and a request; [SEMANTICS.md](../SEMANTICS.md) says what every
number means.

## A first answer

Three customers and five orders, a model, and the revenue per customer in the first 30 days of each monthly cohort, as
of 29 March.

```python
import duckdb
from maratus import Engine

con = duckdb.connect()
con.execute("""
CREATE TABLE customers (customer_id INT, first_order DATE, country VARCHAR);
CREATE TABLE orders (order_id INT, customer_id INT, day DATE, amount DECIMAL(10, 2), status VARCHAR);
INSERT INTO customers VALUES (1, '2026-01-05', 'DE'), (2, '2026-01-20', 'FR'), (3, '2026-03-20', 'DE');
INSERT INTO orders VALUES (1, 1, '2026-01-05', 100, 'paid'), (2, 1, '2026-01-25', 50, 'paid'),
    (3, 2, '2026-01-20', 30, 'refunded'), (4, 2, '2026-03-29', 500, 'paid'), (5, 3, '2026-03-20', 40, 'paid');
""")

open("model.yaml", "w").write("""
entity: {table: customers, key: customer_id, anchor: first_order}    # whose life is counted, and where it starts
facts:
  orders:    {date: day, entity: customer_id}
  customers: {date: first_order, entity: customer_id}
measures:
  revenue:            {fact: orders, agg: sum, expr: amount}
  new_customers:      {fact: customers, agg: count}
  spend_per_customer: {expr: revenue / new_customers}
""")

engine = Engine.from_file("model.yaml", con=con)
engine.show({"measures": ["new_customers", "spend_per_customer@D30"], "by": ["cohort_month"], "as_of": "2026-03-29"})
```

```text
cohort_month  new_customers  spend_per_customer@D30
------------  -------------  ----------------------
2026-01-01                2                   90.00
2026-03-01                1                       —
note: revenue@D30, new_customers@D30: empty in the rows after 2026-02-28, the last cohort day old enough for D30 by as_of (2026-03-29): a cohort too young for the window has no value yet, not 0
```

`spend_per_customer@D30` is `spend_per_customer` in the first 30 days of each customer's life. January's two customers spent 180 in theirs. The
March customer has lived 10 days, so March has no value yet. In a Python call the same request can be shorter,
`engine.show(["new_customers", "spend_per_customer@D30"], by="cohort_month", as_of="2026-03-29")`, and the model needs no
file: `Engine.from_text(...)` takes the YAML itself, `Engine.from_dict(...)` the same as a dict. The SQL one writes
first says something else:

```python
for row in con.execute("""
    SELECT date_trunc('month', c.first_order) AS cohort, sum(o.amount) / count(DISTINCT c.customer_id) AS spend_per_customer
    FROM customers c JOIN orders o USING (customer_id) GROUP BY 1 ORDER BY 1
""").fetchall():
    print(f"{row[0]:%Y-%m}", row[1])
```

```text
2026-01 340.0
2026-03 40.0
```

January is 340 there, because an order of 500 made almost ten weeks after the first one is counted; March is 40, as if the
cohort had collapsed, though it is 10 days old. Every number above comes from one statement: `print(engine.sql(request))`.

## A model of one table

A **fact** is a table of rows with a date. A **measure** is an aggregate over a fact (`sum`, `count`, `count_distinct`,
`avg`, `median` ...) or a formula over other measures. That is a whole model:

```python
open("one.yaml", "w").write("""
facts:
  orders: {date: day}                    # the table is the fact's name; `table:` says otherwise
measures:
  revenue:     {fact: orders, agg: sum, expr: amount}
  order_count: {fact: orders, agg: count}
  aov:         {expr: revenue / order_count, description: average order}
""")
engine = Engine.from_file("one.yaml", con=con)
engine.show({"measures": ["revenue", "order_count", "aov"], "by": ["month"], "as_of": "2026-03-29"})
```

```text
month       revenue  order_count     aov
----------  -------  -----------  ------
2026-01-01   180.00            3   60.00
2026-03-01   540.00            2  270.00
note: orders: no row at all, for anybody, in the month 2026-02 (by the data profile): a sum or a count of it is 0 there whether nothing happened or nothing was loaded
```

`month` needs no definition: every fact with a date has `day`, `week`, `month`, `quarter` and `year`. A division by 0 is
empty, on every database. `expr` and `where` are SQL over the fact's table; what a formula says is checked when the
model is loaded.

`con` is a DuckDB connection or the path of a DuckDB file. A table that lives in a schema or a catalog is named with
`source:` (`tables: {orders: {source: sales.orders}}`); files are read with
`Engine.from_file("model.yaml", tables={"orders": "read_parquet('orders.parquet')"})`
([where the tables are](tables.md#where-the-tables-are)).

## A second table and a join

A **dimension** is what a measure can be broken down and filtered by. One of another table needs the table's key and the
join: which column of the fact holds it.

```python
open("two.yaml", "w").write("""
tables:
  customers: {key: customer_id}
facts:
  orders: {date: day, joins: {customers: customer_id}}
dimensions:
  country: {table: customers}            # the column of the same name; `expr:` says otherwise
  status:  {table: orders}
measures:
  revenue:     {fact: orders, agg: sum, expr: amount}
  order_count: {fact: orders, agg: count}
""")
engine = Engine.from_file("two.yaml", con=con)
engine.show({"measures": ["revenue", "order_count"], "by": ["country"], "as_of": "2026-03-29"})
```

```text
country  revenue  order_count
-------  -------  -----------
DE        190.00            3
FR        530.00            2
```

- A table joins others too (`campaigns: {key: campaign_id, joins: {agencies: agency_id}}`), so a fact reaches tables
  several joins away. Two ways to one table are refused: declare a **role** for one of them, a second name of the table
  (`acq_campaigns: {table: campaigns, key: campaign_id}`, the campaign that brought the customer).
- Several facts stand side by side in one request (`revenue` of orders, `spend` of ad spend): each is counted apart and
  then stacked, so they never multiply each other's rows. A measure whose fact cannot reach a dimension is empty, and a
  note says so.
- A **bridge** (a product in several categories) and a **hierarchy** (people and their managers) are joins too:
  [tables and joins](tables.md#roles-joins-and-bridges).
- A table the warehouse does not have (one row per incident from a log, sessions from hits, several logs as one, any
  SELECT) is [made in the model](tables.md#tables-made-in-the-model).

## A normalised schema needs no SQL

A line of an order has no date and no customer of its own: its order has. Name them as dimensions and put them in
braces, and every line has its order's date and the person behind it, through the joins:

```python
shop = duckdb.connect()
shop.execute("""
CREATE TABLE customers (customer_id INT, person_id INT);             -- one person may have several customer rows
CREATE TABLE orders (order_id INT, customer_id INT, bought_at DATE);
CREATE TABLE items (order_id INT, price DECIMAL(10, 2));
INSERT INTO customers VALUES (10, 1), (11, 1), (12, 2);
INSERT INTO orders VALUES (1, 10, '2026-01-05'), (2, 11, '2026-02-10'), (3, 12, '2026-02-20');
INSERT INTO items VALUES (1, 100), (2, 30), (3, 20), (3, 25), (4, 7);    -- order 4 is not there
""")
open("lines.yaml", "w").write("""
tables:
  customers: {key: customer_id}
  orders:    {key: order_id, joins: {customers: customer_id}}
  items:     {joins: {orders: order_id}}
  persons:   {groups: {of: orders, per: "{person}", columns: {first_at: {agg: min, expr: bought_at}}}}
entity: {table: persons, key: person, anchor: first_at}
facts:
  orders: {date: bought_at, entity: "{person}"}
  items:  {date: "{order_date}", entity: "{person}"}
dimensions:
  order_date: {table: orders, expr: bought_at}
  person:     {table: customers, expr: person_id}
measures:
  revenue: {fact: items, agg: sum, expr: price}
  buyers:  {fact: items, agg: count_distinct, expr: "{person}"}
""")
lines = Engine.from_file("lines.yaml", con=shop)
lines.show({"measures": ["revenue", "buyers"], "by": ["month"], "as_of": "2026-03-29"})
```

```text
month       revenue  buyers
----------  -------  ------
2026-01-01   100.00       1
2026-02-01    75.00       2
—              7.00       0
```

The line whose order is missing keeps its price and has no date: it is in the whole and in no month. A table of
`groups` makes the person, who has no table of its own, so cohorts work too
([through joins](tables.md#dates-and-entities-through-joins)). A spreadsheet's `"Client ID"` gets a plain name in
[`columns` and `source`](tables.md#names-from-outside-and-columns-of-the-models-own).

## Dates

`as_of` is the last complete day: no measure reads a row dated after it, so a request as of a past day answers as the
tables stood that evening. Without it, it is yesterday (less the model's `as_of_lag`), and on old data a relative period
then finds nothing: give `as_of`, or `"as_of": "data"`, the last day there is data for.

`period` cuts the dates of the rows. It takes two dates, or words counted back from `as_of`: `"last 7 days"`,
`"last 3 months"` (the three complete months), `"this month"`, with `day`, `week`, `month`, `quarter` and `year`.

```python
engine.show({"measures": ["revenue", "revenue@delta(-1, month)"], "by": ["month"], "period": ["2026-02-01", "2026-03-29"], "as_of": "2026-03-29"})
```

```text
month       revenue  revenue@delta(-1, month)
----------  -------  ------------------------
2026-02-01     0.00                   -180.00
2026-03-01   540.00                    540.00
note: orders: no row at all, for anybody, in the month 2026-02 (by the data profile): a sum or a count of it is 0 there whether nothing happened or nothing was loaded
```

Every month of the period has its row, a quiet one too (`"fill": false` keeps only those with data). Calendar keys in
`by`: `day` ... `year`, `hour`, `minute`, `day_of_week`, `month_of_year` and more. A model may add a fiscal or a retail
calendar, a time zone, a second date of a fact (`dates: {refunded: refunded_on}` and a measure that follows it):
[dates, calendars, time zones](time.md).

## A request

A request is a mapping, so a client can send it as JSON:

```python
engine.show({"measures": ["revenue", "order_count"],
             "by": ["country"],
             "filters": {"status": ["paid"]},
             "sort": ["revenue", "desc"], "limit": 10,
             "totals": True, "as_of": "2026-03-29"})
```

```text
country  revenue  order_count  is_total
-------  -------  -----------  --------
FR        500.00            1     false
DE        190.00            3     false
—         690.00            4      true
```

- `filters` take a list of values, or a mapping: `{"not": [...]}` (rows without a value are **kept**, unlike SQL's `<>`;
  add `"empty": false` to drop them), `{"between": [10, 100]}`, `{"gt": 500}`, `{"contains": "un"}`; `or` and `and`
  join conditions over several dimensions.
- `totals` adds the request without `by`, computed again and not added up, so distinct counts and ratios are right in
  it. `subtotals` does the same level by level. `having` keeps the rows where a measure's value holds.
- `formulas` compose measures for one request: `{"formulas": {"margin": "revenue - spend"}, "measures": ["margin"]}`.

`engine.run(request)` gives the answer as data: `.rows`, `.df()`, `.json()`, `.notes`, `.sql`; `engine.df(request)`,
`engine.arrow(request)`, `engine.pl(request)` skip the Python objects. The whole of a request, `others`, `cube`, sorting
by several columns, saving an answer to Parquet or Excel: [requests](requests.md).

## Modifiers

`measure@modifier` is the same measure in an added context. A modifier on a formula goes down to the measures in it
(`aov@paid` is `revenue@paid / order_count@paid`), and modifiers chain. Some are declared in the model, as a filter, a
trim of outliers or a cap; many are built in.

```python
open("two.yaml", "a").write("""
modifiers:
  paid: {filters: {status: paid}}
""")
engine = Engine.from_file("two.yaml", con=con)
engine.show({"measures": ["revenue", "revenue@paid", "revenue@share(paid)", "revenue@share(country)"],
             "by": ["country"], "as_of": "2026-03-29"})
```

```text
country  revenue  revenue@paid  revenue@share(paid)  revenue@share(country)
-------  -------  ------------  -------------------  ----------------------
DE        190.00        190.00                 1.00                    0.26
FR        530.00        500.00                 0.94                    0.74
```

| modifier | what it does |
|---|---|
| `@shift(-1, month)` | the measure a month earlier, in the row of this month |
| `@delta(-1, month)`, `@relative_change(-1, month)` | the difference to it, and that over it |
| `@last(7, day)`, `@to_date(month)` | a rolling window, and month to date |
| `@share(paid)`, `@share(country)` | the part a filter keeps; the part of a row in the total over a dimension |
| `@total(country)`, `@ignore(country)` | not broken down by it; not cut by its filter |
| `@D7`, `@DAY7` | the first 7 days of a customer's life; exactly day 7 (next section) |

All of them, with the exact rules: [modifiers](modifiers.md).

## Cohorts and life windows

The **entity** is who has a life: here a customer, whose life starts at the **anchor**, the first order. A fact with the
entity's column (its own, or through a join) then has a day of life for every row, and `cohort_month` groups customers by the month of the anchor.

```python
open("three.yaml", "w").write("""
entity: {table: customers, key: customer_id, anchor: first_order}
facts:
  orders:    {date: day, entity: customer_id, not_null: customer_id}     # no order without a customer
  customers: {date: first_order, entity: customer_id}       # a row per customer: the size of a cohort
dimensions:
  country: {table: customers}
measures:
  revenue:       {fact: orders, agg: sum, expr: amount}
  buyers:        {fact: orders, agg: count_distinct, expr: customer_id}
  new_customers: {fact: customers, agg: count}
  arpu:          {expr: revenue / new_customers}
  retention:     {expr: buyers / new_customers}
modifiers:
  no_largest: {trim: {measure: revenue, drop_largest: 1}}
""")
engine = Engine.from_file("three.yaml", con=con)
engine.show({"measures": ["retention", "arpu"], "by": ["cohort_month", "life_month"], "as_of": "2026-04-30"})
```

```text
cohort_month  life_month  retention    arpu
------------  ----------  ---------  ------
2026-01-01             0       1.00   90.00
2026-01-01             1       0.00    0.00
2026-01-01             2       0.50  250.00
2026-03-01             0       1.00   40.00
note: buyers, revenue by life_month: 0 or not final in the steps of a cohort that reach past 2026-03-29: the data of orders ends on 2026-03-29 (its latest row, by the data profile), before as_of (2026-04-30), so their days are not loaded; `as_of: data` shows only the steps the data holds whole
```

- `@D30` is days 0 to 29 of a life; the anchor day is `DAY0`. Only cohorts that have lived the window by `as_of` are
  counted: a row with none has no value, not 0, and a row where only a part has lived it says so in a note.
- `life_day`, `life_week`, `life_month` break down by the step of life. A cell of the triangle is shown once its whole
  cohort has lived through it.
- A trim leaves out outliers in every row of the breakdown separately (`arpu@D30@no_largest`); a cap counts them as the
  threshold instead.

```python
engine.show({"measures": ["new_customers", "arpu", "arpu@no_largest"], "as_of": "2026-03-29"})
```

```text
new_customers    arpu  arpu@no_largest
-------------  ------  ---------------
            3  240.00            95.00
```

Survival curves, estimates of the cells not yet lived, other anchors (sign-up beside first order), several entities, a
second time axis: [cohorts](cohorts.md).

## Checks and notes

An answer carries **notes**, each with a stable code: what it could not count, what it left out, which rows are partial.
Read them. The model and the data are checked in four ways:

```python
print(engine.check())            # every table and column is there, the SQL binds, keys do not repeat
```

```text
the model agrees with the tables
```

- **check** (`python -m maratus check model.yaml shop.duckdb`): the model against the tables.
- **controls**: a request beside the same rows written by hand, kept in the model and compared by
  `engine.reconcile(con)`.

```yaml
controls:
  revenue_by_month:
    request: {measures: [revenue], by: [month], as_of: 2026-03-29}
    sql: SELECT CAST(date_trunc('month', day) AS DATE), sum(amount) FROM {orders} GROUP BY 1
```

- **invariants**: checks generated from the model, no SQL written (total = sum of groups, week = sum of days ...).
- **contracts**: the same watched over live data every night: repeated keys, rows that find no table, days once reported
  that have changed.

All four: [checking the numbers](checks.md). A **guard** (`guard: "buyers >= 20"`) empties a value that rests on
too few customers, and `round: 2` gives a measure its decimal places ([measures](measures.md)).

## What it assumes

What it assumes, and how it tells you when the data breaks it:

- **The model fits the tables.** An engine made with a connection warns at once (`ModelWarning`) of a table or a column
  that is not there, a sum of text, a date kept as text, each with its cure; a request that reads it is refused with
  the same words (`MODEL_MISFIT`).
- **A table's key is unique.** Facts of different grain never multiply each other's rows (each is counted apart, then
  stacked), but a fact's own rows are joined to a dimension table by that table's key. So an engine made with a
  connection counts the repeats of every key it joins by (and reads the rest of its **data profile**: each fact's last
  day, rows without a date or an entity, the values of small dimensions; the exact checks within a second,
  `profile_seconds`). A key that repeats, also only as the join compares it (`'1'` and `'01'` beside a number), is read
  one row per value, so nothing is counted twice; a column on which the copies differ is empty (`KEY_READ_ONCE`). Where
  the request reads such a column, the first note says so and for how many keys (`KEY_ROWS_DIFFER`): a filter leaves
  their rows out. A key nobody checked has `KEYS_NOT_CHECKED` ([why](design/safe-join.md)).
- **The profile may outlive a load.** It is a value (`engine.read_profile()`, `Engine(..., profile=...)`), not read
  again behind your back, but each answer asks the database's catalog whether a table it joins by its key was written to
  since. Such a table is read as unchecked: the same number whatever was loaded. A server takes `engine.renewed()` to
  read the profile again. What each database tells: [databases](databases.md#a-load-after-the-engine-was-made).
  `python -m maratus profile model.yaml shop.duckdb --out profile.json` in the pipeline reads every check
  and writes a file a server takes (`--profile profile.json`, `load_profile`).
- **SQL taken elsewhere** relies on its keys being unique: `engine.sql()` begins with a comment naming those nobody
  checked, and `engine.compile(request).assumes` lists every one it relies on.
- **A key finds its row.** A row whose key finds no row of the joined table is in the empty group of that table's
  dimensions; the answer's own statement counts such rows of its period for the joins the answer reads a dimension
  through (`ORPHAN_ROWS`, on DuckDB, PostgreSQL, pg_duckdb and Oracle), and says on ClickHouse, Trino and SQL Server
  that it does not count them (`ORPHANS_NOT_COUNTED`), or when a rollup answers a join it cannot count (the count is
  then not known). Where the statement does not count (there, and in total rows, a
  funnel, a sample, an inner statement or a difference), the profile's count over all the history is said instead
  (`ORPHANS_IN_DATA`), and so it is of a filter through such a join (`channel: paid`), which no such row passes. `period` beside a
  filter on another date for the same days cuts the rows by both, and says so (`PERIOD_CUTS_TOO`). A period past a fact's last day with rows says so
  (`DATA_ENDS`; for days of life such as `arpu@D90` with or without a period), and so do rows without a date (`ROWS_WITHOUT_DATE`) or without an entity (`ROWS_WITHOUT_ENTITY`) that
  the answer leaves out.
  Such a row is in the empty group whatever the dimension's expression makes of empty columns: `coalesce(channel,
  'unknown')` is 'unknown' for a campaign without a channel, and empty for a campaign that is not there.
- **Filter values are written as in the data.** `{country: "de"}` keeps no row where the data says `DE`; the answer
  says so (`FILTER_VALUE_NEAR`, and `FILTER_MATCHED_NOTHING` from the data profile's values of the dimension, or from
  the answer's own statement), and a dimension's `values` refuses an unlisted value.
- **A division by 0 is empty**, in a formula of the model or of a request, on every database.
- **A right number easily read wrong says so**, only when the data makes it so, and no number changes: a share or a
  rate of counts above 1 (`SHARE_ABOVE_ONE`); rows of a distinct count that add up past their total
  (`ROWS_ABOVE_TOTAL`); a distinct count summed per day beside the count itself (`DISTINCT_SUMMED`); an average or a
  quantile that left out rows without a value (`EMPTY_SKIPPED`); a trim or a `limit` that cuts between equal rows
  (`TIED_AT_CUT`). Every code: [the reference](reference.md).

## More of the model

**Nested measures**: a measure per customer, day or any dimension first, then an aggregate over those:
`{agg: median, of: revenue, per: entity}` is the revenue of the median customer. `of` may be a formula, `per` several
keys or a cohort, and windows go inside or outside. [Measures](measures.md#nested-measures).

**A value read through a dimension**: `{fact: orders, agg: sum, expr: "amount * {usd_rate}"}` reads a value kept in
another table, such as the rate in force on the row's day; a parameter of a request chooses the currency.
[Measures](measures.md#values-read-through-a-dimension).

**What an entity did, as its attribute**: `orders_d7: {measure: orders@D7}` is a dimension of customers: break down or
filter by it. Bins, quantile groups, the customers most like one, first and last values.
[Behaviour as a dimension](dimensions.md).

**States and intervals**: a subscription, a stay or a balance holds from `from` to `to`. A measure reads it at the end of
each row's days (`closing`), at the start, over every day, as starts and ends; `duration` is the time it held. A balance
is not added up over days. [States](states.md#states-and-intervals).

**The order of rows**: `previous`, `next` and `row_number` of a fact, the nearest row that fits a condition, pairs of
rows a time apart. [Order of rows](states.md#the-order-of-a-facts-rows).

**Funnels**: steps in order within a time limit, per customer or per session; each step is a measure.

```yaml
funnels:
  purchase:
    fact: events
    within: 1 day
    steps: {viewed: "event_type = 'view'", bought: "event_type = 'purchase'"}
```

[Funnels](funnels.md).

**Forecasts, running totals, ranks**: functions of a formula over the rows of the answer: `running(x)`, `previous(x)`,
`rank(x)`, `forecast(x, 3, auto)`, `anomaly(x, 28, 3)`; a plan beside the fact with its pace.
[Formulas](formulas.md).

**Packs**: a ready model of a subject (`shop`, `subscriptions`, `marketplace` ...) with your tables mapped onto it:
`extends: shop` and `map:`. [Packs](tables.md#packs-a-model-built-on-another).

## Why is this number what it is

```python
request = {"measures": ["revenue"], "by": ["country"], "as_of": "2026-03-29"}
print(engine.rows(request, {"country": "FR"}))     # the orders behind France's revenue
```

```text
customer_id  day         revenue
-----------  ----------  -------
          2  2026-01-20    30.00
          2  2026-03-29   500.00
```

- `engine.rows(request, cell)`: the rows a cell adds up.
- `engine.change_by(request, dimension)`: which members moved a number since the period before.
- `engine.difference(start, end)`: why two requests differ, a part for each difference of their definitions.
- `engine.mix_rate`, `engine.drivers`: a ratio's change split into mix and rate, the dimensions that explain it.
- `engine.revision(request, sent, dimension)`: why a number sent last week is another today: the part of the rows loaded since.

[Explaining a number](explain.md).

## Using it from elsewhere

- **An AI assistant** asks through an MCP server: it reads the catalog, sends a request, never writes SQL, and a refusal
  says what can be asked instead. `pip install "maratus[mcp]"`, then
  `python -m maratus mcp model.yaml shop.duckdb`. [Assistants](assistants.md). `private: [email]` on a table keeps a column out of
  every answer ([tables](tables.md#columns-no-request-may-read)).
- **BI tools** connect to a PostgreSQL endpoint (`python -m maratus serve model.yaml shop.duckdb`); saved
  requests are written as views, tables, Excel or Parquet files; a web page asks over JSON. [Out of Python](outputs.md).
- **Large tables**: [rollups](rollups.md) keep the sums of a day; [samples and sketches](statistics.md) read a
  part and say how far off it may be; [databases](databases.md).
- **Is it noise?** `"intervals": true` gives each number its confidence interval ([statistics](statistics.md#is-it-noise));
  an A/B test is one request with `experiment` ([experiments](experiments.md)).
- **Features for machine learning** as of each date, with nothing from after it: [features](features.md).
- **A model from what you have**: a draft from a dbt project (`dbt import target/manifest.json`) or from the queries people ran, or an Apache
  Ossie document: [imports](imports.md).

## Where the ideas come from

That a measure depends on its filters comes from DAX (`CALCULATE`, calculation groups, `USERELATIONSHIP`), and a measure as a
part of SQL itself from the paper "Measures in SQL" by Julian Hyde and John Fremlin. LookML and Malloy showed how to add up
two tables without counting a row twice: here each fact is counted apart, where they use symmetric aggregates, and a fact's own
joins to dimension tables trust their keys, as LookML trusts a declared primary key (see `KEY_READ_ONCE`). The types of metrics
are those of MetricFlow.

One cohort report (life windows, mature cohorts, a trim per cohort, retention on day 30) written here, in dbt MetricFlow
and in Cube side by side, with the same numbers in all three and what each needed by hand: [bench/compare](../bench/compare/README.md).
What two dozen other tools do better, and what is taken from them: [bench/compare/SURVEY.md](../bench/compare/SURVEY.md).

# Explaining a number

What the model offers, the rows behind a cell, why two numbers differ or a number changed, the past as it was known. [Back to the README](../README.md).

## What a model offers

`engine.catalog()` lists measures, dimensions and modifiers as plain data (ready for JSON). Every measure comes with the
dimensions it can be broken down by without becoming empty; every dimension with the facts that reach it.
`engine.request_schema()` is the JSON Schema of a request: an AI agent or a form can only name the measures, modifiers
and dimensions the model has (`arpu@D7@no_whales` fits, `arpu@D7@whales` does not); a combination that makes no sense
is refused by the engine with a message that says why.
`engine.explain(reference)` shows what a reference counts:

```text
>>> print(engine.explain("roas@D7@no_whales"))
roas@D7@no_whales = (revenue@D7@no_whales / NULLIF(spend@D7, 0))
  revenue@D7@no_whales: sum of amount in orders; days 0..6 of each entity's life, cohorts that lived 7 days by as_of;
                        without the entities above the 0.99 quantile of revenue@D7 in each row of the breakdown
  spend@D7: sum of cost in spend; days old enough for 7 days by as_of
  note: spend: not trimmed by no_whales, because spend has no entity
```

A measure, a fact or a dimension may carry the author's warning, `caveat: "excludes test accounts since 2025 only"`: every
answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, and so do
the catalog, `describe` and the OSI export.

## The rows behind a cell

`engine.rows(request, cell)` gives the fact rows a cell of the answer adds up: the same filters, life window, shift,
trim and bridges, in one statement read from the answer's own parts, so the rows cannot disagree with the cell. What the model keeps
[`private`](tables.md#columns-no-request-may-read) is left out of them, with the note `PRIVATE`.

```python
>>> print(engine.rows({"measures": ["arpu@D7@no_whales"], "by": ["cohort_month"]}, {"cohort_month": "2026-02-01"},
...                   measure="revenue@D7@no_whales", columns=["country"], limit=3))
customer_id  order_date  first_order_date  country  revenue@D7@no_whales
-----------  ----------  ----------------  -------  --------------------
        234  2026-02-01  2026-02-01        US                      90.34
        300  2026-02-01  2026-02-01        FR                     110.48
        300  2026-02-01  2026-02-01        FR                     126.48
note: revenue: the rows of orders without an entity (customer_id empty) are not ranked by no_whales: they are kept, whole (`unranked: drop` on the trim leaves them out)
note: only the first 3 rows behind the cell: give `limit` (up to 10 000), or a cell of a finer breakdown
```

`cell` holds the keys of the cell as the answer shows them (a row of the answer as a dict will do); a key of `by` left
out, or `is_total`, means every value of it, as in a subtotal. Each row has the entity, the row's own date (a shifted
measure's rows keep theirs), the anchor when the measure counts from it, the dimensions in `columns`, and the value of
each base measure the measure reads (`aov`: `revenue` and `orders`): they add up to the cell. A cap shows the scaled
values; trimmed customers are not there. A window over dates (`revenue@last(7, day)`) shows the fact's rows on the days
of the cell's window, each once, with their own dates; a state (`subscribers`, `mrr`, `subscription_days`) shows the
intervals in force in the cell, each with a `days` column (the days of the cell it holds) and its value in the cell; a
funnel's step (`purchase.bought`) shows the keys that reached it, each with the time of its first event of each step
(columns named after the steps) and the value 1; a nested measure over a formula (`median_aov`) shows its inner groups
(each customer with its average order `aov`), whose outer aggregate is the cell. A measure's `drill: [status,
channel]` in the model gives the default dimensions shown on each row; a request's own `columns` wins.
At most `limit` rows (100 by default, up to 10 000), with a note when there
are more. A window over dates, a state, a funnel step, a nested measure over a formula and a formula over two facts
are refused with the reason: their cells are not rows of one fact read the same way.

## What explains a change

`engine.change_by(request, dimension)` answers "why did revenue change": the measure in `period` against the same
period before, by the members of a dimension, the largest change first, with the totals row (Tableau Pulse's top
contributors, Power BI's "explain the increase").

```python
>>> print(engine.change_by({"measures": ["revenue"], "period": ["2026-03-01", "2026-03-31"], "filters": {"country": "DE"}}, "acq_channel"))
acq_channel    revenue  revenue@shift(-1, month)     change  share  is_total
-----------  ---------  ------------------------  ---------  -----  --------
organic      35,328.74                 31,384.38   3,944.36   2.33     false
paid         23,782.93                 26,034.64  -2,251.71  -1.33     false
—            59,111.67                 57,419.02   1,692.65   1.00      true
note: revenue in `period` against revenue@shift(-1, month), the same days 1 month back; the members with the largest changes first
```

Organic customers in Germany brought 3,944 more than in February, paid ones 2,252 less: the whole grew by 1,693, so
organic's share of the change is 2.33 and paid's -1.33.

The period before is as many whole months back when `period` is whole months, else as many days back; `shift=[-1,
"year"]` for another. `share` is the member's part of the whole's change, only where the members' changes add up to the
whole's (a sum or a count, not trimmed, not through a bridge); a distinct count or a ratio gets no share and a note.

## Why two numbers differ

The dashboard says one number, finance another, and both are requests of the model. `engine.difference(start, end)` splits
their difference into one **part** per difference of their definitions (the finance "variance bridge", Power BI's
waterfall): the measure, each of its modifiers, each condition of `filters`, `period`, `as_of`,
`having`, `cohort`, the anchor and the other keys that change what is counted. (Not the table `bridge`, several rows per key: [Roles, joins and bridges](tables.md#roles-joins-and-bridges).)

```python
>>> print(engine.difference({"measures": ["revenue"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-01"},
...                     {"measures": ["revenue@paid"], "period": ["2026-02-01", "2026-03-31"], "filters": {"country": "DE"}, "as_of": "2026-04-01"}))
step  part                                                                value
----  ------------------------------------------------------------  -----------
   0  start: revenue                                                 264,751.79
   1  measure: @paid added                                          -121,251.62
   2  filters: country in (DE) added                                -244,296.52
   3  period: 2026-02-01 to 2026-02-28 -> 2026-02-01 to 2026-03-31   155,477.11
   4  end: revenue@paid                                               54,680.76
note: difference: each part is the change its difference makes, averaged over every order of the 3 differences (its Shapley value), from 8 steps in one statement; the parts add up to end - start
```

Each step in between is an ordinary request: the start with some of the differences taken from the end (`revenue@paid`
in February in every country, `revenue` of February and March in Germany, ...), 2^k of them for k differences, stacked
in one statement. Taken in one order, the parts would depend on it: the period's part is all of March's revenue if the
period comes first, and only March's paid German revenue if it comes last. So each part is its difference's change averaged over every
order (its Shapley value): the parts add up to end - start whatever order one would choose, and no remainder is left
unexplained. With `by`, each row of the breakdown has its own difference (the totals row too); a row a step has none of is
0 for a sum or a count, and empty for a ratio, whose parts there are then empty (note `DIFFERENCE_EMPTY`).

`engine.difference({"measures": ["revenue", "order_revenue"], ...})` compares the two measures of one request. Two modifiers
that replace each other are one difference (`@D7 -> @D30`), and so is a condition on one dimension that changes
(`country in (DE) -> country in (DE, FR)`); a filter and the same condition under `and` are none. A filter modifier on
one side and the same condition as a filter on the other (`order_revenue@electronics` against a query's `category =
'electronics'`) are one difference, `filters: category in (electronics) -> @electronics`, not two parts that cancel; none
where both count the same rows (no `@total`, trim or nested measure reads the request's filter apart), with the note
`DIFFERENCE_PAIRED`. Refused with the
reason: different `by`, `totals`, `subtotals` or `fill`; `sort`, `limit`; a count against a value (`revenue`
and `orders`: two quantities, not two definitions of one); more than 6 differences (compare through a request in
between). When the measure's differences cannot be taken one at a time (`orders@D7` against a funnel's step, which
takes no life window), they are one part, with a note. The MCP tool `why` (`ask: definitions`) and `python -m maratus difference
MODEL DB --request JSON --to JSON` give the same; `docs/design/difference.md` has the reasons.

Is the difference, or a part of it, beyond the noise? With `"intervals": true` in a request the difference gives every row
its interval (`value__low`, `value__high`: of the start, of the end, of each part) and one more row per row of the
breakdown, `difference: end - start`, with the interval of the whole difference. Each customer is one draw ([Is it
noise?](statistics.md#is-it-noise)), its own totals in every step side by side, so a customer counted on both sides counts its own
change: a paired comparison, narrower than two intervals put together. A split difference's rows (`split="formula"`, `"mix"`)
get theirs too. `"intervals": {"bootstrap": 200}` takes the Poisson bootstrap instead: each number computed again in each
replicate, a customer weighted alike in every step, so a difference of medians has intervals too. `WITHIN_NOISE` says which
parts hold 0, in how many rows.

For sums, `engine.difference_rows(start, end, cell=None, columns=())` lists the rows themselves: the orders the start counts
and the end does not, and the other way, each with the differences that leave it out of the other side
(`left_out_by`: `filters: country in (DE) added`, `measure: revenue -> order_revenue (...: rows with no order are left out
...)`), in one statement. A row is its entity, date, columns and value (two equal orders are two rows); the end's rows
less the start's add up to the difference. Refused for a distinct count, a ratio or two facts: their difference is not
a sum of rows. The MCP tool `rows` with `end` and the command `difference-rows` give the same. With the key of the fact's table
(`tables: {orders: {key: order_id}}`) a row is its key: an order whose amount changed (a cap) is one row, `changed`,
with its value on each side, instead of a row on each side.

Inside a formula: `engine.difference(start, end, split="formula")` splits each part of a ratio (or any arithmetic of
measures) by the terms of its formula. The average order moved when the paid filter came in: was it the revenue or
the orders? Each part comes as one row per term (column `through`: `revenue`, `orders`), adding up to the part. With
`split="mix"` and a breakdown by one dimension with `totals`, the totals row's parts split into mix (the groups' shares
moved) and rate (each group's own value moved), as `mix_rate` splits two periods. Both are the Owen value: the
differences in every order, and within each the terms in every order, so nothing is left as an interaction. A term
that is itself a formula of measures splits again, down to the base measures (`roas > revenue`, `roas > spend`), at
most 3 levels and 8 pieces; a term with a guard, a share or a comparison stays one piece, and the note says why.

A model before and after a change (a pull request: revenue now leaves out refunded orders): `model_diff(before, after,
con, requests)` compiles each saved request of both models (a feature request as its feature table: a row per customer
and date) and the requests given on both. The same SQL is
unchanged and not run; else both answers are run and compared row by row, and each measure whose values changed gets
the difference between the two models: its parts are the model's differences (`measures.revenue.where added: status <>
'refunded'`, `modifiers.paid.filters: ...`), each step the request on a model in between, in one statement. A
difference that needs another (a formula now reading a new measure) is one part with it. The command `model-diff
BEFORE AFTER --data DB` prints the report a CI job shows and exits 1 when a number changed; without `--data` it
compares the statements only. A saved request with `as_of: data` is compared as of the end of the data each model reads. No MCP tool: a model's expressions are trusted SQL, a model sent by a client is not.

A number from outside (finance's query says 1.15 M): `engine.difference_sql(sql, request)` reads the query (one SELECT, in
the SQL of any dialect sqlglot reads) as a request of the model: each aggregate the base measure of the same fact,
aggregation and expression, each condition `period` or a filter on a dimension, each key a dimension or a calendar
grain, `HAVING` the request's `having`, a `UNION ALL` of selects over the same fact whose conditions are disjoint (one condition of the request, when the branches give no row for the same key), a view that aggregates (a nested measure: the model's `per` when one is it, else a `define` of the reading), a window for a running total along the query's date key (`running(x)`) or a share of a total (`x@total`, `x@by(k...)`). The reading keeps only the rows with data (`"fill": false`); a row a query lacks for a period the model's default `fill` would add is a named gap (`the model keeps a row for a period without rows`). A formula of the reading takes only the operators and functions `with_formulas` takes (arithmetic, comparisons, `BETWEEN`, `CASE`, `nullif`, `coalesce`, `greatest`, `least`, `abs`, `round`, `power`, `sqrt`, `ln`, `exp`, `%`, and the calculations over rows); any other one (`//`, `||`, `CAST`, a string function, ...) refuses the query by name before it is run. What the model reads otherwise is named, never guessed (`revenue counts only the rows where user_session IS NOT
NULL; the query counts every row`, `the condition amount > 10: no dimension of the model is its column`, an inner join
that drops rows, the rows dated after `as_of` that the query counts and the model does not); a `WITH` or a subquery of `FROM` that picks rows, and `IN (SELECT ...)` or `EXISTS`, are read as
the drafts read them; a query it cannot read (another window function, a `UNION` that is not `UNION ALL` of disjoint conditions, an aggregate no
measure has, an operator or function a formula does not take) is refused with the reason. The difference then starts at the query's number: the first part is the query to its reading (the gaps), the next
the differences of the reading from the request, in one statement with the query (regenerated by sqlglot, never run
as its text). `engine.read_sql(sql)` gives the reading alone; the command `difference-sql MODEL DB --sql FILE --request
JSON`. DuckDB only (the reader asks the tables' columns and keys). Over MCP only when the server is started with
`--allow-sql` ([assistants](assistants.md)).

## Why a number changed

The average order fell this month although every channel's average order rose: more of the orders came from the
channel that always pays less. `change_by` shows each channel's own change and leaves a paradox (Simpson's). A ratio is
two sums, so its change splits exactly by the groups of a dimension into the **mix**, the part that comes from the
groups' shares of the denominator moving, and the **rate**, the part that comes from each group's own value moving.

```python
>>> print(engine.mix_rate({"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01"}, "acq_channel"))
acq_channel   start     end  share_start  share_end    mix    rate    part  is_total
-----------  ------  ------  -----------  ---------  -----  ------  ------  --------
organic      120.49  208.63         0.52       0.56  -0.82   47.36   46.54     false
paid         234.72  185.19         0.48       0.44  -0.85  -22.92  -23.77     false
—            175.45  198.22         1.00       1.00  -1.67   24.44   22.77      true
note: mix_rate: aov over 2026-03-01 to 2026-03-31 (end) against 2026-02-01 to 2026-02-28 (start), 1 month back; ...
```

The average order rose by 22.77: organic's own rose by 88 at about half of the orders (+47.36), paid's fell by 50
(-22.92); the orders moved from paid, above the average over the two months, to organic, below it, and that alone took
1.67 off. Each part is its factor's change taken at the average of the other factor over both months (Kitagawa's split of
demography, the Shapley value of share and rate, so no order is chosen and no interaction is left over); per group the
mix is counted against the whole's average, as the finance mix per product is, so a group gaining share pulls the whole
up only if it is above the average. The parts add up to the change. When every group moved one way and the whole the
other, a note `SPLIT_SIMPSON` says so with both parts.

A ratio is a derived measure `a / b` (`b` may be in `nullif(b, 0)`) of sums, counts and distinct counts, the request's
modifiers going down to both. A sum splits against the `volume` it is a rate of: `engine.mix_rate({"measures":
["revenue"], ...}, "acq_channel", volume="orders")` adds a `volume` part (more orders in all) to the mix and the rate (each
channel's revenue per order); Das Gupta's split of three factors. The model can name a sum's volume once, in the measure's
entry (`revenue: {fact: orders, agg: sum, expr: amount, volume: orders}`): then `revenue` splits into volume, mix and
rate without naming it, the request's modifiers going down to the volume as they go down to a ratio's parts
(`revenue@refunded` against `orders@refunded`); a `per` of the call replaces it. The period compared with is the span before
(`shift=[-1, "year"]` for another); when as_of cuts `period`, both are cut to the same days. A group in one period only
(a new channel) has all of its part in the mix. The split needs the groups to add up to the whole: buyers by the
channel of their orders (a buyer of both channels is in both) are not split, the groups' values are shown with a note
`SPLIT_NOT_ADDITIVE` and both numbers. Refused, with the reason: a sum without a volume, an average, a median, a trimmed
measure, a share.

Inside a request the same two parts are nested measures, beside other measures and by any breakdown:

```json
{"measures": ["aov@delta(-1, month)", "mix", "rate"], "by": ["country"], "totals": true,
 "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-01",
 "define": {"mix": {"agg": "mix", "of": "aov@delta(-1, month)", "per": "acq_channel"},
            "rate": {"agg": "rate", "of": "aov@delta(-1, month)", "per": "acq_channel"}}}
```

`mix` is what the shares of the groups of `per` moving did to the change, `rate` what each group's own value did; they add
up to it in every row.

`engine.drivers(request)` searches the model's dimensions for the ones that explain a change: each one's split, ranked
by how much of the change its mix and its most different group explain, beyond the noise.

```python
>>> print(engine.drivers({"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01"},
...                      dimensions=["country", "acq_channel", "channel", "status", "visit_orders", "segment", "visit"]))
dimension  groups  mix  rate  top  top_lift  explained  mix__low  mix__high  rate__low  rate__high  top_lift__low  top_lift__high  top_q
---------  ------  ---  ----  ---  --------  ---------  --------  ---------  ---------  ----------  -------------  --------------  -----
note: drivers: aov 175.449 over 2026-02-01 to 2026-02-28 (start) -> 198.215 over 2026-03-01 to 2026-03-31 (end), a change of 22.7668; ...
note: drivers: the noise checked at 95 %, from the entities' own totals (each one draw) by the delta method: ...
note: drivers, within the noise at 95 %: the change itself (22.7668 -+ 102.669) holds 0: no dimension is likely to explain it; explain at least 0.1 of the change by their values, not beyond the noise, so not ranked: country (1.00 by its values, 0.00 beyond the noise), ...
note: drivers: left out: segment (...); visit (more than 50 groups)
```

The shop's average order rose by 22.77, and some 150 customers a month buy: one customer's large order more or less
moves it that much. The search checks the noise by default, as `intervals` does for a request (docs/design/noise.md):
each customer one draw, every part of a split and every group's lift a function of the groups' totals in both months,
its interval by the delta method over the customers' totals (a customer who buys in two groups ties their noise). Each
dimension here explains the rise by its values, none beyond the noise, so none is ranked and `WITHIN_NOISE` names
them: an assistant should not report any as the cause. `"intervals": false` ranks by the values alone:

```python
>>> print(engine.drivers({"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01", "intervals": False},
...                      dimensions=["country", "acq_channel", "channel", "status", "visit_orders", "segment", "visit"]))
dimension     groups    mix   rate  top        top_lift  explained
------------  ------  -----  -----  ---------  --------  ---------
status             2  -0.51  23.28  completed     85.39       1.00
acq_channel        2  -1.67  24.44  organic       73.97       1.00
country            4   3.19  19.57  FR            64.73       1.00
channel            2   0.15  22.61  organic       23.04       1.00
visit_orders       7  -1.41  24.18  3             11.71       0.51
note: drivers: aov 175.449 over 2026-02-01 to 2026-02-28 (start) -> 198.215 over 2026-03-01 to 2026-03-31 (end), a change of 22.7668; ...
note: drivers: `intervals: false`: the ranking is by the values alone, a lift within the noise of the entities' totals ranked as any
note: drivers: built from what the measure itself is made of, so their groups follow the measure by construction: visit_orders (orders)
note: drivers: left out: segment (the groups of the numerator add up to 296,848 in the period compared with, the whole is 264,752: ...); visit (more than 50 groups)
```

`top_lift` is how much smaller the change would have been had the top group moved as the rest of its dimension did
(the completed orders' average rose by far more than the refunded ones'); `explained` is the mix and that lift, taken
the way the change went, over the change, at most 1. A dimension below `min_share` (0.1) explains nothing and is named
in a note, as is one with a single group; one with more than `max_groups` groups (50), one with no link to the
measure's facts and one whose groups do not add up are left out with their reason; at most `max_dimensions` (20) are
searched, one statement each. A dimension made of the measure's own parts (orders per visit against revenue over
orders) explains a change by construction: it stays ranked and a note `DRIVERS_OWN` names it. With the noise checked,
the groups tried are corrected for many comparisons (Benjamini-Hochberg: the note `FDR` says how many were tried and how many
pass; a top group that does not pass keeps its row, with its q-value in `top_q`, and explains nothing), the note
`REGRESSION_TO_MEAN` marks a top group that had been the lowest at the start and is only recovering, the top group is the one with the largest lift beyond the noise, `explained` counts the mix and that lift only where
their interval does not hold 0, and the columns `mix__low` ... `top_lift__high` give the intervals; `mix_rate` gives each
part's interval when the request asks `intervals` (true or a level), with a note `WITHIN_NOISE` when the change, or a
group's rate part, holds 0. A measure whose parts are not totals of the entities' own rows (a fact without an entity,
ad spend in ROAS) is ranked by its values, a note `NOISE` says why. The MCP tool `why` (`ask: mix`, `ask: dimensions`) and the commands `mix-rate` and `drivers` give the
same; `docs/design/change.md` has the reasons and the prior art.

Two dimensions at once: `engine.mix_rate(request, ["country", "channel"])` splits by the pairs of their values (one row
per pair, both keys), and a pair in the `dimensions` of `drivers` is one candidate. `engine.drivers_tree(request)` goes
down instead, as Power BI's decomposition tree does for a value: the whole split by the dimension that explains most of
its change, then each group whose own rate carries the change split again by the dimension that explains most of that
group's change.

```python
>>> print(engine.drivers_tree({"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01", "intervals": False},
...                           dimensions=["country", "acq_channel", "channel", "status"]))
level  node                dimension    groups   start     end  weight    mix   rate   part  top        top_lift  explained
-----  ------------------  -----------  ------  ------  ------  ------  -----  -----  -----  ---------  --------  ---------
    0  (all)               status            2  175.45  198.22    1.00  -0.51  23.28  22.77  completed     85.39       1.00
    1  status = completed  acq_channel       2  174.06  207.02    0.90  -1.47  31.07  29.60  organic       68.15       1.00
note: drivers_tree: each node is split by the dimension that explains most of its own change; ...
```

(`"intervals": false` here: the shop's rise is within the noise, and with the noise checked the tree stops at its root.)

The completed orders' own average rose from 174.06 to 207.02; at 90 % of the orders on average (`weight`) that is
+29.60 of the whole's change (`part`), and split by the acquisition channel it is -1.47 of mix and +31.07 of rate within
the completed orders. Every part is in the whole's units, so the levels add up: a node's mix and rate add up to its
part, its group's rate part in the level above, and the root's rate (+23.28) is the completed orders' part with the
refunded orders' rate part (-6.33). A group goes down when its rate part goes the way of the change and holds at least
`min_share` of it, beyond the noise when it is checked (`WITHIN_NOISE` names a group left for the noise; `branches` of them a node, 2 by default); `depth` levels (2 by default, at most 3); each node is a
search of its own, one statement per candidate, at most `max_statements` (60) in all, the ones not searched named in
`DRIVERS_CUT`. The MCP tool `why` (`ask: tree`) and the command `drivers-tree` give the same.

## Answers as of a snapshot

A DuckLake catalog keeps every version of its tables. `"snapshot": 3` in a request reads every table of the statement as
it was at that snapshot (`AT (VERSION => 3)`), and the answer carries the number (`result.snapshot`, `"snapshot"` in its
JSON), so a request asked again at the same snapshot has the same answer and the SQL text is a key for a cache.

```python
con = duckdb.connect()
con.execute("INSTALL ducklake; LOAD ducklake; ATTACH 'ducklake:meta.duckdb' AS lake (DATA_PATH 'files/')")
engine = Engine.from_file("model.yaml", con=con, tables={t: f"lake.{t}" for t in ["orders", "customers", "campaigns", "ad_spend"]})
now = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
engine.run({"measures": ["revenue"], "by": ["month"], "snapshot": now})     # the same numbers next week
```

Without `snapshot` the tables are read as they are. The model's tables must be read by name (`lake.orders`), not from a
file or a query. On PostgreSQL, ClickHouse, SQL Server, Trino and Oracle a snapshot is refused, not answered from the latest data:
PostgreSQL keeps no old versions, ClickHouse has snapshots only for Iceberg tables, Trino only for its Iceberg and Delta
catalogs, SQL Server only for temporal tables, Oracle's flashback reads undo (`docs/design/snapshots.md`).

## Answers as known at a moment

`as_of` cuts the rows by the days they are about; `"known_as_of": "2026-04-02T09:30"` cuts them by when they were loaded:
each fact with `loaded_at` (the time a row was loaded, in UTC, dbt's `loaded_at_field`) is read as its rows loaded by
that moment, as SQL:2011's `FOR SYSTEM_TIME AS OF` reads a table. Without `as_of` the request is as of that moment's
day less the model's lag, so a relative period means what it meant then: the March revenue in the report sent on
2 April is

```python
engine.run({"measures": ["revenue"], "period": "last 1 month", "known_as_of": "2026-04-02T09:00"})
```

A moment without an offset is in the request's or the model's time zone; a date alone is the end of that day. A fact
without `loaded_at` is read whole and the note `KNOWN_AS_OF` names it; the dimensions' tables are read as they are now,
and a row changed or deleted in place since is read as it is now (only a lake's `snapshot` holds those). No rollup is
read. A difference takes `known_as_of` as one of its differences. A request of an experiment takes `known_as_of` too: its
exposures are cut by the experiment's `loaded_at` as the facts are by theirs (read whole, with the note, when the
experiment has no `loaded_at`), as of the moment's day.

**Why a number I sent changed.** `engine.revision(request, sent, dimension)` reads the request as known at `sent` and
as known now, both as of the day it was asked as of then, so the rows loaded after that moment are the only
difference: the whole's change and each group's, the largest first, with each group's share of the change for a sum
or a count; by `day`, the days the late rows were for. The note counts the rows loaded late, per fact. On the shop with
some March orders loaded on 10 April (`tests/test_known.py`):

```python
engine.revision({"measures": ["revenue"], "period": "last 1 month"}, sent="2026-04-02T09:00", dimension="day", limit=3)
#  day         then       now        change     share  is_total
#  2026-03-03       0.00  14 172.53  14 172.53  0.28   False     <- every order of 3 March was loaded on 10 April
#  2026-03-17  22 018.76  27 551.21   5 532.45  0.11   False
#  2026-03-20   7 646.38  12 449.27   4 802.89  0.09   False
#             283 059.26 334 587.48  51 528.22  1.00   True
#  REVISION: revenue over 2026-03-01 to 2026-03-31 as of 2026-04-01: 283,059 with the rows loaded by 2026-04-02 09:00:00 UTC
#  (`sent`), 334,587 with every row loaded now, a change of 51,528.2; the rows loaded after 2026-04-02 09:00:00 UTC in its
#  period and filters: 340 of orders; ...
```

`engine.revision_drivers(request, sent)` ranks the dimensions that explain the change of a ratio between the two
readings, as `drivers` ranks a change between periods (mix, rate, the top group). Both are commands (`revision`,
`revision-drivers ... --sent MOMENT`) and the MCP tool `why` with `sent`.

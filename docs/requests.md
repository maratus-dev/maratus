# Requests

What a request says and what its answer holds, on the shop of `examples/shop`. [Back to the README](../README.md).

```yaml
# examples/shop/model.yaml (shortened)
tables:
  campaigns:     {key: campaign_id}
  acq_campaigns: {table: campaigns, key: campaign_id}      # a role: the campaign that brought the customer
entity: {table: customers, key: customer_id, anchor: first_order_date, joins: {acq_campaigns: acq_campaign_id}}
facts:
  orders:    {table: orders, date: order_date, entity: customer_id, joins: {campaigns: campaign_id}}
  spend:     {table: ad_spend, date: day, joins: {campaigns: campaign_id, acq_campaigns: campaign_id}}
  customers: {table: customers, date: first_order_date, entity: customer_id}
dimensions:
  channel:     {table: campaigns, expr: channel}
  acq_channel: {table: acq_campaigns, expr: channel}
measures:
  revenue:       {fact: orders, agg: sum, expr: amount}
  new_customers: {fact: customers, agg: count}
  buyers:        {fact: orders, agg: count_distinct, expr: customer_id}
  arpu:          {expr: "revenue / nullif(new_customers, 0)"}
  retention:     {expr: "buyers / nullif(new_customers, 0)"}
modifiers:
  paid:      {filters: {channel: paid}}
  no_whales: {trim: {measure: revenue, drop_above: 0.99}}
```

```python
from maratus import Engine

engine = Engine.from_file("examples/shop/model.yaml", con="shop.duckdb")
query = {
    "measures": ["arpu@D7", "arpu@D7@no_whales", "retention@DAY7", "revenue@share(paid)"],
    "by": ["cohort_month", "acq_channel"],
    "as_of": "2026-03-20",
}

engine.show(query)            # print the answer as a table
result = engine.run(query)    # or take it: result.rows, result.dicts(), result.df(), result.json(), result.sql, result.notes
print(engine.sql(query))      # or only the SQL, to run it yourself (a comment first names keys nobody checked)
```

A request is a mapping, as JSON has it. In Python it can be written shorter: the measures first (one name or a list), every other
key by its name, one name in `by` without a list: `engine.show("arpu@D7", by="cohort_month", as_of="2026-03-20")`. `show`, `run`, `sql`,
`compile`, `df`, `pl`, `arrow`, `numpy`, `nearest` and `series` take both forms.

The example's data ends on 9 May 2026. A request without `as_of` is one as of yesterday, so give an example on the shop
a day inside the data, or `"as_of": "data"` (below); a relative period counts back from today otherwise, and finds
nothing.

`as_of` is the last complete day (today minus the model's `as_of_lag` when the request gives none), and nothing
after it is known: no measure reads a row dated after it, so a request as of a past day answers as the tables stood
that evening, and the month `as_of` cuts is compared with the same days of the month before
(`revenue@delta(-1, month)` is `revenue - revenue@shift(-1, month)` in every row). A `period` (or a cut, `@after`) that starts after
`as_of` is empty, not 0. A fact dated ahead (a plan, a budget, bookings: `ahead: true` on the fact) is the exception:
its rows are known before their day, so `as_of` does not cut them ([below](formulas.md#plan-against-fact)). Rows without a date are
after no day: they are counted where the request has no `period`. What a row
was given later (an order's status) and the tables without a date (a customer's country) are read as they are now.

`"as_of": "data"` counts from the last complete day of the data the request reads, not from today, so `"period": "last 7
days"` are the last seven days there is data for. The day is the earliest `watermark` of the facts read (without one,
the day of their latest rows); the note `AS_OF_DATA` names it and the facts that decided it.

`filters` take a list of values (`{"country": ["DE", "FR"]}`) or a mapping: `{"country": {"not": ["DE"]}}` (rows
without a country are kept, as in Looker, Tableau and Power BI; add `"empty": false` to drop them),
`{"amount": {"between": [10, 100]}}` (closed; `null` leaves a side open), `{"amount": {"gt": 500}}` and `lt` (strict,
as Cube's `gt` and `lt`; `gte` and `lte` take the value in), `{"buy_potential": {"starts_with": "Unknown"}}`, `ends_with`
and `contains` (SQL's `LIKE '%text%'`, case as written, with `%` and `_` as letters; a list: one of them; with
`"case_sensitive": false` beside them, or beside `in` and `not`, whatever the case), `{"country": {"empty": true}}`. The parts of
one mapping must all hold; `"every": true` among them asks it of each value of a row that has several (through a
[bridge](tables.md#roles-joins-and-bridges)).

A calendar key of `by` cuts too, each measure's rows by their own date, also after a shift: `{"month": ["2026-01",
"2026-03"]}`, `{"quarter": "2026-Q1"}`, `{"year": 2026}`, `{"month": {"not": "this month"}}`,
`{"week": {"between": ["2026-03-02", null]}}`. A state under such a filter is refused (`period` says its days).

Conditions over several dimensions go into `filters` too, under the keys `or` and `and`, as in Cube:
`"filters": {"year": 2026, "or": [{"country": "DE", "status": "refunded"}, {"channel": "paid"}]}` is the German refunds and
the orders of paid campaigns, of 2026. Every entry of a mapping must hold, so filters of one dimension each need no `and`;
it takes a list of mappings where two of them have an `or`: `{"and": [{"or": [...]}, {"or": [...]}]}`. Values reach SQL as
literals and names are the model's dimensions, so an assistant may write them. A measure with
`@ignore(country)` reads `or` and `and` without their parts on the country (the rest of an `and` still holds, an `or` with
such a part cuts nothing), as DAX's REMOVEFILTERS of one column of a filter over several columns. (`where`, in a model, is
always SQL; a request has none.)

`"totals": true` adds one more row: the same request without `by`, marked by the column `is_total`. A total is computed
again, not added up from the rows, so distinct counts, ratios and trimmed measures are right in it; `limit` does not
cut what it covers.

`"totals": "shown"` counts only the rows `having` and `limit` keep, computed again from their rows: the buyers of the
five countries shown, each once. A trim still ranks over every row, so `revenue / revenue@total` is the share the rows
shown have of the whole.

`"others": true` with `limit` adds one row over everything the limit leaves out, flagged `is_other`, its measures
counted again from the rows (a ratio, a distinct count, a median or a share is never added up):

```json
{"measures": ["revenue", "buyers"], "by": ["country"], "sort": ["revenue", "desc"], "limit": 2, "others": true}
```

With a date in `by` the groups are chosen over the whole request and each period has its own row of the others
([why](design/others.md)).

`sort` takes a column, `["revenue", "desc"]`, or a list of such pairs: `[["revenue", "desc"], ["country", "asc"]]`, the
first deciding, the next where rows are equal; empty values come last, then the keys of `by`.

`"subtotals": ["country"]` with `"by": ["country", "channel"]` adds a row for each country after its channels: the
request by country alone, computed again in the same way (the buyers of a country who bought through both channels
are counted once, outliers are ranked among the country's customers, a state is read on one day). `"subtotals": true`
adds them at every level of `by` but the last, as SQL's `ROLLUP` and Power BI's matrix. A column per dimension that a
subtotal adds up, `is_total_channel`, is true in those rows (and in the totals row): an empty key alone would not tell a
subtotal from the group of rows without a value. `sort` orders the rows within each subtotal (Looker), and with
`"sort_groups": true` the groups of every subtotal too, by their subtotal's value (Power BI's matrix, Excel's pivot
table: the country with most revenue first, then its channels, largest first). `limit` counts the rows of the
breakdown in that order, as Looker cuts before it adds subtotals: the subtotal of a group stays with the group's rows
that are shown, and still adds up its rows past the limit, as the totals row does. When every measure is a plain sum,
count, minimum, maximum or average of one scan of the rows, the total rows come from that scan (`GROUPING SETS`)
instead of reading the facts again: the same numbers, faster on DuckDB (`bench/totals.py` measures it).

`"subtotals": "cube"` takes every subset of the keys instead (SQL's `CUBE`): with `"by": ["country", "channel"]` and
`"totals": true`, the rows of each country with its subtotal, then a row per channel over every country (the totals by
columns of a pivot table), then the totals row, in one request. A list of subsets takes only those (`[["channel"]]`:
the rows per channel over every country, SQL's `GROUPING SETS`). Each level is the request by its keys, counted again;
`is_total_country` tells the rows over every country from the customers without one. At most 30 levels (a cube over 5
keys).

With `period` and a calendar dimension in `by`, every day (week, month) of the period has its row, also a quiet one:
0 for sums and counts, empty for an average or a median, and a rolling window shown there as on any other day. A quiet
period after `as_of` is empty for every measure, not 0: nothing is known about it yet (DAX shows a future month blank),
with a note (`AFTER_AS_OF`): no measure has rows there, as none reads a row dated after `as_of`. The periods are crossed with the combinations of the other keys the answer has, never with a whole dimension table.
Two grains of one date in `by` (`month` and `week`, or `cohort_month` and `cohort_week`) are filled together: a row for
each pair a day of the period makes, so a week across two months has two rows and no week stands under a month it has no day in.
`"fill": false` keeps only the rows with data.

`"fill": ["status"]` gives a row to every value the dimension declares (`values` in the model), found in the data or
not: 0 for a sum or a count, empty for an average; the request's filters cut the list
([why](design/declared-values.md)).

For further work in Python take the answer as columns, without a Python object per row:
`engine.df(query)` (pandas), `engine.pl(query)` (Polars), `engine.arrow(query)`, `engine.numpy(query)`.
`result.to_parquet("answer.parquet")` writes a file that keeps the notes: they are in its metadata, with the key
columns and the SQL, as JSON under `maratus` (the same in `result.arrow()`).
`result.to_xlsx("answer.xlsx")` (`pip install "maratus[excel]"`) writes a workbook: the answer with dates and
numbers typed, the header frozen with a filter, the total rows in bold; a second sheet with the notes, the request and
the SQL.

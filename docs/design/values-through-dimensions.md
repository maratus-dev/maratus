# Design: a measure's value read through a dimension, and currency at the row's date

The rules are in SEMANTICS.md (section 1, a dimension's value on a row; section 5, the aggregates;
section 10, a dimension of a state with `per`); the keys in docs/reference.md (a base measure's `expr`, `per` of a
dimension of a state). The evidence: three analyst models (a marketplace, a retailer, `bench/online_retail`)
needed a value kept in another table: the review score of an order read on its items, the selling area of a
store and a sale converted at the rate of its currency on its day, a customer's score (Online Retail).

## A value read through a dimension

`{dimension}` already worked in `where`: each row of a fact carries the value of every dimension it reaches. A base
measure's `expr` now reads it the same way, so `amount * {usd_rate}`, `{review_score}` and `{orders_d7}` are values
of the row, for every aggregate, nested measures, trims (also as the ranking measure), windows, shifts and states (a
dimension of a state in the value of a state read on one day is read on that day, as in a breakdown). A dimension the
fact does not reach is refused when the model is loaded (in `where` it leaves the measure empty: there the condition
may be the point of a modifier that applies to several facts; a value is the measure's own).

### Grain: a coarser value is repeated on the rows of the fact

An order's review score read on its items is the same number on every item; `avg({review_score})` over items weights an
order by its items, and `sum({selling_area})` over sales adds a store's area once per sale.

| tool | what it does |
|---|---|
| Looker | a measure belongs to its view; symmetric aggregates (`SUM(DISTINCT)` over the primary key of that view) count each row of the measure's view once, however the joins fan out. A measure written in `order_items` over `${reviews.score}` belongs to `order_items`: counted per item |
| Cube | a measure belongs to its cube; a measure of a cube on the "one" side of a `one_to_many` join is "multiplied" and computed in a subquery over the distinct primary keys of its cube (needs `primary_key`) |
| MetricFlow | a measure belongs to its semantic model, and a query joins only many-to-one from it: a fan-out cannot happen, a review score by category cannot be asked |
| DAX | a measure iterates the table it names (`AVERAGEX(Items, RELATED(Reviews[Score]))` per item, `AVERAGEX(VALUES(Orders[OrderId]), ...)` per order): the author picks the grain |

What we took: a base measure counts the rows of its fact, as in all four (the measure's view, cube, semantic model,
iterated table). Counting each row of the coarser table once in every row of the answer is Cube's deduplication by
primary key, written in the model as a nested measure per that table's rows (DAX's `AVERAGEX(VALUES(...))`):

```yaml
item_order_score: {fact: items, agg: max, expr: "{order_score}"}    # every item carries its order's score
review_score_by_item: {agg: avg, of: item_order_score, per: order}  # each order once in each row of the answer
```

An order with items in two categories counts once in each, as in Cube and Looker. Nothing is deduplicated silently:
when a measure's value reads only dimensions of a coarser table (no column of its fact) and its aggregate counts
repetitions (`sum`, `count`, `avg`, `median`, `quantile`, `stddev`), the answer has the note `VALUE_REPEATED`, which
names the nested measure that counts each once. Since 6 Dec 2026 only when one of those tables is a table some fact
is on, or the dimension is from a measure: an attribute of a lookup table (a campaign's channel, a currency) is read on
purpose (`docs/design/notes.md`). `max`, `min` and `count_distinct` do not change with repetition.

Not taken: automatic deduplication (symmetric aggregates). It needs a primary key per table, changes a value the model
wrote as a value of the row, and is not needed (our facts are stacked, never multiplied).

## Currency conversion at the row's date

| tool | rates | the rate of a row | target currency | a missing rate |
|---|---|---|---|---|
| dbt (forum pattern, packages) | a table of rates by day and currency, often forward-filled over a calendar spine | a left join on (currency, day), or the latest rate on or before the day (valid-from ranges with `lead`) | fixed in the model (usually USD) | NULL from the left join, or carried forward |
| SQLBI, Power BI | `ExchangeRate` by currency and month (or day) | the month's average rate, applied to the amounts grouped by month and currency | chosen by a slicer on the report currency | not discussed; a blank rate blanks its rows, the sum is of the others |
| Looker | a derived table of rates joined `many_to_one` on date (and currency) | `sql_on` on the row's date | a `parameter` with Liquid in the join | NULL, left out of the sum |
| MetricFlow, Cube | nothing built in: converted upstream | | | |

What we took:

1. **The rates are a fact of intervals.** A rate holds from its day until the next rate of the same currency:
   `rates: {table: fx_rates, from: day, until_next: currency}` (dbt's valid-from ranges, our `until_next`). A daily table
   with gaps (weekends, holidays) then needs no forward fill, a monthly table (a retailer's first of the month) holds for
   the month, and a row before the first rate of its currency has none. To stop a rate after the last one, give `to`
   or `latest_end`.
2. **The rate is a dimension of a state looked up by the row's currency**, not by the entity: `usd_rate: {fact: rates,
   expr: usd_per_unit, per: currency}`, where `currency` is a dimension both the rates and the facts reach (a table of
   currencies both join: Kimball's conformed dimension, MetricFlow's shared entity). The value is the rate in force at
   the row's time, the latest that started by then (MetricFlow's SCD2 join). A measure converts with item 1:
   `revenue_usd: {fact: orders, agg: sum, expr: "amount * {usd_rate}"}`.
3. **A missing rate is no value, not 0.** A row with no rate in force has an empty value; a sum is of the rows that
   have one, and is empty where none has ("Empty, not 0"), as Looker and DAX give; the answer
   says so with the note `NOT_IN_FORCE` instead of leaving it silent. A retailer's sales in PKR, KGS and TMM are empty,
   not 0 USD.
4. **The target currency was fixed in the model**, one measure per reporting currency (dbt, MetricFlow, Cube). Now a request can choose it (Looker's parameter, SQLBI's slicer): docs/design/parameters.md.
5. Rates per day, not the average of the month: the rate of the row's day is what the row was worth; a model that wants
   the month's average keeps monthly rows (holding for the month) or a view of them.

## How the SQL reads it

The value is the row's `"__d_x"` column, as `where` reads it, so nothing new is joined for a value. A dimension of a
state with `per` joins each row to non-overlapping spans of the interval rows grouped by their value of `per` (the
spans built for a dimension of a state per entity, keyed by the currency instead), so a row is never multiplied.

*Where this page names a marketplace and a retailer without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*

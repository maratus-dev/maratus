# A value that stands on several rows, summed

A table of order lines often carries the order's own amounts: `freight`, `subtotal`, `tax`. `sum(freight)` adds each once a line. In AdventureWorks (31,465 orders, 121,317 lines) it gives
78,690,398 for 3,183,430. The SQL is right, the model loads, the table joins nothing twice, and nothing in the statement shows the fault: it is in the data.

Of 112 public dbt projects over that dataset 23 have such a table. So the data profile looks for it, `check` does, and an answer that reads such a sum has the note `SUM_REPEATED`.

## What is looked at

Every base `sum` of a fact of events with a date, whose value is SQL over the columns of the fact's own table (`repeated_sums.py`). A value read through a dimension has `VALUE_REPEATED`
already; one the engine reads off the rows around a row (`previous`, a counter) is the row's own.

The key is a column that names something of several rows: those the model counts distinct, joins by or orders within, then the columns of the table named as keys (`order_id`,
`SalesOrderNumber`), twelve at most; never a `private` one. On ClickHouse, which tells `OrderID` from `orderid`, only a column the model names is found when it is written with capitals.

## When it is said

All of these, or nothing is said:

1. **One value on every row of a key**, in all but 1 % of the keys with several rows.
2. **The rows of a key are of one day.** A subscription paid monthly has one price per customer too, and its sum is right; its rows are of several days.
3. **Chance would not do it.** Two rows taken at random have one value with a chance p; of n keys with several rows n(1 - p) would differ. At least 5 must be expected to, and no more than
   a tenth of those may. A quantity that is nearly always 1 says nothing.
4. **It matters**: the two sums differ by 1 % or more.
5. **The value is not meant to be added so**: a mark of 0 and 1 is added up to count the rows; an amount split evenly over the lines (`freight / count(*) OVER (PARTITION BY order_id)`)
   is right. A split is told by its digits: the share is not round to four places, and the shares of a key add up to an amount that is.

Of several keys the one whose rows never differ is taken, then the one of the fewest: the order and not its lines. Where a join wrote each line twice, the line's own key is named:
the quantity of the same table joined with the reasons of its orders is 285,460 by the rows, 274,914 once per line.

## A note, not a refusal

Three tickets of one price in one order look the same, and their sum is right. The data cannot tell them apart, so the note says both readings and gives both sums. Looker leaves it to the
author (`sum_distinct` with `sql_distinct_key`); nothing there says that it is needed.

The cure is in the model already: a [table of groups](tables-of-groups.md), one row per order.

```yaml
tables:
  whole_orders: {groups: {of: sales, per: order_id, columns: {freight: {agg: max}, day: {agg: min}}}}
facts:
  shipped: {table: whole_orders, date: day}
measures:
  freight: {fact: shipped, agg: sum, expr: freight}
```

## What it costs

Each key is tried on the first 1,000 of its values, one scan without a group per key; most columns fall there. Only a key that stands is grouped over the whole table. On DuckDB, all keys of
one fact: 0.4 s for 121,317 lines of AdventureWorks, 0.6 s for the purchases of REES46, 2.4 s for 12.6 million lines of a retailer (1.9 s of them for the key of the lines, which nothing
rejects early). In the profile it comes last within the budget of a second; `check` and a full `profile` always run it.

Over the 17 datasets of `bench/` whose models have such sums it says nothing.

*Where this page names a retailer without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*

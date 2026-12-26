# Design: a key of several columns

What is there today, what truly needs a list of columns, and how it would be built. Not built.

## What needs one

| where | today |
|---|---|
| The key of a fact's rows, `order_items: (order_id, order_item_id)`: `check`, contracts, `difference_rows` | nothing joins by it, so it may be left out; else one column made of the two (`columns`) |
| A join by two columns: a price of a product in a month, a shipment of an order's seller | one column made of the two on both tables, by the same SQL |
| A row per combination of a table of groups (`groups.per: [a, b]`) | a list is taken; nothing joins to it by one column, but a `columns`-made key of the fact does as `per` |
| Rows numbered, grouped into sessions or read beside one another within two columns | lists are taken (`row_number`, `previous_per`) |

So the one gap is the join. The way round is said by the error a list gets, and works (tests/test_names_from_outside.py):

```yaml
tables:
  prices: {key: pair, columns: {pair: "product || '-' || month"}}
  sold: {joins: {prices: pair}, columns: {pair: "product || '-' || month"}}
```

An empty part makes the whole empty, so the row finds nothing, as an equality of two columns would (on Oracle an empty text is no text: write a CASE there). Two things are the author's: a separator neither
column holds, and the same writing of both sides (`5` and `5.00` are two texts). `check` and `ORPHAN_ROWS` show a join that finds nothing.

What it costs: 20 million lines joined to 1.2 million prices, DuckDB, 2 threads, best of three: 0.73 s by two columns, 1.21 s by one text of the two, 0.62 s by one number (`product * 100 + month`).

## How others do it

Cube and LookML do what `columns` does: their documentation makes a composite primary key as a dimension that concatenates the columns (`{CUBE}.order_id, '-', {CUBE}.product_id`); a join there is SQL
(`sql_on`), so it may state several equalities. OSI has lists: `primary_key: [order_id, line_number]`, `from_columns` and `to_columns` of a relationship, in one order. dbt's `unique_key` takes a list and
recommends it over a concatenation.

## If it is built

- `key: [product, month]` and `joins: {prices: [product, month]}`: the columns of this table that hold the key's, in the key's order. A list on one side and one column on the other is refused by name.
- `Hop` has pairs of columns in the place of one (`on: tuple[(column, key), ...]`); a hop's condition is written in one place (`joined_t`), with `AND`. An orphan is a row all of whose columns have a value and which finds no row;
  a row of the table is told by its first key column being there.
- One row per key (one_row.py) groups by the list. The profile counts `count(*)` over the rows with every part against the distinct combinations (`count(DISTINCT (a, b))` is not on every database: a subquery with
  DISTINCT is), by the types of each pair (join_types.py).
- What reads a table by its key alone asks for one column and says so: the entity, a bridge, a hierarchy, a rollup read through a table's key, `sample_by`, a contract's list of keys.
- Some forty places in about twenty modules read a hop's column or a table's key as one name; the types find them.

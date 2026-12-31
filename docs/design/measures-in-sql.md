# Design: our modifiers beside "Measures in SQL"

Julian Hyde and John Fremlin, "Measures in SQL" (SIGMOD Companion 2024, arXiv 2406.00251), add a measure to SQL as a column of a table. A reference to
it is evaluated in a context, a predicate over the table's dimension columns, and the operator `AT` changes the context. The second reference evaluator of
this library (`tests/reference_cells/`) is written from that idea. This page reads their operator against our modifiers: what is the same under another name,
what differs, what each has that the other has not. No code came of it.

## The same thing under two names

Their context is a predicate. Ours is a set of named parts: the row's keys, the request's filters by dimension, `period`, and what the reference's modifiers add.
Each line was run on the shop (completed orders of DE and FR, by country, as of 31 March; the shift by month, March) and gave the number of the predicate written by hand in SQL.

| theirs | the rows it reads | ours |
|---|---|---|
| `AGGREGATE(m)`, which is `m AT (VISIBLE)` | the row's keys and the query's WHERE | `m` |
| `m` alone | the row's keys, without the WHERE | `m@ignore(country, status)`: every filtered dimension by name |
| `m AT (ALL country VISIBLE)` | the WHERE, not the key | `m@total(country)` |
| `m AT (VISIBLE ALL country)` | neither the key nor the WHERE on country | `m@total(country)@ignore(country)` |
| `m AT (ALL)` | every row | `m@total@ignore(country, status)`, and `period` in the brackets when there is one |
| `m AT (SET country = 'DE')`, the WHERE kept on the other columns | Germany in every row | `m@total(country)@ignore(country)@de`, `de` a filter modifier of the model |
| `m AT (SET month = CURRENT month - 1)` | the row's month moved back | `m@shift(-1, month)` |
| `m / m AT (ALL country VISIBLE)` | the part of the row in the answer's total | `m@share(country)` |

A formula goes the same way in both: a modifier on a derived measure reaches the measures inside it, and a formula is never copied.

## What differs

- **What a bare name means.** In their SELECT a bare `m` does not see the WHERE, and the familiar number is `AGGREGATE(m)`. Here the filters always cut a measure, and
  what lifts one says which (`@ignore(country)`). A reader of an answer sees the filters of the request beside it; a number that silently went past them would be
  read as a mistake. This stays.
- **Order.** Their modifiers take effect in sequence: `AT (ALL country SET country = 'DE')` is Germany, `AT (SET country = 'DE' ALL country)` is every country. Ours are parts of
  a set and any order is the same number (SEMANTICS section 5): `revenue@de@ignore(country)@total(country)` is `revenue@total(country)@ignore(country)@de`, for `@ignore` lifts the
  request's filter and never a modifier's own. So `@share`, `@delta` and `@relative_change` need no rule of place either: each names what it compares with, and the rest is the
  context of both sides. We found nothing that their order can say and our set cannot, given a name for each part.
- **A filter on a dimension that has one.** Their `SET` replaces the term, as DAX's CALCULATE does. Our filter modifier is ANDed with the request's (as in MetricFlow and Cube), and replacing
  takes `@ignore` beside it. With `country: [FR]` the plain `revenue@de` is empty with the note `FILTER_DISJOINT`, not Germany under a heading that says France.
- **Only the predicate, or its parts.** In the paper a measure "cares only about the predicate" and not about how it was built. Then `ALL country` must find the terms of
  a dimension in a finished predicate, which their list of modifiers can do and a filter such as `country = 'DE' OR channel = 'paid'` makes hard. We keep the parts, so
  `@ignore(country)` has a meaning under `or` too, and a note can say which part emptied a row. The named filters the authors leave for later are our filter modifiers.

## What we have and a predicate has not

A row predicate says which rows go into a cell. These modifiers need more than that:

- `@D30`: the predicate compares two dates of a row, and could be written; that a cohort is too young to have lived 30 days is a statement about the cell, not about its rows.
- `@no_whales` and the caps: an entity is kept by its rank among the entities of the same context, and a cap changes the value and not the choice of rows.
- `@last(7, day)`, `@to_date(month)`: the rows of a cell are those of a span that ends in it, so that a row is in several cells.
- A measure over facts of different grain: their measure is locked to the grain of one table, and a join does not multiply it; ours is that for each fact, and one statement holds them all.

## What they have and we have not

- **Everything at once.** `AT (ALL)` needs no names. Ours lists each filtered dimension, and a filter added to the request later is not lifted. No model has asked for a word
  that lifts them all; it would also lift `period`, which is rarely meant.
- **Any predicate, in the query.** `AT (WHERE prodName = o.prodName)` takes an expression. Ours takes the filters of a request or a modifier of the model, checked against the
  model: a request holds no SQL.
- **A measure outside a GROUP BY**, on each order beside the average of its product. Here that is a dimension from a measure, or `rows`, not a modifier.
- **Linked dimensions**, which the authors want and have not: with the year set, the month should not have to be cleared. We have the same gap in one place. By `[quarter, month]`,
  `revenue@total(quarter)` is the row's own number, because the month that stays in the row says its quarter; `@total(quarter, month)` is meant.

## Their syntax in our SQL endpoint

The endpoint takes `MEASURE(x)` and `MEASURE("revenue@D7@no_whales")` (docs/design/pgwire.md). `AT` could be read by the table above, but `SET` would have to become three
modifiers and a filter of the model by its values, a bare `m` would mean another number than the same word in a request, and no client we test sends it. Not built; the table is the
translation if one does.

Calcite's lattices, which choose the stored table that answers a query, are about rollups (docs/design/rollups.md) and not about the modifiers.

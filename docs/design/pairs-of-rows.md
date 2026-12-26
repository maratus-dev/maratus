# Design: pairs of rows

The rule is in SEMANTICS.md, section 1, the keys in docs/reference.md (`fact pair`), the SQL in `model/pairs.py`, the condition in `model/pair.py`.

## The gap

| question | why the row before or after does not say it |
|---|---|
| connections through an airport: a landing and every departure 40 to 180 minutes later, not back to where it came from (bench/logistics q17) | all the rows in a range, a key that is `Dest` on one row and `Origin` on the other, two rows compared |
| the next visit after this one **ends**, where stays overlap | `next` is ordered from this row's own start |
| a repeat visit to **another** doctor | the condition compares the two rows |
| how many other tickets of the customer were open when this one was opened | said already: a dimension of a state, `{fact: tickets, agg: count, before: true}`; a pair says it too, beside other conditions |

## How others do it

| tool | what it has | what we took |
|---|---|---|
| DAX | a calculated column `COUNTROWS(FILTER(visits, visits[patient] = EARLIER(visits[patient]) && ...))` | the shape: an aggregate over the other rows, a value of the row; the row's own columns have a name of their own |
| SQL | a join of the table to itself; `RANGE BETWEEN INTERVAL ...`; `ASOF JOIN` | the join (below) |
| Malloy | `join_cross: ... on` a condition | - |
| LookML, dbt | a derived table | - |
| MetricFlow, conversion metrics | a base and a converting event within a window, by the entity | the window is a part of the condition |

## Decisions

1. **One key for the three needs.** The nearest row after this one's end is the least start after it, a visit to another doctor the first that fits, connections a count. `after:` on `next`, a second
   name for the row in the `where` of `next`, and a range of time for a count would be three keys, each saying less.
2. **`where` of `previous` and `next` keeps reading the other row alone.** It is a mark computed once per row and a window; a condition over two rows is a join. The two cost differently, and the word the
   model writes says which it is.
3. **`this.column`** is the row itself, a plain column the other's: `where` has the same subject everywhere, the rows that are kept.
4. **The key is written in the condition**, not taken from the entity: it may differ on the two sides (`Origin = this.Dest`), and a hidden one would be a surprise there. An equality has to be there, or every row is compared
   with every other.
5. **The row itself is not another row.** Its table's `key` leaves it out. Without a key the condition must exclude it as written (x <> x, x < x, or a = b beside a <> b once both rows are one); otherwise the model is refused,
   since a count of 1 for nobody is the plausible wrong number.
6. **A value of the row, no rows of pairs.** A fact whose rows are pairs would be needed to group by columns of both rows at once (connections by where from and where to). None of the 180
   questions of the nine fields asks that. When one does: a table of pairs `{of: flights, where: ...}`, its columns those of both rows, one with a prefix.

## The SQL

The distinct values of the row's own columns the condition reads (of the rows asked for), joined to the rows known, grouped, and joined back by the same values. No row is numbered: ClickHouse, Trino and SQL Server write a CTE out
wherever it is read, and a number given without an order may differ between two readings.

| database | `RANGE BETWEEN INTERVAL` over a timestamp |
|---|---|
| PostgreSQL, DuckDB, Oracle, Trino | yes |
| ClickHouse | a Date or DateTime as the key, no DateTime64 |
| SQL Server | none: UNBOUNDED and CURRENT ROW only |

A window would be faster where the condition is a key and a range of the order's own column; it says neither another moment of this row (its end), nor two keys, nor a comparison. One way on seven databases was taken; the window is an
optimisation for later. The cost is the number of pairs: a key with n rows has n x n / 2 before the range cuts them, so a condition on a wide range over a key with many thousands of rows is slow.

Rows read: the row's side is cut by the days of the request and by its conditions on the fact's own columns; the other side by `as_of`, and by the days too when the condition ties them
(`FlightDate = this.FlightDate`).

bench/logistics q17 on DuckDB, 2 threads: 2.5 s, 7.6 without the last rule below (2,351,148 pairs), equal to the hand SQL in every value.

## Not built

- `{dimensions}` in the condition: columns of the fact's table alone.
- `avg` (a sum and a count of pairs), `count_distinct`.
- `{as_of}` and parameters in it.
- Elapsed time between columns that hold instants: the condition reads them by the clock of the model's zone.

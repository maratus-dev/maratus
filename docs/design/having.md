# Design: `having` on any measure, flags, `BETWEEN` in a formula

The rules are in SEMANTICS.md (sections 2 and 5); the keys in
docs/reference.md (`having`, `formulas`).

## How others do it

| tool | a condition on a measure not shown | a yes/no value |
|---|---|---|
| SQL | `HAVING` may name any aggregate; the SELECT need not show it | a comparison is a boolean; `HAVING x > y` |
| Looker | a filter on any measure of the explore (HAVING), shown or not; `type: yesno` measures filtered with `yes` / `no` | `yesno` |
| Cube | `filters` on any measure, in the query or not (HAVING) | `boolean` measures, `equals: ["true"]` |
| MetricFlow | `where` with `{{ Metric('revenue', group_by=['customer']) }} > 100`: a metric the query does not ask for | conditions only |
| DAX | `FILTER(SUMMARIZECOLUMNS(...), [Measure] > x)` over a measure added for the filter only | `TRUE()` / `FALSE()` measures |

What reports ask: one keeps the customers whose returns are above 1.2 times their store's (state's) average
without showing the comparison; one keeps the items returned in all three channels without showing the counts; one compares three channels with `BETWEEN 0.9 * x AND 1.1 * x` and shows only the revenues.

## Decisions

1. `having` names any measure reference (with modifiers), of the model or of `formulas`: computed as a requested one,
   left out of the answer (SQL, Looker, Cube). A name that is no measure is refused (`UNKNOWN_MEASURE`, with the
   closest name). The totals and subtotal rows count every row, as before.
2. A **flag** is a formula whose value is a comparison (`=`, `<>`, `<`, `<=`, `>`, `>=`, `BETWEEN`, `AND`, `OR`, `NOT`, or
   a formula that is another flag, whole): its column is a boolean on every database (ClickHouse's comparison is a
   number, 0 or 1, so the answer casts it). `having` compares it with `true` or `false` (`in`, `not`, `empty`; `between`
   is refused), any other measure with numbers only, as before. A flag with an empty side is empty, neither true nor
   false, and passes only `not` and `empty: true`, as an empty number does. Told from the formula itself, not from
   its rows: a `CASE ... THEN 1 ELSE 0 END` stays a number.
3. `BETWEEN` is allowed in a request's formula (sqlglot's `Between` node, closed on both ends as SQL's): the whitelist
   of a formula's nodes gets one more, the rest of it unchanged.

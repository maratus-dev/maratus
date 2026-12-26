# Design: a dimension of facts, and a rank over every level of a rollup

The rules are in SEMANTICS.md (section 1, a dimension of facts; section 5, calculations over the
answer); the keys in docs/reference.md (dimension of facts, `formulas`). It extends docs/design/calculations-over-rows.md.

The need: a report ranks the items of three channels (store, catalog, web returns) within their channel in one list:
`SELECT 'web' AS channel, ... UNION SELECT 'catalog', ... UNION SELECT 'store', ...`. The three channels are three facts,
and `channel` is a column none of their tables has. Another ranks the rows of every level of a `GROUP BY ROLLUP` among each other within a category, so a category's subtotal and its items compete for the top 100.

## What others do

| tool | "which fact a row comes from" as a dimension | a rank over every level of a rollup |
|---|---|---|
| SQL | a literal column in each branch of a UNION ALL | `rank() OVER (PARTITION BY category ORDER BY x DESC)` over the rows of `GROUP BY ROLLUP`: the subtotal rows have NULL keys and rank with the rest |
| Tableau | Measure Names: a dimension whose values are the measures shown | `RANK` computed "table (down)" over the grand totals too only when they are in the view's partition |
| Power BI | a disconnected table of the channels and a SWITCH, or a field parameter | a visual calculation's RANK with the axis over every level (`ROWS COLUMNS`), the totals included |
| Looker | a union derived table with a `channel` column | table calculations see only the result rows (totals apart) |
| Kimball (star schema) | a conformed dimension: one `channel` attribute every sales fact carries, often a constant per fact table | — |
| MetricFlow, Cube | a union in the model's SQL (a view) | — |

The common answer to the first question is a column of the union, each fact's branch giving its value; the common
answer to the second is SQL's rank over the ROLLUP's rows as they are.

## What we took

1. **A dimension of facts**: `facts: {store_lines: "'store'", catalog_lines: "'catalog'", web_lines: "'web'"}` on a
   dimension, SQL over each fact's own table. Every rule that reads a dimension on a fact row reads that fact's
   expression (the conformed column, the union's literal). Facts it does not name have no link to it: their measures
   are empty by it, with a note (`NO_LINK`), as for any dimension a fact cannot reach. A measure over the three facts
   (`sum(store) + sum(catalog) + sum(web)`) is broken down by it: in each channel's row only that channel's fact has
   rows, so the ratios and ranks of a list of channels are one request. The facts are still projected separately and stacked (UNION ALL),
   so the design rule holds: they never multiply.
2. **`rank(x, key, ..., all_levels)`**: with `subtotals` or `totals`, the rank among the rows of every level at once,
   computed on the stacked answer: SQL's rank over the ROLLUP. `having` on it keeps or drops
   rows of every level, unlike `having` on any other measure, which the total rows do not apply.
   Without subtotals and totals it is `rank(x, key, ...)`.
   Now a row that adds the key up ranks among the rows that add it up, apart from the rows of the
   breakdown whose key is empty (before, both had an empty key and shared a partition). The metamorphic properties found why it matters: an item without a country got
   rank 2 behind the totals row, and rank 1 once `limit` cut the rows. SQL can partition by `GROUPING()` of the keys next to the keys themselves, so a rollup row never ranks with a data row; DAX tells a
   total row from a row of the blank member with `ISINSCOPE`. The rank is also computed before `limit` cuts the rows (before, with `totals` alone, after it).
3. **A rank in the totals row is 1**, not empty: the totals row is the one row of its level, and SQL's rank over a
   ROLLUP gives it 1. `running`, `first`, `previous`, `next` and
   `payback` stay empty there, with the note: they go along a key the totals row adds up.

## Decisions

- `all_levels` is a keyword argument, not a function of its own, as DAX's visual calculations take an axis argument
  (`ROWS COLUMNS`) on the same RANK.
- It is the whole formula: it ranks after the levels are stacked, outside the statements that compute the formulas, so
  `rank(...) <= 100` would need a second pass. Refused with the reason; `having` on the rank says the same thing. For
  the same reason a `having` on it must ask for it in `measures`.
- The row `is_other` has no rank (before, it ranked among the other merged rows, always 1 without a key of time, while the
  same rank without `all_levels` was empty there): it is no group of the breakdown, and SEMANTICS section 5 says calculations are empty in it.
- The name of a dimension of facts is the user's (`line_channel`); its values are SQL (literals, or a column of the fact).


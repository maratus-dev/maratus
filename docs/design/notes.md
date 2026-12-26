# Design: what an answer's notes say, and where the rest is said

Decided, after the first batch was merged. A note of an answer says what its numbers
cannot show (README, "notes"; codes in docs/reference.md). Three notes said too much or something untrue; the rules are in
SEMANTICS.md (sections 5, 7 and 11), the tests in `tests/test_rollups.py`, `tests/test_engine.py` and `tests/test_through.py`.

## 1. A rollup that is not read: no note, said where the model is tuned

A rollup that fits a measure but is not read (not built, or built for an earlier day than the request reads) changes no
number: the rows give the same. The answer said so with `ROLLUP_STALE`, which an analyst reading the numbers cannot act on.

| tool | in the answer | where the choice is said |
|---|---|---|
| Looker aggregate awareness | nothing: the query falls back to the raw table | the SQL tab of an Explore has comments on which aggregate table was used and why the others were not (a field it lacks, a coarser timeframe, a better fit); "Why is my aggregate table not being used?" is answered from there |
| Cube pre-aggregations | nothing | the response's `usedPreAggregations`, the Playground's "Query was (not) accelerated with pre-aggregation", the Rollup Designer |
| Power BI aggregations | nothing | DAX Studio and SQL Profiler show "aggregate table hit / miss" with a reason |

What we took: no note in the answer; the reasons go with the compiled query and the model check.

- `Compiled.rollups` (`engine.compile(request).rollups`): for every measure in its context and each rollup that holds
  it, a `RollupUse` with a `verdict` (`read`, `smaller_read`, `stale`, `not_built`, `not_fit`) and `why` (Looker's
  comments): "revenue: not read from orders_by_month: its grain, month, does not make week". The rows it is about are
  named for a total or subtotal row and for the model's minimum group, which are statements of their own.
- `engine.check()` (and `python -m maratus check`) compiles the model's saved requests and controls, its
  typical requests, with the rollups the database has, and adds a note per measure ("saved monthly: revenue is read from
  orders_by_plan; not from orders_by_month (built as of 2026-03-19, and the request reads up to 2026-03-20)") and one
  per rollup none of them reads. Notes, not problems: nothing is wrong, the model may be tuned.
- The code `ROLLUP_STALE` is removed from the codes of notes: nothing emits it, and a verdict is a field of its own.

## 2. `NO_LINK` with subtotals

A measure whose fact cannot reach a dimension of `by` is empty in the rows broken down by it. A total or subtotal row
is the same request with a shorter `by` (as DAX evaluates a total without the row's filter, and Looker's totals are a
query without the dimension), so there the measure has its value. The note said "empty", untrue for those rows. Now:

- all the dimensions it cannot reach are keys of `by` (a dimension, a step of life, a stage, the entity): "spend: empty
  in the rows broken down by country: spend has no link to country";
- one of them is a filter's, a modifier's or the measure's own (`where`, a value): it is empty in every row, total rows
  too, and the note keeps "empty, because ...".

## 3. `VALUE_REPEATED` only for values that repeat

A value read through a dimension (`{dimension}` in a base measure's `expr`) of a coarser table repeats on every row of
the fact that reaches that row; summed or averaged, each counts once per row of the fact. The note fired for every
coarser table, also for intended lookups such as a campaign's channel or a currency on orders.

| tool | what it treats as repeating |
|---|---|
| Kimball | numeric measurements live in fact tables and are added up; a dimension table holds attributes to group and filter by |
| Looker | symmetric aggregates correct a measure of a view that a join fans out: a measure of another fact-like view, not a dimension's attribute |
| Cube | a measure of a cube on the "one" side of a `one_to_many` join is "multiplied" and deduplicated by primary key |
| MetricFlow | measures belong to semantic models of facts; dimensions of a dimension model are attributes |

What we took: the note fires when the value reads a dimension on a table some fact of the model is on (an order's
review on its items, a customer's row on orders), or a dimension from a measure (a value counted from a fact's rows per
entity or per value). A lookup table no fact is on (campaigns, currencies; the rates are a state, said by
`NOT_IN_FORCE`) holds attributes, and reading one is what it is for: no note. The rest of the rule is as before
(`docs/design/values-through-dimensions.md`): no column of the fact in the value, and an aggregate that counts repetitions.

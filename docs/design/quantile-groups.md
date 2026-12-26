# Design: groups by quantiles, and the top of a measure

"What share of all cost do the most expensive 5 % of patients make, and from what cost on is one of them", "the top 1 % of
players" (bench/games q18), "quarters of schools by need" (bench/schools q20). The first two were a trim that leaves the top out, subtracted from the whole, the
threshold in no answer; the third had its edges typed into the model from an earlier request, right until the data changed.

```json
{"measures": ["patients_seen", "cost", "share", "least"], "by": ["tier"], "period": "last year",
 "define": {"tier": {"measure": "cost", "period": "request", "bins": {"quantiles": [0.8, 0.95]}},
            "least": {"agg": "min", "of": "cost", "per": "entity"}},
 "formulas": {"share": "cost / cost@total"}}
```

Three rows: 1, up to the 0.8-quantile of the patients' costs; 2, up to the 0.95-quantile; 3, the top 5 %: how many, what they cost, their share, and the least of the
group, its threshold.

## How others do it

| tool | the groups | ranked over | ties |
|---|---|---|---|
| DAX (SQLBI's dynamic segmentation; quartiles by `PERCENTILEX.INC`) | `SWITCH(TRUE(), v <= P25, 1, v <= P50, 2, ...)` | the table the author gives: `ALL(customer)` or `ALLSELECTED` | equal values in one group, one equal to a percentile in the lower |
| Tableau | `{FIXED customer: SUM(sales)}` with a percentile computed over it | a FIXED expression is before the dimension filters; a table calculation after them | `RANK_PERCENTILE`: equal values one percentile |
| SQL | `NTILE(4)` over a `GROUP BY` of the customers | the rows of the query: customers with rows | split, by whatever breaks them |
| SQL, `PERCENT_RANK` | rank - 1 over n - 1, compared with 0.25, 0.5, 0.75 | the same | equal values one rank |
| pandas `qcut` | intervals open below, closed above, of interpolated quantiles | the values given, empty ones left out | equal values in one group; refuses equal edges |
| Looker `type: tier`, Cube | edges typed | - | - |

## Decisions

1. **Bins of a dimension from a measure, no new kind of thing**: `bins: {quantiles: 4}`, or `{quantiles: [0.8, 0.95]}` for tiers of unequal size, in the model and in
   `define`. The top 5 % is a row of a breakdown (`{quantiles: [0.95]}`, the row 2) or a filter (`{"tier": 2}`), for any measure beside it: what else the dearest patients did.
2. **The value is the number of the group, 1 the lowest**, not its lower edge as other bins' are: an edge read from the data is another number tomorrow, so no filter could
   name it, and people say "the fourth quarter". The edge is a measure: the least value per entity in the group.
3. **Equal values are in one group**; the quarters may then be unequal, or one have nobody. NTILE splits them by the order of keys: two customers who spent the same, one in
   the third quarter and one in the fourth, and the answer changes when a key does.
4. **The quantile is the engine's own** (a trim's, a median's: interpolated, position q (n - 1); DAX's `.INC`), and a value equal to it stays below, as under `drop_above`. So the
   group above 0.95 is exactly the entities `drop_above: 0.95` leaves out of an answer without `by`. Computed by ranks in whole numbers (PERCENT_RANK > q), so no
   rounding of a threshold moves an entity, on any database.
5. **Who is ranked: every entity with rows of the measure** in the dimension's own days. Those without rows are in no group, though their value elsewhere is 0: half the
   customers bought nothing, and ranked they would push every buyer into the top half (a trim and NTILE over a GROUP BY leave them out too).
6. **The request's filters do not rank again**, as they do not change any other value of an entity (DAX's `ALL`, Tableau's FIXED): the same customer is in the same
   decile in the answer for Germany and for the world. Else a filter on the group itself would change the groups. The note `QUANTILE_GROUPS` says it.
7. **`among` ranks a part of the entities** (`{quantiles: 4, among: {in_2019: {gt: 0}, in_2022: {gt: 0}}}`): conditions on the entity's own values, those of `define` among
   them; the others are in no group. It is DAX's `CALCULATETABLE` inside the percentile. No `or`; one that ranks among others itself is refused in it.
8. **`per`**: the values of another dimension are ranked, every one with rows (sessions, orders), not only those of the answer.
9. Under `sample` the groups are those of every entity, the measures are read on the sample. An interval takes the groups as they are: the noise of an edge is not in it (the
   note says so). A trim's threshold has its own noise counted (docs/design/noise.md, step 15), a group's has not.
10. A column's bins (`table`, `expr`) take no quantiles: the values ranked would be a table's rows, many per entity in a history. A measure of the column says which.

## Left

- Quantiles within a group (the top 5 % of each country): a trim ranks within each row of the answer; a dimension has one value per entity.
- An exact number of entities, ties cut by their key ("the 109 richest"): `drop_largest`.
- The N most like an entity by a number: built the same day, docs/design/peers.md.

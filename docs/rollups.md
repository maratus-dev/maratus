# Pre-aggregated tables

Rollups: the sums of a day kept, and read where they give the numbers of the rows. [Back to the README](../README.md).

*Experimental ([what that means](reference.md#the-core-and-what-is-experimental)).*

On large facts the sums and counts of a day are added up again by every query. A **rollup** keeps them, per day and
per value of some dimensions; the engine reads it wherever it gives the numbers of the rows, and the rows elsewhere,
in the same one statement. The library writes the SELECT that fills it and reads it; dbt, an orchestrator or a script
builds it on its own schedule.

```yaml
rollups:
  orders_by_day:   {measures: [revenue, orders], dimensions: [channel, country]}
  orders_by_month: {measures: [revenue, orders], dimensions: [channel], grain: month}
  orders_cohorts:  {measures: [revenue, orders], dimensions: [acq_channel], cohort: true}     # + the anchor day: life windows
  new_by_day:      {measures: [new_customers], dimensions: [acq_channel], cohort: true}
```

```bash
python -m maratus rollup-sql model.yaml orders_by_day          # the SELECT; or engine.rollup_sql("orders_by_day")
# CREATE TABLE orders_by_day AS <that SELECT>   (a dbt model, after every load)
```

- A measure is read from the smallest rollup (the coarsest grain, the fewest dimensions) that has it, every dimension of
  `by`, `filters` and its modifiers, and a grain its calendar keys are made of (months from days or months, never weeks
  from months; a `period` of whole months for a monthly rollup). `revenue` by month reads `orders_by_month`;
  filtered by country, `orders_by_day`.
- Only measures whose parts add up again are kept: `sum`, `count`, `min`, `max`, the ratios of them (`aov`, `roas`),
  `avg`, kept as its sum and the count of its values (the average of a month is their sums divided, not the average of
  the days' averages), and `stddev`, kept as its count, mean and sum of squared deviations and merged by Chan, Golub
  and LeVeque's formula so that groups (days into months, a window, a stale rollup's rows after it) merge without
  losing digits; a standard deviation of fewer than two values is empty, as from the rows. `buyers` (a distinct
  count), a median, a trim and its ranking, and a nested measure are read from the rows: `buyers` and `revenue` by
  country is one statement reading the facts for one and the rollup for the other.
- Windows over dates (`revenue@last(7, day)`, `@to_date(month)`) read the days of a daily rollup; a shift moves its dates
  as it moves the rows' (`@shift(-1, month)` from a monthly rollup too, `@shift(-7, day)` from a daily one only).
- A fact of intervals (subscriptions) has a rollup too: a daily snapshot of what is held, per day and value of its
  dimensions, for sums and counts read `closing`, `opening`, `average` or `each_day` (`mrr`, subscribed days). Days up to the
  build day come from the snapshot, later ones from the intervals. A million intervals over ten years: by month 881 ms
  from the rows, 56 ms from the snapshot; the snapshot is built in 34 s.
- `partition: month` rebuilds a rollup a month at a time (`rollup-sql MODEL NAME --month 2026-03`, then replace that
  month's rows); each month is read up to the day it was built as of (its `__as_of`), the rest from the fact's rows.
- A dimension from a measure (`orders_d7`) may be a dimension of a rollup: its values are those of the day the rollup is
  built as of, so a request by it reads the rollup only as of that day.
- A rollup grouped by the key of a table `T` (a model dimension whose expression is `T`'s key) answers every plain
  dimension of `T` and of the tables `T` joins to, by a join to `T` on that key, in `by`, `filters`:
  `orders_by_customer` by `country` or `acq_channel` reads the rollup and joins customers (and its campaigns). The
  join is strict by the key check (`check_keys`: the engine's data profile must have found the key unique; when it
  was not checked or repeats, the rollup is not read and `RollupUse.why` / `check` says which key) and covering by
  `ORPHAN_ROWS`: rows whose key finds no row of `T` are in the empty group and counted as from the rows. A distinct
  count stays read from the rows.
- With `cohort: true` a rollup also holds the anchor day of the row's entity, so life windows (`arpu@D7`), cohort keys,
  steps of life and stages are answered from it.
- Every row of a rollup carries `__as_of`, the day it was built as of. The engine reads it at each call: from the tables'
  comments (`__as_of=2026-03-20`, written by `engine.rollup_comment_sql(name)`, e.g. as a dbt post-hook) in one query, else
  from that column (a table not there is not built). A rollup built before the last day a request reads (its period's
  end, else `as_of`) is read for its whole periods up to that day, and the fact's rows after them are added, grouped the
  same way, in the same statement (Cube's lambda pre-aggregations, Looker's union of fresh data): a load that came after
  the build costs the new rows only. A rollup built later than a request's `as_of` is read up to `as_of`; one coarser
  than a day holds the rest of the period `as_of` cuts (the whole of March for a request as of 20 March), so it is read
  up to the period before, or a daily rollup instead. `Engine(..., rollups={"orders_by_day": "2026-03-20"})` gives the
  days instead, `rollups={}` reads none.
- `python -m maratus suggest-rollups model.yaml requests.jsonl` reads a log of real requests and prints the
  `rollups:` that would answer them (the coarsest grain and fewest dimensions each measure needs, the same ones merged,
  the heaviest first: by the time a line says it took, `ms` or `seconds`, else by their number), and how many of the
  logged requests they answer. `--max N` folds narrower rollups into wider ones of the same fact until N are left.
- A rollup that is not read changes no number, so the answer has no note about it (Looker falls back to the raw table
  as silently). Where the model is tuned it is said: `engine.compile(request).rollups` lists, for every measure and each
  rollup that holds it, whether it is read and why not ("revenue: not read from orders_by_month: its grain, month, does
  not make week"; "read from orders_by_day up to 2026-03-19, and the rows of orders from 2026-03-20"), and `engine.check()` (`python -m
  maratus check`) says it for the model's saved requests and controls, and names a rollup none of them reads.

On the shop scaled to 10 million orders (DuckDB, 4 threads) revenue by month answers in 12 ms instead of 299, the cohort
triangle in 22 ms instead of 648, the average amount by month and channel in 9 ms instead of 320, revenue by month
from rollups built a week before the last day, with the rows after it, in 27 ms instead of 185 (`bench/rollups.py`); the numbers and the prior art the rules follow (Cube, Looker,
Power BI) are in [docs/design/rollups.md](design/rollups.md). A rollup through a table's key, on 1,000,000 orders and 2 threads: revenue and orders by month and
agency in 13 ms instead of 68 (`bench/rollups.py 1000000 2`).

The SQL of `rollup-sql` and of saved views carries no line about the keys it relies on, unlike `engine.sql()`; and a
rollup built before a key was known to repeat holds the numbers of a plain join: build it again
([checking the numbers](checks.md#keys)).

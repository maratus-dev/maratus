# Design: point-in-time features and series for models outside the engine

The calls are in docs/reference.md (`features`, `series`); SEMANTICS.md, section 13; docs/features.md, "Features
for machine learning".

Gradient boosting models and forecasting models read tables of features per customer. The engine stays SQL:
it writes the tables those models read, and the models live outside it.

## How others do it

| system | what a training row is | how "as of" is kept | one query? |
|---|---|---|---|
| Feast (`get_historical_features`) | a row of the caller's *entity dataframe*: an entity and a timestamp | for each row, the latest feature row of that entity at or before the timestamp, no older than the view's TTL (counted back from each row); rows after the timestamp are not read; `created_timestamp` deduplicates rows of one event time | a point-in-time join per feature view, run by the offline store |
| Databricks feature store (`FeatureLookup(timestamp_lookup_key=...)`) | a row of the training DataFrame | "the most recent value for a primary key that is not later than" the lookup timestamp (an AS OF join), `lookback_window` drops older values; nulls not skipped | one AS OF join per feature table |
| Tecton | a row of a spine (entity, timestamp) | aggregations over windows that end at each spine timestamp, computed from precomputed tiles | the engine's own |
| dbt / MetricFlow | a saved query (`saved_queries`, `exports`) | none: a metric is computed on all the data; time is a dimension (`metric_time`) | one per saved query |
| Chronos 2, AutoGluon | input, not output: a long table `item_id`, `timestamp`, `target` (and covariate columns) | the caller cuts the history at the forecast date | — |

Feast and Databricks join *precomputed* feature rows (a value per entity and time, written by a pipeline) to the
spine; the leakage they guard against is a feature row with a later timestamp. Here a feature is a measure computed
from the raw facts in a context (a life window, a trim, a share, a state on a day), so "as of" must cut the facts
before any of that is computed, as Tecton's windows end at the spine's time.

## What we took

`engine.features(request, dates)`: the request answered as of each date, one row per entity and date, the date a key
(`as_of`) and the measures as columns, in one statement; `result.to_parquet(path)` keeps the notes, the keys and the SQL
in the file's metadata, as every answer's file does. `engine.series(request)`: the request broken down by one calendar
key, in the long format with Chronos' and AutoGluon's default column names.

Decisions:

1. **as_of cuts every fact.** A request's `as_of` cuts no fact by itself (SEMANTICS section 4: a plain sum counts rows
   after it), so a request "as of 15 February" still reads March's orders. A feature reads every fact up to its date by
   the date its measure follows (a refund on the day of the refund, not of the order), with the mechanism the engine
   already uses for the inner statement of a dimension from a measure (`Query.until`): one condition on each instance's
   rows, so trims rank, shares divide and nested measures group the rows known on the date. What already reads up to
   `as_of` (a life window, a window over dates, a state on a day, a funnel's start, a dimension from a measure, a
   watermark) is unchanged. A row without a date stays where nothing needs a date, as in those inner statements.
   Now this is every request's rule (SEMANTICS section 2: `as_of` is the last complete day, no row
   dated after it is read), `Query.until` is gone, and a feature is a request as of its date.
2. **Dates stacked, not a date column through the compiler.** One statement holds the answers of the dates, each the
   engine's own statement for that `as_of`, stacked with UNION ALL, `as_of` in front. The alternative, the dates as a
   key of every CTE, would change every rule that reads `as_of` (life windows, cohorts old enough, states on a day,
   shifts, fills, watermarks) into one that reads a column: a second compiler. Stacking keeps one meaning for every
   measure and a cost linear in the dates: on the shop scaled to a million orders (DuckDB, 4 threads,
   `bench/features.py`), six features for 100 000 customers take 0.5-0.7 s a date (fetching the rows into Python
   included), 6.4 s for 13 weekly dates. At most 120 dates a statement. Now a request of plain sums,
   counts, averages, minima, maxima and distinct counts reads each fact once for all the dates, the same rows (below,
   "One scan for every date").
   Each answer is stacked as the database's own statement, a subquery; T-SQL has no WITH inside a subquery, so on SQL
   Server the answers are stacked in DuckDB's SQL and translated as one statement, their CTEs moved up into one WITH
   (`stacks_finished`). Oracle does the same: the stack's own SQL (a text cast to a date, a subquery's alias after AS)
   is DuckDB's, which Oracle does not read.
3. **One row per entity by default.** `by` absent: the entity's key, a dimension of the model on it, else one named after
   the key column (`customer_id`). `by` given: any keys (per product, per country, none at all for global features).
   `min_group` is off unless the request says otherwise: a breakdown per customer would merge every customer.
4. **The dates are the caller's list**, the same for every entity (a weekly or monthly spine); or a spine of
   (entity, date) pairs, each entity with the day of its own label (below, "A spine").
5. **What still reads the future is said.** A measure shifted forward and a value of the entity's next row (`next`)
   were refused here until 22 Dec 2026, when they still read the rows after the date. Since 16 Dec 2026 no measure does
   (SEMANTICS section 2): a shift forward shows the later days known by the date, a next row not there yet is empty, as
   of each date; both are answered. What the engine cannot see is in the docs, as Feast's
   documentation warns of late-arriving data: a column written after the row's date (an order's status, an end date read
   in an expression), a dimension table read as it is now (a customer's country). The answer to the last is a snapshot.
6. **Snapshots per date.** With a DuckLake catalog, `snapshots={date: id}` reads every table of a date's answer at that
   snapshot (`AT (VERSION => id)`, as a request's `snapshot`), and `engine.lake_snapshots(catalog, dates)` finds the last
   snapshot made before the midnight after each date: the data as it was known that day, Feast's `created_timestamp`.
   A date without a snapshot is refused, not read as of today.
7. **Rollups, cut by each date** (now; before, none was read). Each date's answer is compiled with the
   rollups built, as a request is: the instance reads up to the date (as in any request now), so a daily rollup is read with
   its days up to the date (the same condition as on the fact's rows), and one built before the date has the fact's
   rows after its day added (Cube's lambda). A rollup coarser than a day holds a whole period in a row: it is read
   only for a date that ends one of its periods (31 March for a monthly one), else its row of March would bring the
   days after the 15th into the feature of 15 March; `Features.rollups` says which was read for what, and why the
   others were not, as `Compiled.rollups`. Feast and Tecton read their own precomputed tiles the same way: a tile is
   used when it ends at or before the spine's time, the rest from the raw rows.
8. **Series in the long format.** `item_id` (the other keys of `by`, joined by `/`), `timestamp` (the calendar key), the
   measures: Chronos 2's `predict_df(df, id_column="item_id", timestamp_column="timestamp", target=...)` and AutoGluon's
   `TimeSeriesDataFrame` read it as it is; the first measure is the target, the others covariates the caller names. A
   series is read up to `as_of` like a feature (a covariate over the whole period, `revenue@total(week)`, does not see the
   days after it). The period `as_of` cuts through is left out with a note (a part of a week reads as a drop: the
   classic error of a forecast made on a Wednesday), and so are the rows without a date. Each item starts at its first
   period with a value other than 0 or empty: the zeros `fill` writes before a customer's first order are not
   observations.

## A spine

Feast's `get_historical_features(entity_df=..., features=[...])` takes the spine as a pandas DataFrame or as a SQL query
the offline store runs (a string); each row an entity and an `event_timestamp`, the label's time. Tecton's
`get_features_for_events(spine)` takes a DataFrame of the same shape; Featuretools' `cutoff_time` a DataFrame of
(instance id, time). For each row: the latest feature values at or before that time, so a training row sees what was
known when the label was not yet.

`engine.features(request, spine=...)` (and `compile_features`), the spine in one of two forms:

- **(key, date) pairs**, a list (Feast's DataFrame, without pandas: the core needs only PyYAML), at most 10 000 written
  into the statement as literals (`_lit`), the keys of a date as one `IN` list (the dialect's `one_of`: lists of 1 000 on
  Oracle);
- **`SpineTable(table, key, date)`**, a table of the database (Feast's SQL string, without SQL: three names given in
  Python, as `tables` are, checked to be plain identifiers, never in a request). The engine reads its days and their
  number of keys first (one statement more), then compiles one statement that reads the table per date.

Both, because training spines are of two sizes: a few hundred labelled rows in a notebook, and every customer's churn
label of a year already in the warehouse, which should not travel through Python. A request never carries a spine
(a request carries no SQL and no table names).

The decisions:

1. **As of the day before the spine's date.** Feast reads feature rows *at or before* the entity row's timestamp; a
   date is its midnight, so what is at or before it is everything up to the end of the day before. A label dated
   5 March (a churn observed that day, a purchase made that day) must not see the orders of 5 March: the purchase it
   predicts is one of them. So `as_of` = date - 1 day, and both columns are shown, `spine_date` (the caller's) and
   `as_of` (what was read). A timestamp in a spine table is read as its day (any time of it): the engine's grain is the
   day. Not settled by prior art at the day grain: Feast and Tecton state the rule at a timestamp, and Featuretools
   leaves the choice to a flag (`include_cutoff_time`); a date read as its midnight gives the day before.
2. **One answer per distinct date, stacked, each joined to its entities.** The engine's own statement as of each
   as_of (decision 2), joined by LEFT JOIN to the spine's keys of that date that the entity table holds; at most 120
   distinct dates a statement (MAX_DATES), more split by the caller. A pair given twice is one row.
3. **The measures over no rows where the answer has no row of the key** (since 16 Dec 2026; before, empty, as Feast's
   NULL). Below, "Keys without rows".
4. **Keys the entity table does not hold have no row**, counted in a note (`SPINE_LEFT_OUT`): a training set of rows
   with no entity would be all empty. Feast keeps them (with NULLs); the note says how many there are instead.
5. **`by` absent, the entity's key, or one dimension a table holds** (now, below, "A spine of another
   key"). `SPINE` notes the as_of rule on every such answer, and what a key without rows reads.
6. **Snapshots** are keyed by the as_of days (what is read), as `lake_snapshots` returns them for those days.
   `lake=CATALOG` (`--lake`, now) finds them: the spine's dates (of a table, read from it first, as for
   the statement), each minus one day, each day's last snapshot made before the midnight after it.

On ClickHouse the outer LEFT JOIN is written in its own SQL around the finished answers, so it carries
`SETTINGS join_use_nulls = 1` itself (`dialect.joined_outside`): without it an unmatched entity would read 0 and ''.

## Saved feature requests

A saved request with `dates` is a feature request: `materialize` writes its feature table after every load (a view,
a table, an .xlsx or Parquet file), as it writes a saved request's answer. The dates are a list, or
`{every: month, last: 12}`: the last 12 days that end a month on or before the day it is written as of (today minus
`as_of_lag`), so a monthly training table moves with the data, as dbt's incremental models and Feast's
`materialize-incremental` move their end with each run. Period ends, not the day itself: a feature as of a day that
cuts through a month is a part of a month (the same reason `series` leaves out the period `as_of` cuts through), and
period ends are where coarser rollups are read (decision 7). The comment of a view or a table holds the dates, the
notes and the request. The request is checked when the model is loaded, as a feature request (what a feature table
refuses: a forward shift, totals, `as_of`). A spine is not saved: its pairs are the caller's labels, not the model's.

`check`'s rollup notes and `model_diff` read a saved feature request as the table `materialize` writes (since 16 Dec
2026; before, as one answer of its request as of the model's day): the rollups each of its dates reads (one read on some
dates only is named both ways, "on some dates"), and its rows compared per key and date, the difference of a measure
splitting each (the feature table on every model in between, one statement); its dates moved (a list changed, or
`{every, last}` of the other model) give no difference, as a saved request whose rows changed.

## Keys without rows

A spine's row whose key has no row in the answer of its day (no rows of the request's facts up to it): what is each
measure there?

| system | where a training row has no data | a ratio over it |
|---|---|---|
| Feast | NULL: no feature row within the view's TTL | — (features are precomputed values) |
| MetricFlow | NULL; `fill_nulls_with: 0` on a simple, cumulative or conversion metric (each metric opts in) | a derived or ratio metric stays NULL unless its inputs are also joined to the time spine (`join_to_timespine`); a ratio's denominator goes through NULLIF |
| DAX | BLANK for a measure over an empty filter context | BLANK (DIVIDE by 0 or BLANK) |
| this engine, `fill` | rows it adds (periods without data): 0 for sums and counts, empty otherwise; on by default | the formula over those: `revenue / nullif(orders, 0)` empty |
| this engine, a dimension from a measure | an entity without rows: the measure over none (0 or empty, the formula over those); empty for an entity its conditions leave out, whose anchor is after as_of or that is too young for its life window | the formula over those |

What we took: the engine's own rule for a key's value over no rows, the one its dimensions from measures already follow
(SEMANTICS section 1), and its `fill` switch:

1. **0 for a sum, a count or a distinct count** (a nested sum or count of them too); empty for any other aggregate (an
   average, a quantile, a minimum: no value over no rows). The rule: a sum of no rows is 0, a
   sum of only empty values empty.
2. **A derived measure is its formula over those**, guard included: `aov = revenue / nullif(orders, 0)` is empty (a ratio
   of two zeros), `revenue - refunded_amount` 0, `arppu` (guarded by `buyers >= 20`) empty. MetricFlow fills the inputs
   but leaves a derived metric NULL unless it is joined to a spine again; here the formula is computed, as the engine
   computes it in the rows `fill` adds.
3. **Empty where the value is not the key's own**: a calculation over the answer's rows (`rank`, `running`), named in
   the note `SPINE`. Found by the differential test (16 Dec 2026): a customer with orders and no views read 0 views
   where the reference has it left out. An instance whose fact has no link to the key is empty in every row already
   (`NO_LINK`). Before, an instance not broken down by the key (`@total(customer_id)`, `@by(...)` without it)
   and, over the entity's key, an instance trimmed of outlier entities were empty there too: the first is the same total
   in every row, which the statement now has for an added row as for any; the second ranked the entities among the
   answer's rows, each customer alone in its row, which left everybody out of `no_top1`, and now ranks every entity of
   the day (item 4).
4. **The entity's key: the entity's own value in every row** (review of 20 Dec 2026: before, only in the rows a
   spine added, so that a value hung on whether another measure made the row, and the table by dates had none of it),
   as a dimension from a measure: empty while its anchor is after as_of (a customer counted from its first order is no
   customer the day before it; counted from the sign-up, with `"anchor": "signup"`, it is one, with 0 orders), while it
   is younger than the measure's longest life window (by the facts' last days of data), where a condition on its own
   dimensions leaves it out (the request's filter on the country, a modifier `de`: empty, not 0; a condition on the
   rows, the order's channel, leaves rows out, not the entity: 0), and where a trim of entities leaves it out, ranked
   among every entity of the day (`Query.entity_rows`: the entity's key is added to the ranking's `total`, as a step of
   life is, SEMANTICS section 6; a cap caps among them too). DAX evaluates each measure in the filter of its row alone:
   the row's value cannot depend on the measures beside it.
5. **By default, through `fill`** (true unless the request says false, the switch of the rows the engine adds); `"fill":
   false` gives Feast's and MetricFlow's default, empty wherever the answer has no row. MetricFlow opts in per metric;
   the engine's `fill` opts out per request, and the zeros are the same zeros `fill` writes. The default
   (0 unless `"fill": false`) follows the engine's `fill` and the rule, not MetricFlow's opt-in.
6. **`having` and `min_group` refused with a spine.** Each leaves a key's row out of the answer (a value outside the
   allowed ones, a small group merged), and the key would then read its value over no rows: a customer with 3 000 of
   revenue left out by `having: {revenue: [0, 100]}` would read 0. Feast and MetricFlow have neither over a spine.

7. **The spine's keys are rows of the day's answer** (it replaced values written beside the
   answer). The values over no rows were computed outside the day's statement, a column per measure, for every key the
   statement had no row of. A measure that gives values without making rows (`@ignore` of a filter; until 23 Dec 2026 a window over dates too)
   then read 0 for a key the other measures had no row of, though it had rows of its own: by channel as of
   1 March, `tips@to_date(year)` next to `orders@paid` showed 0 for organic, whose tips of the year to date were
   399.67 (found by the differential test of spines). DAX evaluates each measure for each row of the axis; the
   other option, such a measure empty there and named
   in `SPINE`, gave no wrong number but no value either. Now the statement takes the keys as it takes the periods of
   `fill`, and a row it adds has each measure as any row `fill` adds: a `period` after as_of leaves it empty, not 0.

The day's statement gets the keys (`Query.spine_keys`: a SELECT of the date's keys from their table) and adds the ones
its measures have no row of, as it adds the periods `fill` names, with a column that marks them (`__sp`); an entity a
base measure's own conditions or a trim leave out is made empty in every row in a CTE (`sl`, by `entity_kept` and the
trim's outliers, as a dimension from a measure reads it). Outside it, a measure named in `SPINE` is made empty in an
added row, and every measure of an entity that is not one yet in every row: the conditions on the entity table's row
(its anchor, a watermark read in place), each once per key row (a flag column `__f0`, ... of the keys' subquery,
however many measures read it). A feature table by dates and the entity's key does the same in each date's part.

## A spine of another key

A spine of (product, date) pairs: each product as of the day before its date, its carts and views up to then. "As of
its own date" means for any key what it means for the entity: the request answered as of the day before, every fact
read up to it (decision 1 of the spine), broken down by the key; the key's values are those its dimension's table holds
(the entity table for the entity; the events for `product`, the table products for `product_name`), read as they are
now, as every table without a date is. Feast's entity dataframe takes any join key of a feature view (a driver, a
merchant, a product) in the same way.

The key is the one dimension `by` names. What it can be, and why the rest is refused:

- a plain dimension of a table (`product`, `product_name`, `country`): its values are held by that table;
- not a calendar key (`month`, `cohort_month`): a spine's date is each row's own;
- not a step of life, a stage or an axis key: counted from each entity's anchor or date, not a value a table holds;
- not a dimension from a measure or of a state: its value changes with the day it is read as of;
- not a dimension of facts (no table of its own), nor one of dates (a spine's key is a whole number or a text);
- one key only: a spine row names one thing.

Every measure the engine can break down by the key can be read per it; one whose fact does not reach the key's table is
empty in every row (`NO_LINK`: orders per product in the shop). A key's value over no rows is as above without the
entity's rule: a product without carts up to the day has 0 carts, as a value of a dimension `per` has its measure over
none (SEMANTICS section 1).

## One scan for every date

The answers stacked read each fact once per date. Where as_of only says from which day on a row is known, the answers of
all the dates come from one scan (`features_scan.py`); the rows, the columns and the notes are those of the stacked form.

How others do it: Tecton cuts the time into tiles, aggregates each once and adds up the tiles a spine's time covers;
MetricFlow joins a cumulative metric's rows to the time spine (a range join, a row once per date it counts for); Feast
joins each spine row to precomputed feature rows. The running sum over tiles whose edges are the caller's own dates is
Tecton's idea without a store.

1. **A row has the number of the first date it is known on** (`__i`): the first date on or after the latest of its own
   date, the main date of its fact when the measure follows another one (a refund dated before its order is known with
   the order), and the day its cohort has lived the measure's life window. The conditions of the last date cut the fact,
   as in any answer, so no row after the last date is read; `__i` keeps a row out of every date before its own.
2. **Aggregated by the key and `__i`, then added up along the dates of each key**: a running sum, a running minimum or
   maximum; an average is a sum and a count. A distinct value is counted on the first date it is seen on. Each date
   takes the last such row at or before it, so a key has a row from the first date it has rows on, as stacked.
3. **A key only a window has rows for is a row of that date** (`window-rows.md`): where a window reads rows that no scan of the
   table reads, the keys of its dates are added to those of the running sums (`__at`), and windows alone have only their own.
   **A window over dates loses rows too.** Its rows are summed up by day and each day joined to the dates whose window
   holds it. Not a difference of two running sums: the remainder of floats left in an
   empty window would be a denominator that is not 0.
4. **A spine** is the keys joined to the row that holds on their date: a key without one has its values over no rows.
5. **All of the request, or none of it.** One measure that is not of these kinds and the request is stacked as before:
   trims, shares, states, funnels, nested measures, quantiles, sketches, shifts, `@total` and the like, a dimension from
   a measure, a bridge, a key or a filter the fact has no link to, a condition that reads `{as_of}`, a `period` or
   `cohort`, calendar keys, snapshots, a rollup that is read, facts of intervals. A request split in two, the plain
   measures by one scan and the others stacked, then joined on the date and the key, was measured by its halves and
   not built: five sums and counts and a state (`mrr`) as of 13 dates take 1.7 s stacked, the sums alone 0.3 s by one
   scan and the state alone 0.3 s stacked, so there is about a factor of two to gain. But a row that only one half
   makes needs the other half's values over no rows, so each half would have to be given the keys of the other:
   another set of rules, not a simple join.
6. **`one_scan=False`** in `compile_features` gives the stacked form, for the tests and the bench; `Features.one_scan`
   says which one a statement is. A request of one date is not changed.

The rules stay the builder's: the CTE of the fact's rows, the conditions, the joins and the values are the ones it writes
for the last date. An example counted by hand and drawn requests, one form against the other, are in
`tests/test_features_one_scan.py`.

The bench (`bench/features.py`: 1 000 000 orders of 100 000 customers over a year, DuckDB, 4 threads, 2 GB; six measures:
revenue, orders, refunds, aov, revenue@D7, revenue@last(28, day); the time to write the table, and the peak of memory above
the data):

| rows | dates | one scan | stacked |
|---|---|---|---|
| each customer as of each date | 1 | (stacked) | 0.28 s, 28 MB |
| | 4 | 0.25 s, 96 MB | 0.57 s, 252 MB |
| | 13 | 0.62 s, 223 MB | 2.08 s, 1031 MB |
| | 52 | 1.64 s, 847 MB | out of memory at 2 GB |
| a spine: each customer once, on one of the dates | 4 | 0.30 s, 87 MB | 0.79 s, 236 MB |
| | 13 | 0.43 s, 96 MB | 2.36 s, 875 MB |
| | 52 | 1.39 s, 128 MB | 12.59 s, 1286 MB |

(The stacked spine ran beside other work of the machine: its times are not clean, its memory is.) Compiling still visits
every date, for the notes: 1.1 s for 52 dates in both forms.

## Open

- A request with one measure of another kind (a state, a trim) is stacked whole (item 5: about a factor of two to gain).

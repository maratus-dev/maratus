# Design: sampling by entity

The key is `sample` in a request (docs/reference.md); the rules in SEMANTICS.md, section 12. `bench/sampling.py` measures it on REES46.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Mixpanel (query-time sampling) | a query reads 10 % of the users, chosen by a hash of the user id, with every event of each; totals and unique counts are "upsampled" by the inverse of the fraction, averages, minimums and maximums are not; the chart says it is sampled | the unit (the user, with all of its rows), the hash, what is scaled and what is not, the mark on the answer |
| Amplitude (query sampling) | the same: user-level sampling, "totals and uniques" scaled back, not averages, minimums or maximums, property counts not sampled; its help page lists the percent error at a 95 % confidence for a few sample sizes | the same split of the measures; the 95 % interval, here per cell and computed, not a table |
| ClickHouse `SAMPLE BY intHash32(UserID)` | a table sorted by a hash of the user reads a fraction of it (`SAMPLE 0.1`) by its index; `_sample_factor` scales sums and counts by hand | the hash of the key, the fraction as a number; now the table's own `SAMPLE BY` ("Stored", below) |
| BlinkDB (Agarwal et al., EuroSys 2013), VerdictDB (Park et al., SIGMOD 2018) | samples kept in tables beside the data and chosen by the query; stratified ones, where rare or large groups are kept and each row carries one over its probability; a query names an error or a time | the sample in tables, the stratum read whole, the weights; the error target |
| PostHog | sampling of events in some insights (no intervals) | nothing beyond the above |
| Snowflake, PostgreSQL, DuckDB `TABLESAMPLE` / `USING SAMPLE` | a sample of rows or blocks, different on every run unless seeded, not by entity | not taken: rows of one customer split between in and out break cohorts, funnels and distinct counts, and the sample differs between databases |
| DAX, MetricFlow, Cube, Looker, Malloy, Rill | no sampling of queries | |

The engine samples like Mixpanel and Amplitude: an entity is in or out with all of its rows, so a cohort, a funnel, a
retention or a distinct count of the entities read from the sample is the same measure on fewer entities.

## The hash

An entity is in the sample when `substr(md5(CAST(key AS VARCHAR)), 1, 8) < 't'`, `t` being `round(f * 16^8)` written as
8 hex digits: the first 32 bits of the md5 of the key's text, compared as text (8 lower-case hex digits sort as their
numbers). md5 is built into DuckDB, PostgreSQL and ClickHouse (sqlglot writes `SUBSTRING(MD5(CAST(x AS TEXT)) FROM 1
FOR 8)` and `SUBSTRING(LOWER(HEX(MD5(...))), 1, 8)`), and Python's `hashlib` computes it in the reference evaluator: the
four databases and the reference draw the same entities (the differential test compares them on sampled requests).
Now also Trino (sqlglot writes `LOWER(TO_HEX(MD5(TO_UTF8(...))))`), SQL Server
(`LOWER(CONVERT(VARCHAR(32), HASHBYTES('MD5', ...), 2))`, the key's text as NVARCHAR then a VARCHAR in a `_UTF8`
collation, so that its bytes are UTF-8 as DuckDB's) and Oracle (`LOWER(RAWTOHEX(STANDARD_HASH(..., 'MD5')))`, the bytes
in the database's AL32UTF8): the same 8 hex digits for the same text, checked on integers and on accented text, and a
whole number's text is the same on the seven (`42`). Oracle reads '' as NULL: no key there is '', and such a row has no
entity.
ClickHouse's `intHash32`, DuckDB's `hash` and PostgreSQL's `hashtext` differ from each other. A larger fraction holds
every entity of a smaller one (the same threshold rising), as Mixpanel's and ClickHouse's samples do.

The cut is a semi-join of each fact of the entity to the keys of the entity table that pass:
`fact.customer_id IN (SELECT key FROM customers WHERE hash < 't')`. On REES46 (16 M users, 412 M events) hashing the
users takes 1.2 s, hashing every event row 7.1 s: the hash runs on the entity table, once per statement. So a row with
no entity, or with an entity the entity table does not hold, is out of the sample (it has no key to draw), as an event
without a user in Mixpanel; a fact without an entity (ad spend) is read whole and exact.

## What is scaled

| kind | measures | in a sampled answer |
|---|---|---|
| scaled, with an interval | a `sum` or `count` of a fact of the entity, a `count_distinct` of the entity itself (buyers) or of values the model marks `one_entity_per_value: true` (orders, sessions: each of one entity) | divided by the fraction; a 95 % interval in two columns |
| scaled, no interval | the same under a window over dates, a state, a funnel's step per entity, a nested measure whose values per entity add up (`sum`, `count` per entity), a nested measure of a scaled base measure per a dimension (`sum`, `avg`, `min`, `max`, `median` of the daily revenue) | divided by the fraction; no interval (each would need its own per-entity totals in another shape) |
| an estimate as it is | `avg`, `median`, `quantile`, `min`, `max`, `stddev`, a formula over several instances (a ratio, arpu), a nested average per entity, a nested measure over a formula per a dimension (the formula's value per group is computed from the scaled measures first: a sum is scaled, a ratio is not) | read from the sample, not scaled (Mixpanel, Amplitude): a ratio of two scaled sums is the ratio of the unscaled ones |
| whole | a measure of a fact without an entity | read in full, exact; its interval columns hold its value twice |
| none | a `count_distinct` of other values than the entity (campaigns used), a funnel's step counted per another key, a nested count of the values of a dimension | empty with the note `NOT_ESTIMATED`, its rows kept (those it has on the sample): a sample of customers sees most campaigns, so `count / f` overstates them and the count as it is understates them; no tool scales them right (Amplitude leaves property counts unsampled) |

A dimension from a measure (`orders_d7`) is computed on the entity's own rows, which a sampled entity has all of: the
groups are exact for the entities in the sample, and the measures in each group are scaled.

## The interval

Sampling entities by a hash of their key is Bernoulli sampling of the entities (each in with probability f,
independently): a cluster sample, the entity being the cluster and its rows the elements. For a cell, let `y_i` be
entity i's own total there (its revenue in the month, its number of orders, 1 for a buyer). The Horvitz-Thompson
estimator of the cell's total and the unbiased estimator of its variance under Bernoulli sampling are (Särndal,
Swensson and Wretman, *Model Assisted Survey Sampling*, 1992, section 3.2, Bernoulli sampling; Cochran, *Sampling
Techniques*, 1977, chapter 9 for the cluster form):

    Y^ = sum over sampled i of y_i / f
    V^(Y^) = (1 - f) / f^2 * sum over sampled i of y_i^2

and the interval `Y^ ± 1.96 * sqrt(V^)`. The variance is of entities' totals, not rows: a customer with ten orders
counts as one draw. In the statement each measure with an interval has a second instance, its square: the part
aggregates its rows per (keys of the row, entity) first, then sums the values and their squares per keys, so the
estimate, its variance and the interval come from the same scan. At `sample: 1` the variance is 0 and the interval has
no width (the answer is exact).

The normal interval assumes many entities in a cell. In the shop's test data a week holds about 20 sampled customers:
in a simulation of 200 samples of half of them the 95 % interval held the true value in 77 % of the weeks (60 % at a
tenth). Cells of a few dozen entities are flagged (`is_few_sampled`, below).

## Measured

`bench/sampling.py` on REES46 (DuckDB 2.0.1, 4 threads, best of 5, a tenth of the users; wall s / CPU s of the process),
with the rows out of the plan's operators from DuckDB's profile (the same on a busy machine):

| request | whole | sampled | rows through the operators | cells: median error, largest, interval holds |
|---|---|---|---|---|
| views, carts, visitors by month (412M events) | 35.9 / 89.9 | 13.3 / 37.2 | 6 234M -> 785M | 0.15 %, 0.93 %, 21 of 21 |
| revenue, items, buyers by month (6.8M purchases) | 0.34 / 0.8 | 1.54 / 4.4 | 64M -> 17M | 0.27 %, 1.02 %, 21 of 21 |
| visitors by day, one month | 2.00 / 5.6 | 4.13 / 7.2 | 633M -> 101M | 0.42 %, 1.10 %, 30 of 30 |
| revenue, buyers by category, one month | 0.22 / 0.2 | 0.41 / 0.7 | 13.5M -> 4.5M | 1.79 %, 45.6 % (a category of a few buyers), 25 of 28 |
| new users, buyers@D30, conversion@D30 by cohort month | 1.97 / 5.7 | 3.76 / 12.5 | 209M -> 69M | 0.20 %, 1.84 %, 13 of 14 |

The rows fall 3-8 times, but the md5 of the 16M users (about 1.2 s of wall time, 4 s of CPU) is paid by every sampled
statement: query-time sampling pays on the large scans only. Hashing the fact's rows instead (0.5 s on the purchases,
much more on the events) or the fact's distinct entities (35 s on the events) is worse in general; a hash stored in the
entity table, or a stored sample, removes that cost ("Stored", below).

## Decisions

1. `sample` is a fraction in (0, 1]; 1 reads every entity of the entity table and gives their exact answer with
   intervals of no width. Rows without an entity stay out at 1 as at any fraction (before, 1 read every
   row): the answer moves continuously as the fraction reaches 1, and `sample: 1` is the shape of a sample, not the
   plain request.
2. The interval columns follow the requested measures, `<measure>__low` and `<measure>__high` for each, in the order of
   `measures`; role `interval` in the answer's JSON. A measure without an interval has them empty (whole: its value).
3. A sampled request reads no rollup (a rollup holds every entity) and no result cache.
4. The note `SAMPLED` says what the sample is and lists the measures by kind; `NOT_ESTIMATED` names the empty ones.
5. Inner statements (a nested measure's values, a dimension from a measure, an anchor's lookup) read the same sample
   and are not scaled: only the answer's own values are. One exception (9 Dec 2026): a nested measure over a formula
   per a dimension other than the entity has its inner answer scaled as an answer, then aggregates the groups' values
   as they are. The engine cannot tell whether a formula grows with the entities (`revenue - refunds`) or not
   (`revenue / buyers`); scaling its measures first makes each group's value the estimate either way. Before, such a
   measure was empty (`NOT_ESTIMATED`). A nested measure of a base measure per a dimension gives the same numbers
   either way (an aggregate of values divided by f is the aggregate divided by f), and keeps its unscaled inner
   statement.
7. A guard and the model's minimum group read their measures on the sample as they are, not scaled (9 Dec 2026). They
   ask whether enough entities stand behind a value, and the ones behind an estimate are the sample's: 11 sampled
   buyers estimate 22, and `buyers >= 20` hides the value. Read on the estimate, a guard at a tenth would pass a cell of
   2 buyers. Amplitude flags a sampled chart whose sample is small, and its significance checks count the users
   observed; Mixpanel and PostHog have no minimum-count rule on a sampled query.
8. A measure the sample cannot estimate still makes its rows (9 Dec 2026): the rows it has on the sample, with its
   value empty, so the rows of an answer do not depend on whether a measure can be estimated. Before, it made none,
   and a request of only such a measure came back with no rows.
6. With the calculations over rows (9 Dec 2026): a calculation over the
   answer's rows (`running`, `forecast`, `zscore`, `survival`, `projected`) reads the measures as the sample gives
   them, as any formula does. A forecast of a scaled series is a forecast of the estimate, and a share kept or a
   growth from step to step is a ratio the scale cancels out of; their interval columns are empty, the note lists them
   apart, and `forecast_low` / `forecast_high` are the line's bounds, without the sample's error. The interval
   columns come after the measures, before `is_forecast`, `is_other` and `is_estimate`; in a cell of `is_estimate`
   (and after as_of) the measures are empty and so are their intervals. A feature table refuses `sample`: its rows are
   each entity's own values, which `1 / f` would scale (a model trained on a part of the entities filters them).

## Intervals, distinct counts of an entity's values, cells with few sampled entities

1. **What `intervals: true` covers under `sample`.** Checked shape by shape on the shop: a window over dates, a state
   read on a day, on days or averaged, a funnel's step per entity, a ratio and an average have an interval from the
   entities' own totals with the sample's error in it (honest noise, docs/design/noise.md). A nested measure per
   entity (`avg_aov`, `campaigns_per_customer`) had none under `sample` only ("its entities' values are the sample's"):
   a sampled entity has every row, so its value is exact and is its draw as without a sample; it now has one (in a
   ratio of totals the fraction cancels: the sampled entities' values, their mean and spread). The SAMPLED note said
   "no interval" for measures that `intervals` gave one to; with `intervals` it now says only how each measure is
   estimated, the note NOISE which have an interval, and without `intervals` it says `intervals: true` gives one.
   Coverage on simulated runs (test_noise_shapes.py, 400 runs of about 200 customers, half sampled): a window 92 %, an
   average per customer 93 %, a window's share 94 % (92-93 % without the sample: a hundred customers and skewed
   amounts). Left, with the reason in the note: a measure of another anchor (its inner statement holds its entities'
   totals, the answer does not), a nested median or a nested measure per a dimension (a group is not one entity's); all
   have one since 22 Dec 2026 (below).
2. **A distinct count of an entity's own values**: `one_entity_per_value: true` on a `count_distinct` says each value belongs
   to one entity (an order id, a session id), so the count adds up over the entities: a sample scales it by `1 / f` and
   gives it the interval of a count (each entity's distinct values in the cell are its total); `intervals` reads it the
   same way without a sample. The engine cannot tell an order id from a campaign id (a campaign is shared, a sample of
   customers sees most campaigns), so the model says it; without the key such a count stays `NOT_ESTIMATED`. GA4's
   sampled reports scale sessions, which belong to a user, as they scale users; Amplitude leaves property counts
   unsampled.
3. **Cells with few sampled entities.** `bench/sample_cells.py` copies the shop's 400 customers 200 times under other
   keys (so that the md5 draws 200 samples) and compares each sampled cell's 95 % interval with the whole answer, by
   the number of sampled customers in the cell:

   | cell (by week, `sample: 0.5`) | 1-4 | 5-9 | 10-19 | 20-29 | 30-49 | 50-99 |
   |---|---|---|---|---|---|---|
   | orders (a count) | 88 % | 97 % | 91 % | 94 % | 93 % | 95 % |
   | revenue (a sum, one customer in 53 spends 40 times more) | 81 % | 58 % | 72 % | 81 % | 85 % | 74 % |

   By day the counts hold 82-97 %, the revenue 80-83 %; at `sample: 0.2`, 80-99 % and 49-87 %. The number of
   sampled entities alone does not decide it: a count holds about 95 % from some 20 entities, a sum of skewed totals
   does not at 99 (whether a whale is in the sample decides the cell). The textbook rule is Cochran's (Sampling
   Techniques, 2.15): the normal interval of a total holds when n > 25 G1^2, G1 the skewness of the entities' totals.
   Prior art: Amplitude marks a chart point from a low sample, GA4 marks a sampled report and withholds rows below its
   thresholds, experimentation tools (Statsig, Eppo, Optimizely) refuse a verdict below a minimum sample; DAX and
   Looker have no sampling. Decided then: a flag per row (`is_few_sampled`, after the interval columns), true where
   a measure's cell holds fewer than 30 sampled entities or fewer than 25 G1^2 of them, G1 read from the same
   per-entity totals the interval reads.

   **Built.** The column `is_few_sampled` (role `few_sampled` in the answer's JSON) follows the interval
   columns of a sampled answer, before `is_forecast`, `is_other`, `is_estimate` and the total flags:

   - It judges the measures with the sample's own interval (one scaled instance read from its fact's rows, the ones
     with `__low` and `__high`). For each, in the row's cell: n, the sampled entities whose total there is other than 0
     (an entity without rows in the cell adds nothing to the estimate); and g1, the skewness of those totals pooled
     over the answer's rows: g1 = (M3 / N) / (M2 / N)^(3/2), N the sum of the cells' n, M2 and M3 the sums over the
     rows of each cell's centred second and third moments times its n (each cell about its own mean). Too few: n < 30,
     or n < 25 g1^2. Totals all equal have no skewness: a spread below 1e-9 of their mean square is float noise.
   - Why pooled, not per cell: Cochran's G1 is the population's, and a cell of 50 entities that drew no whale has a
     small g1 of its own, exactly when its interval is too narrow (the whale's absence is what makes the estimate
     low). Measured first with the cell's own g1 (`bench/sample_cells.py`, 200 samples of the shop at half, by week):
     the revenue cells it left false held the truth in 44 % of samples (816 cells), worse than the cells it flagged
     (84 %). The skewness of the whole answer sees the whales of the other weeks: pooled, the revenue cells left false
     fall to a handful, while orders (a count, not skewed) keep their false cells at 94-95 %. Pooling over the rows of
     the answer, not the whole population, keeps it one statement: a window sum over the final rows.
   - True where any judged measure has too few, false where each has enough; false at a fraction that reads every
     entity (the answer is exact there); empty where no measure of the answer has the sample's own interval (a ratio,
     an average, a window, a state, a nested measure: their error is not judged); with `intervals`, the measures with
     an interval by the delta method are judged instead (below, "The flag under `intervals`"). A measure that is empty for want of a link is not judged. A row with no sampled entity
     behind a judged measure (a period `fill` adds, a row after as_of) is flagged.
   - In the statement: four more instances per judged measure (`Inst.moment`, 0 to 3), read in the same part as its
     square: per cell, the number of entities with a total other than 0 and the sums of the totals' first three
     powers (A, B, C), as doubles. The final SELECT computes each cell's n m2 = B - A^2 / n and n m3 = C - 3 A B / n +
     2 A^3 / n^2, sums them over the answer's rows with `sum(...) OVER ()` (with N and the sum of B), and tests n >= 30
     and n M2^3 >= 25 N M3^2. With `having`, the rows are filtered after the windows (the statement wrapped, as for
     calculations over rows), so the pooled skewness is that of every row. The moments go through the assembly of
     parts as any instance does (stacked parts, `fill`, the lookups, the calculations); a total row is a statement of
     its own and pools its own single row. Raw power sums lose precision when the totals' spread is tiny against their mean (10^-8 of it); the
     cells of real data are far from that, and the error there would read as skewness, the flag erring towards true.
   - The SAMPLED note says the rule and which measures it judges, or why the column is empty.

   Checked against Python by hand (test_sampling.py: the weeks of the shop at half, with and without the skewed
   revenue), against SQL by hand (the months with the totals row), and by the reference evaluator in the differential
   test. `bench/sample_cells.py` splits the cells it measures by the flag (200 samples of the shop, by week and by
   day; the cells with at least one sampled buyer):

   | cells, by week | revenue: false | revenue: true | orders: false | orders: true |
   |---|---|---|---|---|
   | sample 0.5 | 26 cells, 15 % | 3772 cells, 76 % | 2655 cells, 94 % | 1143 cells, 93 % |
   | sample 0.2 | 54 cells, 35 % | 3689 cells, 62 % | 347 cells, 95 % | 3396 cells, 92 % |
   | cell's own g1 (0.5, first try) | 781 cells, 44 % | 3017 cells, 84 % | 781 cells, 94 % | 3017 cells, 93 % |

   By day every cell is flagged (fewer than 30 sampled buyers in a day of the shop). The count (orders) holds about
   95 % where the flag is false. The skewed sum (revenue) is flagged in all but 0.7 % (at 0.5) and 1.4 % (at 0.2) of
   its cells, and those few hold far less: the replicates whose sample drew none of the whales at all, so that the
   whole answer looks unskewed. No rule computed from the sample can see a whale the sample does not hold; the flag
   says "too few for the interval to hold" where the sample can tell, not "the interval holds" where it is false.

## The flag under `intervals`, and the shapes left

1. **What is judged.** With `intervals` the interval of every measure is the delta method's (docs/design/noise.md),
   the sample's error in it: a ratio, an average, a window, a state, a funnel's step and a nested measure have one as a
   total has. Each is the normal interval of a sum over the cell's units of a linearised value, z_u = sum_c g_c y_uc
   (y_uc the unit's components: its totals of the measure's instances, an average's sum and count; g_c the measure's
   gradient at the cell's values). Cochran's rule is about that sum, so it judges z: n the units with any component
   other than 0, g1 the skewness of their z pooled over the answer's rows, as before. The power sums of z come from the
   components' moments: sum z = sum_c g_c S_c, sum z^2 = sum_cd g_c g_d P_cd (the interval's own), sum z^3 = sum_cde
   g_c g_d g_e T_cde, the third moments T read in the same CTE `nz` as the second (one more sum per triple of
   components: four for a ratio). A plain total's z is the entity's total: its flag is the one the sample's own
   interval has (the test compares them).
2. **One scale for the pooled moments.** A ratio's gradient (1 / Y, -X / Y^2) changes from cell to cell with Y, so the
   cells' z would be pooled on different scales, the cells with a small Y weighing most. Each cell's gradient is made
   of length 1 first (z / |g|: a ratio's z is then (x - R y) / sqrt(1 + R^2)), which leaves a total's, a sum's and a
   difference's z as they were. Options considered: the cell's own g1 (rejected above: a cell without the whale looks
   even); z without a scale (the small cells' z dominate the pooled skewness); a scale per formula (none is general).
3. **Not judged**: a measure whose parts keep different keys (`@total`: its moments cross two key sets, whose third
   moments are not read); the bootstrap's intervals (their order statistics assume no normal shape; the column is
   empty, the note says so); a shrunk rate (it has no interval under `sample`). False at a fraction that reads every
   entity; empty where no measure is judged.
4. **Measured.** A simulation (tests/test_noise_few.py: 200 runs of 50 to 1500 customers, 1 + Poisson(1) orders over
   four weeks, amounts lognormal(0, 0.6), half sampled; aov by run and week): the 538 cells the flag leaves false hold
   the expected amount 95.2 % of the time, the 262 it flags 90.8 %. With amounts lognormal(0, 1.2) every cell of the
   same runs is flagged (they hold 85.8 %); with lognormal(0, 0.3), 94.1 % against 86.3 %.
5. **The flag for the measures without an interval of the sample's own** (a ratio, an average, a window): judged with
   `intervals`, which gives them their interval; without `intervals` they have none, and a flag about an interval
   that is not there would say nothing.
6. **The sampled shapes left by the section above**: a nested measure per a dimension that is a sum or an average of
   the groups' totals has its interval under `sample` too (each sampled entity's share of the groups' values, scaled by
   1 / f, tested by hand in SQL), a nested median of the entities' values by the bootstrap (each sampled entity's value
   weighted, not scaled, tested by hand in Python). Since 22 Dec 2026 (noise.md, step 19) a
   formula per group has one too (a minimum, a maximum and a median of the groups have none), and a measure of another anchor, by both methods: the inner statement gives its sampled units' own pulls or replicates.
   Tested against the shop that holds only the sampled customers: the same intervals, a total's divided by f. A count of
   the groups has no value under `sample`.

## Entities kept whole

`"sample": {"fraction": 0.1, "whole": {"measure": "revenue", "above_quantile": 0.99}}`. One customer in a hundred holds a large part of a
skewed sum; whether the hash draws him decides the estimate, and no interval computed from a sample that missed him
can know it. So the large ones are read, all of them, and only the rest are sampled: a stratified design with two
strata, the first a census (Cochran, chapter 5; Särndal et al., 3.7; BlinkDB's stratified samples; in accounting,
"certainty items").

**Who is whole.** W is the set of entities whose value of `measure` is above its quantile `above_quantile` over the
entities with a value, or above a number (`above_value`). The measure is computed per entity over the request's
`period`, on every row (this is the cost: one more reading of its fact, without the breakdown), ignoring the request's
filters, cohort and breakdown. Any W chosen without looking at the hash leaves the estimate unbiased; one chosen over
the filtered rows would be no better for the estimate's truth and would change with every filter of a dashboard. Values
equal to the threshold are not above it.

**The estimate.** With s the sampled entities outside W, each in with probability f independently, for a cell's total

    Y^ = sum over W of y_i + (1 / f) sum over s of y_i
    E Y^ = sum over W of y_i + (1 / f) sum over i not in W of f y_i = Y
    V(Y^) = (1 - f) / f  sum over i not in W of y_i^2,   estimated without bias by   (1 - f) / f^2  sum over s of y_i^2

W has no variance, being read whole. The gain is the share of the squares: the top hundredth of the customers of a
heavy-tailed shop hold most of sum y_i^2. In the statement each instance becomes two, the same rows' condition with
`entity IN W` or `NOT IN W`, the second multiplied by 1 / f, and the measure is their sum; the interval and the flag
`is_few_sampled` read the second only, whose totals are the ones the normal interval needs to be many and even.

**The other measures.** An average is not one number to be read off the rows any more, since they weigh 1 and 1 / f: it
becomes the ratio of the weighed sum of its values to the weighed count of them (the combined ratio estimator); so does
an average over the entities' values. A minimum or a maximum is that of the rows read. A quantile, a standard
deviation, a nested measure per a dimension other than a sum over a base measure read its rows weighed in no database's
own function: empty with `NOT_ESTIMATED`. A trim or a cap under such a sample is refused: its threshold is a quantile of
entities that weigh differently, and the whales it is for are read whole here anyway. With `intervals` each entity is a
draw with its own weight w (1 or 1 / f), and the delta method's variance is the sum of (w z)^2, z the linearised value
(as `intervals` without `whole` counts every entity as a draw from a population: the large ones too, so this interval
is about another period like this one; the sample's own is about this period's whole answer). The bootstrap is refused.

**Coverage.** `bench/sample_cells.py --whole 0.9` on the same 200 samples of the shop as the table above (one customer
in 53 spends 40 times more), revenue's cells:

| cells | flagged, plain | flagged, whole above 0.9 | mean width, plain | whole |
|---|---|---|---|---|
| by week, sample 0.5 | 76 % of 3772 | 91 % of 1209 (the 2589 not flagged: 95 %) | 53 864 | 11 687 |
| by week, sample 0.2 | 62 % of 3689 | 92 % of 3592 (not flagged: 88 % of 162) | 90 485 | 23 320 |
| by day, sample 0.5 | 82 % of 24 958 | 90 % of 24 959 | 11 976 | 3 785 |
| by day, sample 0.2 | 74 % of 23 262 | 86 % of 22 967 | 20 126 | 7 274 |

The sum behaves as the count of orders does in the same cells (88-93 %): what is left is the number of customers in
them. The estimates' sum over the whole answer is 1.002-1.005 (0.995 and 1.015 without), no bias. The interval is
three to four times narrower and holds more often. What it costs: with a tenth kept whole, 0.1 + 0.9 f of the entities
are read, and more of the rows (large customers have more of them), and one more scan for their sizes.

## Stored

Three ways not to pay the hash at each request. None changes an estimate except the third, which says so.

1. **A sample in tables.** `samples: {tenth: {fraction: 0.1}}` in the model: `rollup-sql MODEL tenth_events` writes the
   SELECT of the rows of the fact `events` whose entity is in the sample, with `__as_of`; dbt or a script builds the
   table; a request with `"sample": 0.1` or less, or `"sample": "tenth"`, reads it instead of the fact. The rows are
   those the cut would leave, so every measure, cohort and filter reads them as they are. A fraction below the table's
   is cut further by the same hash (a smaller sample is a part of a larger one); of several stored samples the smallest that
   holds the fraction is read. A table built as of an earlier day than the request's, or not built, is not read: the fact is, with
   the same numbers, and `Compiled.rollups` says why. Unlike a rollup, no part of a stale one is read: the rows after
   its day would need the hash again. With `whole`, the sizes are over every day up to the build, the keys of W go to a
   table of their own (`tenth_whole`) and both must be of one day. Facts whose rows are read beside rows of other
   entities (`previous_per`, `until_next` of another key) cannot be stored: refused at load.
2. **The hash in a column.** `entity: {hash: user_hash}` names a column of the entity's table that holds the first eight
   hex digits of the md5 of the key, computed when the table is loaded: the same sample with no md5 at the request.
   `check` compares the column with the md5 (a wrong one samples other entities, or none).
3. **ClickHouse's `SAMPLE BY`.** A fact with `sample_by: intHash32(user_id)`, the key its table is stored by, is read
   with `SAMPLE t / 4294967296` on ClickHouse: only the granules of the sample. Every fact and the entity table are then
   cut by that hash, so that an entity is in or out of all of them; two facts with different hashes are refused at load.
   It is another sample of the entities than md5's, so the numbers differ from those of the other databases by the
   sampling error: the note `SAMPLED` says it. The other databases ignore the key.

**Measured** (`bench/sampling.py` with a store, REES46, DuckDB 2.0.1, 4 threads, memory_limit 6 GB, best of 2, wall / CPU s;
rough, beside other runs, the clean ones come later). `sampled` hashes the keys at the request, `hash` reads
the column, `stored` the tables; all three give the same numbers.

| request | fraction | whole | sampled | hash | stored |
|---|---|---|---|---|---|
| views, carts, visitors by month (412M events) | 0.1 | 34.4 / 91.2 | 14.8 / 35.5 | 13.3 / 31.5 | 5.2 / 13.5 |
| | 0.01 | 48.1 / 92.4 | 7.2 / 14.3 | 4.9 / 8.6 | 0.85 / 1.6 |
| visitors by day, a month | 0.1 | 1.8 / 6.3 | 1.8 / 6.8 | 1.3 / 4.5 | 0.39 / 1.1 |
| | 0.01 | 2.6 / 6.2 | 2.4 / 6.1 | 0.79 / 1.8 | 0.08 / 0.2 |
| revenue, items, buyers by month (6.8M purchases) | 0.1 | 0.38 / 0.9 | 1.7 / 4.6 | 0.72 / 1.3 | 0.25 / 0.2 |
| | 0.01 | 0.40 / 0.9 | 2.2 / 4.7 | 0.50 / 0.8 | 0.05 / 0.0 |
| cohorts: users, buyers in 30 days, conversion | 0.1 | 1.5 / 4.4 | 5.3 / 13.4 | 1.3 / 3.7 | 0.54 / 1.5 |
| | 0.01 | 1.6 / 4.3 | 5.3 / 14.0 | 2.1 / 5.6 | 0.23 / 0.5 |

At a hundredth the views by month are at most 2.1 % off (median 1.0 %) and 19 of 21 intervals hold the whole value; the
revenue by category of one month is 7.3 % off in the middle cell, 22 of 28 hold. Building: the tenth of the events (41.2M rows) 83 s,
the hundredth (4.1M) 30 s, the purchases and the users 3-6 s each, the users with their hash 3 s.

## An error target

`"sample": {"error": 0.01}`: the reader says how wrong the answer may be, the statement finds how many entities that takes.
BlinkDB answers `ERROR WITHIN 1% AT CONFIDENCE 95%` from the smallest of its stored samples that a pilot run on a small
one says is enough; VerdictDB the same over any SQL database. Here both phases are one statement: the CTE `__pilot` is
the request itself over a small fraction p (`pilot`, 0.01), `__need` the fraction its intervals ask for, and the answer
reads the entities below that fraction's threshold.

**The formula** (Cochran, chapter 4: the size of a sample from a pilot's variance). Let S be the sum of the squared totals
of the entities in a cell, Y the cell's value, e the target. The half width at a fraction f is h(f) = z sqrt(S (1 - f) / f),
so the pilot's h_p gives z^2 S = h_p^2 p / (1 - p), and h(f) <= e |Y| asks for

    f >= 1 / (1 + (e Y)^2 (1 - p) / (h_p^2 p))

A ratio or an average has no interval of the sample's own; the pilot then runs with `intervals`, whose
h_p^2 = z^2 S / p for S over the linearised values (no (1 - p): that interval is of the process), and f >= 1 / (1 + (e Y)^2 / (h_p^2 p)).
The largest over the rows of the breakdown and the measures, then up to the next of 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1:
rungs, so that the fraction does not move with every row added, and room above the pilot's own noise.

**Decisions.**

1. The target is of every row of the breakdown, not of the average row or the totals (BlinkDB: of each group). A breakdown
   with a tail of small groups asks for every entity and gets it: the honest answer to "1 % in every row". The
   total rows are not looked at.
2. A row of the pilot flagged `is_few_sampled` asks for every entity: its interval may be far too narrow, and a fraction
   found from it would keep a promise nobody made. With a skewed sum this reads everyone; with `whole` it does not (below).
3. The pilot's entities are a part of the sample (the same hash, lower), so the fraction depends a little on the data it is
   then used on. The alternative, a pilot by other digits of the md5, is unbiased exactly but cannot use a stored
   hash or a stored sample. The simulation below finds no bias worth a second hash.
4. The fraction is in the answer, the column `sample_fraction`, as it is known only when the statement runs. The interval in
   each row is what was reached: the pilot is an estimate too.
5. The answer reads the facts, not a stored sample: the fraction is a value, and which table a statement reads is not.
   Whoever has stored samples asks for one by its name and for a larger one when the interval is too wide.
6. A measure with no interval (a quantile, a distinct count of other values) is refused: there is nothing to aim at.

**Measured** (`bench/sample_error.py`, 50 000 customers with 1 to 6 orders of lognormal amounts, their sigma as
given, 200 runs under other keys, by month over three months, pilot 0.05):

| measures, sigma of the amounts, error asked | fractions read (runs) | runs with every interval within the error | runs with every estimate within it | intervals that hold | mean error |
|---|---|---|---|---|---|
| orders, 1, 5 % | 0.1 (200) | 100 % | 92 % | 95.8 % | -0.04 % |
| orders and revenue, 1, 5 % | 0.2 (34), 0.5 (86), 1 (80) | 87 % | 98 % | 97.1 % | -0.01 % |
| orders and revenue, 1, 10 % | 0.1 (120), 1 (80) | 100 % | 100 % | 97.2 % | -0.08 % |
| average order, 1, 5 % | 0.2 (117), 1 (83) | 100 % | 96 % | none of the sample's own | -0.01 % |
| revenue, 2, 10 % | 1 (200) | 100 % | 100 % | exact | 0 |
| revenue, 2, 10 %, the largest twentieth whole | 0.05 (200) | 100 % | 100 % | 96.2 % | -0.08 % |

The intervals hold what they say, and the estimates have no bias worth the name (decision 3). An estimate is within the error in
at least 92 % of the runs for all three months together, 95 % being the promise for each. Where the pilot is
noisy, a run in eight of the skewed revenue at 5 % ends with an interval wider than asked: the interval shown says so. The
runs that read everyone are decision 2: a pilot row too skewed to judge. The last two lines are what `whole` is for.

## Open questions

- Rows without an entity (guests' orders) are left out of a sampled answer, at `sample: 1` too; Mixpanel does the
  same. Reading them whole would mix an exact part with an estimate in one cell.
- Intervals for ratios, nested measures, windows: with `intervals` (13 and 15 Dec 2026, above), and is_few_sampled
  judges them there; a measure of another anchor (`@anchor(name)`) has one since
  22 Dec 2026, the median, the least and the largest group's value none.

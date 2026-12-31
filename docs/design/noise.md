# Design: honest noise (intervals without a sample, comparisons beyond the noise)

"Honest noise". The key is `intervals` in a request
(docs/reference.md); the rule in SEMANTICS.md (section 12, "Noise"); the use in docs/statistics.md ("Is it noise?").

A number in a dashboard is one draw of a process: this week's revenue is what these customers happened to spend. An
assistant that reads "revenue rose 4 %" calls it a rise; whether 4 % is more than the customers' week-to-week
wandering is a question the number alone cannot answer. Experimentation platforms answer it for an A/B test; BI tools
and semantic layers do not. The engine has what it takes: every measure of a fact of the entity is a sum over entities
of their own rows, and the entities' own totals give the variance in the same statement (the sample's intervals do
this already, `docs/design/sampling.md`).

## How others do it

| tool | the unit | totals and counts | ratios and formulas | a difference | what we took |
|---|---|---|---|---|---|
| Statsig | the unit of the experiment (a user), its metric value aggregated per unit first | a mean per unit, variance of the units' values over n | the delta method for ratio metrics (numerator and denominator per unit, their covariance) | the difference of the arms' means, its interval; "statistically significant" when it excludes 0; 95 % by default | per-unit totals, the delta method with covariance, 95 % by default, "holds 0" |
| Eppo | the subject (a user), aggregated per subject | the same | the delta method for ratios | the lift with its interval (frequentist), or Bayesian | the same |
| GrowthBook | the user | the same | the delta method for ratio metrics | the interval of the change, "significant" by the interval | the same |
| Mixpanel experiments | the user | per-user variance (measured, not assumed Poisson) | "propagation of uncertainty", the components of a formula **assumed uncorrelated** | frequentist and sequential intervals, Bayesian chance to beat | not the "uncorrelated" assumption: revenue and buyers of one customer move together, so their covariance is counted |
| Amplitude experiments | the user | per-user variance | a formula metric's variance built operation by operation from its parts' | the interval of the difference, significance when it excludes 0 | the formula's variance from its parts, here by its gradient (the delta method in one step) |
| PostHog experiments | the user | Bayesian (beta for conversions, gamma-Poisson for counts) | | chance to win, credible interval | the Bayesian view returns in "shrinking small groups" below |
| Microsoft ExP (Deng, Knoblich, Lu, "Applying the Delta Method in Metric Analytics", KDD 2018) | the randomisation unit | | the delta method over per-unit sums; a metric whose analysis unit (a page view) is not the randomisation unit (a user) needs it, else the variance is too small | | the variance of a measure by its entity, never by its rows |
| Google (Chamandy, Muralidharan, Najmi, Naidu, "Estimating uncertainty for massive data streams", 2012) | the user | | the Poisson bootstrap: every unit weighted by a Poisson(1) count per replicate, one pass over the data | | step 3 below |
| DAX, Power BI, Tableau, Looker, MetricFlow, Cube, Malloy, Rill | | none (Tableau's reference bands and Power BI's error bars draw a band the user computes) | | none | |

What all the experimentation platforms share, and the engine takes: the variance comes from the **unit's own totals**
(a customer with ten orders is one draw, not ten), a ratio's variance by the **delta method with the covariance** of its
two sides, a 95 % interval by default, and a change is "beyond the noise" when the interval of the difference does
not hold 0.

## The model of the noise

The entities of a cell are taken as draws from a population of entities that come and go: each entity e brings its
own totals in the cell, y_e (its revenue there, its number of orders, 1 for a buyer). The number of entities is itself
random (a Poisson process of entities, each with its totals), so for a total Y = sum_e y_e

    Var(Y) = E[sum_e y_e^2]   estimated by   V = sum_e y_e^2

(a compound Poisson sum; Cochran's ratio and total estimators under Poisson sampling at rate 1). For a count of
entities (buyers) y_e = 1 and V = n: the Poisson interval n ± 1.96 sqrt(n).

Why this and not the A/B platforms' "n fixed, variance of the mean" model: there the arms' sizes are fixed by the
design and the metric is a mean per exposed user. A dashboard's cell has no fixed n: next week brings another number of
customers, and a total moves with it. For a ratio or an average the two models agree up to n / (n - 1): the residuals
e_e = a_e - R b_e of a ratio R = A / B sum to 0, so their centred and uncentred sums of squares are the same. And the
Poisson model is the one the Poisson bootstrap (step 3) estimates: its replicates' variance of a total is exactly
sum_e y_e^2, so the two methods give the same interval where both apply. It is also the sample's formula as the
fraction goes to 1 from the other side: under a sample of fraction f the variance of the estimate of the process is
the sample's own error, (1 - f) / f^2 * sum_S y^2 (`docs/design/sampling.md`), plus the process's, sum over every
entity of y^2, estimated by sum_S y^2 / f:

    V_f = (1 - f) / f^2 * sum_S y_e^2 + sum_S y_e^2 / f = sum_S y_e^2 / f^2

(Bernoulli sampling of a Poisson process is a Poisson process of rate f). So `intervals` and `sample` together give one
interval that holds both errors: the sample's and the process's.

### A measure of several instances: the delta method

A measure is a formula g over instances X_1 ... X_k (a ratio, a difference with a shift, `@relative_change`), each a total over
entities X_j = sum_e x_ej. Linearised at the cell's values,

    g(X) - g(E X) ≈ sum_j g_j (X_j - E X_j),   g_j = ∂g/∂X_j at X

so

    V = sum_j sum_l g_j g_l M_jl,   M_jl = sum_e x_ej x_el

the entities' cross moments in the cell. For a ratio R = A / B this is sum_e (a_e - R b_e)^2 / B^2, the textbook
variance of a ratio estimator (Cochran, *Sampling Techniques*, 1977, section 6.3; Deng et al. 2018). The covariance
terms M_jl (j ≠ l) are what Mixpanel leaves out: a customer's revenue and the customer itself as a buyer go together,
and ARPPU's interval without them is much too wide (its variance is then sum a^2 / B^2 + R^2 n / B^2 instead of
sum (a - R)^2 / B^2).

The gradient is taken symbolically from the formula's syntax tree, in SQL: `+`, `-`, `*`, `/`, a sign, `nullif`
(through its first argument), `coalesce` (through the argument that is not empty), `CASE` (each branch; the conditions
are constants almost everywhere: a guard, a row after as_of), `CAST`, numbers. Any other function (`greatest`, `round`,
`abs`, a calculation over the rows) has no interval: a note names it.

An average (`agg: avg`) is a ratio of two totals over its fact's rows: S (the sum of the values) over N (their count),
two components per entity, s_e and n_e. A count of rows, a sum, and a distinct count of the entity itself are one
component each.

### What is exact, what has no interval

- A measure of a fact without an entity (ad spend) is not a draw of entities: exact, its interval its value. ROAS's
  interval is revenue's spread over the spend.
- Rows without an entity (a guest's order) are each a unit of their own (one row, one draw). Rows of one measure's
  part hold all of its instances that share the part (`revenue` and `orders` of a guest's order go together), but two
  parts meet on such a row by the key of the fact's table alone (step 32); without one their covariance there is not counted.
- No interval (empty columns, named in the note with the reason), as for the sample, where the cell's value is not a
  sum over entities of their own rows in the cell: a quantile, a minimum, a maximum, a standard deviation, a distinct
  count of other values than the entity (step 3, the bootstrap, takes them, but a minimum and a maximum: step 23). Windows over dates, states, funnels' steps
  and nested measures read their own per-entity totals (steps 7, 10), what an inner statement counts its own units
  (step 19). By neither method: a minimum and a maximum (step 23), a quantile of a window or of a state, a score and a backtest (step 21), and every
  measure in the row of the small groups merged by `min_group`. A measure broken down by fewer keys than the row
  (`@total`, `@by`, `@ignore` of a key) has one since step 6.
- `@share` of a filter (`revenue@share(paid)`: paid over all, by the same keys) has one, with the covariance of the part
  and the whole; a share of `@total` too (step 6: the part's and the whole's entities' totals joined on the entity).

## The request

`"intervals": true` (95 %), or the level as a number (`0.9`, `0.99`; from 0.5 to 0.999). The columns
`<measure>__low`, `<measure>__high` after the measures, as with `sample` (one pair, never two: with both keys they hold
the interval of the process with the sample's error in it). Prior art: every platform above shows the interval next to
the value, 95 % by default, the level a setting.

Notes:

- `NOISE` (every answer with `intervals`): what the interval is (the entities' own totals, the delta method), the
  measures with one, the exact ones, the ones without one and why.
- `WITHIN_NOISE` (from the rows, once the answer is read): for a comparison (`@delta`, `@relative_change`), the rows where its
  interval holds 0, how many of how many, so that an assistant does not call that change a rise or a fall. A formula
  written by hand (`revenue - revenue@shift(-1, month)`) has its interval too, but the engine does not know it is a
  comparison: no note.

Both a column and a note were considered for "holds 0": the interval's two columns already say it row by row, and a
third column per measure doubles what they say; the note is what an assistant reads before the rows.

## A comparison beyond the noise

`m@delta(-1, month)` and `@relative_change` (and `@shift(-1, period)`, the period before, for "two periods") are formulas
over two instances, the measure and its shifted copy, both broken down by the same keys: their interval is the delta
method above, and the covariance of the two sides is counted where an entity is on both (a customer who bought in
both months: M_jl is the sum over entities of this month's total times last month's). A customer's spending is
correlated from one month to the next, so the covariance narrows the interval of the difference, as a paired test is
narrower than an unpaired one.

The difference (`engine.difference`) stacks 2^k requests; its intervals (the whole difference's, each part's) are step 5 below.

## The statement

Every part (one scan of a fact, `docs/design/one-scan.md`) whose rows are broken down by every key of the answer and
whose instances have an interval gets a second reading of its rows, per (keys, entity): its instances' components
there (`p0_e`). The parts' readings are stacked (UNION ALL) and summed per (keys, entity), so an entity's totals of
several facts meet in one row; then summed per keys into the cross moments M_jl the requested measures need (`nz`),
joined to the answer's rows by their keys. The interval is the measure's value ∓ z sqrt(|V|), V the formula of the
gradient over those columns. One statement, as the design wants; the parts' own values are untouched (their SQL is the
same with and without `intervals`, but for the one-scan form, docs/design/one-scan.md, which is not used then: a sum
may differ in its last bits, added in another order). The cost: each such fact read twice, and a GROUP BY per entity (a bench below).

Every database computes the same sums of products (no variance function of the database is used: their definitions
differ); the gradient is plain arithmetic over DOUBLE.

## Step 3: the Poisson bootstrap in one statement

For what the delta method cannot take (a median, a quantile, a distinct count of other values, a formula with
`greatest` or `round`): `"intervals": {"bootstrap": R}` (R from 20 to 1000, `level` beside it). R replicates, in each
every unit weighted by w_ur, a Poisson(1) count drawn from a hash of its key and r (Chamandy et al. 2012: the Poisson
bootstrap needs no resampling, each unit's count independent of the others', so one pass over the units).

The weights: two numbers a_u, b_u below p = 2^31 - 1 from the md5 of the unit's key (its first 8 hex digits and the
next 8, each turned into a number digit by digit with `strpos` and `substr`, since the databases' own hex conversions
differ), u_ur = (a_u + r b_u) mod p, a pairwise independent family over r (for r ≠ r' the pair (u_ur, u_ur') is uniform
on the pairs); then w = the Poisson(1) quantile of u / p, the count of the integer thresholds floor(p F(k)) of its
distribution function (0.3679 p, 0.7358 p, 0.9197 p, ..., k up to 9) at or below u: integers only, the same on every
database. A row without an entity is a unit of its own, keyed by `~` and its number among those rows of the cell
(numbered by its values, so the same rows give the same keys).

The statement:

- `bu`: the units of each cell, with their components summed over the parts' readings (the same `p0_e` readings as
  the delta method) and their a_u, b_u;
- `bs`: per (keys, replicate), the components' weighted totals sum_u w_ur x_uj;
- `bwN`: an instance read from its rows (a quantile, a median, a standard deviation; until step 27 a distinct count of
  other values too): per (keys, replicate), that aggregate over the cell's rows each repeated w times (its unit's weight);
  a quantile by the linear interpolation at q (n - 1) over the cumulative weights, as `quantile_cont` over the
  repeated rows (on DuckDB from one sort of the rows for all replicates, step 30), a standard deviation the frequency-weighted sample one;
- `bf`: the answer's rows crossed with the replicates, each measure's formula over the replicate's values (an
  average: its sum over its count; under `sample`, a total divided by f; an exact instance and any column inside a
  condition, a guard's, keep the row's value);
- `br`, `bq`: per row, the replicates ranked by value (`row_number`, empty values last), and the values at the ranks
  max(1, ceil(n (1 - L) / 2)) and n + 1 - that, n the replicates with a value: order statistics by rank, not a
  quantile function, so that every database picks the same replicate.

The hashes are computed once per unit and the weights once per unit and replicate, in CTEs marked MATERIALIZED where
the database has it (`computed_once` of the dialect): PostgreSQL inlines a CTE read once and puts a subquery's
expressions into every place that reads them, so the md5 and the ten thresholds ran again for each reference (25.6 s
for a median of 2 000 orders at 20 replicates, past the tests' 30 s at 100; 1.0 s at 100 replicates for a median, a
distinct count, a total and a ratio together once materialized). SQL Server has no MATERIALIZED, inlines every
CTE and evaluates a column where it is read (a deferred Compute Scalar): it computed the md5 again in each aggregate of
each replicate, and moved even a `min` of the hash above the aggregate that was to keep it. There (`sorted_once` of the
dialect) the units are numbered by `row_number() OVER (ORDER BY` the two hash parts`)` and joined to the replicates on
that number, so the sort computes the hashes once per unit: 50 replicates of revenue by month on the test data took
13.5 s before, 0.25 s after; revenue, buyers and their ratio together went from past the tests' 30 s to 0.26 s. The weight is a CASE that stops at the first threshold above u, not a sum of ten
comparisons.

Deterministic: the same request, the same interval. Cost: R times the per-unit rows of each cell (and R times the rows
of an instance read from its rows), not R scans of the data. Not taken: a calculation over the answer's rows
(`running`, `rank`: the windows would have to run per replicate), and what the delta method does not take for want of
per-unit totals (windows over dates, states, funnels' steps, nested measures); a distinct count of other values under `sample` (a sample of entities cannot estimate it).

Choices made:

- The unit's key, not the row's, so that a customer's orders move together in a replicate (the clustering of every
  A/B platform above). The `NOISE` note names the clusters (`clusters: customers`) and says, for a measure that is an
  average over rows that repeat the entity (ASP, the average price over orders, Liu and McCoy 2023, footnote 6), that the
  dependence within another dimension (a product or SKU) is not counted: one unit, the entity, is resampled. A second
  unit in the replicate (a two-way bootstrap) was left for a model that needs it (the note only).
- Percentile intervals, not the bootstrap's standard error times z: they need no symmetry (a median of skewed
  amounts) and are what Chamandy et al. and the platforms report.
- R is the user's: 200 is the usual choice (the 2.5 % tail is then the 5th value of 200); below 20 the tails are a
  single value, so refused.

Bench (`bench/noise.py`, REES46, 411M events, DuckDB 2.0.1, 4 threads, best of 3 runs, 14 Dec 2026):

| request | plain | delta | bootstrap 100 | bootstrap 200 |
|---|---|---|---|---|
| revenue, buyers, arppu by month (6.8M purchases) | 0.14 s | 0.64 s | 2.78 s | 4.26 s |
| revenue@relative_change(-1, month) by month | 0.21 s | 0.69 s | 4.82 s | 7.91 s |
| the median price of a purchase by category, one month | 0.06 s | (none) | 37.6 s | 88.9 s |

The half widths agree where both apply: in the largest month revenue ±1.01 % (delta) and ±1.01 % (bootstrap 200),
buyers ±0.31 % and ±0.31 %, arppu ±0.96 % and ±0.98 %, the change ±3.59 % and ±3.47 %. The bootstrap of the totals
costs R times the per-buyer rows; that of a median cost R times the month's purchases, each replicate sorting them again,
until step 30 (its last row: 1.5 s and 2.9 s now).

## Step 4: shrinking small groups

"The best campaign by conversion" is often the one with five visitors and three conversions. `shrunk(x, n)`, a
calculation over the answer's rows in a formula, puts next to the raw rate x / n one pulled towards the rate of the rows
beside it, the more the smaller the group: the beta-binomial empirical Bayes estimate (Efron and Morris; the
"batting average" example), in closed form, so one statement on every database.

The model: each group's rate p_g is drawn from Beta(a, b), its x_g from Binomial(n_g, p_g). The prior by the method of
moments over the groups (the rows with n > 0 among the rows beside it): its mean m = sum x / sum n (pooled), and its
spread through the intraclass correlation rho = 1 / (a + b + 1). With S = sum n_g (x_g / n_g - m)^2 (the rates' spread,
each weighted by its size), E[S] = m (1 - m) ((G - 1) + rho (N - sum n_g^2 / N - (G - 1))), so

    rho = (S / (m (1 - m)) - (G - 1)) / (N - sum n_g^2 / N - (G - 1)),   kept within [0, 1]

(Kleinman 1973's estimator; the ANOVA estimator of an intraclass correlation). The posterior mean
(x_g + a) / (n_g + a + b) is then (rho x_g + (1 - rho) m) / (rho n_g + 1 - rho): m when the rates vary no more than
their binomial noise (rho = 0), the raw rate when they vary as much as possible (rho = 1). Five window sums over the
rows (sum x, sum n, sum n^2, sum x^2 / n, the count), computed a step before the value as payback's running sums are.

Which rows are "beside it": those of the same date, as a rank's (by month and campaign: each campaign among the
month's campaigns), all the rows when `by` has no other key (by day: every day among all of them), or the rows with the
same values of the keys named (`shrunk(x, n, campaign)`: each month of a campaign among its months), and every row of the answer with `all`.

In a feature table of several dates (docs/design/features.md) the rows beside a row are those of its own date: the table is the answers as of
each date, stacked, so the prior is fitted to the rows known by that date. One pool over the dates would count each row once per date it is known on, as if a page's first
visits were new trials every week, and would let a later date's rates into an earlier row, which a model trained on the table then learns from. Over a
spine the rows are those of the whole answer as of the day before, not the pairs of the spine alone. `shrunk(x, n, K)` names another pool within the date; none goes over dates.

Options considered:

- The prior by maximum likelihood (Robinson's "Introduction to Empirical Bayes" fits Beta by MLE): no closed form,
  an iteration a statement cannot do; the method of moments is the closed form.
- The unweighted variance of the rates (each group counted once): a group of five then moves the prior as much as
  one of five thousand; the weighted S above is the textbook moment estimator.
- A measure modifier (`conversion@shrunk`): it would need the rows beside it inside a measure's SQL; a calculation
  over the rows already has them (rank, average).
- x empty with n > 0 counts as 0 (no conversions in a group of five is the case shrinking is for).

Not an interval here: the shrunk rate is a point estimate. Its credible interval came later (step 9).

## Step 5: a difference's intervals

A difference (docs/design/difference.md) says how much each difference of two definitions moves a number; "is the whole
difference, or this part, beyond the noise?" is the question that follows. Its numbers come from 2^k requests (the
steps), each its own statement: the moments of one statement cannot hold the covariance of two.

**The influence of a unit.** Linearised at the row's values, a measure g of instances X_j = sum_u x_uj is
g ≈ g(E X) + sum_u IF_u, with IF_u = sum_j g_j x_uj (centred), so V = sum_u IF_u^2, which is the delta method's
sum_jl g_j g_l M_jl unit by unit. Every number of a difference is a linear combination of its steps' values: the start and
the end one step each, the whole difference the end less the start, a part its Shapley sum sum_S w_S (v(S + i) - v(S)).
Its influence is the same combination of the steps' influences, and its variance

    V_c = sum_u (sum_steps a_c,step IF_u,step)^2

so a customer counted on both sides of a difference counts its own change: the covariance of the steps, as a shift's
`@delta` counts it with its two instances. A row without an entity is a unit of its own in each step (no key to meet
the other step's on), as it is across two parts of one statement.

**The statement.** Each step gets an influence statement (`compile_influence`): the request with `intervals`, whose last
SELECT is, in place of the answer, one row per (row of the answer, unit) with IF_u, its keys, its total flags (each total
row from its own statement, as the answer's). The influence statements are stacked in the difference's one statement with
the steps' values, summed per (row, unit) with each number's coefficients, squared and summed per row: a row of step -1
holds each number's variance. Steps with one statement share one influence statement, their coefficients added (a
difference that changes nothing in a context has its part 0 there and no noise from it). The level's z and the bounds are
applied in Python, where the parts are summed (the parts are Shapley sums of the values read, difference.md decision 9).

**Which numbers have one.** A number has an interval when every step it reads (a coefficient not 0) has one as a request
would: a measure of the steps without an interval (a median, a window over dates) leaves
the parts and the whole difference without one, the note `DIFFERENCE_NOISE` naming the step and why; a step whose measure is
exact (no entity: ad spend) adds no noise. An influence that is empty (a guard hides the measure there) empties the
interval of the numbers that read it in that row.

**Do the parts get intervals?** Yes. A part is a linear combination of the steps, so the delta method gives its
variance with no more arithmetic than the whole difference's; it says whether the change that one difference makes
(the paid filter, the later as_of) would stand in another draw of the same customers, which is the question for the
part an analyst is about to act on. The parts' intervals do not add up (the parts are correlated, through the steps they
share); the whole difference has its own. With `split`, the rows of the terms (`formula`) or of mix and rate (`mix`)
are not linear in the steps' values (a term's share of a change multiplies two steps' values); their intervals came
later, step 11.

**The answer.** The columns `value__low` and `value__high` after `value`, and with `intervals` one more row per row of
the breakdown, step k + 2, `difference: end - start`, whose value is the end less the start. Considered: two columns of
the whole difference's interval on every row (repeated k + 2 times in each), and a note only (no bounds a program can
read). The row keeps the waterfall's rows (steps 0 to k + 1) as they were. `WITHIN_NOISE` counts, per part and for the
whole difference, the rows whose interval holds 0.

The Poisson bootstrap of a difference came later, step 12.

Cost: each step is read twice, once for its values and once per unit; a difference of 2^k steps reads its facts 2^(k+1)
times.

## Step 6: a measure broken down by fewer keys than the row (built 15 Dec 2026)

`revenue / revenue@total` by month (a month's share of the whole), `revenue@ignore(country)` beside revenue by month and
country, `x@by(month)` in a row by month and campaign: an instance whose part keeps fewer keys than the answer (a
lookup, joined to the rows by the keys it keeps). Its value in a row is a total over the entities of a larger cell, the
row's projected on its keys K; a customer of the row is in that cell too, so its two totals go together.

**The moments.** Each part read per (its own keys, entity), as before; the readings are grouped by their keys. For two
components a and b whose parts keep the keys A and B,

    M_ab(row) = sum over the entities e of x_a(e, row|A) x_b(e, row|B)

the per-entity totals of the two sets joined on the entity and the keys they share (A ∩ B), summed per A ∪ B: a CTE of
moments per pair of key sets (`nz` for the answer's own keys, as before; `nz1`, `nz2` ... for the others), each joined
to the rows by its keys. A total @total has M_bb summed over every entity of the whole; the share's covariance M_ab over
the entities of the row (the others have x_a = 0). A row without an entity meets nothing outside its own part unless
its table has a key (step 32).

**The bootstrap.** The units of each key set weighted per replicate (`bu`, `bz`, `bs` for the answer's keys, `bu1`,
`bz1`, `bs1` ... for each other set), each replicate's totals joined to the rows by its keys and the replicate's number.
The weights come from the units' hashes, so a customer has one weight in a replicate whatever the set: its month's
revenue and its whole revenue move together. A quantile @total (read from the rows) is read per its own keys the same way.

**The influence** (a difference's intervals): each key set's units joined to the rows by its keys, their partial influences
summed per unit by the difference's own sum per (row, unit).

Still without one: a part merged by `min_group` (its rows are not the cells); the shapes of step 7 came next. The cost: each set's per-entity totals read once more per pair of sets that meet in a
formula; a share of all by month reads the whole once per entity.

## Step 7: windows over dates, funnels' steps, nested measures, states (built 15 Dec 2026)

The shapes the delta method left without an interval for want of per-entity totals. Each is still a sum over the
entities of something of their own, so each needs only its part's rows read per (keys, entity) once more, from the
rows the part aggregates (the same reading as step 1's, `noise_reading`, over another FROM item):

- **A funnel's step** (`purchase.bought`): the part's rows are one per key that started (a customer, or a session)
  with 1 for each step it reached, and the entity of its start; an entity's total is the number of its keys that
  reached the step (one for a funnel per customer). A conversion (`bought / viewed`) is a ratio of two such totals of
  one entity, with their covariance; a time to convert (an average) its sum and count per entity. A funnel per another
  key takes each key as its start's entity's: a session belongs to one customer. (A funnel per a key that several
  entities share, a product, would pair rows of other entities; the shop has none, and the question is listed below.)
- **A window over dates** (`buyers@last(7, day)`, `revenue@to_date(quarter)`): the part's rows are each answer row's
  window's rows (`windowed_rows`, as a trim of a window reads them); an entity's total in a row is its own over the
  row's window (its revenue over the 7 days, 1 when it bought in them). Rows of two windows overlap, but each row's
  interval reads only its own. Still none then: a window with outliers left out (a trim: the rows after the trim are not
  read per entity), a window of a state (both built in step 10), a window inside a nested measure, a window of a quantile.
- **A nested measure per entity** (`avg_aov`, `campaigns_per_customer`: each customer's value, averaged): each
  entity's value v_e is a function of its own rows, so it is the draw: a `sum` of the values has the component v_e, a
  `count` 1, an `avg` the pair (v_e, 1), the ratio of the entities' sums. Over a base measure the part's rows grouped by
  (keys, entity) with the measure's own aggregate; over a formula the inner statement is a CTE of its own, which the
  part and the reading both read. Still none then: per another dimension (a day, a country: a group is not one entity's), a
  quantile, a minimum or a maximum of the entities' values (step 10 builds a sum or an average of the groups' totals, and
  the bootstrap of the entities' quantiles), and under `sample` (the values of a sampled inner statement are the sample's).
- **A state** (`balance` on the last day, `subscription_days`, `avg_subscriptions`, `subscribed`, `earned`): a sum
  over the entities of what each holds on the days read (its balance on the day; its days in force; those days over the
  days of the row; 1 when it had one on any day). Under `intervals` the two shortcuts of a state, the running totals of
  a sum read on one day and the sums of groups of rows read on days, are not taken: they add up the rows of several
  entities before the days are read. The values are the same (checked); the cost is that of reading the rows held on
  each day.

The bootstrap takes the same readings: its replicates weight the units of each reading, whatever the shape. A shape
read from the rows (a quantile of a window) stays without one.

## Step 8: a calculation over the answer's rows under the bootstrap

`running`, `first`, `rank`, `previous`, `next`, `average` in a formula with `intervals: {bootstrap: R}`: the
replicates' values are those of every row of the answer in that replicate (`bf`: one row per answer row and
replicate), so a calculation's window is computed again per replicate: the replicate's number is added to its
PARTITION BY. A rank's interval says how far a row's place moves with the noise (a campaign ranked second whose
interval is 1 to 5); a running total's holds the noise of the sum up to its row, an entity counted in several months
moving all of them together in a replicate; `revenue - previous(revenue)` the noise of the change.

Still none:

- By the delta method: a rank has no slope, and a running total's variance would need the moments of every pair of
  rows (the note says its formula holds a calculation whose slope is not taken).
- A calculation whose sums over the rows are computed a step before (payback, shrunk, a score, a forecast, survival;
  by the bootstrap payback has one since step 13, a forecast, a projection and survival since step 21): the formula reads those sums as columns, which would have to be computed again per replicate. The note says so, by
  either method. Before, the delta method took those columns for constants and gave such a formula an
  interval without their noise; it is now none, with the same note (shrunk has its own, step 9; payback and survival
  have one by the bootstrap since step 13).

Cost: the windows run over R times the answer's rows.

## Step 9: a credible interval of shrunk

A measure whose formula is `shrunk(x, n)` gets, under `intervals` (the delta method's level), the credible interval
of its posterior: Beta(A, B) with A = x + m (1 - rho) / rho and B = n - x + (1 - m) (1 - rho) / rho, the prior of
step 4 (fitted to the rows beside it) taken as known, its quantiles at (1 - L) / 2 and (1 + L) / 2. Where the posterior
is a point, so is the interval: rho = 0 or m (1 - m) = 0 (the shrunk value), A = 0 (0), B = 0 (1); empty where shrunk
is.

SQL has no Beta quantile function. Options:

- A closed form: the Beta quantile through the F distribution and the Wilson–Hilferty (Paulson) cube-root normal
  approximation. Its error against SciPy's `beta.ppf` is 0.011 at A = B = 1, and it fails (a negative root) below
  A or B of about 0.5, which a small group with no conversions reaches.
- A normal interval on the logit scale (digamma and trigamma would also be needed): wrong for the skewed posteriors
  of small groups, the case shrinking is for.
- Integration on a grid (built): the density in the logit y = ln(p / (1 - p)) is p^A (1 - p)^B, log-concave, its mode
  at y0 = ln(A / B), its spread near s = sqrt(1 / A + 1 / B). 1000 points y = y0 + s sinh(t), t even from
  -asinh(L / s) to asinh(H / s), L = max(10 s, 28 / A), H = max(10 s, 28 / B): the tails beyond hold less than e^-28 of
  the mass, the points are dense near the mode and reach far into the long tail of a small A or B. The density relative
  to the mode's (no Beta function: the sums are normalised), the trapezoid rule's cumulative sums, and the quantile
  interpolated linearly in y between the two points around it. Every exp is guarded (PostgreSQL errors on an
  underflow). One statement on every database: rows of the answer times 1000 points, then a window sum per row.

The error, against SciPy's `beta.ppf` over A and B from 0.05 to 100 000 (both tails): at most 6.4e-5 at 95 %
(1.3e-5 where A and B are 1 or more), 1.3e-5 at 80 %, 1.4e-4 at 99 %; for A of 0.001 to 0.02 the quantiles agree to
4.3e-5 or to the relative 2 % of numbers below 1e-50. A simulation (80 runs of 50 groups of 5 to 200 visitors, rates
from Beta(2, 18)): 93.9 % of the 95 % intervals hold their group's rate, a little less than 95 % because the prior is
fitted and its own error is not counted (empirical Bayes; Morris 1983 widens the interval for it: step 14).

Not taken: `shrunk` under the bootstrap (its sums are computed a step before, step 8), a sampled request (the sample's
counts are not the binomial's); a shrunk inside a larger formula came with step 14.

## Step 10: the shapes left by step 7

Taken one at a time, the simplest first; any shape left keeps its note, never a wrong interval.

- **A window with outliers left out** (`revenue@last(2, month)@no_whales`): the rows of each answer row's window, its
  outliers left out (or capped) as the window's part leaves them, read per (keys, entity) once more: each kept entity's
  total over the row's window is its draw. The outliers were taken as given here, as for a trim without a window (step
  1): the trim's threshold is itself read from the data, and its own noise was not counted. Step 15 counts it (20 Dec
  2026): a 95 % interval of a trimmed mean held the truth 88 % of the time without it.
- **A capped count** (`orders@orders_capped`, with a window or without): its rows are scaled so that an entity above
  the threshold T sums to T, and the part sums the scaled rows. The reading counted the rows instead (a bug found here:
  each entity's draw was its whole count, the capped count's interval the plain count's); it now sums the scaled rows,
  min(n_e, T).
- **A window of a state** (`subscription_days@last(2, month)`, `subscribed@last(2, month)`): a windowed state is read
  day by day, one row per (entity, day it holds) with its days, so the rows of each row's window per entity are what it
  holds there: its days, or 1 for an entity with one on any day of it (a distinct count of the entity).
- **A nested measure per another dimension** (`daily_revenue`, the average of the days' revenue; an average of the
  countries' revenue). A group's value v_g is a sum over the entities of their own totals there, v_g = sum_e x_eg
  (its `of` a sum, a count or a distinct count of the entity or of its own values, with filters only). The nested
  aggregate h over the groups is then, linearised, sum_g h_g v_g, so each entity's influence is
  sum_g h_g x_eg: for a sum of the groups (h_g = 1) its total over the row's groups, for an average (h_g = 1 / G, G the
  groups with a value in the row) that total over G. A customer who bought on several days is one draw with all of them,
  so the days are not independent draws (which is why "a group is not one entity's" left it without one). G is taken as
  given, as the delta method takes a row's keys. In the statement: over the rows of a base measure, the part's rows
  grouped per (keys, group, entity) by the measure's aggregate, divided by G per keys; over an inner statement (per a
  calendar grain, per several keys), a second inner statement broken down by the entity too gives each entity's value
  per group (the rows without an entity of a group are one unit there: the inner statement adds them up), G read from
  the first. Not taken: a minimum, a maximum, a median or a count of the groups (no slope, or none along the entities),
  a formula per group (`avg` of `aov` per day: each group's value a ratio of its own totals, its slope per group), a
  window over dates on it.
- **A quantile of the entities' values** (`median_customer`, `median_aov`): no slope by the delta method (the note
  names the bootstrap); under the bootstrap, each entity's value is one row weighted by the entity's weight, and the
  replicate's quantile (standard deviation, distinct count) is read from those rows as step 3 reads a
  median of orders.

Tests (`tests/test_noise_shapes2.py`): the trimmed window and the capped counts against each customer's totals by hand,
the outliers identified from the value; a window of a state against the reference evaluator by customer; the nested
measures per a day and per a country against SQL by hand; the bootstrap of the median customer by hand in Python; a
simulation of the average of the days and of the countries by both methods (96.5 % of the intervals hold the truth by
the delta method, 95.5 % by the bootstrap of 100 replicates).

## Step 11: the rows of a split difference

A difference split by its formula's terms (`split: formula`) or, in its totals row, into mix and rate (`split: mix`)
gives each part's pieces (docs/design/difference.md, "A difference inside a formula"). A piece is not a linear combination
of the steps' values: the Owen value of a term multiplies the other terms' values at two steps, Kitagawa's mix the
groups' shares by their rates. It is a smooth function of every step's terms (of every group's terms for mix and rate),
so the delta method of step 5 still applies one level down: each unit's influence on each (step, term) is read, and a
piece's variance is gᵀ M g, g its gradient over those inputs, M the units' cross moments of the influences.

- **The inputs.** Each distinct statement of the steps computes the measure and its terms (with the step's modifiers);
  an influence statement per (statement, term) gives each unit's total of the term there (a term is a base measure or a
  formula; its influence is a request's, step 5). With S statements and T terms the S T influences are stacked with
  the steps' and summed per (row, unit); the row of step -1 holds their cross moments, sum_u e_ua e_ub, a column
  `__w{a}_{b}` per pair (S T (S T + 1) / 2 columns, so S T is at most 16: a difference of 2 differences and 4 terms; more
  leave the split's rows empty with the note). An empty influence (a guard's) empties the row's pieces.
- **The gradient.** The split's own arithmetic (`terms_split`, `mix_split`) runs once more on dual numbers: each input a
  value with a unit derivative on its own (statement, term); the arithmetic carries the derivatives forward, so g is the
  exact gradient of the pieces as computed, whatever the formula (no formula is differentiated by hand, none copied).
  The pieces' values are still the exact rationals of difference.md; only their variance goes through floats.
- **Mix and rate.** The totals row's pieces are functions of each group's terms. The cross moments read are each row's:
  a group's M is its own units', and the moments between two groups are not read. The variance is the sum over the
  groups of g_g' M_g g_g, which holds when no unit is in two groups (a customer in one country). The totals row's M is the
  groups' summed when that holds; where it differs by more than a relative 1e-6 (an entity in several groups of a
  dimension of the rows, such as the kind of an order), the pieces have no interval and the note says why, as a
  `drivers` split of an entity in two groups does (SEMANTICS, "The noise of a split").
- **Rows without an entity.** Each such row is a unit of its own in each (statement, term): a row of two terms (an
  order's revenue and its count) is matched to itself only within a term, so the covariance of two terms of one guest
  order is not counted (it is in a statement with an entity). The shop has no guest orders; a model of many guest
  orders should give them an entity.

Prior art: the delta method of a function of several means (Deng et al. 2018, the form step 1 uses for a ratio) with
its gradient by forward-mode automatic differentiation (dual numbers), so that the variance follows the exact split
computed. Considered: a closed form per split (the Owen value of a two-term ratio has one), but every formula and every
depth of a split would need its own; the bootstrap (the next item) gives a piece by recomputing the split per
replicate.

Tests (`tests/test_difference_split_noise.py`): aov against aov@paid of February and March by country, split by terms and
into mix and rate: every piece's interval against the customers' totals in each step by hand SQL, the pieces from their
definitions (the Owen value, Kitagawa) and their gradients by central differences of them; a customer in two groups
(the note); a simulation (400 runs of 200 customers, January against February): 95 % of the revenue's pieces and 96 %
of the orders' hold the truth (the pieces at the expected terms, 5 and 0). A simulation of mix and rate (400 runs of two
groups of customers, outside the suite: 52 s) held the truth in 93.8 % and 96.8 % of the runs.

## Step 12: a difference by the Poisson bootstrap

`intervals: {bootstrap: R}` in a request of a difference (before: refused). A unit's Poisson(1) count in replicate r comes
from its key's md5 and r (step 3), so it is the same in every step: replicate r is one draw of the units for the whole
difference, and every number of the difference can be computed per replicate as it is from the steps' values.

- **The statement.** Each distinct statement of the steps gets its replicates statement (`compile_replicates`): the
  request's own bootstrap (its unit weights, its totals per replicate, a quantile from the rows repeated by their
  weights), stopped before the order statistics: one row per (row of the answer, replicate) with the measure's and each
  term's value, each level of rows (the totals row, the subtotals) from its own statement as an influence statement's.
  The difference's statement stacks them and turns them side by side, one row per (row, replicate), `__step` -1, a column
  per (statement, value).
- **The numbers.** Read in Python: per row and replicate, the steps' values (a value that is exact, a fact without an
  entity, the one read; a step without the row, its 0 or empty as read), the start, each part's Shapley value, the end,
  the whole difference, in rationals as the values read; with `split`, the split computed again (each row's Owen value
  for `formula`; for `mix`, the totals row's from every group's values in the same replicate, so an entity in two groups
  is drawn once for both, which the delta method of step 11 leaves without an interval). The interval is the
  replicates' order statistics at the level's two tails, ranked as step 3 ranks them, the same on every database.
- **What it takes that the delta method does not.** A median, a quantile, a standard deviation
  (the difference of `median_order`), and mix and rate with an entity in several groups. What a request's bootstrap refuses
  (step 13: shrunk, a score, a forecast, projected) leaves the numbers that read that step without one, with the
  reason, as the delta method's.

Cost: each distinct statement is read once more per replicate (its totals per row and replicate, as a request's
bootstrap), and the difference returns rows times R rows to Python (a difference of 4 rows and 200 replicates: 800 rows; by day
over a year with 1000 replicates: 366 000). Considered: the order statistics in SQL (each number a linear combination of
the steps' replicate values, ranked per row), which returns no more rows than the difference; but a split's pieces are not
linear in the steps, and their arithmetic (the Owen value, mix and rate) is the difference's Python, not SQL's. Prior art:
the bootstrap of a statistic recomputed per resample (Efron and Tibshirani 1993), the Poisson resampling of each unit
that keeps a unit's weight the same in every step (Chamandy et al. 2012, step 3).

Tests (`tests/test_difference_boot.py`): every number of a difference of revenue (two differences) against each customer's
weights and step totals by hand; the start and the end against their requests alone; a difference of medians by hand; the
pieces of a split (formula and mix) by hand per replicate; mix and rate with a customer in two groups; a simulation
(400 runs, 100 replicates): 95 % of the whole differences' intervals hold the truth.

## Step 13: payback and survival under the bootstrap

Step 8 left without an interval the calculations whose sums over the rows are computed a step before the formula. Two
of them are a function of the answer's rows alone, so the bootstrap can compute them again per replicate as step 8 does
a running total:

- **payback(x, target).** Its running sums of x and its targets (`__pb<n>r`, `__pb<n>t`, a step before) are computed
  over each replicate's rows (a CTE `bh`, one row per answer row and replicate, its windows partitioned by the
  replicate as well), then the first key where one reaches the other. A replicate where the target is never reached in
  the rows has no payback there: it counts as later than every key, so the ranks count every replicate (n = R, not
  the replicates with a value) and a high bound that falls on such a replicate is empty ("not within the rows"). Left
  out instead, they would pull the interval towards the early paybacks. The bounds are of the payback's own type, a
  date or a step of life.
- **survival(x, n).** Its chain (survival.py: the shares of each step over the cohorts that lived it, their product)
  runs again over the replicates' rows: a CTE `bv` holds each answer row's instances in each replicate, the chain's
  CTEs (`bsv0` ...) partition every window by the replicate as well, and the formula reads the replicate's curve. Only
  when x and n are formulas of the row's instances (a window inside x, `running(...)`, would have to be partitioned
  too: none, with the note). Greenwood's band (`survival_low`) stays the delta method's own; its bootstrap is the
  interval of `survival(...)` itself.

Not taken: a score and a forecast (their fits and medians per replicate; the forecast functions are another area of
work now), projected (the chain-ladder's rows not lived), and shrunk: the bootstrap of the shrunk estimate is the
estimator's spread, not a credible interval of the group's rate, which step 9 gives (its prior's own error: the next
item). Prior art: the percentile bootstrap of a statistic computed from the resample (Efron and Tibshirani 1993, ch.
13), here the units' Poisson weights of step 3.

Tests (`tests/test_noise_steps_before.py`): a payback by country and month against each replicate's running revenue by
hand (dates as bounds, a replicate without a payback ranked last); a survival curve against each replicate's shares
from the reference evaluator by customer; a simulation of a curve (400 runs of two cohorts, the second step 0.6):
95.3 % of the intervals hold it. A payback's coverage is not simulated: its value is a key (a month), whose interval
holds the truth with probability at least the level, not about it.

## Step 14: the prior's own error in shrunk's interval, and shrunk inside a formula

Step 9's interval takes the prior (m, rho) fitted to the rows beside it as known. With 50 groups that costs little
(93.9 % of 95 % intervals hold the rate); with 8 small groups it costs much: 73.6 %, most misses where rho came out 0
and the interval shrank to the point m, though the rates do vary. The empirical Bayes interval is too short by the
prior's own error (Morris 1983, "Parametric empirical Bayes inference", JASA 78: the naive interval undercovers; his
corrected variance for the normal case adds the mean's and the shrinkage factor's estimation error).

Built: the first-order correction of the posterior's variance for the hyperparameters' error (Kass and Steffey 1989,
JASA 84, the general form of Morris's correction for conditionally independent hierarchical models):

    V = Var(p | x, m, rho) + (d mu / d m)^2 Var(m) + (d mu / d rho)^2 Var(rho)

with mu = (rho x + (1 - rho) m) / D, D = rho n + 1 - rho, so d mu / d m = (1 - rho) / D (the shrinkage factor, Morris's
B) and d mu / d rho = (x - n m) / D^2; Var(p | x, m, rho) = mu (1 - mu) rho / (rho n + 1), the posterior Beta's (0 at
rho = 0). The estimates' variances, from the window sums step 4 already has:

- Var(m) = m (1 - m) (N (1 - rho) + rho sum n^2) / N^2: the pooled rate's variance under the beta-binomial model
  (each group's x has variance n m (1 - m) (1 + (n - 1) rho)); a simulation agrees within 4 %.
- Var(rho) = 2 (1 - rho)^2 (1 + (n0 - 1) rho)^2 / (n0 (n0 - 1) (G - 1)), n0 = (N - sum n^2 / N) / (G - 1): Fisher's
  large-sample variance of the ANOVA intraclass correlation, with Smith's (1956) n0 for groups of different sizes; it
  is Morris's 2 B^2 / (k - 3) written for rho, with G - 1 for his k - 3.
- Their covariance taken as 0 (the pooled mean and the spread around it).

The interval is then the Beta of mean mu and variance V (the conjugate family matched by its first two moments, as
Morris 1988 approximates a posterior): Beta(mu t, (1 - mu) t), t = mu (1 - mu) / V - 1, its quantiles on step 9's grid.
It is centred where the shrunk value is, a point where V = 0 (rho = 1 and x = 0: the value 0), all of [0, 1] where no
Beta has that variance (V at least mu (1 - mu)); at rho = 0 no longer the point m but an interval from the prior's
error alone.

Coverage of the 95 % interval (simulations of groups whose rates are drawn from a Beta and conversions from the
binomial; the statement on DuckDB, 4000 intervals each):

| groups beside each other | prior taken as known (step 9) | with its error (built) |
|---|---|---|
| 50 groups of 5 to 200 visitors, Beta(2, 18) | 93.9 % | 94.1 % |
| 10 groups of 5 to 200 visitors, Beta(2, 18) | 89.5 % | 92.7 % |
| 8 groups of 5 to 30 visitors, Beta(1, 9) | 73.6 % | 89.7 % |

A first-order correction: it closes most of the gap, not all of it, with very few groups (the skew of rho's estimate,
cut at 0, is beyond two moments; step 22 averages over rho instead, which replaced this variance). Options considered:

- Morris's k - 3 for G - 1: up to 1.3 points more coverage in the simulations above, and no answer under 4 groups;
  not taken, Fisher's form holds from 2 groups on.
- The jackknife of (m, rho) over the groups (each left out in turn; Jiang, Lahiri and Wan 2002 for the mean squared
  error of empirical Bayes predictors): it finds Var(rho) about 1.5 times Fisher's, yet covers no better (91.8 % and
  90.9 % against 92.3 % and 91.2 % in two simulations in Python), and needs a second step of window sums.
- A floor on rho (Morris caps his B below 1 so that rho is never 0): it would change the shrunk value itself.
- A parametric bootstrap of the prior: refitted per replicate, not one statement.

**A shrunk inside a formula.** A formula of one shrunk(x, n) and numbers under +, -, *, / (`100 * shrunk(...)`,
`1 - shrunk(...)`, `1 / shrunk(...)`) is monotone in the rate (each operation with a number keeps or flips the
direction), so its interval is the formula at the rate's two ends, the smaller low: quantiles carry exactly through a
monotone function. Where the rate is in a denominator, the denominator must keep its sign between the two ends (1 /
(rate - 0.01) where the interval holds 0.01: empty). Any other formula of a shrunk, with a measure beside it
(`shrunk(...) * orders`), a second shrunk (`shrunk(a, n) - shrunk(b, n)`; step 22 builds the sum and the difference) or a
function (`round`), has none, with the note: a posterior's interval does not combine with a sampling interval.

Tests (`tests/test_noise_shrunk.py`): each row's interval against the moments and the matched Beta's quantiles by hand
(SciPy's beta.ppf); the formulas' intervals against the rate's ends mapped by hand, a pole's rows empty; the notes of the
formulas without one; the two simulations (50 groups, 8 small groups: the latter fails with the prior taken as known).

## Step 15: the noise of a trim's or a cap's threshold

A trim leaves out the entities whose score (their total of the ranking measure in the group) is above the q-quantile Q
of the scores; a cap brings them down to Q. Q is read from the same draw as the rest, so it moves with it: an interval
that takes it as given is too narrow. An independent review (20 Dec 2026, against Yuen 1974 and Charette 2025, eq. 7)
simulated customers with lognormal(0, 1) revenue, 300 per data set, and found 87.7 % of the 95 % intervals of
`arppu@t5` (the mean kept under the 0.95 quantile) and 86.8 % of `arppu@c5` (capped at it) holding the truth, against
92.2 % for `arppu` itself. The bootstrap did no better (88.3 %): its replicates kept the threshold of the data.

**The influence of the threshold.** A total of an instance under a top trim is X = sum_e x_e 1{s_e <= Q}, Q the
q-quantile of the scores. Under the Poisson model of the entities (this design's model), adding an entity at score s0
moves Q by (q - 1{s0 <= Q}) / (n f(Q)) (the sample quantile's influence; Serfling 1980, 2.5), n f(Q) the scores per
unit of score at Q, and X by its slope along Q times that. So each entity's component gets

    x_e 1{kept} + c (p - 1{s_e <= Q})                       (a trim)
    x_e min(1, Q / s_e) + G S (p - 1{s_e <= Q})             (a cap)

summed over the entity's scores in the group (one per side when a comparison pools the threshold, step 17), with:

- p: the share of the scores at or below Q (q up to a rank; the corrections then sum to 0 in a cell, so a replicate
  of the bootstrap is centred where the value is);
- for a trim, c = the slope of X along Q over n f(Q): the instance's mean value at the threshold among the group's
  entities. No density is needed. For the ranking measure itself (x_e = s_e) c = Q: each kept entity counts as itself
  less (1 - p) Q and each trimmed one as p Q, the winsorized sample centred, and the variance of a trimmed mean
  becomes Yuen's, sum (w_e - mean w)^2 / h^2 (h the kept entities; Yuen's h (h - 1) is the n / (n - 1) of the Poisson
  model, above). For a count of the entity (`buyers@no_whales`) c = 1. For another measure (`orders@no_whales`) c is
  read by a local linear fit of x on the score over the own side's kept entities nearest Q (the band below), at Q:
  exact for x = s and x = 1, a fit for anything else;
- for a cap, G = sum over the capped entities of x_e / s_e (their number, for the ranking measure itself) and
  S = 1 / (n f(Q)) the spacing of the scores at Q: the winsorized mean's influence holds the density at Q, the trimmed
  mean's does not;
- a bottom quantile the same with the sign turned (Q_L, p_L the share below it); `drop_largest` (a fixed number left out)
  with p = 1 and c read at the highest score kept (step 31; before, with p the kept share).

**The band.** The spacing S is Siddiqui's estimate: the range of the scores whose rank r is within the bandwidth of
Q's rank c = 1 + q (n - 1), over the ranks they span; the bandwidth Hall and Sheather's, K n^(2/3) ranks with
K^3 = z^2 1.5 phi(Phi^-1(q))^2 / (2 Phi^-1(q)^2 + 1), z = 1.96 (Koenker, *Quantile Regression*, 2005, 3.4), at least
the ranks around c. Written |r - c|^3 <= K^3 n^2, no power function on any database. A trim's c reads the kept
entities within the same bandwidth below Q (above Q_L), `drop_largest` that of the 0.99 quantile.

**The statement.** The corrections are rows added to the part's reading per (keys, entity) (`<p>_e`: its rows as before,
`<p>_e0`, UNION ALL a row per cell and scored entity): `<p>_e_k` the scores of each group with their flags (above,
below, in a band) and ranks, `<p>_e_g` each group's p, band sums and spacing, `<p>_e_c` each cell's sums over the band
entities (x, and x times the score's distance to Q). The delta method, the bootstrap and a difference's influence read the
reading as before, so all three count the threshold. Under the bootstrap each replicate then moves the threshold by its
entities' pull on it, to first order, instead of ranking them again: ranking them per replicate would sort each group's
scores R times and compute every trimmed instance again over them, R times the trimmed part's cost; the linear
replicate gives the same variance at no more than the delta method's.

Coverage of the 95 % interval (a simulation; lognormal(0, 1) revenue of 300
customers, one order each, 800 data sets, by the delta method):

| measure | before | after |
|---|---|---|
| `arppu@t5` (trimmed at the 0.95 quantile) | 87.4 % (width 0.252) | 93.8 % (0.321) |
| `arppu@c5` (capped at it) | 86.8 % (0.305) | 94.3 % (0.409) |
| `arppu` (untrimmed, for scale) | 92.2 % (0.465) | 92.2 % (0.465) |
| the Poisson bootstrap, 200 replicates, 300 data sets: `arppu@t5`, `arppu@c5`, `arppu` | 88.0 %, 88.3 %, - | 93.0 %, 93.7 %, 92.0 % |

The trimmed and capped means now hold the truth as often as the plain mean does, or more: what remains below 95 %
at n = 300 is the skew of lognormal totals, which the untrimmed mean shares (the normal interval of a skewed mean).

Options considered:

- Yuen's variance scaled by the kept share for a cap as well (s_w^2 (n - 1) / (h (h - 1))): 89 % in the simulation
  above. The winsorized mean's influence has the density term; scaling cannot give it.
- The spacing from the scores below Q only (one side, no reach into a gap above it): 92 % at n = 300, 94 % at 3 000.
  Both sides (built) give 95 %; where the scores have a gap above Q (the shop's French whales, 4 of 127 customers far
  above the rest), the spacing is large and so is the interval: a few more whales in another draw would move Q into
  the gap, and the interval says so.
- Ranking the entities again in each replicate of the bootstrap: R sorts of each group's scores and every trimmed
  instance computed again per replicate; not built for a total (above), built in step 20 for what the pull cannot give.
- A note only ("the threshold's noise is not counted"): the review's minimum; the interval would still claim 95 % at
  88 %, and `WITHIN_NOISE` would still be read off it.

Not counted, with the reason in `NOISE`: a trim or a cap per a dimension (`per: order`: its units are the dimension's
values, not the entities the interval draws), and a quantile, a minimum, a maximum, a standard deviation or a distinct
count of the rows a trim keeps: by the delta method both have no interval now, where they had one that took the threshold
as given; by the bootstrap both have one since step 20, which ranks again (a minimum and a maximum none: step 23).

Tests (`tests/test_noise_thresholds.py`, `thresholds_ref.py`): each trim (top, both ends, `drop_largest`; the ranking measure,
a count of the entity, a count of rows) and cap (a total, a ratio over every customer, a capped count, windows) by
country, month and window against the formulas computed in Python from each customer's totals; a trimmed mean against
Yuen's winsorized variance; a winsorized mean against its influence with Siddiqui's spacing.

## Step 16: an interval kept within the measure's range (built 20 Dec 2026)

The delta method's interval is the value plus or minus z standard errors: symmetric, so for a total of a few large
values it passes below 0 (a week's revenue of 37 customers, -4 920 to 55 597 in the review of 20 Dec 2026) and for a
relative change below -1. Such a bound says that a total that cannot be negative might be. Decided (20 Dec 2026): clip the bound at the measure's range and say so; the interval is approximate in those rows.

- A measure cannot be negative when each of its instances cannot: a `count` or a `count_distinct`, or a `sum` (`avg`,
  a quantile, `min`, `max`) of a base measure marked `never_negative: true` (the model's key), or found so by the data
  profile (the least value of a plain `expr` of the fact's columns, read when the engine is made: none below 0), or a
  nested aggregate of such; and its formula keeps the sign: `+`, `*`, `/`, `nullif`, `coalesce`, `CASE`'s branches,
  `CAST`. A `-` never does, nor a number below 0. Nothing else is clipped: the model and the data say nothing of it.
- Its low bound is max(low, 0); `@relative_change` of such a measure, (N - T) / nullif(T, 0), max(low, -1). The high bound is
  left as it is (the value plus z standard errors). `@delta` is not clipped: a difference can be negative.
- `NOISE` names the measures kept in range; `engine.run` adds `INTERVAL_CLIPPED` with the rows whose low bound sits at
  the bound while the value does not (a normal interval does not end exactly there).
- Not for the bootstrap: each replicate's value is the measure's own, in range by itself; nor shrunk's credible
  interval (a Beta's quantiles, within 0 and 1).

The log-scale interval (the delta method on log X, exp of its bounds; for a ratio, log N - log T) stays in range by
itself and is asymmetric as the sampling distribution of a skewed total is: the more exact option, step 18.

Tests (`tests/test_noise_range.py`): a marked sum, an unmarked one and a count by month against the bounds computed by
hand; `@relative_change` at -1 against the delta method by customer, `@delta` not clipped; the profile's mark (a plain sum, not a
sum of `amount - 60`); the bootstrap not clipped; the key refused on a count, a distinct count and a formula.

## Step 17: one threshold for both sides of a comparison

The review of 20 Dec 2026 compared two independent months of one population (an A/A comparison; 20 % buyers,
exponential spend with a 3 % Pareto tail, the reviewer's ww.py) capped at the 0.995 and 0.999 quantiles: each side
capped at its own quantile, a 90 % test called a change 15.9 % and 17.7 % of the time; at one quantile of both sides
together (Wang and Burke 2019), close to its level. Decided: in `@delta` and `@relative_change` a trim's or a cap's threshold is read over both sides' scores
(SEMANTICS 6); a plain breakdown keeps each row's own.

Built: a ranking instance in a comparison carries the other side's shift (`Inst.pool`); the statement writes both
sides' scores first, then each side's outliers with the quantile over `<x0>s UNION ALL <x1>s` of its group. The
threshold's noise (step 15) is read over the same pooled scores: each entity pulls the one threshold once per side it
is scored on, p is the pooled share at or below Q, a trim's slope is its own side's sum at Q over the pooled band, and a
cap's spacing is that of the pooled scores. The two sides' readings then carry each entity's pull on the same Q, and
the delta method's covariance of the two sides holds it.

A nested measure's sides are inner statements, one each (22 Dec 2026): the other side's scores are written there too
(`Trims.scored`: ranked for the threshold, no instance is cut by it), and a trim in the measure's own formula finds the
other side's shift on the nested instance (`Inst.pool`). The threshold's own noise in the interval of
a nested measure: steps 20 and 26.

A/A comparisons through the engine (4 000 buyers a month, revenue@cap@delta(-1, month)
at 90 %, 800 data sets; buyers only are scored, so the platform's 0.995 and 0.999 of every user are 0.975 and 0.995 of
the buyers):

| cap at | before (own thresholds, threshold taken as given) | own thresholds, threshold's noise counted (step 15) | one threshold (built) |
|---|---|---|---|
| 0.975 of the buyers | 13.0 % | 9.6 % | 9.0 % |
| 0.995 of the buyers | 15.0 % | 7.1 % | 9.4 % |

(Each month's buyers a Poisson count of mean 4 000, the design's model of entities; with exactly 4 000 a month the
Poisson model's variance, which counts the number of buyers drawn too, is wider than the draw's, and every column is
lower: 5.9, 3.9 and 2.4 %, 10.7, 3.1 and 3.1 %.) Counting the threshold's noise alone already brings each side's own
cut to the level or below it, as it widens the interval; one threshold brings both levels near 10 %, and the value it
compares no longer holds the chance between two cuts.

`drop_largest` keeps each side's own k (a number of entities, not a value), and so does a trim `per` a dimension.

Tests (`tests/test_trim_pooled.py`): both sides' values by month on the shop against the pooled quantile computed in
Python, the measure asked alone against its own; the interval of a pooled trim and cap against each customer's two
components (step 15's formulas over the pooled scores); `drop_largest` unpooled.

## Step 18: the interval on the log scale

`intervals: {scale: log}`, an option of the delta method (not the default). A measure with a
lowest value b (step 16's: 0 for one that cannot be negative, -1 for `@relative_change` of one) is X = b + W, W >= 0. By the
delta method on ln W, d ln W = dW / W, so the standard error of ln W is se(X) / W whatever the formula: for a ratio
N / T, d ln(N / T) = dN / N - dT / T, the slopes of ln N - ln T; for `@relative_change`, (N - T) / T = N / T - 1, those of
ln(N / T). The interval on that scale, exp of its ends, is

    b + W exp(-h / W), b + W exp(h / W),    h = z se(X), the normal interval's half-width,

so it takes no moment the normal interval does not read: only the two ends change. Never at or below b (nothing to clip,
no `INTERVAL_CLIPPED`), the longer side upwards. Where W is 0 there is no logarithm: the value at both ends (V is 0
too: no unit adds anything). The exponent is kept below 300, so that a value next to its bound beside a wide interval
does not overflow a DOUBLE. A measure without a lowest value (a difference, a sum nothing says cannot be negative)
keeps the normal interval, and `NOISE` says which is which. Refused with `bootstrap` (the replicates' own values are in
the measure's range already), in a difference and `mix_rate` (their parts are differences) and with an experiment.

What it is worth (`bench/noise_coverage.py log`: a Poisson(λ) number of entities, 4 000 runs, how many of 100 intervals at
95 % hold the truth; normal, then log):

| amounts, λ | a total | a mean per entity | the change of a total |
|---|---|---|---|
| lognormal(0, 1), 10 | 82.3, 89.5 | 76.9, 79.7 | 85.8, 90.2 |
| lognormal(0, 1), 30 | 88.9, 92.3 | 86.9, 89.1 | 90.8, 93.0 |
| lognormal(0, 1), 100 | 91.9, 92.6 | 90.9, 91.9 | 93.1, 94.0 |
| lognormal(0, 1), 300 | 93.9, 94.1 | 93.2, 93.3 | 94.0, 94.4 |
| lognormal(0, 1.5), 10 | 70.8, 79.4 | 66.0, 71.1 | 80.7, 83.3 |
| lognormal(0, 1.5), 100 | 86.8, 89.3 | 84.5, 87.0 | 90.5, 91.8 |
| exponential, 10 | 87.1, 91.9 | 85.0, 87.0 | 88.1, 92.0 |
| exponential, 30 | 92.6, 94.1 | 91.7, 92.7 | 92.4, 94.2 |
| a count, 10 | 92.8, 96.5 | - | 91.0, 96.2 |
| a count, 30 | 93.0, 94.2 | - | 94.8, 95.8 |

Nearer the level everywhere below 100 entities, the same from 300 up. It does not mend what neither scale can: a few
values from a heavy tail do not show it (lognormal(0, 1.5) at 100 entities stays below 90 %), so `NOISE` says that a row
of few entities with a few large values among them has an interval short of its level on this scale too.

Tests (`tests/test_noise_log.py`): a total, an average order and a change by hand from each customer's totals (the last
two by their own derivation, ln N - ln T); an unmarked sum and `@delta` on the normal scale; a row of 0; the refusals;
600 simulated totals of a Poisson(30) number of lognormal amounts, held more often than by the normal interval.

## Step 19: an instance an inner statement counts

A nested measure over a formula, over a window, per several keys, or with another aggregate than a sum or an average, and
a measure of another anchor, are values of an inner statement: the answer holds no unit of theirs. The inner statement
is asked again for its units (`statement_groups.py`), as a difference asks its steps: as an influence statement (step 5:
each unit's pull IF_ug on group g's value) or a replicates statement (step 12: group g's value X_gr in replicate r,
the same units with the same weights, for the weights come from the units' keys).

- **The bootstrap**: per row and replicate, the aggregate of the X_gr over the groups. A group none of whose units is
  drawn is absent from the replicate, as it would be from another draw: a group of 0 would be the least of every
  replicate. Under an average of totals it counts 0, over the answer's number of groups G, as by the delta method. Under a
  sum or an average of a formula the groups drawn weigh for it (step 24).
- **The delta method**: a sum or an average of the groups' values, sum_g h_g X_g (h_g = 1 or 1 / G), has the unit's pull
  sum_g h_g IF_ug, so an entity of several groups is one draw; V = sum_u (sum_g h_g IF_ug)^2. The pull on a formula of a
  small group is raised first (step 24).
- **A minimum, a maximum, a median or another quantile, a standard deviation**: none, by either method (below).
- **A count of the groups**, by either method: the group g is there while one of its n_g units is. Under the Poisson
  model Var(1{n_g > 0}) = e^-l (1 - e^-l), l = E n_g, and E 1{n_g = 1} = l e^-l >= e^-l (1 - e^-l) since 1 - e^-l <= l. So
  the number of the groups with one unit is above the variance on average, never below. Units alone in several groups
  take all of them away together (under a trim the units kept with rows there, its threshold taken as given, which
  `NOISE` says): x_u = the groups u is alone in, V = sum_u x_u^2. A replicate only loses groups, so its
  own count lies below the value: the replicates add sum_u (w_ur - 1) x_u to it instead.
- **A group within one entity** (`per: [entity, month]`): the entities' own values, as in step 7.
- **Another anchor**: the inner statement's influences (replicates) as they are, one value a row.

A difference reads the same units and replicates, so its start, parts and end of such a measure have their intervals too.

What the bootstrap is worth for the other aggregates of the groups (`bench/noise_coverage.py groups`: groups of a
Poisson(n) number of entities, exponential amounts, 1 000 runs; how many of 100 intervals at 95 % hold the true one),
by how far apart the groups' expected values are, in standard errors of one of them:

| groups of entities, apart | min | 0.25 quantile | median | 0.9 quantile | max | stddev |
|---|---|---|---|---|---|---|
| 3 of 100, equal | 67 | 82 | 98 | 82 | 78 | 0 |
| 3 of 100, 1 | 91 | 92 | 98 | 96 | 96 | 93 |
| 3 of 100, 3 | 95 | 94 | 97 | 96 | 96 | 97 |
| 30 of 100, equal | 0 | 1 | 99 | 0 | 0 | 0 |
| 30 of 100, 1 | 92 | 96 | 96 | 98 | 51 | 68 |
| 30 of 100, 3 | 96 | 96 | 96 | 99 | 65 | 80 |
| 90 of 100, 1 | 91 | 95 | 91 | 96 | 0 | 31 |
| 30 of 30, 1 | 85 | 84 | 81 | 93 | 22 | 40 |
| 90 of 30, 1 | 85 | 51 | 37 | 75 | 0 | 3 |
| 30 of 10, 1 | 54 | 26 | 47 | 84 | 8 | 14 |

The least of groups that differ by chance is the luckiest one, below the true least, and every replicate picks its own
luckiest: the interval lies to one side. No resampling mends it (the bootstrap of an extreme fails, Bickel and Freedman
1981). A quantile off the middle and a standard deviation fail alike: the draw's noise spreads the groups' values, and a
replicate spreads them again. First these had their interval with a note; since a number stated at 95 % that holds the
truth 0 % of the time is wrong whatever stands beside it, they have none (22 Dec 2026).

Nor do the data tell the cells where it would hold (`apart`: the least of the groups; how many of 1 000 draws a rule
passes, and how many of 100 of those hold the truth; `-` none passes):

| groups of entities, apart | every draw | one group the least in 99 % of the replicates | in every one | 3 errors of the difference below the next | 4 errors |
|---|---|---|---|---|---|
| 3 of 100, 1 | 91 | 26, 35 | 8, 0 | 3, 33 | 0, - |
| 3 of 100, 2 | 94 | 124, 74 | 51, 59 | 20, 30 | 0, - |
| 3 of 100, 3 | 95 | 281, 86 | 136, 78 | 66, 67 | 5, 20 |
| 3 of 100, 6 | 94 | 770, 94 | 587, 93 | 417, 90 | 75, 69 |
| 30 of 100, 3 | 96 | 283, 88 | 144, 81 | 49, 57 | 3, 0 |
| 30 of 10, 10 | 86 | 19, 53 | 0, - | 0, - | 0, - |

A rule on the gap found picks the draws where the least came out low by chance, those whose interval misses: the
stricter it is, the fewer of the cells it passes hold the truth, unless the groups are truly so far apart that every
draw holds it. Whether they are is what is not known.

The median holds 91 to 99 % of the time where a group has more entities than there are groups, and far less where it has as
many or fewer (each group's value is skewed, a little to one side of its expected one, and the median of many groups is
narrow enough to show it; with lognormal(0, 1) amounts 30 of 10 hold 33 to 71, 90 of 30 21 to 65). It had its interval
with these numbers in `NOISE`; step 23 looked for a rule on the sizes and found none, so it has none now.

The count of 200 groups of 0.5, 1, 2 and 4 entities on average is held 97 to 100 % of the time by the units alone in their
group, 0 % by the replicates' own counts (`group_counts`).

Without an interval, with the reason: the count of the groups of a measure that reads other rows than the group's
(`x / x@total`: a unit alone in the group is not told), and, by the delta method, the aggregates above; a count under
`sample`, which has no value.

Tests (`tests/test_noise_groups.py`): both ends of the least, the largest, a high quantile and the spread of the groups
empty by either method, with the reason; the median and an average of a formula by country and day per replicate
in Python, the absent groups left out; a difference's ends against the requests' own; each customer's pulls summed over the groups; the count by both methods; a
measure of another anchor by both; coverage on 400 simulated runs.

## Step 20: the outliers ranked again in each replicate

Step 15 moves a threshold by each entity's pull, to first order. That gives a total its interval and says nothing of
which rows stay, which a median of the rows a trim keeps needs; nor does it hold for a
trim `per` a dimension, whose units are not the entities drawn. Under the bootstrap those measures now rank again in
every replicate (`builder/reranked.py`):

- a ranked unit is there as often as it is drawn: an entity w_er times. A value of the trim's `per` dimension that belongs
  to one entity (an order) goes with it: w_er copies, each with its own score. Where some value holds rows of two
  entities (a channel) each value is there once, its score the replicate's total, sum_e w_er s_ue. The data says which;
- the threshold is the quantile of the replicate's scores, a unit's score as many times as it is there (both sides' of a
  comparison: step 17); `drop_largest` leaves out the n highest copies;
- a row counts w_er f times, f its unit's factor: 0 left out, 1 kept, threshold / score for one capped (its value times
  f); the measure is its aggregate over those.

Read so: a trim or a cap `per` a dimension (any aggregate), a quantile or a standard deviation of the rows a trim keeps
(a distinct count of them until step 27), and any trimmed measure inside a nested measure's groups, where a few entities
move the threshold further than its pull says. A total trimmed by the entity stays with step 15, which costs no sort. The
two agree (`bench/noise_coverage.py trims`, below).

How many of 100 intervals at 95 % hold the statistic's mean (1 000 runs, 200 replicates):

| amounts, entities, quantile | total: the pull, ranked again | the width of the second over the first's | median, ranked again |
|---|---|---|---|
| lognormal(0, 1), 50, 0.9 | 94.1, 96.6 | 1.18 | 96.1 |
| lognormal(0, 1), 50, 0.99 | 93.4, 95.8 | 1.19 | 95.6 |
| lognormal(0, 1), 200, 0.9 | 93.5, 94.7 | 1.04 | 93.7 |
| lognormal(0, 1), 200, 0.99 | 94.6, 95.2 | 1.13 | 94.1 |
| lognormal(0, 1), 1000, 0.9 | 95.8, 95.8 | 1.01 | 95.4 |
| lognormal(0, 1), 1000, 0.99 | 95.4, 96.0 | 1.02 | 96.2 |
| lognormal(0, 1.5), 50, 0.9 | 93.3, 96.3 | 1.30 | 96.4 |
| lognormal(0, 1.5), 50, 0.99 | 90.7, 95.4 | 1.29 | 95.4 |
| lognormal(0, 1.5), 200, 0.9 | 93.5, 94.2 | 1.06 | 93.9 |
| lognormal(0, 1.5), 200, 0.99 | 93.6, 96.8 | 1.39 | 94.1 |
| lognormal(0, 1.5), 1000, 0.9 | 95.6, 95.5 | 1.01 | 95.5 |
| lognormal(0, 1.5), 1000, 0.99 | 94.5, 95.7 | 1.05 | 96.0 |
| exponential, 50, 0.9 | 91.5, 94.8 | 1.13 | 95.7 |
| exponential, 50, 0.99 | 91.3, 95.2 | 1.13 | 94.8 |
| exponential, 200, 0.9 | 95.2, 96.3 | 1.03 | 96.3 |
| exponential, 200, 0.99 | 95.9, 96.2 | 1.05 | 95.3 |
| exponential, 1000, 0.9 | 94.1, 94.4 | 1.01 | 94.9 |
| exponential, 1000, 0.99 | 95.0, 94.8 | 1.01 | 94.3 |

With thousands of entities the same; with fifty the ranking is up to a third wider and nearer the level. The pull stays
the answer for a total: it is within 2 points of the level from 200 entities on.

The cost is R sorts of the scores and, for a quantile, of the values: what the bootstrap of a median costs already.

By the delta method these measures have none, and `NOISE` names the bootstrap. Neither method gives one to a trim `per` a
dimension inside each entity's own value (a nested measure per entity: the rank is taken within the value), over a
window over dates, or to a quantile of the entities' values of a formula with a part of it capped.

A nested measure of a formula under a trim by the entity (`avg_aov@no_whales`) had an interval that took the threshold as
given, while `NOISE` said that its noise was counted: the entities' scores are now read by an inner statement, and step
15 corrects the components.

Tests (`tests/test_noise_reranked.py`): sixteen measures per month and replicate in Python (the rows with their
customers' weights, the scores as drawn, the threshold, the measure of what stays), each unlike the same with the answer's
threshold kept; a comparison's pooled threshold; the nested formula against `thresholds_ref.py`; 400 simulated runs of
orders trimmed at their 0.9 quantile, whose mean and median are known in closed form.

## Step 21: a forecast, a projection and a survival curve fitted again in each replicate

`forecast`, `projected`, `survival` of a running value and `expected` are computed in steps of their own over the answer's
rows: window sums, a method chosen, a chain along the steps of life. Under the bootstrap those steps are written once
more, by the same code (`statement_tail.rows_again`), over the rows of every replicate: `ba` holds the answer's rows R
times, each measure its value in the replicate, the replicate's number a key every window, series and chain restarts on;
`be` each formula's value per row and replicate, whose order statistics are the interval (`builder/refitted.py`). So a
replicate has its own line, its own smoothing factor, its own method where `auto` chooses, its own development factors.

What the interval holds: how far the fitted value would move with another draw of the entities. It is not the interval of
the value to come, which also moves by itself: `forecast_low` and `forecast_high` (`projected_low`, `projected_high`)
bound that one. `NOISE` says so for each such measure. A total row of `projected` is the sum of its rows' estimates, which
the replicates are not summed for: it has none, and `NOISE` says that.

**Not built: a score and a backtest** (`zscore`, `anomaly`, `expected_low`, `expected_high`, `backtest_mae` and the others;
decided). They measure how far values lie from what was expected, in units of the values' own spread. The
replicate of a week is the week's value, noise and all, plus the draw's noise again: where the spread of the weeks is the
draw's, a replicate's weeks spread by sqrt(2) more, its scores are 0.7 of the answer's and its backtest's errors 1.4 of
them. The interval lies to one side of the number it is given for (`bench/noise_coverage.py scores`: eight weeks of a
Poisson(100) number of exponential amounts, then one raised by some standard errors; the replicates' median over the value,
and how many of 100 intervals at 95 % hold the statistic's mean):

| the week raised by | zscore(x, 8) | backtest_mae of the mean of four weeks |
|---|---|---|
| 3 standard errors | 0.70, 88 | 1.38, 98 |
| 6 | 0.71, 86 | 1.38, 98 |
| 12 | 0.71, 84 | 1.38, 98 |

A score's holds it under 90 % of the time, a backtest's only by its width. Nor is it missed: a score is itself the
comparison with the noise that an interval would make. `NOISE` gives the reason.

Cost: the windows over R times the answer's rows, as step 8's.

Tests (`tests/test_noise_refitted.py`): for each replicate a shop is built where a customer of weight w is w customers, and asked
for the plain number: the interval's ends are the order statistics of those answers (lines, Holt, a chosen factor and
method, moving averages, expected values, projections, curves); the reasons; 400 simulated runs of a line's value two weeks on.

## Step 22: the posterior of rho in shrunk's interval, and two shrunk rates

Step 14 adds the error of rho to first order around its estimate. With few groups the estimate is often cut at 0 and its
distribution is skewed, which a slope and a variance do not hold: 89 to 92 % at 95 % with 8 small groups, and 89 % with 20
groups whose rates hardly differ. Now the posterior is averaged over what rho can be.

**The density of rho.** Let c = 1 + (n0 - 1) rho, the factor by which the groups' rates spread beyond their binomial noise,
from 1 (rho = 0) to n0 (rho = 1), n0 = (N - sum n^2 / N) / (G - 1). To the accuracy of the method of moments
T = S / (m (1 - m)) is c times a chi-squared of G - 1 degrees of freedom, so its likelihood is c^(-(G-1)/2) e^(-T / (2 c)).
With the prior c^(-1/2) dc the density of u = ln c on [0, ln n0] is

    f(u) = exp(-u (G - 2) / 2 - T e^-u / 2),

log-concave with its mode at ln(T / (G - 2)) (kept within the range). It is summed at 60 points, the middles of equal parts
of the range, or of 8 standard deviations around the mode where that is shorter. Given rho, step 14's mean mu(rho) and variance
V(rho) (the posterior Beta's, plus the pooled rate's error); over f

    mu = E mu(rho),   V = E [V(rho) + mu(rho)^2] - mu^2,

and the interval is the Beta of that mean and variance, on step 9's grid as before. The value shown stays the shrunk
rate at the estimate of rho (the measure does not change under `intervals`); where it falls outside the interval (0.4 % of
simulated rows) the end is moved to it. Where no group has a success (m = 0; or m = 1) nothing tells rho: the interval is Jeffreys' for
one rate, Beta(X + 1/2, N - X + 1/2)'s; it was the point 0.

The prior was chosen by simulation among c^0, c^(-1/2), c^(-1) and the uniform in the shrinkage factor (Morris 1983, Christiansen
and Morris 1997 take that one for the normal case): over 2 to 50 groups the 95 % intervals hold 93.2 to 97.6 %, 93.3 to 97.4 %,
92.8 to 97.1 % and 91.0 to 96.7 %; step 14's 89.2 to 96.1 %.

**Two shrunk rates.** y = a p1 + b p2 + k, a sum or a difference of two shrunk rates each times a number
(`shrunk(bought, n) - shrunk(returned, n)`, `@delta` of a shrunk rate against its own a month before), by the method of
variance estimates recovery (Zou and Donner 2008): with (l_i, u_i) the rates' own intervals,

    low = y - sqrt(d1^2 + d2^2 + 2 r d1 d2),   high the same upwards,

d_i the distance the rate's end that moves y down moves it. It keeps the intervals' own asymmetry, which a normal interval of
the difference would not. r is the correlation of the two rates' errors, turned so that it widens. Rates of
different trials (another month, another n) have r = 0. Two rates of the same n are two outcomes of the same trials, whose
correlation the answer does not hold: a visit that bought may never complain, or always. r is then the furthest it can be
(Fréchet's bounds of P(both)): for a difference sqrt(min(o1 o2, 1 / (o1 o2))), o = p / (1 - p); for a sum the
same with 1 - p2 for p2. At small rates the bound is small (rates of 5 %: r = 0.05), at rates near a half it is near 1.

A product or a ratio of two, and a shrunk beside another measure, still have none (`NOISE` says it): their posteriors do not
combine by their ends. The interval is the posterior's by either method, so a shrunk rate has one under `bootstrap` too.
None in a difference, whose parts are the entities' pulls (a posterior has none), under `sample`, or in the merged row of `min_group`.

How many of 100 intervals at 95 % hold the truth (`bench/noise_coverage.py shrunk`: 6 000 rows a line):

| groups, their rates, their trials | one rate | a difference: other trials | the same trials: as independent, with the bound |
|---|---|---|---|
| 3, Beta(2, 18), 5-200 | 95.2 | 94.8 | 93.8, 94.7 |
| 3, Beta(1, 9), 5-30 | 93.6 | 91.3 | 91.1, 91.8 |
| 3, Beta(1, 60), 20-300 | 93.0 | 90.5 | 91.3, 91.3 |
| 3, Beta(5, 5), 5-30 | 96.1 | 95.5 | 90.0, 95.5 |
| 5, Beta(2, 18), 5-200 | 94.5 | 94.7 | 93.2, 94.2 |
| 5, Beta(1, 9), 5-30 | 94.5 | 92.7 | 91.7, 92.8 |
| 5, Beta(1, 60), 20-300 | 94.0 | 92.2 | 92.2, 92.3 |
| 5, Beta(5, 5), 5-30 | 95.5 | 96.0 | 89.4, 95.4 |
| 8, Beta(2, 18), 5-200 | 94.1 | 93.7 | 93.2, 94.1 |
| 8, Beta(1, 9), 5-30 | 94.0 | 92.7 | 91.8, 92.7 |
| 8, Beta(1, 60), 20-300 | 93.6 | 92.8 | 92.5, 92.6 |
| 8, Beta(5, 5), 5-30 | 94.5 | 95.3 | 88.1, 95.3 |
| 20, Beta(2, 18), 5-200 | 94.1 | 93.7 | 92.8, 93.7 |
| 20, Beta(1, 9), 5-30 | 92.7 | 93.1 | 92.2, 93.2 |
| 20, Beta(1, 60), 20-300 | 93.3 | 92.8 | 92.7, 92.8 |
| 20, Beta(5, 5), 5-30 | 94.5 | 93.6 | 87.1, 94.1 |
| 50, Beta(2, 18), 5-200 | 94.7 | 94.8 | 93.5, 94.6 |
| 50, Beta(1, 9), 5-30 | 94.1 | 93.8 | 93.0, 93.9 |
| 50, Beta(1, 60), 20-300 | 94.2 | 93.8 | 94.1, 94.2 |
| 50, Beta(5, 5), 5-30 | 94.1 | 94.3 | 86.0, 93.3 |

The lowest, 90.5, is three groups of rates near 1.6 %, whose counts are mostly 0 to 5.
Two outcomes of the same trials taken as independent fall to 86 at rates near a half.

A statement with one shrunk rate and its interval plans in 0.3 s and runs in 0.2 s on the shop, with a difference of two in 0.8 s and 0.6 s.

Options considered: a parametric bootstrap of the prior (not one statement); the two rates' joint posterior (needs the count
of the trials with both outcomes, which the formula does not name).

Tests (`tests/test_noise_shrunk.py`): each row's interval against the average over rho by SciPy's quadrature (the 60 points are
within 6e-5 of it) and SciPy's beta.ppf; two rates of the same trials and of two months by hand; groups without a success; the reasons;
simulations of 50, 8 and 3 groups, and of a difference of two outcomes of the same visits.

## Step 23: no interval at the edge of the values

**A minimum and a maximum** of rows, or of the entities' values, have no interval by either method, in any shape: plain,
filtered, after a trim or a cap, in a window or a shift, under another anchor, inside a formula, a calculation over the
answer's rows or a forecast. Step 3 gave them one before. No replicate holds a value beyond the last one found, so
where the truth lies further the interval cannot reach it, and it does lie further: the expected maximum is above the one
found in more than half of the draws of such amounts (Bickel and Freedman 1981: the bootstrap of an extreme fails at any size). How many of
100 intervals at 95 % hold the statistic's mean (`bench/noise_coverage.py extremes`, 1 000 runs):

| amounts, rows | min | max |
|---|---|---|
| exponential, 30 | 61 | 40 |
| exponential, 100 | 63 | 41 |
| exponential, 1000 | 60 | 44 |
| lognormal(0, 1.5), 30 | 59 | 30 |
| lognormal(0, 1.5), 100 | 57 | 32 |
| lognormal(0, 1.5), 1000 | 55 | 32 |

(For exponential amounts the theory says the same: the interval runs from the fourth value from the end to the last one, and the
expected maximum lies above the last one with the probability exp(-exp(-0.577)) = 0.57 for many rows, the expected minimum below
the first with 1 / e = 0.37.)

`NOISE` says why. What reads the ends: `WITHIN_NOISE` (of a request, a difference, an experiment) counts the rows with both ends,
so such a comparison is called neither within the noise nor beyond it; a difference keeps its numbers with empty ends, and
`DIFFERENCE_NOISE` names them; an experiment has the lift without its interval; `having` reads values, never ends; `drivers`,
`drivers_tree` and `mix_rate` refuse a minimum or a maximum before any interval; `forecast_low` and `forecast_high`, the line's
own band, are not the bootstrap's and stay.

**A quantile** near the last value found has the same fault in part: the truth lies beyond every value found with the
probability q^n of n rows. What matters is how many entities are expected beyond the quantile, E min(q, 1 - q), and hardly the
values: exponential, lognormal and Pareto amounts agree within the simulation's error. E is the effective number of entities among the
cell's rows, Kish's (sum m)^2 / sum m^2, m an entity's rows there: 5 rows each is as one each, but one entity of half
the rows leaves E below 4. How many of 100 intervals hold the quantile, by the number expected beyond it (`quantiles`: the 0.5,
0.9, 0.95 and 0.99 quantiles of 10 to 1 600 entities, lognormal(0, 1) values, 700 runs a cell; the least and the most over the
cells; "alike": the part of the logarithm's variance that is the entity's own):

| rows of an entity, alike | under 1.5 | 1.5-3 | 3-5 | 5-8 | 8-12.5 | 12.5-25 | above |
|---|---|---|---|---|---|---|---|
| one | - | 85-90 | 89-95 | 92 | 93-95 | 91-95 | 93-94 |
| five, 0.3 | - | 92-94 | 93-94 | 93 | 93-95 | 95 | 95 |
| five, 1 | - | 86-93 | 89-91 | 94 | 94-96 | 94-95 | 95 |
| geometric, mean 5, 0.2 | 89-91 | 91-93 | 90-94 | 92-94 | 93-95 | 94-95 | - |
| geometric, mean 5, 0.8 | 79-82 | 84-88 | 89-90 | 92-93 | 93-94 | 94 | - |
| Pareto of index 1.5, 0.3 | 86-92 | 90-93 | 93 | 93-94 | 92 | - | - |
| Pareto of index 1.5, 0.8 | 73-84 | 83-92 | 87-92 | 88-94 | 92 | - | - |

So the rule: a quantile has an interval in the cells where at least 8 entities are expected beyond it, E min(q, 1 - q) >= 8: a
median from 16 entities, 0.9 from 80, 0.95 from 160, 0.99 from 800. In the other cells the instance has no value in any
replicate, so both ends of each measure that reads it are empty, though the formula would give the empty value another one
(`coalesce`); a calculation over the answer's rows (`running`, `previous`, a forecast) has none in any row unless every row has
enough; an aggregate of the groups' quantiles (`avg` of a country's median) unless every group has. `NOISE` names the measures and the rule.

Where the rule is weak: numbers of rows with no finite variance (Pareto of index 1.5) whose values are mostly the entity's own.
There about 89 of 100 hold the 0.9 and the 0.95 quantile at 8 entities beyond as at 25 (four cells of 1 500 runs, 400 to 1 600
entities: 89 to 90 of the draws that pass, 92 in one): a few entities carry the rows, another draw has others, and a higher
number asked for does not mend it.

Choices made:

- The number expected, E min(q, 1 - q), not the number found beyond the quantile: a draw whose quantile came out low has more
  entities beyond it, so a rule on the number found lets in the draws that miss (of rows with geometric numbers of them, 0.99 of 200
  entities: 83 of 100 hold it, 63 of those with 8 or more found beyond).
- Counted by the rows, not as distinct entities: at 13 distinct entities beyond the quantile 88 of 100 held it.
- Empty ends, not a wider interval: an exact interval by order statistics (Clopper and Pearson 1934) needs rows drawn one by one,
  and at 0.99 of 100 rows has no upper end either.

In the statement: a CTE per such instance (`bm<n>`) with the rows of each entity counted, then (sum m)^2 / sum m^2 per cell, read
from the rows the replicates read (after the trim); the value of a replicate is a CASE over it. No sort is added.

**The median of the groups' values** (step 19) with heavier tails. The value of a group with a skewed total lies below its
expected one more often than above; the median of G groups averages the draw's noise away as 1 / sqrt(G) but not this shift, so
the size a group needs grows with G. Simulated: 3, 5, 10, 30 and 100 groups; 5, 10, 30, 100, 300 and 1 000 entities each, equal or
spread e^-1.2 to e^1.2 around it; expected values equal, 1 or 3 standard errors apart; a total and a mean per group; 1 000 runs a
cell (600 with 1 000 entities), 200 replicates. The worst cell of 100 intervals at 95 %, inside and outside the rule "the median
group has at least max(300, 30 G) entities", and the cells under 90:

| amounts, value of a group | worst cell inside (36 cells) | under 90 inside | worst outside (156 cells) | under 90 outside |
|---|---|---|---|---|
| exponential, total | 95 | 0 | 0 | 46 |
| exponential, mean | 96 | 0 | 1 | 51 |
| lognormal(0, 1.5), total | 92 | 0 | 0 | 123 |
| lognormal(0, 1.5), mean | 92 | 0 | 0 | 121 |
| Pareto(2.5), total | 96 | 0 | 2 | 35 |
| Pareto(2.5), mean | 92 | 0 | 0 | 83 |

(A cell of the rule: its draws that pass, or do not, where they are 100 or more. `group_medians` prints the cells.)

The size of the smallest group in the place of the median one admits half as many cells and is no safer. 10 G is too low
(100 groups of 1 000 lognormal amounts, equal: 76 to 82), and few groups need some hundreds too (3 of 100, 3 errors apart: 86 to 89).
100 equal groups of 3 000 are held at 92 (totals) and 91 (means).

But the sizes a median needs grow with the square of the skewness too, and that the sizes do not tell. With lognormal(0, 2) amounts the same rule
lets in cells held far below the level (equal groups, 250 to 500 runs): 3 groups of 300 at 86 and 85, 10 of 300 at 76, 30 of 900 at 67 and
63; 10 of 1 000 at 90 and 89. The more groups, the worse, for the interval narrows around a shifted value. The skewness itself is
the least known where the tail is heavy: a draw without the rare large value looks harmless. So there is a tail that breaks any
rule on sizes, and the answer is the simple one: no interval for the median of the groups either, by either method, as for
their other aggregates but a sum, an average and a count (an average of the groups' values keeps its own, by either method).
`NOISE` says why.

Tests: `tests/test_noise_extremes.py` (every shape of a minimum and a maximum by both methods, what reads the ends),
`tests/test_noise_beyond.py` (each cell against the customers counted from the raw orders; at the number and one below it; a few
customers with most of the rows; after a trim, over the groups, under another anchor, in a calculation; every database compiles).

## Step 24: a formula per group where a group has few entities

Step 19 summed the pulls on X_g, a formula of group g's totals (aov of a country's day), over the groups. Where a group holds
one to four entities both methods were wrong, for a sum of a ratio most: the interval stated at 95 % held the truth in 25 to 85 %
of the draws, and the bootstrap's could lie wholly below the value it is the interval of. Two reasons:

- **The delta method**: X_g is taken from the same m units the pulls are measured from. One alone in its group has S / N equal to
  its own ratio, a pull of 0, though the whole of X_g goes with it; the pulls of m units on a ratio are too short by (m - 1) / m
  in their squares, as deviations from a sample's own mean are.
- **The bootstrap**: a group of m units is absent from e^-m of the replicates, a total then moves by its units' weights alone, a
  ratio is lost whole: the replicates' sums have fewer groups than the answer, on average sum_g X_g (1 - e^-m).

So, for a `sum` or an `avg` of groups' values that are not totals (a sum or a count of rows, whose pulls are the units' own
parts of X_g and already hold both):

- **The delta method**. m = the units with rows in the group. m = 1: the pull is X_g for a sum, (X_g - A) / G for an average A
  of G groups (what taking the group away does). m > 1: IF_ug sqrt((m - d) / (m - 1)), d = min(1, |sum_u IF_ug| / |X_g|) (0
  where X_g = 0), then h_g as before. The pulls on a homogeneous function of degree d of the totals add up to d X_g (Euler): on a
  ratio 0, and the factor is the m / (m - 1) of a sample's variance; on a total X_g, and the factor is 1, for under the
  Poisson model a total is not measured from its own mean; between them d says how much of the value is a total. An
  entity with no rows in the group that only pulls on a trim's threshold (step 15) keeps its pull as it is and is not among the m.
- **The bootstrap**. Group g has a value in c_g of the R replicates. Where it has one, it stands for the R / c_g - 1 it has none in,
  and its values are moved so that their mean is X_g (a formula's replicates lie off its value by its curvature, G times over in
  a sum): Y_gr = X_gr - mean_r(X_gr) + X_g. A sum is sum_g Y_gr R / c_g, an average that over sum_g R / c_g of the
  groups there. A group with a value in replicates only (a trim that leaves it no row in the answer) counts in none.

How many of 100 intervals at 95 % hold the truth (`bench/noise_coverage.py group_formulas`: S an amount, N a count of orders, a
Poisson number of entities per group with sizes spread e^-1.2 to e^1.2 around the mean, 1 000 runs, 200 replicates):

| formula, groups of entities | average: delta before, now | bootstrap before, now | sum: delta before, now | bootstrap before, now |
|---|---|---|---|---|
| S / N, 30 of 1 | 59, 90 | 91, 90 | 49, 92 | 59, 90 |
| S / N, 100 of 1 | 59, 92 | 91, 90 | 51, 96 | 25, 93 |
| S / N, 100 of 2 | 72, 95 | 91, 94 | 68, 97 | 41, 95 |
| S / N, 30 of 4 | 82, 95 | 95, 95 | 80, 94 | 85, 96 |
| S / N, 100 of 10 | 90, 95 | 94, 96 | 91, 95 | 94, 96 |
| S / N, 30 of 30 | 94, 94 | 94, 94 | 94, 94 | 94, 94 |
| S - 20 N, 30 of 1 | 94, 94 | 92, 96 | 93, 93 | 94, 95 |
| S - 20 N, 100 of 1 | 94, 95 | 69, 97 | 94, 94 | 94, 96 |
| S - 20 N, 100 of 2 | 93, 96 | 75, 96 | 94, 94 | 95, 95 |
| S^2 / N, 100 of 1 | 95, 95 | 67, 97 | 94, 94 | 95, 96 |
| S^2 / N, 100 of 2 | 95, 96 | 65, 98 | 95, 95 | 95, 97 |
| S^2 / N, 100 of 10 | 95, 95 | 91, 96 | 95, 95 | 93, 96 |

What stays below its level: 30 groups of one or two skewed entities, 90 to 92, as the average of 30 skewed values itself
would be. An average's bootstrap there is no better than before (90 to 91).

Tests (`tests/test_noise_groups.py`, `tests/test_noise_reranked.py`): both methods for the average and the sum over the countries' days
of aov by customer in Python, and formulas with a total in them (d of 1 and between); the outliers ranked again; a
count of the groups under a trim (alone among the customers kept, not among those that pull on the threshold); 400
simulated runs of 40 groups of 2.

## Step 25: a note where few entities stand behind an average or a sum of groups

Step 24 left intervals that miss their level where a nested measure has little data: 12 groups of about two customers, stated at
95 %, held the truth in 87 to 93 % of 600 answers. The interval stays; a note names the measure and the rows.

What decides it was measured (`bench/noise_coverage.py small_groups`: S an amount, N 1 + Poisson(1) orders of an entity,
a Poisson number of entities a group; 2 000 runs, 100 replicates). It is not the size of the groups but the number of
entities in all of them. How many of 100 intervals at 95 % hold the truth, the delta method:

| amounts | groups | entities in all | average of S | average of S / N | sum of S / N | the entities' total, no groups | their mean |
|---|---|---|---|---|---|---|---|
| exponential | 12 | 20 | 95 | 89 | 92 | 92 | 91 |
| exponential | 12 | 60 | 93 | 92 | 92 | 93 | 94 |
| exponential | 12 | 100 | 94 | 93 | 93 | 94 | 94 |
| exponential | 12 | 240 | 95 | 94 | 94 | 95 | 95 |
| exponential | 200 | 100 | 98 | 93 | 96 | 94 | 93 |
| exponential | 200 | 240 | 98 | 94 | 98 | 95 | 95 |
| lognormal(0, 1) | 6 | 20 | 92 | 83 | 86 | 90 | 89 |
| lognormal(0, 1) | 12 | 60 | 92 | 89 | 90 | 92 | 93 |
| lognormal(0, 1) | 12 | 100 | 93 | 90 | 90 | 93 | 92 |
| lognormal(0, 1) | 12 | 240 | 93 | 93 | 93 | 93 | 94 |
| lognormal(0, 1) | 200 | 100 | 98 | 91 | 94 | 94 | 92 |
| lognormal(0, 1) | 200 | 240 | 97 | 91 | 95 | 94 | 93 |
| lognormal(0, 1) | 200 | 600 | 95 | 93 | 96 | 94 | 95 |

200 groups of one or two entities hold as 12 groups of twenty do; a rule on a group's size would name the first and be
silent about 6 groups of ten. So the rule: fewer than 100 entities stand behind the value in the row, an entity of several groups counted
once. There is no step in the numbers: the coverage climbs slowly, and at 100 a skewed value is still held 90 % of the time.

**The bootstrap** (200 replicates) is as the delta method, but for an average of a formula where the groups have about one
entity each: 200 groups of 0.5, 1.2, 3 and 5 hold 87, 90, 93 and 95 of 100 (lognormal 86, 89, 93, 93), for a group of one has one value
and no spread in the replicates. `NOISE` says it.

**Also tried: the skewness.** Cochran's rule (at least 25 g1^2 units, `is_few_sampled`'s) on the entities' pulls. With g1 of the row
itself it passes the draws that missed the large values (30 entities and that rule: 66 to 80 of 100 held, lognormal(0, 1.5)); pooled over
12 rows alike it is safe but fails two thirds of the rows of 40 groups of five that hold 93. The count is plain and says what it is.

**Which entities.** Those of whose rows a value goes into the groups of the instance, not those whose pull is other than 0 (the
first form of this step, repaired the same day). The pull of an entity whose orders all cost the group's average is 0, or the
last bit of a float: at 9.99 or 0.1 it was counted, at 3.00 not. And 150 people at one price are 150 entities. A
measure of several instances is as good as its least known one, so each is counted by itself and the smallest decides:
March against February with 5 people against 150 stands on 5. An instance nobody has values in is exact there (0)
and is left out, so a row `fill` adds and the same row made by another measure say the same.

**In the statement.** Where `run` counts, the readings of the entities' pulls carry a mark per instance, 1 for a unit
with a value there (from an inner statement as its column `c___has`), and the moments' CTE sums it over the units. The
statement `run` sends (probe.py) marks each row beside the answer and sums the marks over the rows shown, so `limit` and `having`
count; nothing is read twice, on any database. The compiled answer has no new column. Where that statement is not
sent beside the answer's CTEs (total rows) and under the bootstrap, whose replicates hold no count of units, `NOISE` says the rule.

Not covered: a plain total or mean of few entities has nearly the same fault (the last two columns), and a model's
`min_group` is the guard for it.

Tests (`tests/test_noise_small.py`): months of 100 people alone in a shop each, 99 in groups of 33 and twice in the data, 30 with 300
orders, 150 in 40 shops; `limit`, `having`, an answer without rows; prices that leave dust and that do not; rows nobody has values in, filled and
made by another measure; a formula and a comparison of a small side with a large one; drawn requests on the shop against each customer's orders by hand.

## Step 26: the threshold in a nested measure compared, capped, or trimmed in its formula (built 22 Dec 2026)

Steps 15 and 20 count the noise of a trim's threshold in a nested measure per entity (`avg_aov@no_whales`). Three shapes were
left, each with a wrong width and no word of it:

- **Compared** (`@delta(-1, month)`, `@relative_change`): since step 17 both sides are cut at the quantile of their scores
  together, but each side's pull was read at its own month's. A customer's pull is now its sum over its scores of both
  sides, on the one threshold, times each side's own slope. The two sides' pulls then cancel in the difference as the
  threshold does, and the interval gets narrower.
- **Capped**: the slope along Q was taken for the whole of an entity's value and for the number of entities too. A cap leaves
  nobody out, so N gets no pull (nor does a count of the entities). A value of a formula may hold a part the cap does
  not touch (`revenue - 2 * orders`): with u the entity's value without the cap, x with it and s its score, the slope is
  (x - u) / (Q - s), exact where the formula is linear in the capped measure (a ratio to an uncapped one is); for the capped measure
  itself it is x / s, as before. u is one more read of the inner statement, only for a formula under a cap.
- **A trim in the formula** (`{agg: avg, of: aov@no_whales, per: entity}`): the threshold was taken as given. Where all of the formula
  is under one trim by the entity it leaves out whole entities, as the same trim written on the measure, and is read as that.

Where neither holds, a sentence of `NOISE` says that the threshold is taken as given and the interval may be too narrow: a cap in the
formula (82 to 87 of 100 intervals hold the truth, 0.7 to 0.8 of the true width), a trim of a part of it (`revenue - revenue@no_whales`), a median of such values, a count of the groups.

**Coverage** (`bench/noise_thresholds.py`, the engine's own answers: two months of about 200 customers, half of them in both, lognormal
levels, outliers above 0.9; 1 000 data sets). Of 100 intervals at 95 %, how many hold the truth, and the interval's
standard error over the real one, before and after:

| the measure per customer | alone, before | after | against the month before, before | after |
|---|---|---|---|---|
| avg of revenue, trimmed | 93.3, 1.01 | the same | 95.5, 1.04 | the same |
| avg of aov, trimmed | 93.0, 1.02 | the same | 97.8, 1.22 | 96.5, 1.05 |
| avg of revenue - 2 orders, trimmed | 94.9, 1.03 | the same | 97.8, 1.17 | 96.3, 1.03 |
| avg of aov@trimmed, the trim inside | 86.5, 0.78 | 93.0, 1.02 | 95.2, 1.00 | 96.5, 1.05 |
| avg of revenue, capped | 92.5, 0.96 | 95.8, 1.12 | 96.6, 1.03 | the same |
| avg of aov, capped | 91.5, 0.95 | 94.7, 1.10 | 98.9, 1.29 | 96.7, 1.01 |
| avg of revenue - 2 orders, capped | 90.4, 0.89 | 96.0, 1.11 | 98.8, 1.30 | 96.7, 1.02 |

With 1 000 customers a month the ratios after are 0.96 to 1.04 everywhere (before, 0.78 to 1.20); with 60 the capped ones
alone are 1.1 to 1.3, for the density at Q is read from few order statistics (step 15). The bootstrap (400 data sets, 200
replicates) goes as the delta method: the trim inside 83.0, 0.77 before and 92.8, 1.01 after. An average over shops of a trimmed
aov was right before (step 19) and is unchanged.

**Scores that tie**. All of this reads the threshold's noise from scores that lie close to each other. The orders of a customer are 1, 2,
3 ...: where 81 % have three or fewer, the 0.8 quantile is 3, and 4 in the next draw, where 79 % do. The entities' pulls hold nothing of
that jump, and neither do the bootstrap's replicates, which move the threshold by the pulls. `bench/noise_thresholds.py ties` (1 000 data sets of
about 400 customers a month, trimmed or capped at the 0.8 quantile of their orders; held of 100, standard error over the real one):

| customers of three orders or fewer | orders per customer, trimmed | capped | orders, trimmed | capped | revenue per customer, trimmed | the first against the month before |
|---|---|---|---|---|---|---|
| 70 % | 98.0, 1.17 | 98.7, 1.18 | 94.7, 0.96 | 95.2, 1.04 | 95.3, 1.07 | 96.3, 1.02 |
| 78 % | 74.8, 0.53 | 79.6, 0.60 | 73.2, 0.56 | 88.2, 0.81 | 85.8, 0.77 | 95.9, 1.05 |
| 80 % | 33.2, 0.42 | 46.3, 0.48 | 51.3, 0.46 | 84.4, 0.74 | 80.4, 0.69 | 94.7, 1.00 |
| 81 % | 52.2, 0.44 | 60.6, 0.50 | 60.4, 0.48 | 85.8, 0.75 | 81.8, 0.71 | 96.4, 1.04 |
| 83 % | 92.6, 0.74 | 92.2, 0.79 | 88.8, 0.75 | 93.0, 0.93 | 92.1, 0.93 | 95.5, 1.03 |
| 90 % | 97.6, 1.16 | 96.3, 1.05 | 94.7, 0.98 | 95.0, 1.00 | 94.8, 1.03 | 95.2, 1.04 |

The bootstrap (300 data sets, 200 replicates) is the same to the draws: 32 and 46 of 100 at 80 %, 56 and 60 at 81 %. So it is no way out, and the measure
need not be nested: `orders / buyers` gives the first column's numbers. A comparison holds, as both sides are cut at one threshold and share its
jumps. The fault is there only near a step: within two standard errors of the quantile's rank, 2 sqrt(q (1 - q) / n) of the customers, 4 % of 400 and
1.5 % of 3 000. How coarse the scores may be was tried on whole amounts of ever finer steps: with two different scores among those ranks
70 to 73 of 100 held at the worst, with three 90 to 92 (0.85 to 0.88 of the width), with four and more 91 to 95 (0.92 to 1.02).

The interval stays, and the note `INTERVAL_TIED_THRESHOLD` counts the rows where two or three different scores stand at those ranks, each held by two
customers or more on average. It reads the scores, not the model, so a month of orders at 90 % is not named and a sum of three prices is. It is
counted in the statement `run` sends alone: one more reading of the scores the threshold's noise has read already (REES46's purchases by month, trimmed: 2.2 s
before, 2.1 s with it), and nothing in the compiled answer. Under the bootstrap, with total rows and for a trim inside the groups of another dimension
`NOISE` says the rule instead, of every quantile of a count. Inside those groups the bootstrap ranks the entities again (step 20), and there it does hold: an average over four shops of
the orders per customer, at 81 %, 52 and 61 of 100 (trimmed, capped) by the delta method and 94 and 93 by the bootstrap, so `NOISE` names it. No other method for ties: a jump makes the measure itself have two likely values, which no
interval of one centre describes.

Tests of the note (`tests/test_noise_tied.py`): four months of 100 people with a step near the 80th place, away from it, with scores that never tie and
with two steps; the value a draw of ten people fewer gives, outside the interval; the bottom quantile, one price; the branch a `CASE` takes; drawn
scores against the places counted by hand.

Tests (`tests/test_trim_pooled.py`): five measures per customer, trimmed and capped, alone and compared, and the trim in the formula,
against each customer's pull by hand from two months of 9 and 10 customers of which 5 bought in both; the same
with drawn amounts and orders.

## Step 27: a distinct count of other values, by the units alone with one

The number of the campaigns used, or of the products bought, had an interval by the bootstrap alone: in each replicate, the
values in the rows drawn. A replicate only loses values, so its count is at or below the answer's and the interval lies to one
side of it, as that of a count of groups did before step 19: it is the same number (the groups of `per: campaign`). Now it is
read as that count is, by both methods: a unit takes away with it the values it is alone with, so its component is their number
x_u, V = sum_u x_u^2, and a replicate has the value plus sum_u (w_ur - 1) x_u. P(a value has one unit) = l e^-l is at
least the variance of its being there, e^-l (1 - e^-l), so V is not too small on average.

**Coverage** (`bench/noise_coverage.py distinct_values`: a Poisson number of entities, 1 + Poisson(1) rows each, every row a value at
random, alike or by Zipf's law; 1 000 draws, 200 replicates). How many of 100 intervals at 95 % hold the expected number to half a
value, and the standard error over the true one:

| values, popularity, entities | expected number | delta method | bootstrap | the replicates' own counts |
|---|---|---|---|---|
| 5, equal, 30 | 5.0 | 100.0, - | 100.0 | 100.0 |
| 5, equal, 200 | 5.0 | 100.0, - | 100.0 | 100.0 |
| 5, equal, 2000 | 5.0 | 100.0, - | 100.0 | 100.0 |
| 5, Zipf, 30 | 5.0 | 99.2, 2.63 | 99.2 | 99.2 |
| 5, Zipf, 200 | 5.0 | 100.0, - | 100.0 | 100.0 |
| 5, Zipf, 2000 | 5.0 | 100.0, - | 100.0 | 100.0 |
| 50, equal, 30 | 34.8 | 98.0, 1.19 | 97.6 | 27.1 |
| 50, equal, 200 | 50.0 | 98.3, 2.77 | 98.3 | 98.1 |
| 50, equal, 2000 | 50.0 | 100.0, - | 100.0 | 100.0 |
| 50, Zipf, 30 | 24.6 | 96.7, 1.10 | 95.7 | 33.8 |
| 50, Zipf, 200 | 47.4 | 99.0, 1.57 | 99.2 | 55.2 |
| 50, Zipf, 2000 | 50.0 | 100.0, - | 100.0 | 100.0 |
| 1000, equal, 30 | 58.6 | 94.8, 1.02 | 94.8 | 12.5 |
| 1000, equal, 200 | 329.4 | 95.3, 1.03 | 96.1 | 0.0 |
| 1000, equal, 2000 | 981.5 | 100.0, 1.99 | 100.0 | 0.0 |
| 1000, Zipf, 30 | 42.0 | 94.9, 1.05 | 95.8 | 19.2 |
| 1000, Zipf, 200 | 179.9 | 95.6, 1.02 | 95.6 | 0.0 |
| 1000, Zipf, 2000 | 691.5 | 98.1, 1.19 | 98.2 | 0.0 |
| 20000, equal, 30 | 60.3 | 94.0, 1.01 | 94.0 | 14.4 |
| 20000, equal, 200 | 395.5 | 94.7, 0.99 | 94.6 | 0.0 |
| 20000, equal, 2000 | 3620.8 | 94.7, 1.00 | 94.8 | 0.0 |
| 20000, Zipf, 30 | 49.1 | 95.1, 1.03 | 95.4 | 17.3 |
| 20000, Zipf, 200 | 254.5 | 95.2, 1.00 | 95.9 | 0.0 |
| 20000, Zipf, 2000 | 1674.5 | 95.8, 1.02 | 96.0 | 0.0 |

Where nearly every value is found the interval is too wide or has no width at all, as the number then hardly moves: step 29 names the rows, and leaves out an interval of no width.

**In the statement.** In the reading of a part's rows a row keeps its value where the rows of the cell that hold it are all of its
entity (two window counts, over the keys and the value, and over those and the entity); an entity's component is the number of
the different values left. The rows are read as those of a sum beside it, so the two have their covariance (`revenue / campaigns_used`).
A window over dates is read the same way, which had none by either method.

Under a trim the units are those kept, the threshold as given: `NOISE` says it. The bootstrap ranked the outliers again before,
and counted the values left: moved with the threshold, and low by far more. Under `sample` the number itself is not estimated.

In a nested measure of such counts (the ads of each shop) and of counts of groups, every unit of the group now stands beside those
alone in it: a unit alone with a value among many entities was taken for the group's only one, and pulled by the whole value
(step 24).

Tests (`tests/test_noise_distinct.py`): eight ads of five people and three guests by hand, by both methods, beside the count of
the same groups, with revenue in one formula and under a trim; drawn purchases; the shop's campaigns by day; 400 simulated runs.

## Step 28: a threshold that cannot move, and one that may jump a gap

**In the middle of tied scores.** Step 26 names a threshold near a step of tied scores. Far from any step the threshold is one value in every
draw, and step 15 pulled it all the same: 1 + Poisson(1.5) orders a customer, trimmed at the median, is cut at 2 orders among 3 000 customers in every
data set, and the count of the customers kept, 56 % of them, had the variance n p^2 where that of a Poisson number is n p. The pull of an
entity on a quantile, (q - 1{s <= Q}) / (n f(Q)), supposes a density at Q (Serfling 1980, 2.5; Yuen's variance stands on it): a sample quantile of a discrete
distribution has no normal limit (Ma, Genton and Parzen, *Asymptotic properties of sample quantiles of discrete distributions*, 2011), and one
strictly inside a mass is that value with a probability that goes to 1. So where one value stands at every rank within two standard errors of the
quantile's (and at the two ranks it is read from), nobody pulls it, and the measure's noise is that of the entities kept, or of their capped values.
Two or three values there: step 26's note; more: the pull. `drop_largest` is another matter, and keeps its pull (step 31): a number of entities is cut, so one more
above the threshold lets the next in whatever its score.

`bench/noise_thresholds.py mass` (1 000 data sets of about 3 000 customers a month, 400 for the caps before; cut at the median of the orders; held of 100,
standard error over the real one, alone):

| | trimmed, before | now | capped, before | now |
|---|---|---|---|---|
| customers | 87.7, 0.77 | 94.3, 0.99 | 95.2, 0.98 | 94.5, 1.00 |
| orders | 88.6, 0.80 | 94.5, 0.98 | 98.8, 1.36 | 94.9, 0.99 |
| revenue | 92.5, 0.92 | 94.7, 1.00 | 95.8, 1.05 | 94.7, 1.02 |
| revenue / orders | 96.6, 1.05 | 95.3, 1.03 | 97.2, 1.17 | 95.7, 1.04 |
| orders per customer | 97.4, 1.15 | 94.1, 0.97 | 99.2, 4.29 | 93.9, 0.98 |
| revenue per customer | 95.9, 1.04 | 95.3, 1.03 | 94.8, 1.03 | 95.6, 1.03 |
| average of the customers' revenue / orders | 95.5, 1.03 | 95.7, 1.03 | 94.8, 1.02 | 95.2, 1.04 |

A comparison holds before and after (94 to 97), as the pulls of its two sides on one threshold cancel.

**Near a gap.** One to eight orders a customer, and some with thirty more: the scores near the threshold are 7, 8, 31, 32 ..., more than three values, so
step 26 did not name it. A cap's pull reads how far apart the scores lie, G S, and S, a mean spacing over many ranks, says nothing of
one wide step among them. So a threshold is named also where the widest step g between neighbouring scores within two standard errors of the rank is more than half as
far again as the pull moves the threshold there: g > 1.5 * 2 sqrt(q (1 - q) n) S, with five scores or more expected above the cut. `bench/noise_thresholds.py gap`
(1 000 data sets of about 400 customers, capped at the 0.8 quantile of the orders; rows named of 1 000):

| customers with thirty orders more | orders, capped | per customer | named before | now |
|---|---|---|---|---|
| 16 % | 94.9, 0.73 | 91.2, 0.68 | 580 | 588 |
| 18 % | 74.6, 0.44 | 70.7, 0.41 | 786 | 841 |
| 20 % | 17.6, 0.39 | 4.8, 0.36 | 754 | 961 |
| 22 % | 82.1, 0.56 | 82.3, 0.53 | 532 | 938 |

What is not named there held one side of the gap for good: in such a draw nothing says that a gap is near. How often scores without a gap are named, 500 draws each of 60 to 3 000
lognormal, Pareto, exponential and normal scores at the quantiles 0.8 to 0.99: 0 to 1 % (with 1 for 1.5, up to a quarter at 0.95 of 100; without the five
above, 12 to 23 % at 0.99 of 400, whose highest scores lie apart anyway). Not caught: amounts of money whose density falls steeply but not to nothing at the
threshold (exponential amounts, a fifth of them 30 higher: 56 to 78 of 100 held, a few to a third of the rows named).

**A trim beside a gap** (later the same day; before, only a cap was judged, for a trim's pull reads no spacing). Its mean jumps too: past the gap one more score kept is worth
34 orders and not 8. Trimmed at 0.8, the four rows of the table (rows named of 1 000 before, by step 26 alone, and of 400 now):

| customers with thirty orders more | orders, trimmed | per customer | named before | now |
|---|---|---|---|---|
| 16 % | 95.8, 0.99 | 97.0, 0.94 | 58 % | 60 % |
| 18 % | 93.5, 0.88 | 93.1, 0.79 | 79 % | 85 % |
| 20 % | 71.8, 0.77 | 45.5, 0.75 | 75 % | 96 % |
| 22 % | 78.4, 0.83 | 78.8, 0.82 | 53 % | 94 % |

The same rule serves, with the same S (of the scores around the rank on both sides), at a trim's top and at its bottom. In numpy (600 draws each, 400 customers), continuous scores with the
upper fifth 3 or 10 times their range higher held 50 to 86 of 100, never named before and in 80 to 94 % of the draws now; lognormal, Pareto, exponential and normal scores without a gap are named
in 0 to 2 %. A rule that also asks for a step wider than the threshold's distance from the mean of those kept names fewer beside a gap of ten orders (77 % for 97) and no fewer without one. So
sums of money that lie in heaps are named too, though no two are equal: 3 orders at 1.07 to 1.08 each, then 4 at 1.08. In a comparison both sides are cut at one threshold (95 to 97).

**Near a step two standard errors do not see every jump.** Orders capped at the median, 300 and 400 customers (the formulas alone in numpy, 500 draws each): per
customer 90 and 93 of 100 held in all, 87 and 92 of the draws without a note, where the pull held all of those by being far too wide. A band of 2.5 or 3 standard
errors names more draws and the rest hold no better (83 and 79 at 300), so it stays at two. From 600 customers on 96 to 97.

Tests (`tests/test_noise_tied.py`): ten customers whose median cannot move and ten whose may, by hand; drawn orders against each one's
pull; a hundred amounts with a gap of 22 and of 23, the first not named and the last named, capped and trimmed, at the top and at the bottom.

## Step 29: a distinct count where nearly every value has been found

The count of step 27 (the campaigns used), and that of a nested measure's groups before it, is moved by the values one entity alone holds, f of them. Where nearly
every value has been found f is small or 0: 30 campaigns, 60 buyers of two purchases each, and in one draw of ten nobody is alone with one, so the interval was
30 to 30, though 0.6 of a campaign is missed on average.

`bench/noise_coverage.py nearly_all`, by f (1 000 draws of a Poisson number of entities, 1 + Poisson(1) rows each; how many draws had that f, and how many of 100 of
their intervals at 95 % held, a count to a twentieth of a value; the change is of two draws, f the smaller of the two):

| values, popularity, entities | not found, expected | the count: f = 0; 1; 2; 3; 4; 5 and more | a sum of money / the count | the change of the count |
|---|---|---|---|---|
| 5, equal, 8 | 0.32 | 431, 0; 330, 97; 164, 100; 65, 100; -; - | 431, 97; 330, 92; 164, 72; 65, 48; -; - | 336, 88; 138, 99; -; -; -; - |
| 5, equal, 15 | 0.03 | 869, 98; 119, 100; -; -; -; - | 869, 95; 119, 69; -; -; -; - | 491, 97; -; -; -; -; - |
| 5, Zipf, 15 | 0.16 | 624, 0; 306, 100; 67, 100; -; -; - | 624, 96; 306, 90; 67, 72; -; -; - | 433, 91; 64, 100; -; -; -; - |
| 5, Zipf, 60 | 0.00 | 999, 100; -; -; -; -; - | 999, 94; -; -; -; -; - | 500, 100; -; -; -; -; - |
| 30, equal, 60 | 0.61 | 109, 0; 202, 99; 250, 99; 203, 100; 130, 100; 106, 100 | 109, 94; 202, 99; 250, 99; 203, 95; 130, 92; 106, 83 | 104, 93; 163, 100; 137, 100; 68, 100; 22, 100; - |
| 30, equal, 90 | 0.09 | 615, 0; 296, 100; 75, 100; -; -; - | 615, 94; 296, 95; 75, 88; -; -; - | 434, 94; 62, 100; -; -; -; - |
| 30, Zipf, 60 | 4.70 | -; -; -; 30, 87; 85, 93; 862, 99 | -; -; -; 30, 100; 85, 99; 862, 96 | -; -; -; 30, 93; 79, 96; 368, 100 |
| 30, Zipf, 120 | 1.22 | 36, 0; 109, 95; 222, 100; 246, 100; 193, 99; 194, 100 | 36, 94; 109, 97; 222, 97; 246, 99; 193, 97; 194, 92 | 36, 89; 100, 100; 167, 98; 120, 100; 60, 100; - |
| 30, Zipf, 400 | 0.01 | 971, 99; 29, 100; -; -; -; - | 971, 95; 29, 93; -; -; -; - | 500, 99; -; -; -; -; - |
| 30, k^-1.5, 400 | 0.72 | 119, 0; 297, 97; 284, 99; 188, 100; 84, 100; 28, 100 | 119, 94; 297, 98; 284, 97; 188, 97; 84, 98; 28, 100 | 110, 92; 220, 99; 131, 100; 35, 100; -; - |
| 50, equal, 120 | 0.44 | 111, 0; 284, 99; 243, 100; 180, 99; 96, 100; 86, 98 | 111, 97; 284, 99; 243, 98; 180, 94; 96, 84; 86, 86 | 108, 95; 210, 100; 116, 100; 47, 100; -; - |
| 50, Zipf, 400 | 0.29 | 299, 0; 350, 100; 225, 100; 94, 100; 28, 100; - | 299, 96; 350, 96; 225, 97; 94, 97; 28, 100; - | 248, 91; 189, 100; 54, 100; -; -; - |
| 200, equal, 700 | 0.19 | 280, 0; 323, 100; 236, 100; 100, 100; 46, 100; - | 280, 96; 323, 95; 236, 96; 100, 94; 46, 85; - | 228, 94; 196, 100; 56, 100; -; -; - |
| 200, Zipf, 2000 | 1.33 | -; -; 63, 100; 111, 100; 164, 100; 643, 100 | -; -; 63, 100; 111, 95; 164, 98; 643, 96 | -; -; 61, 100; 96, 99; 119, 100; 205, 100 |

**No interval where nothing moves the count.** With f = 0 the interval of the count alone has no width, and it holds never where a value is missing on average (more
than a twentieth of one) and always where none is; nothing in the draw tells the two apart. As for a minimum or a quantile near the last value (step 23), both ends are
empty there, by either method. With f of 1 to 4 the count holds 87 to 100 of 100, so the interval stays and the note `INTERVAL_FEW_ALONE` speaks. What decides is the width, not that the
measure reads such a count: money per campaign with f = 0 holds 94 to 97, by the money's own noise, and a change 88 to 100, by the other side's, and both keep theirs;
twice the count, or a change none of whose sides moves, has none. (Money per campaign with f of 3 or 4 holds as few as 48 where the number found
is itself unusual; the note is there.)

**Unless there are 30 entities or more to a value found**: 2 shops of a thousand customers are 2, the interval 2 to 2, and no note. A value is missing there only where
the popularity falls very steeply (30 values by k^-1.5: half of such draws, 14 of 100; by Zipf's law under 1 of 100). Between the two (5 values, 60 entities) the interval
would be right and is not given.

**In the statement.** The reading of such a count carries the mark of the units with a value (step 25), and the moments, or the bootstrap's totals, their number and the sum of the
components, f, next to the products: also in a compiled answer and with total rows, for the ends are empty there too. `run` counts the rows without an
interval and those with 1 to 4; where it does not count, `NOISE` says the rule. Of a calculation over the rows (`running(campaigns_used)`, by the bootstrap) one row where f = 0 is
enough for the rows that nothing moves to have none.

Considered, not built: one end alone. The number of values found is a sure lower end of how many there are at all, and Chao's f^2 / (2 f_2) (f_2 the values two units hold) adds the least
that is missing; but both are of another number than the interval's, which is what another draw of the same size finds, and at f = 0 that lies below the number found
(29.4 of 30 above), and Chao's term is 0. What the next draw loses can be read from the values few units hold, a value of m units being lost with a chance near e^-m: an end
from their sum is an idea, not built.

Not covered: a sum or an average of such counts over groups (the ads of each shop), judged by its units (step 25), which may have no width still; a difference's parts; a sampled answer; and
a ratio that hangs on the values several units hold (`orders / campaigns_used` where nearly every row has a value of its own: the ratio is 1 but for the few that repeat).

Tests (`tests/test_noise_alone.py`): five ads of one person each, four, and two that 59 and that 60 people saw, by hand and by both methods; formulas that the count
alone moves and that money moves; a running count; guests; the branch a `CASE` takes; drawn purchases against those alone counted by hand, there and in
`tests/test_noise_distinct.py`.

## Step 30: a quantile of every replicate from one sort of the rows

A replicate's quantile reads the rows in the order of their values, each as often as its unit is drawn. The order is the same in
every replicate; only the weights are not. The statement sorted R times all the same: a window over (keys, replicate), R n
rows. Now (`builder/blocks.py`), for an instance read from its rows:

- `bwNh`: the rows of a cell numbered by value (then by their unit's two numbers) and cut into blocks of ceil(sqrt(n)) rows: the one sort;
- `bwNb`: per replicate and block, the sum of its rows' weights: a hash aggregation, no sort;
- `bwNp`: the running sums over the blocks (about sqrt(n) a replicate) say in which block the place q (W - 1) lies, W the copies drawn in the
  replicate, and in which the next place: one block, or two;
- `bwN`: the rows of those blocks alone get a running weight, and the value is read between the two places as before.

By hand: prices 10, 20, 30, 40, 50 in blocks of three and two, drawn 1, 0, 2, 1, 2 times. The blocks weigh 3 and 3, the median is at 2.5, places 2
and 3: the last copy of the first block (30) and the first of the second (40), so 35. The first block alone would give 30.

**The same numbers.** The weights, the places and the interpolation are those of before, so the values are held to equality of every bit,
not to a tolerance: 277 drawn requests of quantiles (trims and windows beside or under them, 1 to 3 measures, formulas, calculations, samples, total rows, with
rows without a customer, empty amounts and tied ones), 7 084 ends of intervals, none different. This is on one thread. On several, a value that is itself a
sum of floats (a customer's revenue) differs in its last bits between two runs of one statement, the old form's too (4e-14 at most between the forms).

One thing is new: a row without an entity is numbered before the entities' rows of its value. Its number names its unit, so with a tie between such a row
and a customer's the old interval was one of several, by the order the table was stored in (a shuffled copy of the table gave another).
Without such ties the numbers are those of before, to the bit, by both forms and for a standard deviation too.

**Bench.** REES46, the median price of a purchase by a key, November 2019, DuckDB 2.0.1, 4 threads, 6 GB; the same rows by both
forms in every line. Other work ran on the machine, so read the ratios, not the seconds.

| by, replicates | rows of the answer | a sort per replicate | one sort |
|---|---|---|---|
| category, 40 | 14 | 22.8 s | 1.1 s |
| category, 100 | 14 | 71.4 s | 1.5 s |
| category, 200 | 14 | 186 s | 2.9 s (5.1 s in a busier hour) |
| nothing, 20 | 1 | 4.3 s | 1.5 s |
| day, 20 | 30 | 7.0 s | 0.7 s |
| brand, 20 | 2 558 | 12.1 s | 1.0 s |
| product, 20 | 52 054 | 5.8 s | 3.0 s |
| session, 20 (about one row a cell) | 773 214 | 21.9 s | 19.1 s |

Small requests, the shop example, 200 replicates, the best of 9: the median order by month 0.29 s before, 0.07 s after; of one month 0.12 s and
0.05 s; by day and country, cells of an order or two, 0.24 s and 0.27 s, the one shape that is not faster.

**Where it is not used.**

- The other six databases keep a sort per replicate (`sorted_blocks` of the dialect): the new form has not been run there. It reads its CTE of rows
  twice, which ClickHouse, Trino and SQL Server compute twice, and joins on the number of the block. The statement is written for all seven
  (`tests/test_noise_dialects.py` parses it in each), so turning it on after a measurement is one word per dialect.
- A quantile under a trim or a cap, ranked again in each replicate (step 20): which rows stay, or how much of each counts, is another
  in each replicate, on top of its unit's weight. The threshold's own quantile there sorts per replicate too. Not measured.
- A standard deviation needs no order and never sorted.

Tests: `tests/test_noise_blocks.py` (the example above; drawn rows against each replicate written out and sorted in Python; the two forms equal to the bit
over eleven shapes of request), three mutations.

## Step 31: a fixed number left out

Step 15 took `drop_largest: k` for a quantile at the share kept, p = 1 - k / n, and gave every entity the pull c (p - 1{kept}). A quantile's cut moves with the number
of entities: of 10 % more, 10 % more are cut. A number k does not. The number of entities varies with the draw (the Poisson model of step 1), and one more of them above the cut
leaves k above it by letting the next one in, which brings c; one more below the cut brings itself only. So the pull is c on an entity left out and 0 on a kept one: p = 1. By
hand: five customers pay 1, 2, 3, 4 and 10, the highest is left out, the total is 10. Its variance is 1 + 4 + 9 + 16 + 4^2 = 46, where the share kept gave 26.8; the
number of customers kept, n - k, has the variance n, 5, where it had 0.8.

These pulls sum to c k, not to 0, and what adds the components up has to know: a replicate of the bootstrap would lie c k above the value, and the number an average is divided by would be
k too large. So each pull stands in a column of its own beside its component (`o_c_...`), summed unweighted and taken off the total. No other modifier has such columns.

`bench/noise_thresholds.py top` (1 000 data sets, 1 + Poisson(1.5) orders a customer; held of 100, standard error over the real one, by the delta method, alone):

| | 20 of 400 left out, before | now | 80 of 400, before | now | 200 of 400, before | now | 20 of 60, before | now |
|---|---|---|---|---|---|---|---|---|
| customers | 92.7, 0.93 | 94.0, 0.98 | 86.9, 0.79 | 94.0, 0.98 | 67.2, 0.49 | 94.0, 0.98 | 78.2, 0.66 | 94.9, 0.99 |
| orders | 92.3, 0.92 | 93.3, 0.98 | 87.2, 0.78 | 93.7, 0.99 | 69.8, 0.53 | 92.9, 1.00 | 81.7, 0.71 | 94.4, 1.05 |
| revenue | 92.8, 0.92 | 94.6, 1.01 | 85.4, 0.75 | 94.7, 1.00 | 68.9, 0.50 | 94.4, 1.00 | 75.9, 0.64 | 92.6, 0.99 |
| revenue / orders | 95.6, 1.03 | 95.8, 1.04 | 94.0, 1.00 | 94.7, 1.05 | 88.7, 0.89 | 92.2, 1.11 | 87.6, 0.91 | 91.1, 1.02 |
| revenue per customer | 94.8, 1.01 | 95.1, 1.02 | 94.3, 0.95 | 94.9, 1.01 | 87.3, 0.78 | 94.3, 1.00 | 88.9, 0.85 | 92.8, 0.97 |

Against the month before 94 to 96 in every cell (68 to 94 before). By the bootstrap (200 data sets, 200 replicates) 91 to 97 alone and 93 to 97 against the month before. What is still short, revenue / orders with half of the
customers or a third of a few left out, is the slope: the orders at the cut are read from few entities (`drop_largest` takes the band of the 0.99 quantile).

A replicate moves the cut to first order only, so where fewer than twice k entities stand in the row it may leave less than nobody; ranking again (step 20) would not.

**A spread of one row.** The bootstrap reads a standard deviation from the rows, each as often as its customer is drawn: one order drawn twice has a spread of 0, and the interval was 0 to 0 beside an
empty value. An instance read from its rows is empty in every replicate where it is empty in the answer, as a total is.

Tests (`tests/test_noise_thresholds.py`): the five customers by both methods, the total, the number and the mean by the formula and nested; one order's spread.

## Tests

- Each interval against one written by hand: SQL over the raw tables that sums each customer's totals per cell, the
  moments, the gradient by hand (`tests/test_noise.py`), on every database.
- A coverage check by simulation: a model of customers whose orders are drawn from a known distribution, many data sets,
  the share of 95 % intervals that hold the expected value (of a total, a ratio and a difference).
- A difference (`tests/test_difference_noise.py`): each number's interval against the customers' own totals of every step by
  hand (a part's Shapley average of their changes, squared and summed); the start's and the end's equal to their
  requests' own; a simulation of two months of correlated customers where about 95 % of the whole difference's intervals
  hold the expected change, and the intervals without the covariance (each side's added) hold it nearly always.
- Fewer keys (`tests/test_noise_fewer_keys.py`): a share of all and an average against its month's by hand; the bootstrap
  by hand; a difference of a share; a simulation of a share of all by both methods.
- The shapes of step 7 (`tests/test_noise_shapes.py`): a window by hand in SQL; a funnel's steps, a nested measure per
  entity and every way a state is read against each customer's own values from the reference evaluator; simulations of
  a window (both methods), a conversion, an average per customer and a state's days and last day.
- A calculation under the bootstrap (`tests/test_noise_calcs.py`): running, rank and previous over each replicate's
  revenues by hand; a simulation of a running total.
- shrunk's credible interval (`tests/test_noise_shrunk.py`): each row's posterior averaged over rho by SciPy's quadrature,
  the matched Beta's quantiles from its `beta.ppf` (within 2e-4), at two levels; a formula around it; a sum and a
  difference of two; simulations of groups whose rates are drawn from a Beta (many groups and few). SciPy is a test dependency only (skipped without it).
- What an inner statement counts (`tests/test_noise_groups.py`), the outliers ranked again (`tests/test_noise_reranked.py`), the
  fits per replicate (`tests/test_noise_refitted.py`): steps 19 to 21 say how.

## Step 32: a row without an entity, met by its own key

100 ads of guests, all of the summer: `ads@summer / ads` had 0.72 to 1.28 for 1 to 1 (the bootstrap 0.76 to 1.36), and `ads@summer + ads` 172 to 228 for 161 to 239: each ad was a unit
in each part, so the parts' covariance on it was lost. Decided:

- **The key of the fact's table names the row**: `~ads:17` beside the entities' keys as texts, in each reading per unit (builder/guests.py). Everything after a reading sums by the unit's key already:
  the moments of one key set and of two (`@total`), the counts of units, the bootstrap's hashes. So two parts, a part and the whole, and two windows meet on it.
- **Only where it can matter**: two instances of one table read apart, and rows that may lack an entity: not where `not_null` names the entity's column, nor where the data profile found none. A text
  groups slower than a number: 4 million ads of 500 thousand people by shop, one in five a guest's, 2.3 s of CPU before and 2.8 after; without guests the statement is the one it was.
- **Without a key** nothing tells the row in one part from that in the other (its values may repeat): the interval is as before, and `NOISE` says how many such rows there are and what cures it.
- **Not under a trim or a cap** (its scores are joined by the entity's own key), nor for a quantile, an inner statement, the interval of a difference: SEMANTICS section 12 says it.

Tests: `tests/test_noise_guests.py`, by hand from the units.

## Open questions

1. Totals under the Poisson model (V = sum y^2) or no interval for totals, only for means and ratios as the A/B
   platforms do. Built: the Poisson model (a total's noise is what a dashboard's week-to-week question is about).
2. Rows without an entity: one draw per row (built), or one draw per cell for all of them (wider), or no interval.
3. A funnel per a key other than the entity (a session): each key counted as its start's entity's (built: a session
   belongs to one customer), or the key itself one draw (narrower where a customer has many sessions), or none.
4. A state under `intervals` reads each entity's rows held on each day (built: the shortcuts that sum several entities'
   rows first are not taken), or no interval for a state where the shortcut would be faster.

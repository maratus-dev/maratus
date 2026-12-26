# Design: experiments as part of the model

"Experiments as part of the model". The keys are
`experiments` in a model and `experiment` in a request (docs/reference.md); the rule in SEMANTICS.md (section 16); the
use in docs/experiments.md ("Experiments").

An A/B test read by hand goes wrong in a few well-known ways, and an assistant writing SQL trips on every one of them:
it counts events instead of users (a user with ten orders weighs as ten draws), it counts what a user did before being
exposed, it keeps users who saw both variants, it compares totals of arms of different sizes, it trims each arm at its
own percentile, it reads an interval although the split itself is broken (a sample ratio mismatch), and it looks every
day at an interval made for one look. Experimentation platforms (GrowthBook, Eppo, Statsig, Amplitude, Mixpanel) do
each of these right; semantic layers have no notion of an experiment. The engine has most of the parts: the entity is
the unit, an anchor starts each life, life windows count days from it, intervals come from the entities' own totals
with the delta method, and a trim in a comparison already cuts both sides at one pooled threshold (`TRIM_POOLED`). An
experiment puts them together so that the right reading is the only one the request can ask for.

## How others do it

| question | GrowthBook | Eppo | Statsig, Amplitude, Mixpanel | what we took |
|---|---|---|---|---|
| the unit | the user (the hash attribute) | the subject | the user | the model's entity |
| what an assignment is | an exposure event: user, experiment, variation, timestamp | an assignment row: subject, variant, timestamp | an exposure event | a table of rows (entity, variant, exposure time); several rows per entity allowed |
| when metrics start | at the user's first exposure (metric window from it) | at the first assignment | at the first exposure | at the first exposure: it is the anchor of every life, so `@D7` is the first 7 days from it |
| a user in two variants | "multiple exposures": removed from the analysis, a warning above 1 % | "subjects seen in multiple variants are removed from analysis" | Amplitude: "exclude users who variant jumped" (an option); counts them in each variant otherwise | removed, counted in a note (`VARIANTS_MIXED`) |
| the value of a variant | a mean per user (sum over users / users), or a ratio of two sums (the delta method) | the same | the same | a measure that adds up over units is read per unit; a ratio as it is |
| the lift and its interval | relative lift (μT − μC) / μC, its variance by the delta method; absolute optional | the same | the same | relative lift, its interval by the engine's delta method over the entities (or the bootstrap) |
| outliers | winsorizing at a percentile pooled over the variations | winsorizing, pooled | Statsig: capping per metric, pooled | a trim's or a cap's threshold read over the units of every variant together |
| sample ratio mismatch | chi-square against the planned weights (p < 0.001 by default) | Pearson's chi-square, α = 0.001 | Statsig p < 0.01; Amplitude a sequential chi-square at α = 0.01; Microsoft ExP p < 0.0005; Harness p < 0.001 | Pearson's chi-square of the assigned units against `split`, p < 0.001 (GrowthBook's and Eppo's default): a note that the comparison must not be read; the numbers are still shown |
| CUPED | the same metric in a pre-exposure window (14 days by default), θ pooled over the variations | the same | Statsig, Amplitude, Mixpanel (2 weeks by default) | stage 2 below |
| peeking | sequential testing: asymptotic confidence sequences (Waudby-Smith et al.), tuning N* = 5 000 | sequential (mixture SPRT) | Amplitude and Mixpanel: sequential by default (mSPRT) | stage 3 below |

Sources: GrowthBook's documentation (statistics/details, statistics/sequential, statistics/cuped, the knowledge base on
multiple exposures), Eppo's (statistics/sample-ratio-mismatch, the data pipeline and diagnostics pages), Amplitude's and
Mixpanel's (sample ratio mismatch, variant jumping, CUPED, sequential testing). Papers: Deng et al. 2013 (CUPED), Deng et al. 2018 (the delta method), Wang and Burke 2019 (winsorizing two
arms at one threshold), Charette 2025 (CUPED with trimmed means), Johari et al. 2017 (always-valid inference).

## The model

```yaml
experiments:
  new_checkout:
    table: exposures                 # rows: who saw which variant when (several rows per entity are fine)
    entity: customer_id              # the column with the entity's key
    variant: variant
    exposed: exposed_at              # a date or a timestamp: the first one of an entity starts its life in the test
    control: control                 # the variant the others are compared with
    split: {control: 0.5, treatment: 0.5}   # the planned shares, for the sample ratio check
    where: "experiment_id = 'new_checkout'" # optional: one table of exposures for many experiments
    ends: 2026-03-31                 # optional: the planned last day; nothing after it is read
```

Checked when the model is loaded: an entity exists; the names are plain; the shares are numbers above 0 that add up to
1 (within 1e-9); the control is one of the variants; at least two variants; the experiment's name is no dimension,
measure, modifier or anchor already (it becomes the variant's dimension in an experiment's request).

## The request

```python
engine.run({"experiment": "new_checkout", "measures": ["revenue@D14", "buyers@D14", "aov@D14"], "as_of": "2026-03-20"})
```

One row per variant (the control first by the variant's own order), the key column named after the experiment; then
`new_checkout.units`, the units exposed (each counted once); then each measure as asked, read per unit where it adds up
over units; then each measure's lift against the control, `<measure>__lift`; then the intervals of all of them
(`__low`, `__high`; `__lift_low`, `__lift_high`), 95 % unless `intervals` gives a level or `{bootstrap: n}`.

### Decisions

1. **The unit is the entity, its life starts at its first exposure.** The engine's anchor is that day: the request is
   compiled against the model with one more anchor (the experiment's), the default for every measure in it. Life
   windows count from it (`@D14`: the exposure day and the 13 after it), and only units that have lived the window by
   `as_of` count (a unit exposed yesterday is in no `@D14` yet). A measure without a life window counts from the
   exposure day up to `as_of` (`@DAY0+`), never a row before it. Life windows count days; on the exposure day itself a
   fact that says the moment of its rows (`time`, as a funnel's facts do) is read from the exposure's moment: its rows
   dated on that day or later and timed before the exposure are not read (derived.py wraps the fact's table for the
   experiment's request; until 23 Dec 2026 the day of the `time` was asked, and a sale of the evening before, booked on
   the exposure day, was counted), as
   GrowthBook and Eppo compare timestamps; otherwise they would count as the variant's effect. A fact with dates only
   cannot be cut so: its rows of the exposure day are counted whole, and the note `EXPOSURE_DAY` names it (over a cut by day everywhere). The rows of the exposure day before its moment are
   in no window, CUPED's covariate included (it reads the days before the exposure day). The cut is the fact's own: of two facts on one table,
   an order by the time it was made and by the time of its refund, the first of the model cut both. The table is read once, so measures of two facts that cut
   it apart are refused in one request, with the reason.
2. **A unit in two variants is counted nowhere.** Its exposures up to `as_of` name two variants: it has no variant and
   no anchor, so no measure counts it, and the note `VARIANTS_MIXED` says how many (Eppo and GrowthBook remove them; a
   share that grows says the assignment leaks). Exposures after `as_of` are not read.
3. **Units are the entity table's rows.** A unit exposed but missing from the entity table (a visitor who never became
   a customer, where the entity table holds customers only) cannot be counted per unit: the note `UNITS_UNKNOWN` says
   how many; the entity table should hold every unit (the users, not the buyers).
4. **Per unit.** A measure that adds up over units (a sum, a count, a distinct count of the entity, a nested sum per
   entity, and a formula of degree one in them: `revenue - refunds`, `100 * revenue`) is divided by the units it was
   counted over: the units that have lived its life window, kept by its trim and by its filters on the entity's own
   dimensions (`revenue@D14@de` is the revenue of German units over the German units). A filter on another dimension
   (`revenue@paid`) does not change the units: paid revenue per unit. A ratio (degree zero: `aov`, `revenue@share(paid)`,
   an average, a median) is read as it is: GrowthBook's ratio metrics. A formula of mixed degree (`revenue - aov`), or
   one the engine cannot place (a CASE, a function), is refused with the reason: there is no per-unit reading of it.
   A distinct count of other values (campaigns used) does not add up over units and is refused too.
5. **The lift** is `m / m@control - 1` per row, `m@control` the control's value (the measure in the variant `control`,
   not broken down by the variant), so the formula is the engine's and so is its interval: the delta method over the
   entities' totals, with the covariance of the parts (two variants share no unit, so it is GrowthBook's formula (2)
   for a mean; for a ratio the delta method of both ratios). The control's own row holds 0. `intervals` with
   `bootstrap` takes the bootstrap for it instead.
6. **One threshold for a trim.** A trim or a cap ranks the units of every variant together (in each group of the other
   keys of `by`): Wang and Burke, and every platform, winsorize the arms at a pooled percentile; a threshold per arm
   would move the lift by chance alone. The note `TRIM_POOLED` says so.
7. **Sample ratio mismatch.** The units each variant was assigned (exposed up to `as_of`, in one variant only) against
   `split`: Pearson's chi-square with k − 1 degrees of freedom. Below p = 0.001 the note `SAMPLE_RATIO_MISMATCH` says
   the comparison must not be read (the assignment or the logging is broken; the units that stayed are not a random
   split), with the counts and the expected counts; the numbers are still shown, as every platform shows them under a
   warning. Above it, the `EXPERIMENT` note gives the p-value. Computed by `engine.run` from the answer's rows (the
   counts are columns of the statement), as `WITHIN_NOISE`.
8. **The planned end.** With `ends`, a request as of a later day reads up to `ends` (the answer's `as_of` says so): the
   days after the test, when every unit gets the winner, are not the test.
9. **Other keys of `by`** split each variant (a segment: country): the lift in each group is against the control of the
   same group; a trim ranks within the group; the sample ratio check is over the whole experiment.

### Refused, with the reason

- `period` (the experiment is read from each unit's exposure; `cohort` picks units by their exposure day), `anchor`
  (the exposure is the anchor), `totals` and `subtotals` (a row adding up the variants is not a variant), `having`,
  `sort` and `limit` (the rows are the variants), `sample`, `timezone`, `snapshot`, `intervals: false`;
- a modifier that reads other days than the unit's own from its exposure: a shift, a window over dates, `@before`,
  `@after`, `@anchor`, and `@total`, `@by`, `@ignore` (the variant is the comparison); `@delta`, `@relative_change`;
- `@same_entities`: each unit is read from its own exposure on, with no answer periods or date-key cells to compare
  entities across (kept refused);
- a measure of a fact without the entity (ad spend: no unit), and the degree cases of decision 4.

### Known then (`known_as_of`)

A request of an experiment takes `known_as_of`, as any request does: the exposures are read as the rows
loaded by that moment by the experiment's `loaded_at` (an optional key of the experiment; read whole, and named in
`KNOWN_AS_OF`, when absent), and the model's facts by their own `loaded_at`. Without `as_of` the request is as of the
moment's day less the model's `as_of_lag`, so the exposures read are those exposed up to that day and loaded by the
moment. Late exposure rows leave their units (or un-mix a unit whose second variant was loaded late) and late facts
leave the arms' values; `EXPERIMENT_ENDED` caps the day as before.

## Stage 2: CUPED

A unit's value of a measure in the days before its exposure says much of its value after it (a customer who checks out
often keeps doing so), and it cannot depend on the variant: it was there before the test. CUPED (Deng et al. 2013)
subtracts what it explains from each variant, which removes the noise it carries and the chance imbalance of the
arms before the test (in the shop's data the control's units happened to check out more before their exposure: the
plain lift of `checkout_value@D14` is +3 %, the adjusted one +20 %: the adjusted difference is the plain one minus
theta times the arms' difference before the test, 0.54 x 27). The variance falls by the share of it the covariates
explain within the variants, 1 - R^2 over both together (R^2 = 0.30 here; with x alone 1 - rho^2): the intervals are
some 16 % narrower (21 % in the control, where rho is 0.60, 14 % in the treatment, 0.52).

```yaml
experiments:
  new_checkout:
    ...
    cuped: 14                        # the days before the exposure whose value adjusts each measure
```

With `cuped`, every measure the request reads per unit is also given adjusted: `<measure>__cuped`, its lift
`<measure>__cuped_lift`, and their intervals (`_low`, `_high`), next to the plain columns, which stay: the adjustment is
a reading of the same test, never a silent replacement. The note `CUPED` says which measures are adjusted, how, and
which are not and why.

### Decisions

1. **The covariate is the same measure before the exposure**, `m@life(-cuped, -1)` with `m`'s other modifiers (the
   `cuped` days up to the day before the exposure): Deng et al. found it the best one (section 4.1), and GrowthBook,
   Statsig, Amplitude and Mixpanel all default to it (14 days for GrowthBook and Mixpanel). The model names the window,
   not the request: the test's reading is decided before it is read.
2. **A unit with no data before the exposure** (a customer who was not one yet) has a covariate that is not 0 but
   undefined. Deng et al. (section 4.2) add an indicator of whether the unit was there before as a second covariate,
   with the missing value set to any constant (0 here): the units are then adjusted within two strata, those that were
   there and those that were not. Whether an entity was there before its exposure is read from the model's own anchor
   of the entity (its first order, in the shop): the indicator is `anchor < exposure day`. Mixpanel and GrowthBook set
   the missing value to 0 without the indicator; Charette and Boudreault (2025, 5.2) impute the pooled mean, which
   leaves such a unit unadjusted. The indicator is what the paper does, and it is never worse than either: where it
   does not vary it drops out (decision 3).
3. **One theta, pooled over the variants**: the regression of y on the covariates z = (x, seen) over every unit, each
   variant's units centered on their own means (Deng et al. 3.2: "the same theta has to be used for both control and
   treatment"; Charette and Boudreault eq. 17 sums the arms' covariances the same way). Solved in the statement as two
   equations; when the indicator does not vary (every unit was there) or goes with x exactly, x alone; when x does not
   vary, the indicator alone; when neither does, no adjustment. "Does not vary": a centered sum of squares below 1e-9
   of the raw one, so that a sum in another order does not flip the choice.
4. **The adjusted value is a mean**: `ybar_v - theta . (zbar_v - zbar)`, zbar the covariates' mean over the units of
   every variant (Charette and Boudreault eq. 18). It is the variant's value as if its units had the covariates of all
   the units, readable next to the plain value, and its ratio to the control's is a relative lift (their section 4.2:
   the original CUPED gives a difference only).
5. **Its variance** is that of `y - theta . z` over the variant's units divided by n (the engine's variance of a mean
   per unit, sum of squares / n^2: with theta = 0 the interval is the plain one), theta taken as known (as every
   platform does: its own noise is of a smaller order). The lift's interval is the delta method of two independent
   means, as the plain lift's (GrowthBook's (2)); the control's row holds 0 with no width.
6. **Which measures**: those read per unit (degree one) without a trim or a cap. A ratio (`aov`) would need a covariate
   for each of its parts (GrowthBook's regression adjustment of ratio metrics); a trimmed or capped measure needs
   Charette and Boudreault's method (each of y and x trimmed at its own threshold, the covariance from the winsorized
   pairs). Both are named in the note, not built. A guard that empties
   a measure empties its adjusted value too.
7. **In the same statement**: the engine's statement of the answer, joined on its keys to a statement over the units'
   own rows (the request asked by unit, `__x_<name>_unit`, with `m`, its covariate, whether the unit counts for it and
   `__x_<name>_seen`): per variant the sums of y, x, seen and of their squares and products, then the pooled ones by a
   window over the variants (in each group of the other keys of `by`), theta, the adjusted values and their lifts
   (`experiments_sql.py`). Plain SQL for every database: CASTs to DOUBLE, no division of integers, `nullif` before
   every division, `greatest(..., 0)` under every square root, `IS NOT DISTINCT FROM` on the keys (Oracle's DECODE).

Tests (`tests/test_experiments.py`): the adjusted values, their intervals and the lifts against a reference written by
hand from the units' rows (SQL over the raw tables, then the least squares in Python); the interval narrower than the
plain one; the variances' ratio to the plain ones, 1 - R^2, and the shift of the difference by theta, by hand; a
reading without the indicator differs; by country, each country's own theta and control; the measures
left as they are, with the note.

## Stage 3: always-valid intervals

A 95 % interval holds the true lift 95 % of the time when it is read once, at a size fixed before the test. Read
every day and stopped at the first day it leaves 0, it calls a lift of 0 a win or a loss far more often: in the
test's own simulation (400 A/A tests, 40 looks of 50 units an arm, seeded) 31 % of the time, against 4.3 % for the
same interval read once at the end and 1.0 % for the always-valid one (whose width at 2000 units is 1.55 times the
fixed one's). That is how experiments are read in practice, and how an assistant would read them ("is it
significant yet?").

```yaml
experiments:
  free_shipping:
    ...
    ends: 2026-03-31                 # the planned end
    sequential: 2000                 # read at any time: always-valid intervals, tightest at 2000 units
```

### Decisions

1. **Without `sequential`, the answer says so.** The note `PEEKING`: read before `ends`, or without `ends`, the
   intervals hold for one reading at a planned size, and what goes wrong otherwise (Johari et al. 2017); at `ends`
   the reading is the one they hold for. Nothing is refused: the numbers are right, their reading is the risk.
2. **With `sequential: N`, the lifts' intervals are always valid**: the mixture sequential probability ratio test
   (Johari et al., eq. 7) with a normal mixture N(0, tau^2) over the effect, its interval at level 1 - alpha for an
   estimate with variance V: `+- sqrt(V (V + tau^2) / tau^2 (log((V + tau^2) / V) - 2 log alpha))`. tau is set as
   GrowthBook sets it (Howard et al. 2021's normal mixture is the same boundary): tau^2 = rho^2 sigma^2, sigma^2 = V n
   the variance per unit (n the units the two rows compare), rho^2 = (-2 log alpha + log(-2 log alpha + 1)) / N, so
   that the interval is tightest at N units; with r = n rho^2 the half-width is
   `se sqrt((1 + r) / r (log(1 + r) - 2 log alpha))`. N is the units planned, the model's choice, made before the test
   (Johari et al. 5.4 tune tau to a prior of effects; the units planned are what a team knows).
3. **The estimate and its variance are the fixed interval's**: the lift and its standard error by the delta method
   (the plain lift's read off its upper bound in SQL, the lower one may be clipped; CUPED's from its own variance), as
   Johari et al. section 6 apply the mSPRT to the difference of two streams by its asymptotic normality. So
   `intervals: {bootstrap}` is refused for a sequential experiment.
4. **Only the lifts**: the comparison is what is stopped on; the values' intervals stay for one reading, and
   the note `SEQUENTIAL` says so. `WITHIN_NOISE` reads the always-valid bounds.
5. **In SQL**: the answer's statement rewritten around (experiments_sql.py), the units of each measure a hidden
   column (`__xu<k>`), the control's by a window over the variants; `ln` and `sqrt` with `nullif` and `greatest` as
   everywhere else.

Tests: the always-valid bounds against the formula by hand from the units' rows (wider than the fixed ones by more
than half); a seeded simulation of 400 A/A tests read 40 times (the fixed interval errs in more than 15 % of them, the
always-valid one in at most 5 %); the notes before, at and without the end.

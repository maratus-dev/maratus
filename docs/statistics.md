# Sketches, samples, noise

Approximate counts, a sample of the entities, intervals, customers who will come back. [Back to the README](../README.md).

## Approximate distinct counts and quantiles

`"approximate": true` in a request counts the distinct values of its measures (`buyers`, `visitors`) approximately where
the database can: DuckDB and pg_duckdb with `approx_count_distinct` (HyperLogLog, a few percent off; before DuckDB 2.0 a tenth off and
up to a half, so counted exactly there), ClickHouse with
`uniq` (exact up to 65 536 values, then about 1 % off), Trino with `approx_distinct` (HyperLogLog, about 2.3 % off), Oracle with
`APPROX_COUNT_DISTINCT` (HyperLogLog, a few percent off). PostgreSQL has none built in and counts exactly; with
pg_duckdb the schema the extension was created in (`public`) must be on the `search_path`. A note names
the measures and says how they were counted. A dimension from a measure stays exact: an approximate count could move
a customer into another group.

The answer shows how far off it may be: `buyers__low` and `buyers__high` hold the count within the sketch's 95 % error, a
formula's with the errors of its parts added up, and an exact measure's value twice. `"approximate": ["counts",
"quantiles"]` reads medians and quantiles from a quantile sketch too (a t-digest, Greenwald and Khanna's summary or KLL, by the
database; PostgreSQL has none and refuses it), their interval the values at the two ends of its rank error (1.8 % of the values at
the median, 0.6 % at the 99 % quantile on DuckDB): the median price by month over 411 million events does not fit in
6 GB exactly; the sketch answers it, with the 90 % quantile and both intervals, in 58 s. Trim thresholds stay exact: they are not what a trim costs
(`docs/design/sketches.md`, with the measured errors).

```python
engine.run({"measures": ["buyers", "median_order"], "by": ["month"], "approximate": ["counts", "quantiles"]})
#   month  buyers  median_order  buyers__low  buyers__high  median_order__low  median_order__high
```

On the 411 million REES46 events (DuckDB, 4 threads, `bench/approximate.py`): visitors
and sessions by day for a month 5.3 s -> 1.6 s, buyers and orders by month and category 1.8 s -> 0.5 s, visitors by
month over seven months 13.5 s -> 8.5 s; the largest error of a cell 5-8 % (DuckDB's HyperLogLog is coarser than
"a few percent" on some cells: use it to explore, not to report).

**The largest groups, counted exactly.** The twenty products with the most visitors need the visitors of twenty products, not of
four hundred thousand:

```python
# the model of bench/rees46
engine.run({"measures": ["visitors", "views"], "by": ["product"], "sort": ["visitors", "desc"], "limit": 20,
            "candidates": {"sample": 0.05, "keep": 200}})
```

The 200 products that look largest on one customer in twenty are counted over every row, in the same statement, and the
largest twenty of them shown. The values are exact; a product the sample missed is not shown, and the note `CANDIDATES` says
how many were counted. On REES46 the twenty products with the most visitors take 13-18 s instead of 42 s, and are the true
twenty; a plain count or a sum gains nothing (`bench/candidates.py`): it is for distinct counts over very many groups.

## A sample of the entities

*Experimental ([what that means](reference.md#the-core-and-what-is-experimental)).*

`"sample": 0.1` in a request reads one entity in ten, each with all of its rows, as Mixpanel's and Amplitude's sampled
queries do: a cohort, a funnel, a retention or a count of buyers from the sample is the same measure over fewer customers,
the same ones on every database. Sums, counts and distinct counts of the entity are scaled up and come with their 95 %
interval (`revenue__low`, `revenue__high`); averages, ratios and quantiles are read as they are; a fact without an entity
is read in full. A distinct count of other values (campaigns) cannot be estimated from a sample: with `"approximate": true`
it is read over every customer by a sketch. The column `is_few_sampled` is true where too few sampled customers stand
behind a row to trust the interval, and a guard reads the sample as it is. The note `SAMPLED` says how each measure was
read; rows without an entity are left out, and a sampled request reads no rollup. All the rules:
[docs/design/sampling.md](design/sampling.md), the keys of a request in [the reference](reference.md).

```python
engine.run({"measures": ["revenue", "buyers", "aov"], "by": ["month"], "sample": 0.1})
#   month  revenue  buyers  aov  revenue__low  revenue__high  buyers__low  buyers__high  aov__low  aov__high  is_few_sampled
```

On the 411 million REES46 events at a tenth of the users (DuckDB, 4 threads, `bench/sampling.py`): views, carts and
visitors by month 35.9 s -> 13.3 s, each cell within 1 % of the whole answer and inside its interval (half width about
0.9 %). On a smaller scan the md5 of the 16 million users costs more than it saves (revenue by month 0.3 s -> 1.5 s,
visitors by day for one month 2.0 s -> 4.1 s): sampling at query time pays on the large scans. Three ways not to pay it
at each request (docs/reference.md, `sample`):

```yaml
samples: {tenth: {fraction: 0.1}}                  # the sampled customers' rows kept in tables: rollup-sql model.yaml tenth_events
entity: {table: users, key: user_id, hash: user_hash}      # the hash of the key computed when the table is loaded
facts: {events: {table: events, sample_by: intHash32(user_id)}}   # ClickHouse: the table's own SAMPLE BY (another sample, says a note)
```

From a stored tenth the same views, carts and visitors by month take 5.2 s instead of 34 s, from a stored hundredth 0.9 s
instead of 48 s with errors of about 1 % (4 threads, 6 GB, beside other work; `bench/sampling.py`, docs/design/sampling.md).

A sum that rests on a few large customers is badly sampled: whether one of them is drawn decides it. **Keep them
whole**, and sample the others:

```python
engine.run({"measures": ["revenue"], "by": ["week"], "sample": {"fraction": 0.1, "whole": {"measure": "revenue", "above_quantile": 0.99}}})
```

Every customer above the 99 % quantile of revenue over the period is read and counts as 1, the others are a tenth, each
counting as 10; the interval is of the others only. On the shop's data, where one customer in 53 spends forty times more
(`bench/sample_cells.py`, the largest tenth kept whole), the weekly revenue cells flagged `is_few_sampled` hold the truth
in 91-92 % of samples instead of 62-76 %, and their interval is four times narrower.

Or say how wrong the answer may be, and let the statement find how many customers that takes:

```python
engine.run({"measures": ["orders", "revenue"], "by": ["month"], "sample": {"error": 0.01}})
```

A pilot of one customer in a hundred measures how much the customers differ, Cochran's formula gives the fraction that
keeps every row's 95 % interval within 1 % of its value, and the answer reads it, in one statement; the column
`sample_fraction` says which it was. Where the pilot has too few customers to tell, every one is read. `whole` goes with
it: a skewed revenue that needs every customer needs one in twenty once the largest are kept whole
(`bench/sample_error.py`).

## Is it noise?

Revenue rose 4 % this month: is that more than the customers' own wandering from month to month? `"intervals": true`
in a request gives each measure its interval (95 %; `"intervals": 0.9` for 90 %) in the columns `revenue__low` and
`revenue__high`, computed in the same statement from the **entities' own totals** (the **noise**): each customer is one
draw, its total in the row, so a customer with ten orders weighs as one, as every experimentation platform counts
(Statsig, Eppo, GrowthBook, Amplitude, Mixpanel: by the user, not the event). The note `NOISE` says what the interval
is clustered by (`clusters: customers`); for a measure that is an average over rows that repeat the entity (an average
price over orders) it adds that the dependence within another dimension (a product) is not counted: the interval
clusters the rows by the entity alone. A sum's variance is the sum of the
customers' squared totals, a count of buyers is a Poisson count. A ratio, an average or a formula takes the **delta
method**: its slope along each of its measures, with their covariance (revenue and buyers of one customer go
together; Mixpanel's formulas assume they do not). A comparison with a shift, `revenue@delta(-1, month)` or
`@relative_change` (`@delta(-1, period)` for "the period before"), has its interval too, a customer who bought in both months
counted once with the difference: where it holds 0, the note `WITHIN_NOISE` says in how many rows, so that an assistant
does not call that change a rise.

```python
engine.run({"measures": ["revenue", "arppu", "revenue@relative_change(-1, month)"], "by": ["month"], "intervals": True})
#   month  revenue  arppu  revenue@relative_change(-1, month)  revenue__low  revenue__high  arppu__low ...
# note: revenue@relative_change(-1, month): its 95 % interval holds 0 in 1 of 3 rows: there the change is within the noise ...
```

A measure of a fact without an entity (ad spend) is exact, its value in both columns. A share of all
(`revenue / revenue@total`), a window over dates, a state, a funnel's step, a nested measure and one of another anchor have
one, each customer's own rows read as the cell reads them; a quantile has none (the bootstrap below gives one), and the note
`NOISE` says which and why. With `sample` the interval holds the sample's error too. A difference between two
requests has intervals of its parts and of its whole difference ([Why two numbers differ](explain.md#why-two-numbers-differ)).
An average or a sum over groups (AOV by shop, averaged) needs people behind it: where fewer than 100 move a row's value, the
note `INTERVAL_FEW_ENTITIES` says that the interval there may be too narrow, and in how many rows.

A trimmed or capped measure (`revenue@no_whales`) counts the noise of its threshold too: the quantile it cuts at is
read from the same customers, and another draw would move it, so each customer's pull on it is in the interval (for a
trimmed mean that is Yuen's winsorized variance). In a comparison (`revenue@no_whales@relative_change(-1, month)`) both
months are cut at one threshold, the quantile of their customers together, as experiment platforms winsorize two arms
at a pooled quantile: two cuts of their own would move the change by chance alone (note `TRIM_POOLED`). The normal interval is symmetric, so for a total of a few large
values it would pass below 0, and for `@relative_change` below -100 %: a measure that cannot be negative (a count, a sum the
model marks `never_negative: true` or whose values the data profile finds none below 0 of) keeps its low bound at 0,
its `@relative_change` at -1, and the note `INTERVAL_CLIPPED` says in which rows the interval was clipped, approximate there. `"intervals": {"scale": "log"}`
takes the interval of such a measure on the logarithm instead: above its lowest value by itself, its longer side
upwards, closer to its level for a week of thirty customers (92 % against 89 % of simulated totals of lognormal amounts),
the same as the normal one for thousands.
A cut at a quantile of a count (orders per customer) can sit on a step: 3 orders in this draw, 4 in the next. The note
`INTERVAL_TIED_THRESHOLD` says in how many rows it does; the interval may be far too narrow there.

"The best campaign" by conversion is often the one with five visitors. `shrunk(conversions, visitors)` in a formula
puts next to the raw rate one pulled towards the rate of all the rows beside it, the more the smaller the group:
beta-binomial empirical Bayes (the prior's mean the pooled rate, its spread what the rates vary beyond their binomial
noise, by the method of moments), in closed form over the answer's rows, so one statement on every database. With
`intervals`, a measure `shrunk(conversions, visitors)` gets its credible interval: wide for the five-visitor campaign,
narrow for the five-thousand-visitor one, and wider where few rows are beside it (the prior fitted to them is itself
uncertain, Morris 1983). A formula of it with numbers (`100 * shrunk(...)`, `1 - shrunk(...)`) carries the interval
through; so does a sum or a difference of two such rates, or a rate's change since a month before (`@delta(-1, month)`), wider for two outcomes of the same visits, which can
go against each other. Beside another measure it has none.

The number of campaigns used, or of products bought, has an interval too: a customer's part in it is the number of values
that no other customer has, for only those leave with it.

*Experimental ([what that means](reference.md#the-core-and-what-is-experimental)).*

For the measures the delta method cannot take, `"intervals": {"bootstrap": 200}` asks for the **Poisson
bootstrap** (as A/B platforms at scale do it, Chamandy et al., Google, 2012): 200 replicates in the same statement, in
each every customer weighted by a Poisson(1) count drawn from a hash of its key and the replicate's number, so that a
median, a percentile or any formula (`greatest(revenue, spend)`) gets the interval between the
replicates' 2.5 % and 97.5 % values; so does a calculation over the answer's rows, `running(revenue)` or
`rank(revenue)`, computed again over each replicate's rows (how far a campaign's place moves with the noise), and a
forecast, fitted again to each: the interval of the line, not of next week's value (`forecast_low` and `forecast_high`
are that one's). A percentile near the last value found has the trouble of a maximum, so it has an interval only where
enough customers stand beyond it: 16 in the row for a median, 80 for the 0.9 quantile, 800 for 0.99 (counted by their rows: a few with
most of the orders count for few). A minimum and a maximum have none: no resampling finds a value larger than the largest
found, and such an interval, stated at 95 %, held the truth in 30 to 63 % of simulated draws. A median without the outliers (`median_order@no_whales`) ranks the outliers again in every replicate.
The weakest country's revenue (`min` per country) has none by either method, nor the largest, the median or
the standard deviation of the groups' values: the least of several close values is the luckiest of them, no
resampling tells by how much, and the note says so. Deterministic: the same request gives the same interval on every database. It
costs more than the delta method: on REES46's 411 million events revenue, buyers and arppu by month take 0.7 s with
intervals by the delta method, 4.3 s by a bootstrap of 200 replicates, giving the same widths. The design, the formulas
and the prior art: `docs/design/noise.md`.

A survey's margin of error comes from its replicate weights, declared on the fact:

```yaml
facts:
  answers: {table: puf, survey: {weight: PWEIGHT, replicates: "PWEIGHT1..PWEIGHT80", method: fay, factor: 0.5, waves: WEEK}}
```

`"intervals": 0.9` then gives every weighted sum, share, ratio and change between waves the margin the publisher's method
gives. A weight without replicates is named (`SURVEY_NO_REPLICATES`), never passed off as a margin of error
([why](design/survey-weights.md)).

## How many will come back

`engine.lifetime("orders", days=90, by=["country"], money="revenue")` says how many purchases the customers will make in
the next 90 days, how likely they are to be still alive and what that is worth. One statement counts each customer's history
(the days with a purchase after the first, the last one, the age), and Python fits BG/NBD and Gamma-Gamma (Fader, Hardie and
Lee 2005; Fader and Hardie 2013) to those counts: no row leaves the database, and no other library is needed. The notes give the
parameters (`LIFETIME_FIT`) and say when not to trust them (`LIFETIME_UNSURE`). A history with too few repeat purchases to fit,
as the shop's, is refused with the reason. The rules and the prior art: `docs/design/fits.md`.

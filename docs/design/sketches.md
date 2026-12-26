# Design: answers from sketches, and candidates

Built from the item "Approximate answers on request, next". A sketch reads every row and keeps a small
summary of the values: its error is of the summary, not of who was read (docs/design/sampling.md is the other way to be
approximate). The rule of both: an approximation is asked for, its error is in the interval and in a note, never the
default. The keys are in docs/reference.md (`approximate`, `candidates`).

## How others do it

| tool | distinct counts | quantiles | the error |
|---|---|---|---|
| DuckDB | `approx_count_distinct` (HyperLogLog), not mergeable by SQL | `approx_quantile` (a t-digest), a list of quantiles from one digest | not documented |
| ClickHouse | `uniq` (a sample of the hashes, exact to 65 536), `uniqState` / `uniqMerge` | `quantileGK(accuracy, q)` (Greenwald and Khanna), `quantileTDigest`, `quantileDD` | GK: the rank within 1 / accuracy |
| Trino | `approx_distinct` (HyperLogLog, 2.3 %), `approx_set` / `merge` | `approx_percentile` (a t-digest) | the count's standard error; none for the quantile |
| Oracle | `APPROX_COUNT_DISTINCT`, `..._DETAIL` / `..._AGG` | `APPROX_PERCENTILE` | none in the reference |
| SQL Server | `APPROX_COUNT_DISTINCT` | `APPROX_PERCENTILE_CONT` (KLL) | 2 % with 97 %; the rank within 1.33 % with 99 % |
| Snowflake, Databricks | `APPROX_COUNT_DISTINCT`, HLL and KLL sketches as values | `APPROX_PERCENTILE` (a t-digest), KLL | the standard error in the text |
| PostgreSQL | none built in | none built in | |
| Looker, Cube, DAX | `approximate: yes`, `count_distinct_approx`, `APPROXIMATEDISTINCTCOUNT` | `percentile` with the database's own | not shown |

None shows the error in the answer. The papers: Flajolet, Fusy, Gandouet and Meunier 2007 (HyperLogLog), Dunning and Ertl
(the t-digest), Greenwald and Khanna 2001, Karnin, Lang and Liberty 2016 (KLL).

## Decisions

1. `approximate: true` is what it was, the distinct counts; a list says more: `["counts", "quantiles"]`. Quantiles are not
   in `true`: a request written before would change its medians.
2. **The interval.** Every approximate answer has `<measure>__low` and `<measure>__high`, as a sampled one.
   - A distinct count read as v with a relative error e: v / (1 + e) .. v / (1 - e), e = 1.96 standard errors (the count n
     has v between n (1 - e) and n (1 + e)).
   - A quantile q: the digest's values at the ranks q - r and q + r, r the sketch's rank error. The interval is in the
     measure's units and as wide as the values are far apart there, which a rank error alone does not say.
   - A formula of several: each sketch alone moved to either end, the furthest it moves the value taken, and those moves
     **added**. Not squared and added: the sketches of a statement hash the values alike, so buyers this month and last
     month err together.
   - A measure no sketch reads: its value twice.
   - Empty, with the reason in the note: a nested measure over values that are approximate themselves (their errors do not
     add up in a known way), a measure of another anchor, a calculation over the answer's rows, a value true or false, a database that states no
     error (Oracle; Trino's quantile).
   - Empty in a cell of fewer than 500 values for a quantile: there the digest keeps each value, and it reads between two
     neighbours by another rule than `quantile_cont`, up to half a rank away.
3. **Beside a sample.** A distinct count of values that are not the entity's (campaigns, products) cannot be scaled from a
   sample of the entities: how many campaigns the other nine tenths would add is not in the tenth. With `sample` and
   `approximate: true` such a count is read over every entity by the sketch, its error in the interval, and the note says
   so. The other counts of the request are counted exactly on the sample: a sketch over it would add an error the sample's
   interval does not hold. A count under a trim, a nested one, one of another anchor stays empty (`NOT_ESTIMATED`): its
   threshold or its groups would be of the sampled entities.
4. **A rolling count** ("active in the last 30 days" by day) keeps one sketch a day and merges those of each row's window
   where the database can: ClickHouse, Trino, Oracle. DuckDB cannot keep an HLL as a value, SQL Server neither: there the
   days' distinct values are read as for the exact count, and only the counting is approximate.
5. **Not with `intervals`** for quantiles: the entities' noise and the digest's error are two intervals, and one pair of
   columns holds one. With `counts` the columns stay the entities' and the note says the sketch's error is not in them.
6. **A database without the sketch**: a distinct count is exact there and the note says so; `quantiles` is refused on
   PostgreSQL and pg_duckdb with the reason. Nothing is imitated in SQL.
7. **An operator over the values** (`change_by`, `difference`, `revision`, a feature table, a series) takes `approximate` as before and has no
   interval columns: the error of a difference of two approximate answers is not computed.

**Trim thresholds are exact (decided 22 Dec 2026).** The item asked for the threshold from a sketch, its rank error carried
into a bound on the trimmed mean. The threshold is not what a trim costs. REES46, the sum of the price per user and month
over 412 million events, 4 threads, 6 GB (rough, beside other work): the users' totals alone 18.5 s; with the exact 0.99
quantile of them 19.1 s; with the t-digest's 30.3 s. The quantile runs over a few million totals, after the rows were
grouped by user, and a digest of them is slower than the selection. A bound would read the trimmed sum at two more
thresholds, for a wider answer in more time. It would pay on a database where the exact quantile of the totals does not
fit in memory; none of ours is known to be there.

**Measured.** `bench/sketches.py`, DuckDB 2.0.1, 1 000 000 values per size of a group; quantiles of a Pareto of shape 1.2:

| values in the group | groups | standard error of the count | largest | intervals that hold it |
|---|---|---|---|---|
| 10 | 100 000 | 2.1 % | 20 % (2 of 10) | 95.7 % |
| 100 | 10 000 | 2.3 % | 10 % | 99.5 % |
| 1 000 | 1 000 | 2.5 % | 9.1 % | 99.4 % |
| 5 000 | 200 | 3.2 % | 10.8 % | 95.5 % |
| 30 000 | 33 | 3.2 % | 8.0 % | 93.9 % |
| 100 000 | 30 | 3.1 % | 6.8 % | 100 % |

DuckDB's HyperLogLog has few registers, so its error is 3.5 % at worst, not the 1 % of a larger one; e = 1.96 * 3.5 % = 6.9 %.

| values in the group, all different | largest rank error at 0.01, 0.05, 0.25, 0.5, 0.9, 0.99 (% of the values) | intervals (the ones chosen below) that hold the exact quantile |
|---|---|---|
| 500 | 0.10, 0.43, 0.56, 0.52, 0.23, 0.10 | 100 % |
| 1 000 | 0.21, 0.31, 0.43, 0.58, 0.38, 0.21 | 100 % |
| 5 000 | 0.12, 0.12, 0.28, 0.19, 0.16, 0.11 | 100 % |
| 30 000 | 0.04, 0.07, 0.12, 0.18, 0.08, 0.05 | 100 % |
| 100 000 | 0.02, 0.05, 0.12, 0.05, 0.05, 0.05 | 100 % |

Finer towards the ends, as a t-digest is made to be: r(q) = 0.1 % + 1.2 % sqrt(q (1 - q)) is above every error of this table.
But these values are all different, and prices are not. Between two values a digest interpolates, so across a tie it reads a
value on the wrong side of it, or one that no row has, and is off by more ranks. Intervals that hold the exact quantile, the
lowest and the highest of eight quantiles from 0.01 to 0.99:

| values | 0.1 % + 1.2 % sqrt(q (1 - q)) | 0.3 % + 3 % sqrt(q (1 - q)) |
|---|---|---|
| REES46, the price by day and category (cells of 500 and more) | 86-98 % | 98.9-100 % |
| REES46, the price by hour | 98-100 % | 100 % |
| 5 different values, 5 000 in a cell | 64-100 % | 100 % |
| 20 different values | 49-100 % | 94.4-100 % |
| 100 different values | 57-100 % | 99.5-100 % |
| all different | 100 % | 100 % |

So the interval is the second: 1.8 % of the values at the median, 1.2 % at 0.9, 0.6 % at 0.99. Wider than needed where no value
repeats, and it holds where they do.

`bench/approximate.py` on REES46 (412 million events), 4 threads, memory_limit 6 GB, best of 2 (the last row: 1), wall / CPU s, beside other
runs (rough; the clean ones come later):

| request | exact | approximate | largest error of a cell | intervals that hold |
|---|---|---|---|---|
| visitors and sessions by day, a month | 9.7 / 16.2 | 3.7 / 5.4 | 7.3 % | 58 of 60 |
| visitors by month | 18.9 / 47.4 | 8.1 / 26.1 | 5.2 % | 7 of 7 |
| buyers and orders by month and category | 1.7 / 4.8 | 0.4 / 1.4 | 8.3 % | 191 of 196 |
| median and 0.9 quantile of the price by month | out of memory | 57.9 / 187.4 | | |
| the same by category, a month | 5.4 / 12.4 | 5.2 / 16.3 | 5.6 % | 27 of 28 |

A quantile sketch is not faster on DuckDB; it is what answers where the exact quantile does not fit in memory.

## Candidates

"The twenty products with the most visitors": an exact answer counts the visitors of every product to show twenty.
`"candidates": {"sample": 0.05, "keep": 200}` finds the 200 largest on a sample of the entities and counts only those, over
every row. The values are exact; only which groups were counted was decided cheaply. (Fagin's and the "heavy hitters"
literature; Snowflake's and Databricks' `APPROX_TOP_K`, DuckDB's `approx_top_k`, ClickHouse's `topK` find the most
*frequent* values with a sketch and return approximate counts. None sorts by a sum, a distinct count or a ratio.)

1. The request is asked twice in one statement: over the sample for the measure of `sort`, its `keep` largest groups kept in
   the CTE `__candidates`; then over every row with the filter `by in __candidates`. A sample of the entities, not a
   sketch: it ranks by any measure a sample estimates (a sum, a distinct count of the entity, a ratio), and `sample` may name
   a stored sample, which costs next to nothing.
2. Asked for only where the choice cannot change a value: one dimension of the model in `by`, `sort` by a measure from the
   largest, `limit`. Refused with the reason: a calculation over the rows, `@total`, `@by`, `@ignore` (they read the groups not
   counted), totals, subtotals, `having`, a merge of small groups, a dimension through a bridge (a row's other
   values would be counted in part), a `sort` measure the sample cannot estimate. The smallest groups are refused too: they are
   the ones a sample misses.
3. What can go wrong is a group of the true top left out, and the note `CANDIDATES` says it: how many were counted, on which sample. The
   chance is small when `keep` is well above `limit`: a group with n entities is estimated within about 2 / sqrt(f n) of itself, so
   at f = 0.05 one of 8 000 visitors within 10 %, and it is lost only when `keep` groups pass it. `keep` is ten times
   `limit` when not given.
4. **`drivers` counts every group.** The item named it too. The parts of a change add up to the change only over all the
   groups, and the largest driver may be a group small in both periods that grew: a sample of one period does not find it.
   It costs one grouping of the two periods per dimension, not a query per group. Not built.

**Measured** (`bench/candidates.py`, REES46, the 20 largest, `keep` 200, 4 threads, memory_limit 6 GB, best of 2, wall / CPU s, beside
other runs: rough). `sampled` hashes the keys at the request, `stored` reads a stored sample:

| request | exact | sampled 0.1 | stored 0.1 | stored 0.01 |
|---|---|---|---|---|
| products by visitors (and views, carts), 7 months | 42.2 / 112.0 | 17.7 / 55.9 | 13.0 / 39.1 | 14.0 / 31.1 |
| products by views (and sessions), a month | 40.4 / 85.9 | 12.2 / 26.9 | 9.8 / 19.4 | 7.6 / 17.8 |
| products by views, 7 months | 4.8 / 17.0 | 8.4 / 28.9 | 4.6 / 14.7 | 4.3 / 13.0 |
| brands by revenue, buyers, orders, 7 months | 4.2 / 7.1 | 5.7 / 12.7 | 4.2 / 7.0 | 2.6 / 5.7 |

It pays where a group is expensive (a distinct count over many groups: 2.4 to 4.5 times), and **costs** where it is cheap (a plain
count or sum over few rows: the sample is a scan more). So it is asked for, never chosen by the engine. The true twenty were
found in full in every case with `keep` 40 and more; with `keep` 20 at a hundredth of the users 19 of them.

## Points for a chart: `chart`

A month of a busy site by the minute is a line of up to 44 640 rows: 56 points a pixel on a plot 800 wide. `"chart":
{"width": 800}` keeps of the answer the rows the picture needs, in the same statement (SEMANTICS section 5; `chart.py`;
`tests/test_chart.py`). (Beyond 10 000 periods the empty ones are not filled, with or without `chart`.)

| tool | what it does | the picture |
|---|---|---|
| M4 (Jugel, Jerzak, Hackenbroich and Markl 2014) | first, last, smallest and largest row of each pixel column, by SQL over the query | the same pixels: the line between two columns is the same segment, and inside a column it covers the pixels from the smallest to the largest value |
| `lttb` (DuckDB, ClickHouse) | the points of the largest triangles, a number of them | close, no guarantee: a spike may go |
| a coarser grain, an average a bucket | another measure of another grain | a peak is lowered; a ratio or a distinct count averaged is a wrong number |

Decisions:

1. **M4, over the answer's rows**, after formulas, `having` and total rows: every row kept is a row of the answer, so a
   distinct count, a ratio or a running value is the one the answer had. Nothing is averaged.
2. **The scale is the answer's**: the first row at the left edge, the last at the right, one scale for every line (one x
   axis). The rows with the first and the last date are always kept, so a client that scales to the rows it got has the
   same scale. `width` is the plot's in device pixels: a retina screen has two a CSS pixel.
3. **A line per combination of the other keys**, and of the flags of total rows (`is_other`, a subtotal by hour). Several
   measures: a row needed by one of them comes with all its values; extra points of a line do not change its picture. The
   ends of an interval are lines too, a band's edges.
4. **Empty values.** The first and the last row of a column are kept whatever they hold, so a break that a column begins
   or ends with is drawn. A break inside one column, between two values of it, is narrower than a pixel, and the picture
   may differ there: the break may be closed, or, when the empty row is kept because another measure has its largest
   value on it, the pixels beside it lost (of 9, 5, empty, 1, 2 are kept 9, empty, 1, 2: nothing from 9 down to 5).
   Keeping both would take more rows and still not the exact pixels.
5. **4 rows a column are not a cut**: a line of at most 4 x width rows comes back whole. A month of hours (744) is whole on
   any plot wider than 186.
6. **`limit` is refused** with it: a line with rows cut is another line. The MCP server and the HTTP example, which add a
   `limit` to keep an answer small, cut a charted answer after it.
7. **How many rows stood behind** is the column `chart_rows`, a window over the answer, so that every way to read an
   answer has it (a DataFrame, the SQL run elsewhere), and the note `CHART_POINTS` says it in words. A reader that adds
   up the points is wrong, and the note says that too.

The proof is a test, not a citation: the polylines of every row and of the rows kept, rasterised in fractions, cover the
same set of pixels, for loads with spikes and with breaks, and a sample of as many rows taken evenly does not.

The cost (22 Dec 2026, DuckDB on 2 cores, 5 M events in a month, width 800, median of 5 with the rows read into Python): a
line of 44 640 minutes, 0.098 s whole and 0.135 s as 3 133 points; two channels, 89 280 rows in 0.42 s and 6 258 points in
0.21 s. The windows cost some hundredths of a second, and the rows not sent give them back.

Before this key there was no use for it: the finest calendar key was a day, and 800 pixels need up to 3 200 points of a
line, 8.8 years of days. With minutes (docs/design/hours.md) a day has 1 440 and a week 10 080.

Not built: a key of a cohort, a step of life or an axis along the plot (their answers have hundreds of rows); the grain
chosen from the width (`auto` minutes or hours), which would change what a value is.

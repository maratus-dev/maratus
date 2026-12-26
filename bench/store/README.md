# The store model on REES46

The model a multi-category online store's analytics team would keep, on the public REES46 events (Oct 2019 - Apr 2020,
411.7 million events), and 36 questions of that team answered by it.

- `SPEC.md`: the 36 requests, each defined in plain words from the events alone, without the engine.
- `model.yaml`: the model; every request of the spec is one request of it.
- `prepare.py`: the tables built upstream, as a dbt project would (users with two anchors and the first product seen,
  products, purchases, price changes); each is a documented step.
- `run.py`: answers the 36 requests on DuckDB, one CSV per request and `summary.json` (time, rows, notes).
- `compare.py`: compares two directories of answers, request by request (exit 1 on any difference).
- `difference.py`: why revenue by orders is not revenue, the difference between two requests (below).
- `../store_independent/`: the same 36 requests computed in Polars straight from the raw monthly files, written from `SPEC.md` alone, without reading the library, its tests or this model.

```bash
python bench/store/prepare.py DATA_DIR [--months 2019-11]          # DATA_DIR/store/<full | months>/store.duckdb
python bench/store/run.py DATA_DIR/store/full                       # DATA_DIR/store/engine/<id>.csv
python bench/store_independent/calc.py DATA_DIR prepare             # DATA_DIR/store/polars_work
python bench/store_independent/calc.py DATA_DIR run                 # DATA_DIR/store/polars/<id>.csv
python bench/store/compare.py DATA_DIR/store/engine DATA_DIR/store/polars
```

## Results (12 Dec 2026)

**Equal on all 36.** The same rows in every answer, every value within a relative 1e-6 (sums of floats added in
another order). The comparer was checked by mutation: a value moved by 1e-5 and a dropped row are both reported. No
engine bug was found; on the way, two small fixes of messages and printing (a YAML value with a comma, DECIMAL sums
without separators) and a faster `prepare.py`.

**Times** on the full data (Windows, 16 cores, DuckDB 2.0.1 with a 16 GB memory limit, Polars 2.2):

| | engine (DuckDB) | Polars |
|---|---:|---:|
| tables upstream | 215 s (`prepare.py`) | 51 s (a compact copy: session ids as numbers, prices in cents) |
| the 36 requests | 885 s | 99 s (peak 8 GB) |
| slowest | q12 abandoned carts 450 s, q04 session quality 135 s, q09 user funnel 68 s, q10 session funnel 49 s, q08 sessions with a purchase 40 s | q34 catalog prices 35 s, q12 14 s |

28 of the engine's 36 answers take under 10 s. The slow ones read every event of their period for a dimension per
session (`visit_carts`, a median per session, a funnel per session) and count distinct session ids, 36-character text;
the Polars side holds a session as a 128-bit number and writes one function per question.

**Five readings** the Polars side had to choose, now stated in `SPEC.md`: an order in a row is a distinct session among
the row's purchases (q14, q19, q20); no revenue tie at the tenth brand (q15, checked); every month with every label,
18 rows (q21); the cumulative ARPU is the cumulative revenue over the cohort's users (q24); the categories of q34 are
those with a product priced or changed in the period. Both sides read them the same way.

**What the spec's category rule hides.** The spec gives a product the category of its latest event that has one
(section 2), as a product table in a warehouse would. But REES46 re-files products: 44,715 of the 315,880 products with a code carry
more than one category code over the seven months (36,382 more than one first level), most of them from the first days
of December 2019 (20,451 of the 45,154 changes on 1 December). Product 1005115, an Apple phone, is
`electronics.smartphone` up to 30 November and `construction.tools.light` from 1 December. With the latest value most
phones land under construction in every month: 64 % of December's revenue in q14, and electronics is small in q16 and
q35. The engine and Polars agree because both follow the spec; an analyst would not expect it.

Three readings of a purchase's category, as shares of the month's revenue (construction / electronics; computed by
hand SQL over the change table below, the engine's answer by `category_then` equal to it for December):

| month | latest code (the spec) | code in force when bought (SCD type 2) | the product's first code |
|---|---:|---:|---:|
| Nov 2019 | 61.7 % / 8.4 % | 0.4 % / 74.6 % | 0.9 % / 74.7 % |
| Dec 2019 | 63.7 % / 7.5 % | 63.3 % / 7.4 % | 1.3 % / 77.0 % |
| Mar 2020 | 64.2 % / 9.5 % | 64.2 % / 9.5 % | 9.2 % / 66.7 % |

The category in force when bought, the slowly changing dimension an analyst usually asks for, fixes October and
November but not the months after: December's own events carry the new codes. This is a change of coding in the
source, not of the products; what the analyst needs is a stable taxonomy, a mapping of the new codes back to the old
ones made upstream (data cleaning, not the engine's job). The first code is a fair stand-in for products seen before
December only.

The model can say the category in force when bought today, without a new feature: a change table built upstream as
`prices` is (`product_categories`: one row per product and moment where its latest non-empty code changes), read as a
fact of intervals (`from: valid_from, until_next: product_id`) and a dimension of a state looked up by product
(`category_then: {fact: product_categories, expr: "split_part(category_code, '.', 1)", per: product}`, SEMANTICS
section 10). Tried on the full data (12 Dec 2026, a scratch copy of the model): the table takes 161 s to build, the
December breakdown 0.2 s, equal to a hand-written `ASOF JOIN`. A raw event column is also a dimension today (a
dimension of facts reading `category_code` of `events`), which labels each event by its own code, empty where the
event has none. Since 15 Dec 2026 the change table need not be built upstream: a fact of changes (`changes: {of:
events, key: product_id, value: category_code, where: "category_code IS NOT NULL", pick: max}`) is derived by the
engine, as the model's `prices` now is; the spec and its 36 answers keep the latest value,
as agreed with the Polars side.

## Why revenue by orders is not revenue (13 Dec 2026)

The first case of the item "Why two numbers differ": `revenue` adds up every purchase, `order_revenue` adds up
the orders, a session's purchases (`{agg: sum, of: revenue, per: order}`). `python bench/store/difference.py
DATA_DIR/store/full`, on the full data, DuckDB 2.0.1, 16 GB, best of 3: the difference by month in 0.30 s, the second one
in 0.06 s (one statement each, every step in it).

| month | revenue | measure: revenue -> order_revenue | order_revenue |
|---|---:|---:|---:|
| Oct 2019 - Mar 2020 | 229,957,502.27 ... 381,178,935.42 | 0.00 (a few 1e-8: the same prices added in another order) | the same |
| Apr 2020 | 244,525,792.11 | -950.06 | 244,524,842.05 |

The part's label says why, from the two definitions alone: "sum of price of purchases -> sum per order of revenue:
rows with no order are left out of order_revenue". Four purchases of April have no session.

The same April revenue against the order revenue of electronics (a dashboard with a filter against finance's total):
two differences, four steps.

| step | part | value |
|---:|---|---:|
| 0 | start: revenue | 244,525,792.11 |
| 1 | measure: revenue -> order_revenue (... rows with no order are left out of order_revenue) | -475.03 |
| 2 | filters: category in (electronics) added | -216,748,011.37 |
| 3 | end: order_revenue | 27,777,305.71 |

The four purchases are not electronics: the measure's change is -950.06 without the filter and 0 with it, so its part
depends on the order of the steps, and Shapley gives it the average of the two orders, -475.03; the filter's part
carries the other half. The parts add up to the whole difference either way.

**Rows on one side only** (`difference_rows`, 15 Dec 2026, same run, best of 3): April's revenue against its order
revenue, 0.32 s: four purchases on the start's side, adding up to 950.06, each left out by "rows with no order are
left out of order_revenue". The dashboard against finance, 0.50 s: 882,248 purchases of April that are not
electronics, adding up to 216,748,486.40 (the first 10 shown), each left out by the filter; two equal purchases of a
user on a day are two rows.

**A part split inside the measure** (`split`, same run): the average order of March against the average order of
electronics in April, 0.13 s: @electronics moves it by +38.70, of which -1,820.94 through revenue and +1,859.64
through orders; the period by -35.22 (-64.41 revenue, +29.19 orders). View to purchase by category, March against
April with `split: mix`, 2.56 s: the totals row's -0.407 points split into mix -0.029 and rate -0.379, the numbers of
`mix_rate` below.

**A query from outside** (`difference_sql`, same run, 0.44 s): finance's electronics revenue by month, written by hand
(an inner join to products, `price > 0`, January to April 2020), against `order_revenue@electronics`. The reading:
`revenue` by month with the filter category electronics; the one gap, `price > 0` (no dimension is the price), is 0
(no purchase has a price of 0). Until 15 Dec the query's filter and the model's `@electronics` were two parts that
cancel (-108,373,926.51 and +108,374,084.86 in April), and the measure's part, -158.34, was an artefact of the two:
a sixth of -950.06, its change in the step with neither the filter nor the modifier (every purchase counted). Since 15 Dec they are one difference, `filters: category in (electronics) -> @electronics`: one part, not
"none", as `order_revenue` is nested (the note says so); 0.08 s, 4 steps instead of 8. Every part is 0 in every
month: the query gives the model's number (27,777,305.71 in April), the four purchases without a session are not
electronics.

**A change of the model** (`model_diff`, 15 Dec 2026): `python bench/store/model_diff.py DATA_DIR/store/full`, a pull
request that makes revenue count only purchases in a session (`measures.revenue.where: user_session IS NOT NULL`) and
the `electronics` modifier take computers too, over the 36 requests of run.py. 32.1 s in all (DuckDB 2.0.1, 8 GB, 8
threads, the machine shared): 19 requests have the same SQL and are not run; 17 have another statement, of which 9
give the same numbers (the four purchases without a session fall outside their periods or groups) and 8 changed:
q13, q17, q20, q23, q24, q29, q31 by the revenue's condition alone (April's revenue -950.06, its difference one part),
q35 by both (buyers of electronics 124,775 -> 163,235: +38,460 the modifier, 0 the condition, Shapley over four
models in between in one statement). Without the data (`--sql-only`), the 17 statements in 1.3 s.

## Why the conversion fell in April 2020 (14 Dec 2026)

The item "Why a number changed": `python bench/store/change.py DATA_DIR/store/full`, April 2020 against March
2020, on the full data, DuckDB 2.0.1, 16 GB, best of 3, one statement each (both months in it).

**View to purchase by category, 1.6 s.** Purchases over views fell from 1.958 % to 1.550 %, -0.407 points. The split:
mix -0.029, rate -0.379. Views moved to appliances (17.7 % -> 21.8 % of views), whose conversion is below the whole's,
but that explains 7 % of the fall; every large category converted less. Construction alone (the category that holds
most phones after the re-filing of December, above) carries -0.226 points, more than half of the fall: -0.026 of mix
(its share of views fell from 26.6 % to 24.5 %, and it converts above the average) and -0.200 of rate (3.38 % -> 2.60 %).

**Revenue per visitor by the first category a user saw, 3.9 s.** 78.12 -> 54.22 a visitor, -23.89: mix -0.88,
rate -23.01. The visitors did not move between their first categories; each group's visitors spent less. A user has one
first category, so the groups add up (a user's own attribute; by `category` a visitor of two categories counts in
both, and the engine shows such groups without parts, `SPLIT_NOT_ADDITIVE`).

**Revenue against its items by category, 0.08 s.** 321.4 M -> 244.5 M, -76.9 M: volume -16.5 M (5 % fewer items),
mix -7.9 M (items moved to cheaper categories), rate -52.5 M (the revenue per item within each category fell). The
rate part of construction is -40.1 M of it. Since 15 Dec 2026 the model names revenue's volume (`volume: items`), so
`mix_rate({"measures": ["revenue"], ...}, "category")` gives this split without naming a volume: the same statement and numbers,
0.08 s (best of 3, `change.py --only splits`), the note naming "the model's volume of revenue".

**The search over the model's 15 dimensions for the conversion, 253 s, 15 statements.**

| dimension | groups | mix | rate | top | top_lift | explained |
|---|---:|---:|---:|---|---:|---:|
| visit_purchases | 54 | -0.00063 | -0.00344 | 1 | -0.00247 | 0.76 |
| category | 14 | -0.00029 | -0.00379 | construction | -0.00138 | 0.41 |
| first_category | 14 | -0.00000 | -0.00407 | construction | -0.00138 | 0.34 |
| weekday | 7 | 0.00020 | -0.00427 | 1 (Monday) | -0.00057 | 0.14 |

The hour of the day explains 0.06 (named in `DRIVERS_NOTHING`); brand, product, visit, the measures per visit and per
user have more than 50 groups and order and order items have no link to the events (`DRIVERS_SKIPPED`). The first row
is the reason for the note `DRIVERS_OWN`, added after this run: `visit_purchases` counts purchases per visit, the
measure's own numerator, so it splits the conversion by itself (visits with one purchase converted less); it stays
ranked and the note names it. The answer an analyst would give, construction converting less, is the first real row.

Time: each dimension's statement alone took 0.5 to 3.4 s for the attributes (category, brand, product, hour, weekday,
first category, the two spends), 11 s for orders in 30 days, 25 to 32 s for a visit and the carts and purchases per
visit, and 277 s for `visit_events` (every event of every visit counted: the slow class of the 36 requests above). The
search is the sum of its statements; give `dimensions` to leave the heavy ones out.

**Two dimensions at once** (15 Dec 2026, `change.py --only pairs tree`, same machine and data): the conversion by
the pairs of category and weekday, 98 groups, 1.67 s (best of 3): the rate fell most on Mondays and Tuesdays in every
large category (construction's Monday -0.00050, its Wednesday -0.00022). Its decomposition tree over the five
attributes (category, first category, brand, hour, weekday), 16.9 s once, 13 statements:

| level | node | dimension | start | end | weight | mix | rate | part | explained |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | (all) | category | 1.958 % | 1.550 % | 1 | -0.029 | -0.379 | -0.407 | 0.41 |
| 1 | category = construction | first_category | 3.377 % | 2.595 % | 0.255 | 0.001 | -0.201 | -0.200 | 0.19 |
| 1 | category = appliances | first_category | 1.544 % | 1.315 % | 0.198 | 0.001 | -0.046 | -0.045 | 0.23 |

(points of conversion, in the whole's units.) Construction's own fall (-0.200 of the -0.379 rate) has no mix inside it:
within construction the users of every first category converted less, so the next level explains little (0.19);
brand has more than 50 groups and is left out at every node.

**The noise of a lift** (15 Dec 2026, `change.py --only noise tree`, same machine and data): with millions of users
every ranked attribute is beyond the noise, so the answers are those above, with their intervals (category's top lift,
construction's, -0.00138 in [-0.00147, -0.00130]; first category's mix, -0.000002, is within it and no longer counts
in its `explained`, 0.33958 -> 0.33953); in the split by category the rate parts of four small categories (furniture,
kids, medicine, stationery) hold 0. The cost of the per-entity reading:

| | without the noise | with it |
|---|---:|---:|
| the split by category (best of 3) | 1.77 s | 16.38 s |
| the search over the five attributes | 9.29 s | 120.25 s |
| the tree over them (13 statements) | 16.9 s | 152.5 s |

Each statement reads the events twice more, per (group, user) in each period, and joins those rows on the user; brand,
left out for its groups, still reads them (23 s against 1.7 s): open.

## Contracts on the real data (14 Dec 2026)

`bench/contracts.py` runs the command `contracts` (README, "Contracts on live data") on a big DuckDB file with a
connection made for a long run (memory limit, spill directory), and prints the seconds per kind of contract. Four runs,
DuckDB 2.0.1, 16 threads, as of 30 April 2020 (`today` is the day of the run), one at a time:

```bash
python bench/contracts.py bench/store/model.yaml DATA/store/full/store.duckdb \
    --request '{"as_of": "2020-04-30", "period": ["2020-04-01", "2020-04-30"]}' --sample 2 --budget 900 --out april.json
python bench/contracts.py bench/store/model.yaml DATA/store/full/store.duckdb --request '{"as_of": "2020-04-30"}' \
    --previous april.json --only "key of" "rows of" "in the future" "reported days"
```

| model | days | contracts | result | time |
|---|---|---|---|---|
| `bench/rees46` | April (66.6 M events) | the data's 15 | 15 pass | 4.9 s |
| `bench/rees46` | Oct - Apr (411.7 M events), April compared with the run above | the data's 15 | 15 pass | 33.4 s |
| `bench/rees46` | April, `sample` 2, `budget` 900 s | 58 (15 data, 43 invariants) | 53 pass, 1 fail (below), 4 skipped | 904 s |
| `bench/store` | April, `sample` 2, `budget` 900 s | 78 (19 data, 59 invariants) | 63 pass, 15 skipped | 1 256 s |
| `bench/store` | Oct - Apr, April compared with the run above | the data's 19 | 19 pass | 31.0 s |

The data holds its contracts: no key of users or products repeats, every event and purchase finds its product and
user, no row is dated after the day of the run, and the days of April read on all the rows equal those of the April run
(a day is compared up to the previous run's as_of; 30 days compared per fact). The cost is in the reads of the facts:
the keys take 0.3 s, the references 1 to 2 s on 411.7 M rows (one statement per fact checks all its references), the
reported days 23 to 28 s (the measures of every day of every fact).

The invariants are the expensive part, and the rolling windows lead them: `year = last(1, year) by year` took 342 s on
REES46 and 427 s on the store, `quarter = last(1, quarter)` 126 s and 159 s, because a window reaches back before the
period (a year before April). `total = groups` by a dimension takes 1 to 42 s (the slowest by
the lifecycle keys: new, returning or resurrecting, which look at the period before). The budget is checked between statements: the store's run started the year window at 830 s and ended at
1 256 s; 11 formula checks after it were skipped with a note. A nightly run: the data's contracts over everything
(30 s) plus the invariants on a sample with a budget; a weekly run: all the invariants.

The one failure was the invariant's, not the engine's or the data's. `D7 <= D30` compared April's cohort month as of
30 April: its `@D30` counts only the cohorts of 1 April (the only day old enough for 30 days; the answer says so,
PARTLY_LIVED), its `@D7` those up to 24 April, so 188 796 items against 9 455 were other customers. The diagnosis said
"no contract of the data explains it: the engine's two answers disagree", which pointed at the right place: the
invariant now compares only the months where `complete(m@D30)` is true, with a test of a month lived in part on the
shop. Rerun on REES46 over every day up to 30 April (`--only "D7 <= D30" "share of all"`): `D7 <= D30` passes on the
six months that have lived 30 days (October to March, April left out), in 469 s; `share of all = 1` passes by ten
dimensions in 3 to 28 s (by `session` of the purchases: 5.4 million groups, 5.9 s), and by `visit` (the session of
every one of the 411.7 M events, one group per session) it ended as `error`, not `fail`: DuckDB ran out of its 16 GB
after 118 s. A contract that cannot be computed says so with the database's message, and the run exits 1; `sample`
leaves such a dimension out of a nightly run.

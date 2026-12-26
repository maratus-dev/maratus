# Design: subtotals, `@by` and `@ignore(period)`

The rules are in SEMANTICS.md (sections 3, 4 and 5); the keys in docs/reference.md (`subtotals`,
`by(d, …)`, `ignore(period)`).

## Subtotals: how others do it

| tool | what it has | what we took |
|---|---|---|
| SQL `GROUP BY ROLLUP(a, b)`, `GROUPING SETS`, `GROUPING(a)` | the levels (a, b), (a), (); a flag per column, 1 where it is rolled up | the levels along the order of `by`, a flag per rolled-up column |
| DAX `SUMMARIZECOLUMNS` with `ROLLUPADDISSUBTOTAL(col, "IsColTotal", …)` | a subtotal row per level, measures evaluated again in the filter context of the level (a distinct count is not summed); a boolean column per rolled-up column, named by the author | measures computed again per level; one boolean per rolled-up dimension |
| Power BI matrix, Tableau "Show subtotals", Looker "Subtotals" | subtotals per level of the row hierarchy, after the rows of each group; Tableau and Looker compute them in the database, not by adding the rows | after the rows they add up; switched on per dimension or for every level |
| Cube, MetricFlow, Malloy | no subtotal rows in the API (Malloy nests a query per group) | nothing |

### Decisions

1. `"subtotals": ["country"]` adds a row for each value of `country` (and of the dimensions before it in `by`), adding
   up the dimensions after it: the request with `by` cut after `country`, computed again, never summed from the rows
   below. So a distinct count, a ratio, a trim (outliers ranked among the subtotal's entities), a nested measure, a
   window and a state are what the same request with the shorter `by` answers. `true` is every dimension but the last
   (Power BI's matrix, Looker); with `"totals": true` it is SQL's `ROLLUP`. `totals` keeps its meaning and its column.
2. The flags: one boolean column per dimension some subtotal row rolls up, `is_total_<dimension>`, true where that
   dimension is added up (in the subtotal rows and in the totals row), as SQL's `GROUPING(col)` and DAX's
   `ROLLUPADDISSUBTOTAL` flags. A rolled-up key is empty, but so is the group of rows without a value, so the flag,
   not the empty key, tells them apart. `is_total` stays the totals row's own flag, the last column.
3. Order: as a pivot table, each subtotal after the rows it adds up, the totals row last. `sort` orders the rows within
   the deepest subtotal; `limit` with subtotals was refused before (below).
4. Each level is its own body of the one statement (`UNION ALL`), as the totals row already was. Since 7 Dec 2026, when
   every measure is a plain aggregate of one scan, the levels come from that scan with `GROUPING SETS` (below).
5. With the model's `min_group`, each level merges its own small rows (a country with few buyers goes to `is_other`
   among the subtotals), so a subtotal never shows a group the minimum hides. `having` keeps rows of the breakdown only;
   the total rows count every row (note `HAVING_NOT_IN_TOTALS`), as the totals row does. `running`, `first` and `rank`
   are empty in them (`CALC_NOT_IN_TOTALS`). A state in a subtotal without a calendar key is read on one day, as in
   the totals row, with a note (`STATE_DAY`).

## `@by(d, …)`: how others do it

| tool | what it has | what we took |
|---|---|---|
| Malloy `all(aggregate, d1, d2)` | grouped only by the named dimensions, the others of the query ungrouped; the named ones must be in the query's `group_by` | the meaning |
| Cube `group_by` (now `grain: keep_only`) | a measure of the model computed by these dimensions only, whatever the query | a model's formula may name a dimension the request has not: it changes nothing then |
| DAX `ALLEXCEPT` | removes every filter but those on the named columns | the same idea for the breakdown; filters are lifted by `@ignore` |

`@by` is `@total` of every other dimension of the breakdown, decided when the request is known, so the breakdown of a
report need not be known when the model is written (`revenue / nullif(revenue@by(country), 0)`: the share in a
country, whatever else the report breaks down by). Two of them keep what both keep; with `@total` the named ones are
taken away from it. A dimension that `by` does not have is not refused (unlike Malloy): a model's formula is written
once for many requests. Outliers of a trim are ranked in the same breakdown, as with `@total`.

## `@ignore(period)`

DAX's `ALL('Date')` (and `REMOVEFILTERS`) lifts the date filter and the date breakdown together; Malloy's `all()` keeps
filters; MetricFlow has no such thing. Ours keeps the two apart, as `@ignore` and `@total` already are: `@ignore(period)`
lifts only `period` (the whole history up to the data's end next to the period, `revenue@ignore(period)` by country),
`@total(month)` lifts the breakdown by month, both together are DAX's `ALL('Date')`. For a life window `period` picks
cohort days, so `arpu@D7@ignore(period)` is every old enough cohort; a window ends on `as_of` instead of the end of
`period`. Not built yet, refused: a state or a funnel step with it, and a fact the model reads only for a period
(`needs_period`), which `@ignore(period)` would read whole.

## `limit` and `sort_groups` with subtotals

| tool | sort with subtotals | row limit with subtotals |
|---|---|---|
| Looker (table chart) | "sorting occurs within each subtotal category independently; the leftmost subtotal is always sorted" (by its values) | the row limit cuts the data first; "if the row limit cuts off your data table partway through a subtotal category, the entire category will be hidden"; totals cover the rows past the limit ("a total for your data before the limits are applied") |
| Power BI matrix, Excel pivot table | sorting by a value orders each level's groups by their subtotals, and the children within each group by their own values | no row limit; a Top N filter keeps the top groups of one field |
| Tableau | a nested sort orders the inner members within each outer one; a field sort on the outer dimension orders it by the aggregate over its pane (its subtotal) | no row limit in the view |
| SQL `ROLLUP ... ORDER BY ... LIMIT n` | any order the query writes (`lochierarchy DESC`: subtotals first) | the limit counts subtotal rows too |

### Decisions

1. `sort` keeps its meaning (Looker's, decided 6 Dec 2026): the groups in the order of their values, the rows within
   the deepest subtotal by the measure. `"sort_groups": true` is Power BI's and Excel's order: the groups of every
   subtotal by their subtotal's value of the `sort` measure (in its direction, empty last), the rows within each group
   by their own; a dimension without subtotals keeps the order of its values. It needs `subtotals` and `sort` on a
   requested measure. A window over the stacked rows (`max(CASE WHEN <the group's subtotal row> THEN m END) OVER
   (PARTITION BY <the group's keys>)`) gives each row its group's value; the order reads it before the group's key.
2. `limit` counts the rows of the breakdown, in the answer's order: Looker's "sort, then cut, then subtotals", and the
   meaning `limit` already has with `totals`. The subtotal row of a group stays while one of the group's rows is shown,
   and it still adds up the whole group, rows past the limit too, as the totals row does (and as Looker's totals do).
   Looker hides a category cut partway; we do not: the subtotals are computed, never sums of the rows shown, so hiding
   would protect no number, and a first group longer than the limit would leave an empty answer. A group with no row of
   its own (`having` dropped them all) keeps its subtotal while fewer than `limit` rows come before it. In SQL: a
   running count of the breakdown's rows over the order, and the first of it per group.
3. SQL's way (the limit counts subtotal rows) is not taken: with subtotals after their rows, the last group shown would
   lose its subtotal, and the number of rows of the breakdown would depend on how many levels the request has.

## Total rows from one scan: `GROUPING SETS`

Every level of total rows was a statement of its own, reading the facts again. Measured first (`bench/totals.py`,
DuckDB 2.0.1, 4 threads, in-process, best of 3, other tests running on the machine): GROUPING SETS over the
engine's own scan against a statement per level.

| request (subtotals at every level and the totals row) | a statement per level | GROUPING SETS |
|---|---:|---:|
| REES46: purchases, revenue, items and distinct buyers by category and brand | 1.76 s | 2.35 s |
| REES46: distinct visitors by category and day, November | 22.0 s | 13.0 s |
| REES46: distinct visitors and sessions by category and brand, November | 84.3 s | 82.7 s |

(Ranges: four runs of the script, best of 3 to 7 each, on a machine shared with other tests; the REES46 rows
are one run, the GROUPING SETS column there is the statement the script writes for any aggregate.) In short: sums,
counts and averages of one fact 1.1 to 1.5 times faster when the breakdown is small next to the scan, the same when
the breakdown is large (q22); distinct counts gain or lose by request (DuckDB keeps a distinct set per grouping set). So the engine groups one scan by every level
when every measure is a plain sum, count, min, max or average (no life window, window, shift, trim, nesting, state,
funnel, rollup, `@total`, `@by`, `@ignore`, bridge), the keys are dimensions or dates, and the request has no `having`,
merging, calculation over rows or periods to fill; otherwise each level stays a statement of its own. The flags come
from `grouping()`, 1 where a key is added up, as SQL's. ClickHouse fills an added-up key with its type's default
unless `group_by_use_nulls = 1`, which the statement sets when it groups by sets. The notes stay those of each level:
the levels are still compiled, for their notes only.

## Every subset of the keys: `"subtotals": "cube"`

Subtotals along `by` (ROLLUP) give a pivot table its totals by rows only; the totals by columns (every country, a row per
channel) took a second request with the keys in the other order (the refusal of a subtotal of the last key said so).

| tool | what it has | what we took |
|---|---|---|
| SQL `GROUP BY CUBE(a, b)`, `GROUPING SETS ((a), (b), ())`, `GROUPING(a)` | every subset of the columns (2^N levels), or the listed ones; `GROUPING()` tells a rolled-up column from a NULL value | `"cube"` and a list of subsets; a flag per key some level adds up |
| Gray et al. 1996, section 3 | the cube is the union of the 2^N group-bys; ALL is a set of values, not a value; "a 6D cross-tab requires a 64-way union"; holistic aggregates (median) cannot be computed from the sub-aggregates | each level the request by its keys, computed again, never from the levels below; the flags stand for ALL |
| DAX `SUMMARIZECOLUMNS` with `ROLLUPADDISSUBTOTAL` on each column | a subtotal of every column on its own, every combination of them (a cube), each in its own filter context | the same rows; the flags named by the engine, `is_total_<dimension>` |
| Power BI matrix, Excel pivot table | row totals and column totals of a cross table | the order: the rows of a value, its subtotal, ..., then the rows over every value of the first key, the totals row last |

### Decisions

1. `"cube"`: every subset of `by` but the whole (the rows) and the empty one (the totals row, still `totals: true`, as
   `true` leaves it out along `by`): a cube over N keys is 2^N - 2 levels of subtotal rows. A list of subsets takes the
   listed ones (SQL's GROUPING SETS); a list of prefixes of `by` is the subtotals along it, the same request.
2. Each level is `by` cut to its keys, computed as a request of its own, exactly as a level along `by` (decision 1
   above): distinct counts, ratios, trims (outliers ranked among the subset's entities), medians, nested measures,
   life windows and states (read on one day where the subset has no calendar key, the note `STATE_DAY`) are right in
   every row. With plain sums, counts, minimums, maximums and averages of one scan, the levels are that scan's
   `GROUPING SETS`; the totals row's flag is `grouping()` of every key (the first key alone is added up in other rows of
   a cube). Oracle and SQL Server stack a statement per level, as they already did along `by`.
3. Flags: `is_total_<dimension>` for every key some level adds up, true where it is added up; `is_total` only in the
   totals row. The empty key of the rows without a value keeps its flag false (Gray's ALL against NULL).
4. Order, key by key along `by`: the rows with a value of the key, then the rows that add it up (SQL's
   `ORDER BY GROUPING(a), a, GROUPING(b), b`); `sort` orders the rows of the last key within the others. `sort_groups` is
   refused: a row of a cube is in several groups that do not nest.
5. `limit` counts the rows of the breakdown in that order; a subtotal row stays while a row it adds up is shown (its
   group: the rows with the same values of the keys it keeps), as along `by`.
6. A cap of 30 levels (a cube over 5 keys, 32 grouping sets with the rows and the totals row). Each level is a statement
   wherever GROUPING SETS cannot serve, and a cube of N keys with C values each has (C + 1)^N rows; Gray's 64-way union
   for six keys is the point past which a list of the subsets needed is the better request. The refusal says so.
7. `projected(...)` in total rows is refused with subsets: its sums are taken level by level along `by`
   (`projected_totals.py`); a cube of a triangle has not been asked for.

## Several sort keys

`sort` takes a list of [column, direction] pairs, as LookML's `sorts`, Cube's `order` array, DAX's `ORDER BY` and dbt's
`--order-by a,b`. Empty values stay last in each direction and the unnamed keys of `by` stay the last tie-break. With
subtotals the hierarchy of `by` comes first (a pivot table keeps a group's rows together), so a named key only turns its
level. With `sort_groups` groups are compared by the same measures, in order, on their subtotal rows (Power BI's matrix
sorted by several columns). `candidates` chooses the groups by the first pair only.

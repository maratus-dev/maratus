# Design: versions of a record

SEMANTICS section 1 ("Versions of a record"); keys in docs/reference.md ("fact versions", `version(...)`).

A fact may hold several publications of the same period: a budget adopted and modified, a statement restated, forecasts of one month
made in different months. Their sum means nothing (a city's plan of a year published twice was 251,684 for 125,842), and nothing said so.

## How others do it

| system | which version | what is one record |
|---|---|---|
| Snowflake semantic views | `NON ADDITIVE BY (dim ASC/DESC)` on a metric: the values of the last (first) ones of the rows a query keeps; any dimension | none: the last of the queried group, so an account not in the last date drops out of the total |
| MetricFlow | `non_additive_dimension: {name, window_choice: max/min, window_groupings}`: a time dimension | `window_groupings`: each account's own last, added up |
| DAX | a pattern: `CALCULATE` with `LASTNONBLANK(column, ...)`, or a filter version < current for the one before | the context the pattern is written in |

## Decisions

1. **On the fact, not on each measure.** That two publications are never added up is true of the rows, so a measure cannot forget it.
2. **The last of each record** (MetricFlow's `window_groupings`), with the record declared (`per`). The last publication over everything loses
   the records not published again. A record is what a publication gives anew as a whole: a budget published whole is a record of the year.
3. **Conditions on the version come first, the others after.** `published` up to March reads what was known in March (Snowflake filters
   before it takes the last). Any other condition cuts the versions chosen, as a filter never changes which row is the `previous` one: a line
   moved from one category to another between two versions is in its last category only, and categories add up to the total.
4. **By the version, each row its own.** A key that tells versions apart (the column, its month, how long before the period it was published)
   makes the choice within each of its values; a total row, a subtotal without it and `@total(key)` choose again over all of them. So a
   forecast against the later value of the same month is `x - x@total(published)` by `published`, and its average miss by months ahead is a
   nested measure over it.
5. **`previous` is the one before the last of each record**, and a record with one version has none (DAX's pattern gives BLANK). A record
   that takes its only version instead would call a line added by the last publication unchanged. The note says it, as `x - x@version(previous)`
   counts such a record whole.
6. **An order for names** (`values: [adopted, modified]`); dates and numbers have theirs. A value `values` does not name, then an empty one,
   is read only where a record has nothing better: dropping such rows would be silent.
7. **`as_of` cuts the days of the rows, not their publication**, as everywhere (valid time). `loaded_at: published` on the fact makes
   `known_as_of` read the versions published by a moment.

8. **A version of a record is one row, unless `lines` names what tells its rows apart, and the data is asked.** Two publications with the same `version`
   were added up in silence: the error this key is for. Rows alone do not say whether they are two publications or lines of one, so the
   model does. Putting every line into `per` instead is not the same: in New York's expense budget it brings back the lines the last publication
   dropped (FY2027 128.864 bn for 128.426). The count is the data profile's, as for a key that repeats: read once, said on every way of asking and
   on every database, and a problem of `check`; the statement's own count would be missing under total rows, nested measures and features.
9. **`version` takes several columns** (Snowflake's list of dimensions), compared in order: New York uploaded four monthly statements on one day.
   `values` stays for one column.
10. **How many records have no previous version** is counted in the statement (`VERSION_ALONE`): it depends on the request's conditions, so no profile
   can say it. One more window over the fact's rows, only with `@version(previous)`.
11. **`version` and `per` take SQL** (23 Dec 2026), as the fact's `date` does: New York's publications are labelled 2026_APR, 2026_FEB, 2026_MAR, whose order as
   text is not that of time, and two files write the date in two formats. A dimension tells versions apart when it reads a column that `version` reads and
   `per` does not name: a year read by both is the same in every version. `lines` stays columns.

One scan: the rank of a row's version (`dense_rank()`) is a column of the fact's rows, one per way of choosing in the request.

## Not built (refused, with the reason)

The version column as the fact's date; facts of intervals; `previous` and `next`; funnels, first and last values and rollups over such
a fact; `min_group` by a version; a version read through a bridge, a measure or a state; `values` over several columns.

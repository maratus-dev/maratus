# Design: the invariants of one request

The code is `src/maratus/properties.py`,
run by `invariants` when `--request` has `measures`; `tests/test_metamorphic.py` runs it over the differential test's
requests on every database.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| SQLancer, ternary logic partitioning (Rigger and Su, OOPSLA 2020) | a query `Q` and the same query with `WHERE p`, `WHERE NOT p`, `WHERE p IS NULL`: the three results together are `Q`'s; for aggregates, `SUM`/`COUNT` of the parts added up, `MIN`/`MAX` the least/greatest of the parts. Run in ClickHouse's CI since 2021 | a filter of the request and its parts; sums, counts, minimums and maximums combined the same way |
| SQLancer, NoREC (Rigger and Su, ESEC/FSE 2020) | the same predicate as a `WHERE` and as a counted flag, so that the optimizer cannot rewrite one of them | a filter (or `where`) against the request without it broken down by its dimensions, the rows whose keys pass it added up in Python |
| Metamorphic testing (Chen et al.) | no expected answer, a relation between the answers of related inputs | the relations below |
| Cube (Explore's totals), Power BI, DAX | a subtotal is computed by the database for its own filter context, one more query per level, not summed from the visible cells, so it is right for non-additive measures | totals = the request without `by`, for every measure; groups = totals only for those that add up |
| dbt data tests, `dbt_utils.equal_rowcount`, `expression_is_true`; MetricFlow's validations | assertions written by hand over the data, checks of a model's configuration | the model-wide invariants (`invariants.py`); nothing per request |
| Hypothesis | draws inputs and shrinks a failing one | the differential test's generator draws the requests |

## Decisions

1. The properties extend `invariants`, not a second tool: `--request` with `measures` asks for the properties of that
   request; without them the model-wide checks run as before. The same `Outcome` lines, `--only`, exit code.
2. Which measure a property holds for is decided from the model (the resolved instance), not from the engine's notes:
   a sum, count, minimum or maximum of one base measure, with filters, a life window, `@before`, `@after`, `@anchor`.
   A trim (outliers ranked in each row), a window, a shift, `@total`, `@by`, `@ignore`, a guard, a nested measure, a
   funnel's step, a distinct count or a quantile does not combine over parts of its rows. Totals = the request without
   `by` and alone = together hold for every measure but the calculations over the rows of the answer.
3. A key of `by` (or a filter's dimension) splits a measure's rows when each row has one value of it: not through a
   bridge (through one, the filter's parts are `in` and `not` with `every`), not a cohort or a step of life (a row
   before the anchor has no cohort; a step not lived through is not shown), not a dimension of a state for a state read
   on several days, not a calendar key for a state read on one day, nor for one read on days when the request reads the
   anchor (a bug, below). A measure without a link to the key is empty in every row, so it is left out.
4. A filter's negation is written as a filter: `in` → `not` + `empty: false` → `empty: true`; `not` → `in`; `between`
   → `lt` and `gt` of its ends; `gt v` → `between [null, v]`; `empty` → its opposite. `starts_with` and a filter of
   several parts have no negation in the request's words: not checked.
5. `period` is cut at its middle day; not when the request reads a dimension counted in its period (or around it), which
   changes with the period, and not by a step of life (the steps lived through follow the period's last day).
6. A request made from the request that the engine refuses is a note, not a difference (without a filter, a state that
   had no link to it may need what it is not built for); a statement that fails on the database is a difference.
7. An empty value and 0 are one value when sums and counts are added up (a sum of no rows is 0, of empty values empty);
   the differential test tells them apart.
8. Alone = together keeps the request's `having`, unless it is on a calculation over the rows (`next`, `rank`...): the
   rows the other measures make change its value, so the rows it keeps; the two are compared without it then.
9. A filter that keeps every row = none (16 Dec 2026): a filter of the request is replaced by `{"not": [v]}`, v a value
   of the filter's type no row has (a text, -987654321, 1901-02-03), and the answer must be the request's without a
   filter on that dimension, for every measure (not only those that add up). Not through a bridge (`not` keeps a row
   with one value outside the list), nor on a dimension with a closed list of `values`, nor for a filter that names no
   value (`empty`), nor when a measure has no link to the dimension (empty under any filter on it, `NO_LINK`). It catches a join the filter adds that drops or repeats rows: a key written twice in the
   dimension's table multiplies the rows joined to it.

## What the properties found

- Fixed: after `as_of`, a count with no rows was empty in a row `fill` added and 0 in a row another measure's rows made,
  so its value depended on the other measures asked (alone = together). Empty in both now, as the note already said;
  the same for a measure that only gives values to the rows by every key (`@ignore(period)`).
  Of the controls' statements (`tests/sqldump.py`) only OULAD's `q22_states_after_as_of` changes; its control holds.
- Fixed: `complete(x)` by a cohort's retail month wrote the month's end as a shift by retail months (an AssertionError
  in the engine and in the reference): its last day as the calendar gives it.
- Fixed 11 Dec 2026: a state read on days with `cohort` or by a cohort key counted the days before an entity's anchor
  in a piece of several days that ended after the anchor, but not by day, so its days by day did not add up to its
  value without a calendar key (the engine and the reference agreed). Only the days from the anchor on count now
  (SEMANTICS section 10), and the properties check such states too. A stage key labelled a piece of several days by
  its last day, so the properties left it out of the sums over days; now each day is under its own
  stage (docs/design/states-in-context.md) and they check it (a lifecycle key on a fact of intervals is refused).
- Fixed: `rank(x, key, all_levels)` with `totals` ranked the row of an empty key with the totals row when
  the rows were not cut, and alone once `limit` cut them. A row that adds the key up now ranks apart from the rows of
  an empty key, and the rank is computed before `limit`; limit = the first rows checks such requests too.

## More properties

`src/maratus/properties_more.py`, run with the first six; `tests/test_properties_more.py` makes the engine
wrong on purpose for each and leaves out what each rule says; `tests/test_metamorphic.py` draws requests with an
additive measure by a calendar key and a shifted measure by the key of its unit more often, so that each has rows to
compare.

| property | the request made from it | which measures, which requests |
|---|---|---|
| `month = sum of its days` (each calendar or cohort key coarser than a day) | `by` with `day` (`cohort_day`) in its place, the days added up into their period | additive, of events (also the starts and ends of intervals), a state only as the sum or count of its days (each day under its own stage and value of a dimension of a state); not by a step of life (a cell is shown once its cohort has lived it, so by cohort day sooner than by cohort month: invariants.py counts the cells lived through) |
| `shift(n, unit) = the period before` | the measure without its shift, `period` moved by n units, the row n units away | one base measure of events with filters and a shift (or `parallel`) only; by the key of the shift's unit and the model's dimensions (not of a state), no `cohort`, nothing counted in `period`; the rows whole in `period` (each side in its own) that end by `as_of`, where a shifted measure keeps every moved row |
| `share = part over whole` | the part and the whole asked as measures | every reference with `@share(...)`, of a modifier or of dimensions, but over a calculation along the rows |
| `@ignore(period) = no period` (22 Dec 2026) | the measure without `period`, in the rows both answers have | a nested measure over a window whose measures all lift the period; not by a step of life, nor with a key or a filter counted in the period |
| `having = the rows that hold` | the request without `having`, its measures with those of `having`, cut in Python | every request with `having`, but on `rank(..., all_levels)` (it keeps or drops total rows too); total and subtotal rows compared by value, not by which are kept |
| `NoREC on d` (a filter, or the `or` and `and` of `filters`) | the request without it, broken down by its dimensions too, the rows that pass added up | additive measures each dimension is a partition of and linked to; not through a bridge (a row is under each of its values), not a text compared by order (`between`, `gt`, `lt` on texts: each database's collation, Python's code points) |
| `a comparison = its two columns` (`properties_identities.py`) | each measure m with `m@shift(-1, U)`, `m@delta(-1, U)` and `@relative_change` next to it (U the request's first calendar key, else a month) | every measure that is one reference without a shift or a comparison; one the engine refuses so (a funnel's step, a flag) is not checked, with a note |
| `a share added = the part over the whole` (`properties_identities.py`) | each measure `m@A…@X` with `m@A…` and `m@A…@share(X)` next to it | every measure that is one reference with a modifier and no comparison; refusals as above |

Decisions:

1. A month and its days are asked with the same filters, `period`, `as_of` and other keys: the model-wide check
   (invariants.py) asks every measure by each grain without them, this one the request as it is.
2. The shift is compared over whole periods up to `as_of`. SEMANTICS section 4: a shifted measure keeps only the moved
   rows up to `as_of` and its row that `as_of` cuts is compared with the same days of the period before; in a whole
   period up to `as_of` the two read the same rows. (When this was written the measure without a shift counted the
   rows after `as_of`; since 16 Dec 2026 none does, SEMANTICS section 2, and the check is as it was.) `period` is moved with the shift so that the rows the shifted measure reads in
   a whole period are the plain measure's in the period it moves from (31 March a month back is 28 February).
3. A share is compared with its part and whole asked in the same request, not alone: SEMANTICS section 3 resolves both
   in the context of the reference, a guard of each in its own; the database divides, the check divides in Python, so
   an integer division (PostgreSQL, Trino, SQL Server) or a lost `NULLIF` shows.
4. `having`'s conditions are read in Python as their SQL holds them (`in`, `not` with an empty value passing, `between`
   closed, `gt` and `lt` strict, `empty`; a payback's date written `YYYY-MM-DD` read as a date). The values compared
   are the database's own, so a float near a limit is the same number on both sides (the generator's limits end in
   ...0005).
5. NoREC as SQLancer runs it counts the rows of a predicate in the SELECT; a request cannot carry SQL, so the predicate
   is read in Python on the keys of the rows instead: the WHERE of the database against the request's words read
   once more, with `starts_with`, an empty value and an `or` of several dimensions. A filter whose dimension the
   engine reads through another role of its table, or an `or` that loses a part, shows (both in the tests).

Found by them on DuckDB, over 2 000 drawn requests and the tests' cases: nothing. The SQL the engine writes is not
changed by this part.

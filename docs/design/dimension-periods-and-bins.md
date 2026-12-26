# Design: a dimension from a measure over dates of its own, and bins of one width

The rules are in SEMANTICS.md
(section 1); the keys in docs/reference.md (a dimension's `period` and `bins`). The reference evaluator (`tests/reference/`) computes both, and `period: request` and
`@anchor(name)`, on its own; the differential test draws them.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| DAX, calculated columns and dynamic segmentation (SQLBI) | a column per customer computed with `CALCULATE(..., DATESBETWEEN(...))`: dates of its own, whatever the report's | `period: [1999-01-01, 2001-12-31]` |
| DAX `PARALLELPERIOD(dates, n, unit)` | the dates in context, first and last moved n units, filled out to whole units | `period: {unit: year, from: n, to: n}`; `from` and `to` apart (`DATESINPERIOD` over whole units) |
| DAX `DATEADD` | the same days moved | `period: request` with `@shift(n, unit)` on the measure, as built 7 Dec 2026 |
| Looker derived tables (`customer_order_facts`), MetricFlow metrics as dimensions, Cube subquery dimensions | a measure per entity joined as an attribute; its dates are those written in its SQL or filters (MetricFlow: all time) | the default `as_of`, dates of its own as the written filter |
| Looker `type: tier` (`tiers: [0, 10, 20]`, `style: integer`, `interval`), Looker custom bins "Equal-sized" (bin size, minimum, maximum) | listed edges, or a size from a minimum; values below the minimum in a bin of their own | listed edges, and `{width: 50, from: -25}`: below `from` the bin minus infinity, as below the first listed edge |
| Tableau bins, Power BI "bin size" | `floor(value / size) * size`, the bin named by its lower edge, edges at every multiple of the size | `{width: 50}` |
| Malloy histograms | `floor(value / size) * size + size / 2`, the bin named by its middle | not taken: every bin here is named by its lower edge, as listed edges are |
| Cube, "Bin size" | boundaries from the range's start, open-ended bins at both ends | the open bin below `from`; no upper end (a value above every edge is in the last bin, as with listed edges) |

## Decisions

1. `period` of a dimension from a measure takes, besides `as_of` and `request`, two dates (both included) or whole units
   around the request's period, `{unit, from, to}`: from the start of the unit `from` units after the one the period's
   first day is in, to the end of the unit `to` units after the one its last day is in. The request's year and the two
   before is `{unit: year, from: -2, to: 0}` (November 2001 reads 1999 to 2001); the month before is
   `{unit: month, from: -1, to: -1}` for a one-month request (PARALLELPERIOD). `from` and `to` count from the two ends,
   so a request of several units widens the dimension's dates as it does with PARALLELPERIOD.
2. Every rule of `period: request` holds for both: rows up to `as_of` only, rows without a date not counted, no life
   window (a life counts from each entity's anchor, not the days of a period). Around the request's period, a request
   without one counts every row up to `as_of`, as `request` does.
3. A rollup holds the values of the day it is built: a dimension of (or around) the request's period changes from
   request to request, so a rollup refuses it at load (that was not checked for `period: request` before). Dates of
   their own are fixed, and a rollup may hold them.
4. Bins of one width are named by their lower edge, as listed edges are: `floor(v / width) * width` (negative values
   too), or with `from`, `from + floor((v - from) / width) * width` and minus infinity below `from`. A count binned
   with whole numbers and no bin below stays a whole number. `round(revenue / 50)` is
   `{width: 50, from: -25}`: the segment s covers [50 s − 25, 50 s + 25), named 50 s − 25.
5. A value exactly on an edge is in the bin above it, as with listed edges; the edge is computed in floating point,
   so a width that is not a whole number (0.1) may put an edge a last bit off its decimal value.

## The reference evaluator and `@anchor`

The reference evaluator counts a dimension's measure in the days of its `period` (the request's, its own, around the
request's) and bins it, and counts an instance of another anchor in an inner answer of the request's kept keys and
filters under that anchor (SEMANTICS section 2). Drawing them found three differences, fixed in the engine:

- the cohort size of another anchor (`signed_up@anchor(signup)`, the entity table dated by that anchor) was broken down
  by the step of life in its inner statement and so had no rows there: empty in every step; it repeats in each step,
  as in a request with `"anchor": "signup"`;
- a count of another anchor without a link to a filter's dimension (`ended_subscriptions@anchor(signup)` filtered by
  the order's agency) read 0, not empty, although the note said empty: it is now empty with the note, as without @anchor;
- a state of another anchor (`avg_subscriptions@anchor(signup)`) checked the day its data starts against a CTE of the
  inner statement from the outer one: DuckDB found it, PostgreSQL did not; the inner statement's check is enough.

The request's JSON Schema did not take `@anchor(name)`; it does now.

## Left

- Bins with an upper end (Looker's maximum, Cube's last boundary): a value above it in a bin of its own.
- A label per bin ("50 to 99").
- Subtotals of only the rows `having` kept; `subtotals` adds up every row. A "best customer" is a dimension per a key of one value for every customer
  (`every_customer`): DAX's `ALL(customer)` inside a calculated column; a key of its own for "over every entity" when a
  second model asks for it.

## Bins of a column, and labels (Dec 2026)

`bins` on a dimension of a table is the same rule over the column (LookML `type: tier` on any column, Cube's bins: lower
edge in, upper out; no closed-upper switch, neither has one). The value stays the lower edge, so rows sort and filter by
the edge without a second column, and `labels` are carried beside the values as the labels of brackets of days of life
are. Made labels are LookML's `integer` and `interval` styles; `integer` asserts whole values. Bins of one width have no
labels (an unknown number of them).

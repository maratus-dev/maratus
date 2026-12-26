# Design: reading a fact fewer times

Four items about scans of a fact. The keys are in docs/reference.md
(`longest` of a dimension), the rules in SEMANTICS.md (section 1, a dimension per value). The numbers are measured with
`bench/scans.py` (the scans of every table in DuckDB's plan, and the best time of several runs) and the A/B runs
below; the machine was shared with other tests, so the scans are the measure that does not depend on the load.

## How others do it

| tool | what it does | what we took |
|---|---|---|
| MetricFlow | measures of one semantic model with the same filters and grain are aggregated in one SELECT; measures with different `filter`s are separate subqueries joined on the group keys | the default: parts by conditions, stacked (ours: UNION ALL, one GROUP BY) |
| Cube | measures of one cube in one query, a measure's `filters` written as `CASE WHEN` inside its aggregate | conditional aggregation for dimensions per value (below) |
| SQL `FILTER (WHERE ...)`, `CASE WHEN` inside an aggregate | one pass over the rows for several conditions; an aggregate skips the NULL of a row that fails | `agg(CASE WHEN cond THEN value END)`: every database here, every aggregate the model has (each skips NULL) |
| Amplitude, Mixpanel | a session is closed after a time of inactivity, Amplitude's at most 24 hours after it starts | `longest`: the model says how long a value lasts, the engine reads only the rows near the period |
| DuckDB zone maps, ClickHouse `minmax` indexes, PostgreSQL BRIN | a condition on the bare date column skips row groups, granules, blocks outside it | the dates on the bare column, as for a fact's own rows |

## 1. Measures that differ only by a filter: measured, not built

Two measures of one fact with different conditions (REES46's views and carts by category, buckets of a price, morning and evening lines) are two parts over the fact's CTE. Written by hand as one GROUP BY with the conditions inside
the aggregates (`count(CASE WHEN ... THEN 1 END)`, the rows of neither left out by an OR), they were not faster:

| query | parts (today) | one GROUP BY | rows read |
|---|---:|---:|---|
| REES46 funnel by category, January, DuckDB | 0.98 s | 1.00 s | `events` once either way |
| the same on ClickHouse | 0.42 s | 0.46 s | 55.9 M either way |

DuckDB computes a CTE read twice once (its plan reads the fact once: `bench/scans.py` on every control of REES46), ClickHouse read the rows once too, and PostgreSQL materialises a CTE read twice. So the parts stay as they are.

## 2. Two dimensions per value of the same `per`: one GROUP BY

A request that reads two dimensions per value of the same `per` over the same fact (REES46: a session's carts and purchases, `sessions@abandoned`) joined two lookups,
each a GROUP BY over the fact with its own semi-join (the values the request's rows can have). Now the dimensions whose
measures read the same rows (the same fact, `per`, dates, rows without a date) are one lookup:

```sql
LEFT JOIN (SELECT r.__k, count(r."__v_visit_carts") AS "__v_visit_carts", count(r."__v_visit_purchases") AS "__v_visit_purchases"
           FROM (SELECT "__d_visit" AS __k, CASE WHEN (event_type = 'cart') THEN 1 END AS "__v_visit_carts", ...
                 FROM (...rows up to as_of...) WHERE ((event_type = 'cart') OR (event_type = 'purchase')) AND "__d_visit" IN (...)) r
           GROUP BY r.__k) AS __mg0 ON __mg0.__k = (events.user_session)
```

A condition every measure has stays in WHERE; each measure's own conditions go inside its aggregate, and when each has
some, a row none of them counts is left out. A single dimension keeps the SQL it had. A funnel's step is counted alone.

| query (DuckDB) | before | after | scans of the fact |
|---|---:|---:|---|
| REES46 `abandoned_carts_january` (as_of 2020-04-30, best of 3) | 45.4 s; 80.8 s in a busier hour | 17.8 s; 24.8 s | `events` 5 -> 3 |
| ... with `longest: 1 day` (a broken promise there, see 3) | | 14.9 s in the busier hour | `events` 3, January and a day each side |

## 3. `longest`: a value read near the period

A dimension per value counts a value over all its rows up to `as_of`, since nothing in the data says that a session
ends: a January question about REES46's sessions grouped every event up to April. `longest: 1 day` on the `per`
dimension is the model's promise that a value's rows are within a day of each other; then a value met in the rows of
the period (the semi-join above) has its rows within the period widened by the margin, and the lookup reads only those
(the dates on the bare column, so zone maps and indexes skip the rest).

Decisions:

1. `longest` is on the dimension that names the value (the session), not on the dimension from a measure: it is what a
   session is, the same for every measure counted per session.
2. The margin is ⌈L⌉ days each side, on the fact's date: a row of the period at any time of its day reaches at most L
   before or after.
3. Only when the dimension's measure is over the same table as the fact that reads it, dated by the same column (a
   catalog order's lines by sale date and its shipments by ship date: no bound), when the semi-join applies, and when the
   outer fact reads no row without a date (such a row's session could be anywhere).
4. The promise is the model's: a row farther away is not counted, documented (SEMANTICS, README), not checked against
   the data (the check would read what the bound saves). REES46 breaks it: 904 465 of its 89.7 M session ids span more
   than a day (up to 211 days; the ids repeat), and `abandoned_carts_january` with `longest: 1 day` gives 864 423 abandoned
   sessions instead of 844 619. Its model does not say `longest`; the shop's sessions (`longest: 2 days`) and visits
   (`longest: 1 day`) keep it, and the differential test draws them.

## 4. The end of an interval when `to` is a date

A row of an interval fact ends at `to`; its last day is the day before `to` when `to` is a midnight, else the day of
`to`. That test (`date_trunc('day', to) = to`) and the days moved by an interval ran on every row: weekly stock snapshots (`to: day + INTERVAL 7 DAY`, a timestamp) spent most of their time there. Now:

1. a day back from a date is `date - 1` (DuckDB, PostgreSQL and ClickHouse), not `+ INTERVAL '-1 day'` through a
   timestamp (`Dialect.day_before`), for every interval fact;
2. when `to` is written as a date (a cast to DATE, a date literal, or a column or one of these plus or minus a whole
   number: in the model's SQL, DuckDB's, only a date takes a number of days), there is no midnight to test: such snapshots are written `to: day + 7`.

A bare column stays the general case: its type is not known without the table. A day held and the day after it written as dates (`to: day + 7`) are read fastest, about as fast as `last_day: day + 6`.

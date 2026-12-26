# Design: a group of entities by what they did in a window the request chooses

"Schools with data in both years", "patients who had the drug in the first quarter and not in the second", "who were there then
and are here now", "by the plan they had last spring": the group is told by one window and measured in another. A dimension from a measure said it
only with the dates in the model (`period: [2020-01-01, 2020-12-31]`), so analysts of two fields wrote the year of a question into the model
(bench/schools q05, q16, q19), or with the request's own (`period: request`), which cuts the measures of the answer too, so that
each needed `@ignore(period)`. A first or last value had no window at all, only a `where` with the year in it.

```json
{"measures": ["cost"], "period": ["2026-07-01", "2026-08-31"],
 "define": {"q1": {"measure": "doses", "period": ["2026-01-01", "2026-03-31"]},
            "q2": {"measure": "doses", "period": ["2026-04-01", "2026-06-30"]}},
 "filters": {"q1": {"gt": 0}, "q2": 0}}
```

## How others do it

| tool | the group | the window | what we took |
|---|---|---|---|
| Amplitude, behavioural cohorts (inline in a chart too) | users who performed / did not perform an event N times | each clause its own time frame | each value has a window of its own, beside the chart's |
| Mixpanel, cohort builder | "did", "did not do" an event, a count or an aggregate of a property compared with a number, joined by AND / OR | between two dates, in the last N days, "between 14 and 7 days ago" | the comparison is the request's filter vocabulary; `or` and `and` join the values; windows in words count back from `as_of` |
| DAX | `INTERSECT` / `EXCEPT` of `CALCULATETABLE(VALUES(customer), dates)`, or a measure per customer inside `FILTER` | the dates of each `CALCULATETABLE`, whatever the report's | a set per window, both and not: two values and two conditions, no algebra of sets of its own |
| MetricFlow, `{{ Metric('orders', group_by=['customer']) }} > 5` in a `where` | a metric per one entity compared in the query | none (all time) | the measure reference per entity, named in the request |
| Cube, subquery dimensions | in the model only | the query's with `propagate_filters_to_sub_query` | `request` |

## Decisions

1. **No new thing: a definition may be a dimension.** The request writes the model's own entry, `{measure, period, bins}`, and the loader's code checks it;
   `define_yaml` gives it back for the model. The key `measure` tells it from a measure's definition (`of`, `agg`).
2. **Another window of a value the model has**: `{of: last_plan, period: ...}`. The rule of ties and the condition stay the model's; a request cannot
   write them (`ties` is SQL). For that a first or last value takes `period` in the model too, with the same words.
3. **0 or empty** is the measure's value over no rows, as everywhere: a count of nothing is 0, an average of nothing is empty. "Did not" is `0`
   on a count. An entity that was not there yet (its anchor after `as_of`) has no value: neither did nor did not.
4. **The request's `period`, filters and `by` do not reach the window** (as `period: as_of` and dates of its own in the model: DAX's CALCULATETABLE with dates of
   its own). A condition on the rows counted is a definition of a measure, named in `measure`.
5. **`as_of` holds**: nothing after it is known. A window it cuts is counted so far and the note `WINDOW_SO_FAR` says so; a window that starts after it
   is refused, since 0 for everyone is a plausible answer to "who did not".
6. The note `DEFINED` names each value with its days, so an answer says which window made the group.

## A value per entity and class, and a value of one row

Two questions of a clinic looked like a missing key each, and neither was.

- **A share of days covered per patient and class of medicines** (q17: a mean over the patients of each class, how many are at 0.8 or more). Not a dimension
  with `per: [entity, class]`: nobody filters by the value, it is averaged and counted, which is a nested measure, and `per` of a nested measure takes several keys
  over a formula: `mean_covered: {agg: avg, of: share_covered, per: [entity, class]}`, broken down by class, a row per class (DAX: `AVERAGEX(SUMMARIZE(...))`). "How
  many are at 0.8 or more" is a sum of a flag of the formula. The day each patient's class starts counting is not a parameter of the class: the days possible are
  the `max` over the class's fills of the days since each of them, a state read at the end of the period.
- **The last blood pressure reading** (q10: two rows of the source, one reading). The last value of each code apart may come from two readings. The row is
  made first, a table of `groups` per patient and moment with a column per code; then one last value reads the columns of its one row
  (`{fact: readings, expr: "systolic < 140 AND diastolic < 90", take: last}`), in a window by `{of, period}`. Several columns of one last row shown apart take the
  same `where` (both present), so that each is of the same row.

Hand cases: `tests/test_row_and_group_values.py`. A definition of a request still cannot make either (a request writes no SQL): the model says what a reading and a share are.

## Left

- `per` (a value of a session, a class) in a definition: the model declares it. Asked only by a filter or a breakdown by a value per another key than the entity; no
  question of the six fields does.
- "The first year of the request's period" (`{unit, from, to}` counts from both ends): two dates say it.
- A comparison of two windows of one entity ("renamed", "spent more than before"): a condition compares a value with a constant. A
  dimension over dimensions of the model does it (`{first_name} <> {last_name}` with `period: request`); a request cannot write one.

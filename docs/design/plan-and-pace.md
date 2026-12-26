# Design: plan against fact, and the pace of a period

The rules are in SEMANTICS.md, section 2 (a fact dated ahead) and section 5 (`elapsed`); the keys in
docs/reference.md (`ahead`, `formulas`); tests in `tests/test_plan.py`.

## The question

Every company keeps a plan next to its actuals: a budget by month and country, a daily sales target, bookings for next
month. Three things are asked of it, every week, in a spreadsheet: the plan next to the fact (the gap, the share
done), the plan to date (what should be done by today), and the pace (are we ahead or behind, and where will the month
end at this rate). Two rules of the engine stood in the way: `as_of` cut every fact's rows, the plan's future months
too; and nothing knew how much of a month is gone on its 15th.

## How others do it

| Tool | What it does | What we take |
|---|---|---|
| DAX (Power BI) | no `as_of`: a budget's future months show; "budget to date" is written by hand, `[Budget] * DaysElapsed / DaysInMonth`, or the budget is allocated to days | the even spread by day, `elapsed(month)` |
| DAX Patterns, "Budget" | a forecast at a coarse grain allocated to a finer one by the previous year's sales (the allocation factor: last year's sales of the cell over those of the coarse cell); "YTD Adjusted Projection" scales the rest of the forecast by actual over forecast to date | the profile a year back, `elapsed(x, month)`; the projection at the current pace is `actual / elapsed(x, month)`, the same thing for one period |
| Anaplan, Adaptive Insights | a plan is spread over time by a spread method: evenly, by days, or by a seasonal profile | the two methods; the profile read from the actual fact, not typed in |
| Cube, MetricFlow | read every row: a plan's future rows show, and so do an actual fact's rows after the last complete day | nothing more |

## Decisions

1. `ahead: true` on a fact: its rows are known before their day, so `as_of` does not cut them; `period`, the calendar
   keys, the filters and the other modifiers still do. Everything else of the request still reads up to `as_of`: the
   actual's rows after it are empty, not 0, as before (`AFTER_AS_OF`). The other option, one
   rule without exception and a second request with a later `as_of` for the plan, moved every other measure too.
2. Where it applies in the builder: the dates a fact's rows are read between (`facts.dates`, a window's last day), the
   condition that counts no row moved past `as_of` (`conditions.cut_to_known`), the last day a window reads
   (`states.cap_day`), the emptiness after `as_of` (`calcs._reach`, `statement_tail.part_value` and the rows `fill`
   adds), the notes. All read one method, `_Core.ahead(i)`.
3. What reads a life (life windows, cohorts, steps of life, stages, axes), a funnel, a
   watermark, the previous or next row, a rollup, intervals: refused on a fact dated ahead, with the reason. None has a
   meaning a plan asked for; each would need its own rule of what is known when.
4. The spread inside a period is a calculation over the answer's rows, `elapsed(key)` and `elapsed(x, key)`, not a
   property of the fact: the share of the row's period gone by `as_of`. The plan to date, the pace and the run rate
   are one product or quotient with it, written in a formula, so each column says what it divides.
5. Evenly by day, or by a profile. The profile is x a year back, in units of the key (12 months, 4 quarters, 52 weeks:
   a week's days line up), read twice: `x@shift(-n, key)` counts the days gone (a shifted measure reads no day moved
   past `as_of`) and `x@parallel(-n, key)` the whole period. The references are added when the formula is read
   (`formula._profiles`), so a modifier on x goes down to its measures and the two are ordinary instances in the same
   statement.
6. A row's plan is spread over the row's period as one amount. By month with a monthly plan that is each month by
   itself; by quarter it spreads the quarter's plan over the quarter (a monthly plan spread month by month would give
   another number; break down by month for that). Spreading each row of the plan by its own period would need the
   plan's grain on the fact and a day spine in the builder: not built until a model asks.
7. `period` must hold whole periods of the key where a part of one would be counted: a start inside one (the actual
   would count a part of the period the share is of), an end inside one before `as_of`, or an end inside one while a
   fact dated ahead is read ("this month" ends on `as_of`: a monthly plan dated on the 1st would be whole and a daily
   plan cut at `as_of`, both then spread again). "this month" without a plan is allowed: the actual reads the same
   days either way, so `revenue / elapsed(month)` is the month's end at the current pace.
8. Where the profile's whole period is 0 or empty (no sales a year back), the share is empty, as any division by 0.
9. **A nested measure over a plan** (23 Dec 2026, a city's "average miss of the forecast"). Its groups are those of the rows, after `as_of` too, and the
   base measures under it are empty or not there by their own rule, so `abs(plan - paid)` has no value in a group of a month to come and an average leaves it
   out, as DAX's `AVERAGEX` leaves out blanks. A sum or a count over no value is where the two readings part: 0 for a plan alone (it is known there is none),
   nothing for a plan beside what is known up to `as_of`. That request is refused past `as_of` instead of a rule of its own for telling "no group" from "no value known".

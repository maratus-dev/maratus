# Design: the row of everything `limit` leaves out

SEMANTICS section 5 ("The others"); the key `others` in docs/reference.md.

A top list without its rest hides how much it leaves out, and the reader cannot add it: the sum of a ratio, of a distinct count or of a median over
the cut rows is no number. The finance and store fields asked for it (a list of the ten largest agencies and "all other").

## How others do it

| system | the rest | which members come first |
|---|---|---|
| Cube, "Top N" field | a member `Other`, computed in SQL, so ratios are right; after the others | ranked over the whole report, or within dimensions the user picks; ties by the member's value; other filters first |
| Tableau | "Include Other" of a manual group: listed members, no rank | - |
| DAX | no construct: `TOPN` and a `UNION` written by hand | the context the pattern is written in |
| Mixpanel | `$other` past the first values of a property | the report's order |
| MetricFlow, LookML, Snowflake, Malloy, Rill, Amplitude | nothing found | - |

## Decisions

1. **`limit` keeps its meaning, `others: true` adds the row** (Cube's rule, in the words the request has). Without a key of time the answer is the one
   `limit` gives plus one row, the empty key among the groups included: a country nobody filled in may be among the first ones, and is told from
   the others by `is_other`. (Cube gives an empty member no place; here `limit` always did.)
2. **With a key of time the groups are chosen over the whole request** (Cube's "whole report"), one row of the others per period. Chosen in each
   month, a line of a chart would be one country in March and another in April, and the row of the others would hold different ones.
   So `limit` counts groups there, not rows.
3. **Counted again, by the merge that `min_group` has**: the rows of the groups left out get an empty key before the GROUP BY. A distinct count,
   a ratio, a median, a nested measure are those of the rows together. The rule of a trim is `min_group`'s too: an outlier is one of its own
   group's row, and the merge does not rank again.
4. **A share has its value in the row.** `revenue / revenue@total` is what the row is asked for. An instance by keys the merge leaves alone
   (none, or the month) is the same number there as in the rows beside it. In the row of `min_group` it is still empty.
5. **The groups are chosen by a statement of their own** (the CTEs `ranked` and `kept`), the request by the merged keys, with every measure of the
   answer: a measure that only makes rows (a country with costs and no revenue) may fill a place, as with `limit` alone. Sums are rounded to 6
   places before they are compared, since a database that computes a CTE at each reading may add them in another order.
6. **Refused, not guessed**: `having` (whether the row counts what `having` dropped), `subtotals` (each level would have others of its own), a model's
   `min_group` in force (two reasons to merge into one row), `candidates` (the other groups are not counted), a parameter in `by` (each value is an answer with groups of its own),
   a list in `fill` (nothing is filled beside a merge, so a declared value's 0 could not be among the groups kept), a breakdown by a version of a
   record (versions would add up), and, with a key of time, a `sort` by a calculation over the rows (it has no value without them).

## Not built

A label for the row (the flag tells it; the name is the tool's that shows it); groups chosen within each period or within another key (Cube's "Ranked
within"); the periods `fill` adds, as with `min_group`; intervals beside the row; calculations over the rows in it.

For the totals of the rows shown (`totals: shown`): `Query.kept` is the request whose rows the answer keeps, and a row of the merge has `ko` 0 when
its group is kept.

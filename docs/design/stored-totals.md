# Design: totals stored beside their parts, and rows of several kinds

SEMANTICS section 1 ("Rows of several kinds"); keys `stored_totals`, `needs_one` in docs/reference.md.

Published tables hold totals among their rows: "All Grades" beside each grade, a total line beside its categories. A sum over the column counts everything twice or
more, and nothing in the number shows it: 71,304 pupils tested for 3,036 in a district of New York (bench/schools), 184,872 for 92,436 in the city's revenue (bench/finance).

## How others do it

| system | what it has |
|---|---|
| SQL's data cube (Gray and others 1996) | the total of a dimension is a value of its column, ALL; the paper warns that every query over such a table then has to keep the ALL rows apart, and adds GROUPING() to tell them |
| SQL Server Analysis Services | a member of a hierarchy may hold a value of its own besides its children's ("non-leaf data"); a query that names no member of an attribute reads its default member, by default the member All (from memory) |
| SDMX (official statistics) | the code `_T` of a dimension is its total; a query names one code of every dimension (from memory) |
| MetricFlow, Snowflake | `non_additive_dimension`, `NON ADDITIVE BY`: one value of a dimension is read, the first or the last; none for totals |
| LookML | nothing for totals; `always_filter` makes an Explore require a filter, `conditionally_filter` unless another field is filtered; the user may still widen it |
| Cube, Power BI | nothing: a filter written into the measure or the view |
| dbt | the advice to leave the total rows out in a staging model, which loses the publisher's totals |

## Decisions

1. **On the fact, not on the dimension or the measure**: that a row is a total is true of the rows, so no measure can forget it. A dimension over the column is found by what it reads.
2. **Not named, the total is read** (the default member of a cube), not the parts added up. The publisher's total is the right number where the two differ: values withheld for privacy, pupils in no group;
   and a distinct count, a median or a published percentage cannot be made of the parts. In bench/schools (2023, pupils with disabilities, 1,120 schools) the proficient of "All Grades" are more than those of the grades added up in 76 schools and
   less in none. In 174 schools it is the total that is withheld and some grade that is not: there the total is empty, which `EMPTY_SKIPPED` counts, and not the few grades shown.
3. **`default: parts`** where the totals are not always there: the city's revenue has its total line up to 2021 only, and reading it gives nothing for later years. `check` counts the days that have rows
   and no total. The engine does not add up the parts by itself where a total is missing: a number would change its meaning from row to row.
4. **Several total values** (a district, a borough and a city above the schools) read the parts, and `default: total` is refused: nothing says which of them holds everything.
5. **By the column, the parts; its total row, the total.** The total row of an answer is the request without the key (as everywhere), so it reads "All Grades" and may differ from the sum of the rows
   above; the note says so. A share of the total may then add up to less than 1.
6. **A filter that lists the total alone reads it; a total beside its parts is refused**, unless the column is a key, where each value has a row. A condition that is not a list (`not`, `between`, a stage made of
   grades) is about the parts: a range that happens to hold the total's name would otherwise add it.
7. **`needs_one` refuses, it has no default.** For a month's figure and the year's to date, or visits and money in one column, no value is the natural one. A refusal with the reason, as `needs_period` gives. For every aggregate, not only sums: a
   maximum of visits and money means as little. A total row over the column is refused too.
8. **Undeclared totals are noticed by the data profile** (`totals_likely.py`): one scan per text column that a dimension shows, in the profile's budget, none where its values are read already and none is named so. A value is likely a total when it is named as one
   (all, total, overall, grand total, `_T`, or begins with one of these) and no other value is more on most days: "All Inclusive" among boards is not one where Breakfast has more nights. The note `TOTALS_LIKELY` is on an answer that adds the column's rows
   up, not on one that keeps one value of it; `check` says it of the model. A note, not a refusal: it is a guess.

## Not built

- Facts of intervals and of changes, neighbours, counters, sessions, groups, funnels, first and last values and rollups over such a fact: refused when the model is loaded.
- **A parent's rows beside its children's** (an account and its sub-accounts, each with a row): which rows are totals is told by a hierarchy, not by a value. A list of the parents under `stored_totals` says it where they are few.
- Totals marked by an empty value (the output of GROUP BY ROLLUP): an empty value is a part here. Give them a name upstream or in a union's column.
- A column whose values are totals of one another by another column's value (a district's row for one, a city's for all): `needs_one`.

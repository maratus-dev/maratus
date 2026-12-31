# Design: a table of groups made from a fact's rows

The rules are in SEMANTICS.md, section 1; the keys in docs/reference.md (`table groups`). From the fields: 17 of
the 20 questions on a support log needed a table of incidents that only the log holds, and those on ads an order made from
its clicks; each had to be written as a view upstream.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| LookML, native derived table (`explore_source` with columns) | a table written in the model's own words, grouped and aggregated, joined by its primary key | the construct: a table of the model, not a new kind of fact |
| DAX, calculated table (SUMMARIZE, ADDCOLUMNS) | the same, computed at refresh | relationships to it as to any table |
| Malloy, a query as a source | the same, inside the statement | one statement |
| MetricFlow, Cube, Snowflake | a model or SQL upstream | nothing: that is the gap |
| Tableau, `{FIXED [Customer]: MIN([Date])}`; DAX, FIRSTNONBLANKVALUE | a value per group on every row | an empty value is skipped by `first` and `last`, as `take` does |
| DAX, ORDERBY with a list of columns | the order of the rows named by the query | `order`, a list, each maybe `desc` |

## Decisions

1. **An entry of `tables`**, not of `facts`: one construct then serves a dimension, the entity, an anchor and several facts dated by
   its columns (opened, resolved), with the rules those have already. `changes` is a fact because its rows are intervals.
2. **As of the request's day.** The groups are made of the rows dated by `as_of`: with later rows the state and the last resolution of an incident would
   read the future (LookML's table reads all the rows, or what a templated filter passes). The day is a part of the compiled model (`Model.read_to`),
   set where a request's `{as_of}` is. A row without a date is grouped, as `as_of` never cuts one elsewhere.
3. **The request's period and filters do not reach inside.** Otherwise an incident's opening would be its first row of the period. A
   filter of the rows grouped is the model's (`where`).
4. **One `order` for the table**, for both ends: `last` is the end of the order `first` begins. (`ties` of a first or last value orders only the rows of one
   moment and is written for each end.) A log whose version counter orders it better than its clock says `order: [version, changed_at]`.
5. **The watermark is the source's**, as for a fact of changes: no group is known after the log's last day. `watermark`, `loaded_at`, `freshness` are
   refused on a fact on such a table and said on the source.
6. **No average**: a sum and a count are two columns, their ratio a dimension's `expr`.
7. **The SQL**: a subquery where the table stands in FROM (`derived_groups.py`). `first` and `last` are FIRST_VALUE windows whose value, the same in
   every row of the group, the GROUP BY names as a key: one read of the source, any type (PostgreSQL has no `max` of a boolean).

8. **Only the columns read are computed** (`groups_read.py`). The builder writes the table before it knows what the statement reads of it, so the grouping is
   recorded and written again, once the statement is there, with the columns whose names stand somewhere else in it. A name that is there for another reason keeps a column that
   is not needed; none that is read is left out. A table given by SQL may take the columns by their places, so what it reads is whole. A made-up log of 142 thousand rows and
   30 thousand incidents with nine columns, on DuckDB, a run, median of 7: incidents by month 113 -> 15 ms, by two dates 294 -> 28, by the last state 148 -> 36, rows of the log by
   a value of their incident 158 -> 37, three measures by three keys 397 -> 96. Compiling takes as long as before (4.8 and 4.5 ms).

9. **`skip_empty: false` on a `first` or `last` column** takes the first (last) row as it is. The support log says `?` for a group nobody wrote down; once
   it is declared `missing`, the opening group was the first known one in silence: 245 incidents for 244 of one group on a day. The word is that of `previous`; the default stays
   true here, as DAX's FIRSTNONBLANKVALUE and our own `take` read a first value, so that no model's answers change. A note was the other choice: whether the first row is empty
   is known only by reading every group once more, and in most logs an empty first value means "not said yet", which skipping is for.
   In SQL the emptiness of that row is asked apart: FIRST_VALUE passes over empty values on ClickHouse, and RESPECT NULLS is not in every PostgreSQL.

10. **Groups of a fact of intervals**: the rows known start by the day, and `{agg: end}` is when the last of them ends (docs/design/sessions.md, 15).

## Not built

- Values read through `{dimension}`s: `expr` and `where` read the source's own columns.
- Rollups and stored samples over one, refused: they would hold the groups of the day they were built.
- A filter value that some row of the source has and no group is a 0 without a note. A value in no row of the source is told (`FILTER_MATCHED_NOTHING`), of a fact of
  changes too: a `first`, `last`, `min`, `max` or a key is a value of some row, so the rows say it. Over 5 million rows and a million groups that look takes 0.05 s beside an answer of
  0.86 s; making the groups once more took 0.57 s.
- Speed: every reading of the table writes the grouping again (DuckDB computes identical subqueries once). A feature table over a model with such tables is a statement per date.

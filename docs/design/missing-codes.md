# Codes of missing answers (`missing` of a table)

A survey writes "not reported" as -88 and "seen and left out" as -99; clinical forms, ratings ("0: not rated") and sensors (-999) do the same.
`avg(spend)` over such a column is an average of money and codes: on the survey of the breadth check 192.98 for 250.58, with no note.

## What others do

No semantic layer declares it (searched the documentation of DAX and Power BI, MetricFlow, Cube, LookML, Malloy, Snowflake, Databricks and Tableau for
missing values, sentinels and codes). Loaders do, once per file: DuckDB's `nullstr`, Snowflake's `NULL_IF`. SPSS (`MISSING VALUES`) and Stata (`mvdecode`)
declare it per variable, and every procedure then leaves the codes out. The meaning is theirs: a code is an empty value, and an empty value follows the rules it
already has here. In the other layers it is a CASE or a filter written again in each measure, which is where it is forgotten.

## Decisions

1. **On the table's column**, as `zoned` is, not on a dimension or a measure: one place for every measure, condition and dimension that reads it.
2. **Empty, not left out.** The row stays: respondents are counted, a breakdown shows the group without an answer. Which base a share takes is the
   question's to say: `people` (all) or `people` where `vaccinated` is not empty (those who answered).
3. **Only the listed values.** Nothing is guessed from a negative number or a 0.
4. **Naming a code is refused**, in a filter and in the model's SQL: after the declaration the comparison is true of no row, so an old `where: x = -99` would turn into a
   silent 0. An order (`x >= 0`, `BETWEEN`) stays as it is: right before and after.
5. **All codes of a column read alike.** Not asked (-88) and not answered (-99) are different bases; who needs both leaves the column out, or gives the view two columns.
6. **Not for columns read by name** (keys, anchors, dates named alone): the engine puts them into joins and cuts of the period as they are, where an index or a partition serves
   them. A date with a code is written as SQL: `date: "nullif(day, DATE '1900-01-01')"`.

How it is written: `model/missing.py` puts a CASE around the column in the SQL the model holds, once, when the model is loaded (`model/rewrite.py`, which reads
instants in their zone the same way), so no later step knows of it. The reference empties the column in the rows instead.

## An empty value the model's SQL answers for

`CASE WHEN level >= 3 THEN 'yes' ELSE 'no' END` puts a person who did not answer among the "no", and `least(a, b)` passes over the empty one of the two (DuckDB, PostgreSQL; empty
on others). Before `missing` the author wrote around the codes, and after it that text may give another answer: on the survey, the short set of disability questions would lose its branch
"missing" (`least(...) >= 1`). The text is the author's and may be meant, so it is not refused: the note `MISSING_CODES` says which rows take which value. Asked for in
the text (`level IS NULL`, `coalesce(level, 0)`) nothing is said, nor for `sum(CASE ... ELSE 0 END)`, which counts the rows that meet the condition. The set above is written:

```yaml
expr: "CASE WHEN seeing IS NULL OR hearing IS NULL THEN NULL WHEN greatest(seeing, hearing) >= 3 THEN 'yes' ELSE 'no' END"
```

## The notes

The count is the one of the empty values an average skips (docs/design/warnings.md), so one row is never said by two notes: `EMPTY_SKIPPED` names the codes, takes any
aggregate, and has no lower limit, since the author of the model has said that these rows are no answers. A plain empty value and a code are counted together: they are read alike,
and what the reader needs is the base. `MISSING_CODES` counts the same for a key of the breakdown. A condition that a row without an answer does not meet is not counted.

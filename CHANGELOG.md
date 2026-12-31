# Changelog

Versions follow [semantic versioning](https://semver.org). Before 1.0 a minor version may change names and meanings; every such change is listed here.

## 0.0.5

**Wrong numbers repaired.** Every open question of the project was run against the data again, and these came out. Each needs what its line names, in the model, the data
or the request; where that is there, a plain sum was wrong too (a rollup, a saved view, `as_of` on the endpoint, a key whose case is ignored).
0.0.4 has them; earlier versions were not looked at. If a line is about something you use, take this version and ask again.

| what was asked | was | is |
|---|---|---|
| a `watermark` that is a constant (`DATE '2026-02-10'`, `current_date - 1`): each row counted once for each row of the table | 90 | 30 |
| a `watermark` the data give no value (`max(loaded_at)`, and no row has one): no row was read | 0 | 35 |
| a level (`read: closing`, `opening`) on a DOUBLE column, by a date, after rows have ended: a remainder instead of 0, and `n / nullif(mrr, 0)` over it | -281474976710656 | empty |
| a rollup over a joined key that repeats, built without a connection; a saved view, where the key came to repeat later | 1,037,939.58 | 916,055.36 |
| `SET as_of = '2026-03-10'` on the PostgreSQL endpoint: taken, shown by `SHOW`, used by nothing | 927,141.10 | 466,913.83 |
| the same endpoint read past `TABLESAMPLE`, `DISTINCT ON`, `SUM(DISTINCT x)`, `BETWEEN SYMMETRIC` | an answer without them | refused |
| `SELECT * FROM (SELECT country, SUM(revenue) ...) t` on the endpoint | the first column alone | both columns |
| rows held in two stages of a customer (`read: touching`, by `stage_month`), in `totals: shown` and in the row of `others` | 278 | 164 |
| `running`, `previous`, `streak`, `payback`, `survival` by two steps of a life (`[life_quarter, life_month]`) | 1206, 198 | 1206, 1404 |
| `streak` along brackets of days of life | never above 1 | the run |
| `gaps: empty`: a window, a life window or a step of life that reads only days in the gap | 0 | empty |
| `revenue@shift(-1, month)` by month and day of the month, on 29, 30 and 31 March: February has no such day | 0 | empty |
| by year and month of the year, beside a plan known ahead (`ahead: true`): sales in the months after `as_of` | 0 | empty |
| a forecast of such a plan, in the months after its last (a plan of 10 to 80) | no estimate | 80 |
| `round(x, 2)` in a formula, a half away in the last digit | 2.71 | 2.72 |
| `round: 2` of a sum above 45 trillion | 140999999999999.97 | 141000000000000 |
| `floor`, `ceil`, `trunc` in a model's formula, of a value a last digit off a whole number: `floor(n * 0.01 * 100)`, `n` 29 | 28 | 29 |
| `bins: {width: 0.1}`: 0.3, 0.6 and 0.7 fell into the bin below, and a filter by the edge 0.3 found no row; with any bins, a sum a last digit short of an edge | the bin of 0.2 | the bin of 0.3 |
| the order of rows by a column of instants (`ties`, `order`, `version`) in the hour that comes twice in autumn: the last status, `previous`, a price in force | 10 | 20 |
| `until_next` over rows without a value of its key: they ended one another | 27 | 32 |
| an axis whose `since` is SQL: rows of an entity that is not in its table | a day of the axis | the empty row |
| DuckDB, a join on a column that ignores case (`COLLATE NOCASE`) over keys `a` and `A` | 25 | 15 |
| the interval of a ratio that cannot move, over rows without a customer | 0.72 to 1.28 | 1 to 1, with a `key` on the fact's table; without one, a note |
| an OSI document read without this library's extension, a fact whose date is SQL | another of its dates | no date, and a note |

**Told now, where an answer was right and easily misread.** No number changes.

- A filter through a join (`channel: paid`) leaves out the rows whose key finds no row there, whatever value it asks for: how many (`ORPHANS_IN_DATA`).
- `period` beside a filter on another date for the same days (tickets opened in April, `period` April) cuts the rows by both (`PERIOD_CUTS_TOO`).
- `revenue@relative_change(-1, month)` without days to move compares the measure with itself: 0 in every row, and why (`COMPARE_SAME`).
- A cohort too young to have a row, after the last one shown (`YOUNG_COHORTS`); a gap that a window or a shift reads (`DATA_GAP`), and the days
  between the regular dates of a level, a stock counted each Monday; growth of a counter over a gap that began before the period (`COUNTER_GAP`);
  a rounded total that is not the sum of its rounded rows (`TOTAL_ROUNDED`).
- Rows of one moment that nothing orders, where the answer reads their order (`ROWS_UNORDERED`; `ties` is the cure); sessions over a union in which one part has days and no times (`COLUMN_TYPE`);
  a misspelt filter value of a column of a table of groups, of a fact of changes, of a state or of a first or last value (`FILTER_MATCHED_NOTHING`); an experiment none of whose units is counted
  (`UNITS_UNKNOWN`, `VARIANTS_MIXED`).
- With `totals: true`, and (on DuckDB) for each value of a parameter in `by`, an answer keeps the notes it has without them: ties at a cut, distinct counts added up, rows in no group, versions, counters.
- `NOT_RANKED` is said only where the answer has rows the trim does not rank; `KEY_ROWS_DIFFER` says how many rows the answer is short of; `ROWS_WITHOUT_ENTITY` and `ROWS_WITHOUT_DATE` say that their
  number is of the whole history.
- `check` tells two rows of one key and month in a fact with a `grain`, and names the columns that look private by their names (`email`, `phone`) in a table without `private`.
- After a load, an engine made before it no longer says that later rows are missing.
- The notes stand in an order: what makes a number wrong, what is not final, the rest, how a number is read. The longest are shorter.

**Added**

- Filters take `gte`, `lte`, `ends_with` and `contains`, and `"case_sensitive": false` compares texts whatever their case. The endpoint reads `LIKE` and `ILIKE` of `'text%'`, `'%text'` and `'%text%'`.
- Fiscal and retail periods have names beside their first day (`FY2027-Q1`, `2026 P04 W2`), which a filter takes too; `calendar.year_named` says by which year. A nested measure takes them in `per`, a rollup
  as its `grain`. Bins of one `width` take `labels`: `0-499`, `500-999`.
- The endpoint for BI tools answers `MIN(day)`, `MAX(day)`, `COUNT(DISTINCT country)`, and `WHERE`, `GROUP BY`, `HAVING` and `WITH` over an inner SELECT; a top N is computed by the database.
- `draft` and `difference_sql` name what a query's SQL does that is easily missed: a LEFT JOIN turned INNER, `count(column)` for `count(*)`, a DISTINCT that takes out rows, with the rows concerned. `difference_sql` reads `count(column)`
  against a model that counts the rows, and a drafted request sorts by every column of `ORDER BY`.
- `units: {EUR: {round: 2}}` gives every measure in a unit its decimal places; a forecast by `[year, month_of_year]`; `shrunk(x, n, all)`, the prior of every row of the answer.
- A misspelt measure or dimension without a link to the breakdown is offered what the right name would be. The MCP server's instructions say when to stop asking.
- An OSI document keeps a `caveat` and a dimension of `type: date` when it is read without this library's extension.
- An engine over a DuckDB 2.0 server: `quack:HOST:PORT` where a file's path goes, tried on one machine only. An installed package can add a command to the command line. What is experimental is labelled.
- The README says that the engine knows no rights to rows, and who keeps it. SEMANTICS says the rules without the dates they were made on.

**To do after an update**

- A rollup over a joined key that repeats is not read until it is filled again and the comment of `rollup-sql --comment` is written: its answers come from the rows, right and slower. `rollups` says which.
- A rollup or a stored table that holds a dimension in bins of a fractional width is built again: its edges were 0.30000000000000004.
- The endpoint refuses a setting it does not have (42704) instead of taking it in silence.
- A `watermark` with a value for each row (a bare column, a window) is refused when the model is loaded, with the way to write it; so is `round(x, n)` with an `n` that is computed.
- A filter with a null bound (`{"gt": null}`) is refused; beside another condition it was left out with no word.
- By weeks and months of life together `running`, `previous` and the like are refused, as by those of a date: they cut each other.
- Levels on DOUBLE columns by a date take 1.5 to 3.5 times as long as before.

## 0.0.4

- **A sum over a value that stands on several rows is told.** A table of order lines with the order's `freight` on each line adds it once a line. The data profile finds it, `check` and the
  answer say so (note `SUM_REPEATED`) with both sums, by the rows and once per order, and with the way to count it once. No number changes. See
  [docs/design/repeated-sums.md](docs/design/repeated-sums.md).

## 0.0.3

- **A wrong number repaired.** A window of dates moved *forward* by a shift, in an answer without a date in `by`, lost its first days: `carts@last(1, month)@shift(1, month)` gave 127
  for 635, and nothing said so. 0.0.1 and 0.0.2 have the fault; `last(n, ...)` and `to_date(...)` with `shift` or `delta` of a positive number. Take this version if you use them.
- **PostgreSQL 14 to 18**, beside 19: the 241 questions and 890 requests of the tests give the same answers on each. `try_cast` in a model works before 16.
- **ClickHouse 26.8** (LTS), beside 26.11; 26.3 with enough memory. Before 26.8 the total row had `''` and not an empty cell for a key that cannot be empty.
- `try_cast` to a decimal with a precision gives nothing for a number too large for it, an infinity or a NaN on PostgreSQL; the first two stopped the statement.

## 0.0.2

What two readers of 0.0.1 stumbled over. No number of a complete model changes.

- **A forgotten `entity` is told.** A fact whose rows belong to a customer, written without `entity`, was counted by calendar days in a cohort and in a life window (`revenue@D30`), and
  nothing said so. Now `check` and the answer do (note `ENTITY_NOT_DECLARED`), with the line to write; `entity: null` says that it is meant, as for ad spend.
- An answer is printed whatever the encoding of the output: `python ask.py > out.txt` on Windows stopped at a name such as Łódź.
- Clearer refusals: a model's file that is not there, a DuckDB file another process holds, a misspelt measure in a formula of the model, a measure without `agg`, a price list no fact reaches.
- A recipe for a price list in [docs/measures.md](docs/measures.md).
- The survey of other tools corrected in four places, with a section on where they are ahead; the README says when to stay with dbt or Cube.

## 0.0.1

The first public version.

- A model in YAML (tables, facts, dimensions, measures, modifiers) and requests in JSON or Python, compiled to one SQL statement.
- Life windows, cohorts, trims, states, funnels, sessions, comparisons, subtotals, nested measures, forecasts, intervals and experiments. What each means is in [SEMANTICS.md](SEMANTICS.md).
- DuckDB, PostgreSQL, pg_duckdb, ClickHouse, SQL Server, Trino and Oracle.
- `check`, `reconcile`, `invariants` and `contracts` for a model; `difference` and `change_by` for a number.
- An MCP server and a skill for assistants, a PostgreSQL endpoint, saved requests as views, tables, Excel and Parquet, and import and export of OSI documents.
- Columns no request may read, and names out of a spreadsheet.
- `demo`: five traps of a small shop in one command. A first draft of a model from a log of queries or from a dbt project.
- Packs of ready measures to build a model on.

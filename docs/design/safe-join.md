# Design: a join that no repeated key multiplies

The rule is in SEMANTICS.md, section 1; the code in `one_row.py`, `model/query_keys.py`. Before it a repeated key was noted (`KEY_REPEATED`)
and the numbers were wrong: one campaign written twice, revenue by channel too large by its orders.

## How others do it

| tool | a key that repeats on the one side of a join |
|---|---|
| DAX | the load is refused; a column with several values in a context has none (`SELECTEDVALUE` is blank) |
| Looker | `symmetric_aggregates`: a measure counts each row of its own view once, by a declared primary key trusted as it is; the row is in the group of each copy |
| Malloy | aggregates know the grain they are of; `join_one` trusts that the key is unique |
| dbt / MetricFlow, Cube | the key trusted; a `unique` test apart from the queries |

## Decisions

1. **One row per key, a value only where the rows agree.** A fact's row is in one group, so groups add up to the whole. "The first row" would need an order no model states, and would give
   a value the data contradicts; Looker's way leaves groups that add up to more than the whole. An empty copy beside a full one differs too: nothing says which is right. A refusal
   would stop every answer over a row loaded twice whole, for which this rule gives exactly the answer over clean data.
2. **By column, not by row.** Two versions of a campaign that differ in `updated_at` alone keep their channel. Only the columns the model reads are looked at.
3. **Only where the data profile found a repeat, or was to look and did not** (24 Dec 2026: one request gave 13,591,643.70 when the profile had its second and 14,209,250.31 with 0.05 s). The keys a
   statement joins by are counted whatever the budget, up to 20 million rows (DuckDB: 15.6 M in 0.2 s on 16 threads, 2 s on 2; 2 million on databases that keep rows); a larger one nobody
   counted is read one row per key. So the budget decides how fast an answer is, never what it says. The engine marks the table in its model (`Model.repeats`); every other table is joined as before, by the same text. In an engine that was
   told to check nothing, or has no connection, a key is joined plainly and noted: to group every joined table of every statement for the case that it repeats would make clean data pay.
4. **The entity's table everywhere, another fact's rows nowhere.** The size of a cohort counts entities. A key declared on a table of order lines may be no key at all: its sums are right, and a
   rule that empties an amount on which two lines differ would lose them.
5. **`GROUP BY` with a minimum and a maximum**, not a window per column: one pass on every database. PostgreSQL and SQL Server have no maximum of true and false, so those
   are compared as 0 and 1; a table with a column of another type without one (JSON, a CLOB), or of a type the catalog did not say, is joined as it stands on those databases.
6. **A key known from the query is not counted**: three states, unique, repeats, not known. Spark's `DistinctKeyVisitor` and Calcite's `RelMdColumnUniqueness` have rules for every operator; here
   only those a table given by SQL needs (GROUP BY, DISTINCT, UNION of one column, the first by `row_number`, a SELECT from one of these). A join inside the query is not known.

## What an answer loses

With the filter city in [Moscow, Kazan] the sales of a store that is Moscow in one row and Kazan in the other were 0, and the note spoke of columns in general. A reader took the 0 for an answer.

- The profile counts, for a table whose key repeats and for no other, the keys whose rows differ in each column the model reads (one GROUP BY over the table, `rows_differ.py`). The builder records which of these
  columns a statement reads, and for what, where it collects the dimensions of an instance: so every way of asking says it, `run`, `features`, `series`, `difference`, `rows`. A column on the way counts: a campaign with
  two agencies has no agency's manager.
- **Keys, not rows, in the statement.** The orphans of a join are summed inside the statement over the rows its parts read, which are those a filter has let through; the rows a filter leaves out for an empty value are gone by then, and to count
  them would take each part a second time without its conditions.
- **The rows, by the profile**. "1 key" was 798 orders, 121,884.22 of 416,284.90 paid, and the note did not say so. The profile counts, for each fact and each such column, the rows joined to the keys found, over all the
  history, as it does orphans: a join to those keys alone, only where a key repeats and its rows differ, while the budget lasts. None: no note, for nothing is lost.
- Two rows both empty do not differ. Where the rows agree on every column the model reads, `KEY_READ_ONCE` says so.

## An engine that outlives a load

An engine made in the morning trusted its check after a load had written a region twice, 1,420 for 1,160 and no note. The engine keeps no state and reads no data behind the caller's
back; what the catalog says costs one statement (1 ms on DuckDB, 3 ms on PostgreSQL) and is asked at each answer (`table_stamps.py`).

| database | told by the catalog | not told |
|---|---|---|
| DuckDB, DuckLake | the table's number, its rows with each written since; a file's size and time | a key changed by UPDATE in place (DuckLake tells it); a reload of as many rows after a checkpoint |
| PostgreSQL, pg_duckdb | rows inserted and updated, the file node | a change of the last seconds, sent when the session that wrote goes idle |
| ClickHouse | the table's uuid, the largest block of each partition, the last mutation: a merge changes none of them (tried on 26.11) | a table that is no MergeTree: a check counts for a day |
| SQL Server | rows, the last update | the last update before a restart of the server |
| Oracle, Trino, views, files elsewhere | nothing: a check counts for a day | |

The answer of that moment reads the table as one nobody checked. A server owns its engine: `engine.renewed()` gives it one with the profile read again. Against a stamp of the whole file or lake: every write to any table would undo every check.

**The facts too**. Only the tables joined by a key were asked about, so after twenty orders of May were inserted the answer counted them and said beside the number that the data ends on 9 May and later rows
"are none because none are loaded"; a status first written that morning was "in no row". Every table the profile read has its stamp now, and of one written to since nothing it read of the rows is said; `PROFILE_NOT_CHECKED`
says that instead. Three judgements stay, since rows added do not undo them and each guards a sum that means nothing: that a fact looks like a daily snapshot (`SNAPSHOT_SUMMED`), that a value is one per key of several rows
(`SUM_REPEATED`), that a value is the total of the others (`TOTALS_LIKELY`). A key the database enforces is unique after a load as before. An answer after a write costs 0.9 ms more on the shop's 22 tables (1.8 to 2.7).

**A key changed in place on DuckDB** (2.0.1, 4 threads): nothing in its catalog changes. What was tried:

| what is asked | the first `UPDATE` | a second one | 300 thousand rows | 20 million |
|---|---|---|---|---|
| `pragma_storage_info`, the flag `has_updates` and the segments' statistics | told | not told before a checkpoint; a checkpoint alone changes it | 5 ms | 230 ms |
| the key hashed and added up | told | told | 2 to 3 ms | 20 to 90 ms |
| the key counted again | told | told | 11 ms | 400 ms |

The first misses what it is for, and says "written to" of a checkpoint. The other two read the column of every joined table at every answer, 0.6 to 1 ms a table of a thousand rows, against 1.8 ms for the whole catalog, for an `UPDATE` of
the column a table is known by. So it is a sentence in SEMANTICS: make the engine again after one.

## A statement taken elsewhere

A statement compiled without a connection joins every key as it stands, and only README said so. `Compiled.assumes` names the keys it relies on (`regions.region_id`), but for those the database
enforces, a query makes unique, or the statement itself reads one row per key; a key checked today is among them, since a statement kept in dbt is not checked after tomorrow's load. `engine.sql()`, the text one
carries away, begins with a comment that names the ones nobody checked. The MCP tool `query` with `run: false` gives them as `relies_on_unique`. Not a note: a note is read at each compile by people who can do nothing about it.

## A statement kept

The SELECT of `rollup-sql` is written by an engine without a connection, which joined every key as it stands: with one campaign written twice the rollup held 1,037,939.58 of revenue for 916,055.36, and
every answer read it with the verdict `read` and no note. A saved view held the statement of the day it was made: the campaign loaded twice the day after, paid was 538,169.12 for 416,284.90, and its comment said `"notes": []`.

- **What is kept reads every key one row per value** (`kept.py`), as an answer does where the key repeats: over clean data the same numbers. An answer is still written for the data as it is and joins a checked key plainly.
  Not so where the database enforces the key or the table's query makes it unique; nor, without the types of the columns (any database but DuckDB without a connection), where a maximum may not exist: the keys are named then,
  in a comment before the SELECT. A saved table is written now, from what is checked now, and its comment names the keys it relied on.
- **A rollup says how it was built** in the comment of its table, beside its day. The other ways: a column more would break the monthly `INSERT` of rollups built before; a note over every rollup without the word would stand on
  answers that are right. So where the profile finds the key repeated, or did not count it, a rollup without the word is not read, and the answer comes from the rows: right, slower, the reason in `rollups`. Without a profile it is
  read, and its keys are in `KEYS_NOT_CHECKED`, as a join's.
- **The notes are those of the rows**: a rollup over a key whose rows differ has the orders of that key in no channel, and the answer says `KEY_ROWS_DIFFER` as from the rows.
- **Not told**: a rollup built plainly while a key repeated, and the key repaired since without building the rollup again.

Seconds, DuckDB, 4 threads, 10 M orders, joins as they stand against one row per key: a view by channel (1,000 campaigns) 0.24 / 0.22, by country (1 M customers) 0.63 / 0.65; the SELECT of a rollup by channel 0.27 / 0.29,
by country 0.99 / 0.98.

## Two types

After a sceptical user's case: store ids kept as text, '1' and '01', joined with a number. The profile counted them unique, as text; the join compared numbers and
counted the sales of store 1 twice, in the total row too, with no word of it.

- **What is counted is what the join compares** (`join_types.py`). The catalog tells both types (on DuckDB a bound statement does for a file or a subquery); only where the database converts the
  key, and may make two of its values one, is one more count read, in the profile and in `check`.

| key | the other side | DuckDB | SQL Server, Oracle | PostgreSQL, Trino, ClickHouse |
|---|---|---|---|---|
| text | number, date, time, true or false, UUID | converts the key | converts the key | refuses |
| number, date, time | text | converts the text: each finds one row | the same | refuses |
| whole numbers past 2^53, decimals | DOUBLE, REAL | converts the key | the same | the same (ClickHouse refuses some) |
| a time | an instant | converts the key | the same | the same (PostgreSQL) |
| text | text `COLLATE NOCASE`, `NOACCENT` | compares both without case, without accents | DISTINCT compares as the join does | the same |
| VARCHAR | CHAR | nothing is lost | nothing is lost | Trino drops the blanks at the end of the key |
| DATE | TIMESTAMP, and back; DECIMAL and whole; ENUM | nothing is lost | the same | the same |

- **The join stays as the database makes it.** To convert the other side to the key's type instead would lose the rows of a store written '007' that a number 7 finds today.
- **An entity is compared everywhere**, so its columns go together: a state, a first value, a dimension from a measure are grouped by one fact's column and joined with another's. A text is read as the number
  writes it and stays text, so one that is no number stays too. On DuckDB `* REPLACE`, elsewhere the columns the catalog lists.
- **Nothing to do** for CHAR beside VARCHAR (but on Trino) and for a collation that ignores case on SQL Server and PostgreSQL: DISTINCT compares as the join does, or two collations are refused.
- **A collation is asked of the comparison** (31 Dec 2026: a fact's column declared `COLLATE NOCASE` beside a plain key with 'a' and 'A' gave 25 for 15). DuckDB tells it in no catalog column and no DESCRIBE, so the
  profile compares two letters in the type of the column, only where something in the database is declared with a collation. The key is then read by `lower`, `strip_accents`, which these collations are; written as
  `COLLATE NOCASE` it is refused beside a column declared `nocase`. Trino's VARCHAR beside a CHAR is read without the blanks at its end.
- **Not covered**: DuckDB's collations of a language (ICU); on databases other than DuckDB and SQL Server (which describes a statement without running it)
  a relation the catalog does not list (a subquery, a view of another schema), whose types are not known. A text that is no number stops the statement on DuckDB and SQL Server, as before.

## Measured

23 Dec 2026, DuckDB, 8 threads, REES46 (6.8 M purchases, 15.6 M users, 386 k products), seconds, a warm run, plain join against one row per key (the tables marked by hand):
revenue by category 0.08 / 0.09, by the category of the first product (through users) 0.30 / 0.98, revenue and ARPU of 30 days by cohort month 0.67 / 1.38. Paid only where a key
repeats: the SQL of 1,203 requests on seven dialects is the same as before, byte for byte.

## Not built

- Keys through a join inside a table given by SQL, through a union of tables.

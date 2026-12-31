# The data profile, and the orphans inside the statement

The decision of 16 Dec 2026: what the engine knows of the data is read in one explicit step, as dbt runs its
data tests apart from its models, not at every query; and the connection stays fast ("not 30 seconds"). A check is
put where its cost allows:

| when | what | budget |
|---|---|---|
| at connection | the profile from the catalog, column statistics and declared constraints, plus the exact checks that are cheap | 1 second in all; what is left: "not checked" |
| inside each statement | the orphans of the joins the answer reads a dimension through | one more aggregate of a scan it makes anyway |
| a command in the pipeline (`profile`) | every check above without a budget, and rows repeated whole | any; 0 for the server |

## At connection (`data_profile.py`, `profile_catalog.py`)

`Engine(model, con=...)` reads the profile when it is made (unless `check_keys=False` or `profile=` gives one), and
keeps it as it keeps its model: an immutable value (`Profile`), never refreshed behind the caller's back. Data loaded
again: a new engine, or `engine.read_profile(con)` given to one (`Engine(..., profile=...)`); a server reads it once
at its start.

0. **Whether the model fits** (24 Dec 2026, `binds.py`): every table, column, expression and date is bound over no rows, what goes together in one statement
   (the shop's 22 tables and 72 measures: 61 statements, 0.06 s of DuckDB), within the same number of seconds and not at all with `profile_seconds=0`. What does
   not fit is one Python warning (`ModelWarning`) with every problem by name and its cure, not an error: a table may not be built yet, and one broken measure is no
   reason to refuse the others, as a broken model does not stop dbt's. The request that reads it is refused in the same words (`MODEL_MISFIT`), found then, on any
   engine: a first request with a misspelt column died of a statement nobody wrote (`f_sales`, `r."vc0"`), and only `check` named the measure.
   A psycopg connection is left as it was, open transaction or none: what may fail runs in a savepoint, and a request that opened the transaction by failing rolls
   it back (an answer that comes leaves it open, so that several read one snapshot). On a transaction aborted before the engine was made nothing is checked, and
   the warning says that alone. ClickHouse compares a text with a date without a word until there is a value to compare, so there the date asked of is the default of its type.
   The cure is written in the model's SQL, which is DuckDB's, by what the database has a translation of (`strptime` where Oracle's cast goes by the session's format).
   A date kept as text is such a problem: the note `COLUMN_TYPE` about it was added to an answer that never came.
1. **The catalog**, never a pass over rows: the size of each table, the type of each column, the keys a constraint
   makes unique, and where the database keeps it, an estimate of a column's distinct values.

   | database | sizes | column types | keys | distinct values |
   |---|---|---|---|---|
   | DuckDB | `duckdb_tables().estimated_size` | `duckdb_columns()` | `duckdb_constraints()` | `stats(col).approx_unique` |
   | PostgreSQL, pg_duckdb | `pg_class.reltuples` | `information_schema.columns` | `information_schema.table_constraints` | `pg_stats.n_distinct` |
   | ClickHouse | `system.parts` (active) | `system.columns` | none enforced | not read |
   | SQL Server | `sys.partitions` | `INFORMATION_SCHEMA.COLUMNS` | `INFORMATION_SCHEMA.TABLE_CONSTRAINTS` | not read |
   | Oracle | `user_tables.num_rows` | `user_tab_columns` | `user_constraints`, enabled and validated | not read |
   | Trino | not read | `information_schema.columns` | none enforced | not read |

   A part a database does not give is "not read on this database" in `Profile.catalog`. Only a table read by a plain
   name is looked up (not `read_parquet(...)`, not a subquery), in the schema a plain name is read from.

2. **The exact checks**, each one statement, in order of value per cost (the rows of the table it reads, by the
   catalog; 10 M where it does not say): whether a table's key repeats (worth 4), one pass over each fact for its rows,
   rows without a date, rows without an entity and its last day with rows (3), the rows whose entity the entity's
   table does not hold (2, a join), the values of each dimension that has at most 200 (1; dbt's `accepted_values`,
   text values only), and (20 Dec 2026) the least value of each `sum` whose `expr` is a plain expression of its
   fact's columns and that the model does not mark `never_negative` (1; one statement per fact: none below 0 marks it
   so, and its interval by the delta method keeps its low bound at 0, noise.md step 16), and (21 Dec 2026) whether a
   fact of events with an entity whose sums or counts the model reads as flows looks like a daily snapshot (1; one
   statement per fact: its rows equal its (entity, day) pairs, the entities with rows on two days or more hold most of
   them, and they have rows on at least 90 % of the days from their first row to their last). A PRIMARY KEY or UNIQUE constraint the database enforces (DuckDB, PostgreSQL, Oracle, SQL Server)
   stands for the check of that key: nothing is read. A dimension whose distinct values the statistics put above the
   limit is not read either.

3. **The budget**, `profile_seconds` (1 by default): before a check, the time spent so far, and the time the checks of
   its kind took per row so far, say whether it ends inside the budget; if not, it is `Unchecked` with why
   (`profile_seconds=0: the catalog only`, `the budget of 1 s was spent`, `the N rows it reads would take past the budget`). The keys a statement
   joins by are counted past it (safe-join.md, decision 3): the budget decides what notes say, never a number.
   A table the connection cannot read is `Unchecked` too ("it could not be read: ...").

### Notes from the profile (`profile_notes.py`)

Only on an answer that reads the fact or joins the table:

- `KEY_READ_ONCE`, `KEY_REPEATED`, `KEYS_NOT_CHECKED` (repeated.py; safe-join.md): a table the answer reads whose key repeats; one the profile did not check, with why.
  The tables read are recorded where the builder writes each relation (recorded.py, `rel`), while one call compiles:
  a table read by an inner query (a lookup) or as a fact counts too, which a search of the statement's text missed
  (review R1, 20 Dec 2026). Every way of asking that returns numbers adds them (`Engine._key_notes`).
- A profile records what it read: (table, relation), the dialect and the database's name. Given to an engine
  (`profile=`), it is fitted to it (`fitted`): a table read from another relation, every table when the database
  differs, and a table whose size by the catalog (read when the engine is made, metadata only) is not the size the
  profile read, are dropped and named as not checked. Two in-memory DuckDB databases share the name `memory`; their
  sizes tell them apart unless the tables have the same sizes.
- `DATA_ENDS`: `period` runs past the fact's last day with rows and the fact has no watermark. `as_of` is the last
  complete day by the request's word (SEMANTICS section 2: nothing after it is known); the profile tells what the
  data holds, so the answer can tell "no orders" from "no orders loaded". With a watermark the days after it are
  empty already (the note `WATERMARK`), and nothing is added. Of a fact the answer only looks values up in (a first or last value, a state made
  of another fact's changes; in `by`, a filter, or the value a measure adds up, 23 Dec 2026) it says that its values are those known by that day.
  Not of intervals on a table of the database: a row holds after the day it starts, so the latest start is no end of the data. Where the answer counts such
  rows in its period, the note says that those still in force are counted after the latest start, and up to which day one is (it said that
  none were loaded, beside an open row that was counted). A `latest_end` is not read for that day.
  Of measures in days of life (24 Dec 2026, lives_end.py) `as_of` says which cohorts have lived the window, and without one it is yesterday: over data that ends before, `arpu@D90` showed the
  last month's cohort as whole though nobody was seen for 90 days, and said nothing. The note names the last cohort day the data holds whole (its last day less the window's), only when the
  request asks for a later cohort. The numbers stay: `as_of: data` is the request that leaves such cohorts out, a `watermark` the model that does.
- `ROWS_WITHOUT_DATE`: the fact has rows without a date, and a `period` holds none of them, nor does a cohort or a day of life (`revenue@D30`, or a breakdown by `cohort_month`,
  left them out in silence). The dates the pass over a fact's rows does not
  count have a check of their own (`dates`, 1; one statement per table): another date of a fact (`dates`), and every date of a fact on a table
  of groups, counted over the groups (an incident not resolved). Before, these were left out in silence.
- `DATED_BEFORE_ANCHOR`: the fact has rows dated before their entity's anchor, or of an entity whose anchor is empty, and the answer counts it from the anchor's day on (a life window from day 0 or later,
  `cohort`, a cohort key, a step of life). SEMANTICS always had such a row in no cohort; no answer said so. Counted for every anchor of the model's own entity by a check of its own
  (`early`, 0.1: the last to run in the budget, as it reads what others have read, and more), as of the rows of a table of groups and by another of a fact's dates; of a fact of intervals
  the rows that end before it, for a measure of its ends. The other `entities` of a model have no such count, and one the budget left out has no note. In one join with `entities` it took the time of 28 other checks of `bench/games`. Without a profile nothing is said: as a rule
  it would stand on every answer by cohort.
- `ROWS_WITHOUT_ENTITY`: the fact has rows without an entity, or with one the entity's table does not hold, and the
  answer counts per entity (a cohort, a life window, a trim, a nested measure per entity, a key of the entity's life).
  Also where the answer reads a dimension from a measure per entity on the fact's rows (23 Dec 2026): such a row has no value of it, so a filter `n_days > 0` left out 295 rows of
  944,729 in silence, those of schools the table of schools lacks. The number is that of all the fact's history: the rows a filter left out are in no CTE to count.
- `SNAPSHOT_SUMMED`: the answer adds up a sum or a count (a flow by its `kind`) of a fact that looks like a daily
  snapshot over rows of several days (no `day` key, step or axis key of a day, no `period` of one day; or a window over
  dates): if its rows are levels, the sum means nothing (a retailer's inventory, a bank's balances). A note and not a
  refusal: a table of daily activity (a row per customer and day active) has the same shape and adds up. A measure that
  says `kind: stock` is refused there instead (SEMANTICS 10).
- **The weights of a weighted bridge** (`bridge: {column, weight}`): one statement per weighted bridge table:
  the keys whose weights do not add up to 1 within 1e-6 (or with an empty weight), in `Profile.weights`; `check` gives a
  problem too. Not a note on every answer: the note `ALLOCATED` says that an answer used weights for a sum or count, and
  `WHOLE_ROWS` that it read a non-additive measure whole over a filtered weighted dimension.
- `SUM_REPEATED`: a sum over a value that is one per key of several rows, the freight of an order on each of its lines ([repeated-sums.md](repeated-sums.md)).
- `ROWS_UNORDERED`: rows at one moment with another of their key that nothing orders, of a fact whose `row_number`, `previous`, `next`, `counters` or `until_next` the
  statement reads (`unordered.py`, the count of `check`): one GROUP BY of the key, the moment and the `ties` per order (0.5). Not counted within the budget, and no `ties`: `PROFILE_NOT_CHECKED` says so.
- `PROFILE_NOT_CHECKED`: a fact the answer reads was not read by the profile, where the three notes above would speak.
- `FILTER_MATCHED_NOTHING`: a filter value not among the dimension's values in the profile, with the spelling the list
  has when case or spaces differ. The statement then looks for nothing of a dimension whose probe would read every row
  of its table (the list says the same); a dimension of a fact's rows is still looked for in the rows of the period
  for the values the list has (the probe of probe.py).

The catalog (`engine.catalog()`, the MCP server's `catalog`) gives a dimension's values in the data as `known`, and
`describe` writes them ("Its values in the data: DE, FR, US"), beside the model's `examples`.

### Sanity, types and the database

- **Intervals** of a fact with a `to` or `last_day` end: rows that end before they start (1; one scan) and, with an entity,
  rows that start while an earlier row of their entity still holds (0.5; a window over the fact, the SQL of `check`'s hint
  on a state's distinct count). An `until_next` fact cannot overlap by construction; rows of it at the same moment are in
  `check`. Notes `INTERVALS_ENDED_EARLY`, `INTERVALS_OVERLAP`; several rows of one entity held at once may be meant
  (two subscriptions, open tickets), so the overlap note is said only where the answer sums or averages the fact's values,
  and says what that does, not that the data is wrong.
- **Orphans over all history**, a check per join a dimension is read through (1; fact rows and the table's): the number
  the answer's statement cannot give where it does not count (totals, a funnel, a sample, an inner statement, a difference,
  ClickHouse, Trino, SQL Server). The answer says it as `ORPHANS_IN_DATA`, over all history, not over its rows; an
  `ORPHANS_NOT_COUNTED` whose joins the profile counted is dropped. A count inside those statements was not built: it
  needs the orphan flags carried through each assembly step, and a second scan where a CTE is planned again.
- **Types** against the model's use (`data_notes.py`), from the catalog: nothing is read. `COLUMN_TYPE`.
- **What is compared** (`compared.py`), taken from the measures as the statement resolves them (the statements inside too),
  not from the request's text: `CASE_IGNORED` and a text column compared with a number see `by`, `filters`,
  modifiers, a measure's `where`, a funnel's steps and a trim's ranking.
- **The database** (`profile_db.py`), metadata statements: the session's time zone and current date, the collation of the
  database (DuckDB, SQL Server, Oracle) and of columns (SQL Server, PostgreSQL). `CASE_IGNORED`, `SERVER_DATE`.

### The command `profile` and its file

`python -m maratus profile MODEL DB [--out profile.json]` reads with `full=True`: no budget, and rows that
repeat another row in every column (dbt-utils' `unique_combination_of_columns` over all of them; 0.5; `ROWS_REPEATED`).
The file (`profile_file.py`) is what `load_profile` and `--profile` read. Each check's result is kept with its statement
and a version of each table it read; a later run of `profile` with the same `--out` takes the result where both are the
same, on the same database. Versions (`profile_db.table_version`): DuckDB and DuckLake, the rows and the sum of a hash
of each row (a scan, far cheaper than the checks it spares); PostgreSQL, the change counters of `pg_stat_user_tables`
and the file node; ClickHouse, the rows, the largest block of each
partition and the last mutation (not the parts: a merge changes them and writes nothing); SQL Server, the rows and `last_user_update` (none after a
restart: read again); Oracle and Trino none, so their tables are read every time. A change of the model changes the
statements, so its checks run again.

## Inside the statement: orphans (`orphans.py`)

Where a fact's CTE joins a table by a key, each row has a flag per join the answer reads a dimension through (a dimension in `by`, in the request's filters, or in a condition or filter of a measure the request
computes, `orphans.read_through`; flags on every join cost +22 % on the REES46 bench), 1 when its key is not empty and
found no row (dbt's `relationships` test, the contract "rows of F find T" of contracts.md, now in every answer). Each
part that reads the fact's rows as they are sums the flags in the GROUP BY it makes anyway, over its own rows (the
period, the filters, the measure's conditions). The statement `run` sends (`Compiled.probe.sql`; `Compiled.sql` is the
answer alone, as before) is the answer's CTEs, then one row of the probe that reads each part's sums from the part's CTE,
and the answer's rows. A database that computes a CTE read twice once (DuckDB, pg_duckdb, PostgreSQL; Oracle by its
heuristics) does not scan the fact again: the part's CTE, a few grouped rows, is kept. ClickHouse, Trino and SQL Server
plan each reference again: there the count would be a second scan, so there are no flags and no count
(`dialect.counts_orphans`); the compiled answer then has the note `ORPHANS_NOT_COUNTED` naming the joins whose orphans
would be counted elsewhere, or none when the answer joins no table whose orphans are not accepted (`orphans: accept`).

The note `ORPHAN_ROWS` names the fact, the column, the table and the count (the largest among the parts that read the
fact), and where the rows went: "orders: 1 row the answer reads has a campaign_id that finds no row of campaigns:
every value read through campaigns is empty for it, so it is in the empty group of channel". A join made for no
dimension the request reads (an entity's anchor, a date, a key only) gets no flag, and a table whose orphans the model
accepts (`orphans: accept`) has no flag.

Not counted: the rows a part's own condition leaves out (an order of a customer the table does not
hold has no anchor, so no cohort part reads it: the profile's `ROWS_WITHOUT_ENTITY` says it), the total rows (a
request with `totals` or `subtotals` has its CTEs in several statements), a funnel's rows, a sample's entity totals,
rows met through a bridge, a shift's copy of the rows, an inner statement's rows.

## Prior art

dbt's data tests (`unique`, `not_null`, `relationships`, `accepted_values`, `source freshness`) and dbt-utils'
`unique_combination_of_columns` run as a step of their own, on a schedule; LookML trusts a declared primary key;
Great Expectations and Soda check ranges and intervals; a database's catalog (DuckDB's `duckdb_constraints`,
PostgreSQL's `pg_stats`) answers much of it without reading the rows.

## Facts on tables the engine makes

- A table with `sessions` is a table of the database under two more columns: the catalog is asked for that table, so its size, types and version are known and
  its checks have a cost. Before, its size was taken for unknown (10 million rows) and its facts were left out of the budget: `PROFILE_NOT_CHECKED`.
- A fact on a table of groups or of changes has no rows of its own in the database. The notes read the fact it is made of: its data ends where the log ends, not
  on the day of the last change or of the last incident opened, and a month without a row is a gap only when the log has none. When the log has rows and nothing
  began, the 0 is true.

*Where this page names a bank and a retailer without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*

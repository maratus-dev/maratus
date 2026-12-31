# Databases

The seven databases, their differences, one DuckDB for several, a result cache. [Back to the README](../README.md).

## Databases

DuckDB, PostgreSQL (plain or with pg_duckdb), ClickHouse, SQL Server (2022 and later; the same T-SQL reaches Azure
SQL and Fabric's warehouse), Trino (the engine of Amazon Athena and Starburst) and Oracle (23ai and later). The statement
is written for DuckDB and translated by sqlglot, with rules of our own where its translation is not exact.

```python
engine = Engine.from_file("model.yaml", con=psycopg.connect(...), dialect="postgres")
engine = Engine.from_file("model.yaml", con=clickhouse_connect.get_client(...), dialect="clickhouse")
engine = Engine.from_file("model.yaml", con=pymssql.connect(..., autocommit=True), dialect="mssql")
engine = Engine.from_file("model.yaml", con=trino.dbapi.connect(..., catalog="lake", schema="shop"), dialect="trino")
engine = Engine.from_file("model.yaml", con=oracledb.connect(...), dialect="oracle")
```

The same on every database:

- Formulas and conditions of a model are written in DuckDB's SQL and translated with the statement. A function of one
  database that the translation does not know is passed as written, and works there alone.
- The usual functions of texts, numbers, dates and casts give DuckDB's value on every database, though another has some
  of them not or reads them otherwise (where one cannot be written it is refused by name; the exceptions of a database
  are said below): `substr` from 0 or from the end, `right`, `split_part`, `regexp_replace` (the first match, all with
  `'g'`), `regexp_extract`, `contains`, `log` (by 10), `make_date`, `to_seconds` to `to_years` of a column (a day plus
  hours is a time), `timezone` around `timezone`, and `try_cast` of a text (`'12.5'` as an integer is 13, a text that is
  no number is empty).
  `tests/test_model_functions.py` lists them, and compares each with DuckDB on the database.
- Written the database's own way, so write what you mean: a time or a double cast to a text (use `strftime`, `round`), `//` of two doubles (use
  `floor(x / y)`), and a double exactly between two whole numbers cast to an integer (2.5 is 2 in DuckDB, 3 elsewhere: use `round(x)`).
  `strptime` and `try_strptime` read a written format of `%Y %m %d %H %M %S`, `%B` and `%b` (month names in English; on SQL Server a name
  alone); another format of `try_strptime` is refused by name, and on SQL Server one of `strptime` too.
- A part of a date or a time in a model's SQL is DuckDB's number everywhere, however it is written: `hour(x)`,
  `date_part('hour', x)`, `extract(hour FROM x)`, and `date_trunc`, `date_diff` and `date_sub` by any unit. The week and
  its year are ISO's, `dayofweek` counts from 0 on Sunday, `second` is whole, `millisecond` and `microsecond` hold the
  seconds too, `date_diff('week', a, b)` counts whole weeks of days. What has no translation is refused when the
  request is compiled, with what to write instead: a list of parts, the offset of a zone, and `epoch_ms(x)` of a column alone (write whether it is a number or a time: `epoch_ms(CAST(x AS BIGINT))`).
- A column that holds instants is listed in its table's `zoned` ([time zones](time.md#time-zones)): it is read by the
  clock of the model's zone, whatever zone the session or the server is in. A column not listed is read as it is written.
  An instant (`TIMESTAMP WITH TIME ZONE`) left out of `zoned` is cut into days by the database's session zone, and the
  note `COLUMN_TYPE` says so.
- A time compared with a day is compared with the midnight that starts it: `shipped_at <= DATE '2026-03-31'` leaves
  out the rest of the 31st.
- `round:` of a measure takes a half away from zero and gives the same number everywhere, and so does `round(x, n)` in a formula. `round()` in the SQL of a column
  goes by the database's arithmetic for a double that only looks like a half: `round(2.675, 2)` of a double is 2.67 in
  DuckDB and 2.68 where PostgreSQL goes through an exact number.
- A date plus days in a model's SQL (`signup_date + 6`) is translated only where the engine knows it is a date;
  elsewhere write `signup_date + to_days(6)`, and `signup_date + to_hours(36)` for a day plus hours (Trino and SQL Server stop at `+ 6` and
  `+ INTERVAL 36 HOUR`, the others take them).

For each database below: what the engine takes care of, what is yours to know or set, and how it is tested.

### DuckDB

The engine takes care of:

- A value past the last row: empty, as the database gives it.
- Rounding: a half away from zero.
- A day beside a time: the day's midnight.
- Names: the database's own rules.
- DuckDB 1.5 answers some comparisons of `date_trunc` wrongly: `date_trunc('week', day) <> DATE '2026-04-28'` is true for a row without a day (repaired in
  2.0.0). For it the engine writes `coalesce(date_trunc(unit, x), x)`, the same value, which its optimizer leaves alone; in the conditions and expressions
  of your model too.
- `approximate` counts distinct values exactly on DuckDB 1.5, with a note: its `approx_count_distinct` was a tenth off at the median and up to a
  half in our measurements (DuckDB 2.0: 2 %).

Yours to know or set:

- DuckDB 1.5 or later. The engine refuses a connection of 1.4 (its support ended in November 2026): beside a recursive CTE its `UNION` keeps repeated rows, so
  a forecast had rows twice.
- The version is read from the engine's connection; without a connection it is that of the `duckdb` package installed beside the engine, and without the
  package, or in `compile_query` called with a dialect's name, DuckDB 2. A statement compiled for DuckDB 2 and run elsewhere on 1.5 is not protected:
  give the dialect its version, `dialect("duckdb").of_version("1.5.6")`.
- DuckDB 1.5 needs the package `pytz` to hand Python a value of `TIMESTAMP WITH TIME ZONE`, as when `engine.rows` is asked for such a column: `pip install pytz`.
  DuckDB 2 does without it.
- A file written by DuckDB 2 is not read by 1.5.
- DuckDB 2.0 still compares `date_trunc` of a part shorter than a day over a `DATE` column wrongly (`date_trunc('hour', day) <= ...`): in a condition of your
  own cast the day to `TIMESTAMP` first.

Tested: the rows of every compiled statement in the tests are compared with SQL written by hand and with a second
implementation of the model's meaning. The other databases are compared with DuckDB's answers.
That is DuckDB 2.0.1. On 1.5.6 the answers to the 241 questions and to more than 1 000 requests of the tests are compared with 2.0.1's over the
same rows (equal), and the tests of the engine, of the functions and of drawn requests run there.

### PostgreSQL

The engine takes care of:

- A value past the last row: empty, as the database gives it.
- Rounding: `round()` of a double goes through an exact number, so that a half goes away from zero, not to even.
- A day beside a time: the day's midnight.
- Names: PostgreSQL cuts a name to 63 bytes, so a longer one the statement defines (a measure with many modifiers) is
  written as its first bytes and a hash; the answer (`run`, `compile(...).columns`) keeps the full names.

Yours to know or set:

- Two logs put together in a `union` with a text column in one and an enum in the other are refused ("UNION types ...
  cannot be matched"): cast the column in the model.
- Text is ordered by the column's collation ([text order](#text-order)).
- PostgreSQL stores rows, not columns: a request over hundreds of millions of rows is slow, see pg_duckdb below.

Tested on PostgreSQL 19: the rows of hundreds of requests are compared with DuckDB's, also on tables of `NUMERIC`,
`SMALLINT`, enum, `CHAR(3)`, `VARCHAR(80)`, `TIMESTAMP(0)` and `TIMESTAMPTZ` columns, and the answers to the 241 questions of analysts over twelve
public datasets. 
PostgreSQL 14, 15, 16, 17 and 18 too (29 December 2026): on each the 241 questions and the rows of 890 requests give DuckDB's answers. Before 16 the server cannot say whether a text is a
number or a day, so `try_cast` in a model goes by the form of the text there, the days of the calendar included; a hexadecimal number (`0x1F`) is none then. The engine reads the version
from the connection (psycopg); for a statement compiled without one, `dialect("postgres").of_version("15")`.

- For a second or so after a load an answer may say that the keys were not checked (`KEYS_NOT_CHECKED`): PostgreSQL tells of the rows written with that delay, and the engine takes the table
  for one loaded again. The numbers are the same.

### pg_duckdb

With the [pg_duckdb](https://github.com/duckdb/pg_duckdb) extension installed, `dialect="pg_duckdb"` runs the same
statement through DuckDB inside PostgreSQL, on the same tables (the setting is switched on for the statement only). On
REES46 (411 million events) the funnel by category for a month takes 116 s in plain PostgreSQL and 10 s with pg_duckdb.

The engine takes care of:

- A value past the last row: empty, as the database gives it.
- Rounding: a half away from zero, through an exact number.
- A day beside a time: the day's midnight.
- Names: as PostgreSQL, cut to 63 bytes (the answer keeps the full ones).

Yours to know or set:

- Take pg_duckdb 1.2 or later: it carries DuckDB 2. The 1.1 releases carry DuckDB 1.4, whose comparisons of `date_trunc` with a day are wrong (above, DuckDB);
  the engine does not write around them here.
- pg_duckdb 1.2.2 reads no `numeric` column without a precision and no column of an enum: it refuses the statement, or
  runs it on PostgreSQL with a warning. Give the columns a precision (`SET duckdb.convert_unsupported_numeric_to_double
  = true` reads them as doubles) and keep such texts as `text`.
- In SQL of your own give every cast to `numeric` its precision, and a negative constant with a fraction its type
  (`CAST(-0.1238 AS DECIMAL(4, 4))`): PostgreSQL hands a bare one on as a `numeric`, which DuckDB reads with three
  decimals. The engine writes its own this way.

- `try_cast` and `try_strptime` go by the form of the text: a day the calendar has not (`2024-02-30`) stops the statement. `regexp_extract` is refused by
  name.

Tested on pg_duckdb 1.2.2, as PostgreSQL: rows compared with DuckDB's, the 241 questions too.

### ClickHouse

The engine takes care of:

- A value past the last row: empty, not the 0 or `''` of the column's type; so is a sum over no rows and the other side
  of a join that finds nothing.
- Rounding: a half away from zero, in `round()` and in a cast to a `Decimal`.
- A day beside a time: midnight on the clock the column shows. Days from 1900 to 2299 are kept.
- Names: a name in a `SELECT` is the column first, as in DuckDB, not the alias of the same `SELECT`.

Yours to know or set:

- A statement ends with `SETTINGS join_use_nulls = 1`, and `group_by_use_nulls = 1` with subtotals. Keep them when you
  copy the SQL. `CREATE VIEW v AS` followed by the statement keeps them inside the view, whatever the reader's session
  says; so does the statement as a subquery or a CTE.
- A large statement raises the limits on its size and on the steps of its plan by itself; `max_query_size` is the
  client's to set (`settings={"max_query_size": 4_000_000}`).
- To see a statement's plan write `EXPLAIN pretty = 0`: a plain `EXPLAIN` of ClickHouse 26.11 writes every column by its
  whole definition, which for a long chain of calculations (a projection with a tail) fills the server's memory. The
  statement itself runs in a second.
- An `Enum` is ordered by its numbers, not by its texts: in a sort, and in the smallest and largest value.
- `CAST` of a text that is no number or date stops the statement, as in DuckDB; `TRY_CAST` leaves it empty.
- Two time columns in different zones compared with each other in your SQL are compared as moments, not by their clocks.

**Why your own SQL can give another number than the engine.** A query carried over from DuckDB runs without an error and
reads otherwise:

| in ClickHouse's own SQL | the engine |
|---|---|
| a `LEFT JOIN` that finds nothing gives 0 and `''` (`join_use_nulls = 0`) | empty |
| over a column that is not `Nullable`, `lead`, `lag` past the last row and `sum`, `min`, `max` over no rows give 0 or the type's default | empty |
| `round(2.5)` of a float is 2 (to even); a cast to a `Decimal` cuts the digits off | 3; rounded |
| a `Decimal` divided keeps its scale: `1.00 / 3` is 0.33 | a double |
| a sum of `Int64` past 2^63 wraps around | summed exactly |
| a day cast to a `DateTime` is midnight in the server's zone; a `Date` holds 1970 to 2149 | midnight on the column's clock; `Date32` |
| `week()` starts on Sunday | the ISO week, as DuckDB |
| `lower`, `substring`, `left`, `lpad` work on bytes: `lower('Ä')` is `'Ä'` | letters |
| a cast of a `Decimal` or a `Float` to an integer cuts the fraction off: `CAST(2.50 AS Int32)` is 2 | 3 |
| `log(x)` is the natural logarithm, right to nine digits | by 10, as DuckDB; `ln` to the last digit |
| `toDate32OrNull('2024-02-30')` is 1 March | empty |
| `SELECT a + 1 AS a, a * 2 AS b` reads the new `a` in `b` | reads the column |

Tested on ClickHouse 26.11: the rows of hundreds of requests are compared with DuckDB's, over columns with and without
`Nullable` and over `UInt32`, `UInt64`, `LowCardinality`, `Enum8`, `FixedString`, `Date`, `DateTime` with and without a
zone, on a server in UTC+1 and in sessions in Los Angeles and Tokyo; so are the 241 questions of analysts over twelve public datasets.

Older ClickHouse (29 December 2026), each statement given 2 GB:

| version | the 241 questions | the rows of 890 requests |
|---|---|---|
| 26.8 (LTS) | 240 as DuckDB; one needs more memory | 888; the rest of the statements of that run needed more memory |
| 26.3 (LTS) | 236 as DuckDB; five need more memory (2 to 7 GB) | not finished: the heaviest statements took all the memory of a server of 6 GB |
| 25.8 (LTS) | most, but not supported | it has no `LEFT JOIN` on a condition over both tables, nor `IS NOT DISTINCT FROM` outside a join |

No answer that came back differed. Take 26.8 or later; on 26.3 give a large request memory.

### SQL Server

The engine takes care of:

- A value past the last row: empty, as the database gives it.
- Rounding: a half away from zero, as DuckDB computes it.
- A day beside a time: the day's midnight.
- Names: up to 128 characters.

Yours to know or set:

- Text is compared by the column's collation. The usual one ignores case: `'DE'` and `'de'` are one key, and the answer says so (`CASE_IGNORED`). For
  DuckDB's keys give the column a binary one (`Latin1_General_100_BIN2_UTF8`, for an `NVARCHAR` `Latin1_General_100_BIN2`). Trailing spaces never count
  in any: `'DE '` and `'DE'` are one key, noted `PADDED`.
- A sum of an `INT` column overflows past 2^31: cast it to `BIGINT`.
- SQL Server knows only the zones of Windows: a zone it cannot convert as the IANA zone does is refused.
- A flag is a `BIT`.
- Regular expressions came with SQL Server 2025. Before it `regexp_matches(x, 'insulin|metformin')`, texts one of which is found, is written as `LIKE`;
  any other pattern stops the statement there, by the name of the function.

Tested on SQL Server 2022: the rows of 952 requests are compared with DuckDB's, also on tables of `SMALLINT`, `CHAR(3)`, `NVARCHAR(80)`, `DATETIME2(0)`,
`DATETIME` and `MONEY` columns, and so are 240 of the 241 questions of analysts over twelve public datasets, in the usual collation (one of them asks a regular
expression). A few of the largest drawn requests take over 30 seconds. Details: [SQL Server](design/sql-server.md).

### Trino

The engine takes care of:

- A value past the last row: empty, as the database gives it.
- Rounding: a half away from zero.
- A day beside a time: the day's midnight.
- Names: long names are kept.

Yours to know or set:

- Trino refuses a statement of more than 150 stages (parts of its plan), and a large request passes that: several
  windows with a trim and subtotals can take 600. The session property `query_max_stage_count` raises the limit for your
  connection (Trino marks it temporary and does not list it in `SHOW SESSION`); the server's setting is
  `query.max-stage-count`. Every stage takes threads of the server, so raise it with care.

  ```python
  con = trino.dbapi.connect(..., session_properties={"query_max_stage_count": "700"})
  ```

Tested on Trino 484: the rows of hundreds of requests are compared with DuckDB's, also on tables of `CHAR(3)`,
`VARCHAR(80)`, `TIMESTAMP(3)`, `DECIMAL(20, 6)` and `SMALLINT` columns; so are the 241 questions of analysts over twelve public datasets (`bench/`),
asked of the same rows by `tests/fields_sweep.py`. The largest requests are refused at the default
limit of stages.

### Oracle

The engine takes care of:

- A value past the last row: empty, as the database gives it.
- Rounding: a half away from zero, also of a `BINARY_DOUBLE`, which Oracle itself rounds to even.
- A day beside a time: a `DATE` of Oracle holds a time, so a cast to a date cuts it to midnight.
- Names: written so that Oracle reads them as you wrote them, reserved words quoted; up to 128 bytes.

Yours to know or set:

- An empty string is NULL: a key `''` is one row with the empty keys. In a model's SQL `x = ''` asks for the empty ones and `x <> ''` for the others,
  `coalesce(x, '') <> 'done'` keeps the rows without a value, and `a || b` is empty when one of them is, as in DuckDB (Oracle's own passes over it).
- A `DATE` column is shown as a day: name one that holds times as the fact's `time`, or cast it to a `TIMESTAMP`.
- Tables need statistics (`DBMS_STATS`), or plans are poor.

Tested on Oracle AI Database 26ai: the rows of 952 requests are compared with DuckDB's, also on tables of `NUMBER`, `CHAR(3)`, `VARCHAR2(80)`, `DATE` with a
time and `TIMESTAMP(3)` columns, and so are the 241 questions of analysts over twelve public datasets. Details: [Oracle](design/oracle.md).

How the statement differs from database to database, with the measurements: [other databases](design/other-databases.md).

## Text order

Text order is the database's: a sort with a limit, `between`, `gt` and `lt` on text follow the collation of the column,
as they do in the database's own queries (Cube, MetricFlow and LookML leave it to the database too); the engine does not
force one, since it does not know a column's type and a COLLATE would stop an index. DuckDB, ClickHouse and Trino
compare bytes. PostgreSQL follows the database's or the column's collation: in C or C.UTF-8 the bytes, in en_US.UTF-8
or an ICU collation the order of a dictionary. For the cities berlin, Zagreb, Ämmer, amsterdam, Berlin:

```sql
SELECT city FROM (VALUES ('berlin'), ('Zagreb'), ('Ämmer'), ('amsterdam'), ('Berlin')) t(city) ORDER BY city COLLATE "C";
-- Berlin, Zagreb, amsterdam, berlin, Ämmer     (DuckDB, ClickHouse, Trino, PostgreSQL in C)
SELECT city FROM (VALUES ('berlin'), ('Zagreb'), ('Ämmer'), ('amsterdam'), ('Berlin')) t(city) ORDER BY city COLLATE "en-x-icu";
-- Ämmer, amsterdam, berlin, Berlin, Zagreb     (PostgreSQL in en_US or ICU)
```

so `{"sort": ["city", "asc"], "limit": 1}` answers Berlin on the first and Ämmer on the second, and a `between` of
`a` and `c` keeps another set of cities. Oracle follows `NLS_SORT` and `NLS_COMP` (bytes by default), SQL Server the
column's collation (its default ignores case, and trailing spaces never count: `'DE '` and `'DE'` are one key, noted
`PADDED`). For DuckDB's answers keep text keys in a binary collation (PostgreSQL `COLLATE "C"`, SQL Server
`Latin1_General_100_BIN2_UTF8`); `tests/test_dialect_edges.py` checks it.

## One DuckDB for several

A DuckDB file is open in one process that writes, or in several that only read. For several people or assistants on one database, one
process holds it and the others ask it: DuckDB 2.0's server, whose address goes where the path of a file goes.

```bash
duckdb -readonly shop.duckdb -serve                                      # listens on localhost alone, port 9494
python -m maratus mcp model.yaml quack:localhost              # an assistant's server; as many as there are assistants
python -m maratus check model.yaml quack:localhost
```

```python
engine = Engine.from_file("model.yaml", con="quack:localhost")           # with a token of your own: con=served("quack:localhost", token), from maratus.quack
```

- Each statement runs in the server whole, and its rows come back. A connection of your own that attached the server, or was routed with `CONNECT`, does not do
  for the engine: `CONNECT` holds for one cursor, and what is only attached DuckDB partly runs in the client, where it refuses a statement that reads several tables.
- The token is DuckDB's: `-serve` keeps one in the secrets of the user who runs it, and an engine of the same user finds it. For another user or machine,
  once: `CREATE PERSISTENT SECRET (TYPE quack, TOKEN '...', SCOPE 'quack:HOST')`. It is on no command line of this library.
- The engine only reads, but over this protocol a client cannot open a database read-only: whoever holds the token may write what the server may. So the server is
  the one to open it read-only (`-readonly`).
- On another machine, put a proxy with TLS before the server, as [DuckDB's documentation](https://duckdb.org/docs/current/quack/security) says.
- An engine is safe for threads: each has a session of its own on the server. `df`, `pl`, `arrow` and `numpy` are built from the rows, as DuckDB hands over nothing else here.

Tested on DuckDB 2.0.1, server and client on one machine: the answers over the server are compared with those in the process. Not tested: another machine, a proxy,
and `CONNECT` to a PostgreSQL or a MySQL.

## A load after the engine was made

The engine checks a table's key once ([checking the numbers](checks.md#keys)); what it asks at each answer is only the
database's catalog, whether the table was written to since:

| database | told by the catalog | not told |
|---|---|---|
| DuckDB, DuckLake | the table's number and rows, a file's size and time | a key changed by `UPDATE` in place (DuckLake tells it); a reload of as many rows after a checkpoint |
| PostgreSQL, pg_duckdb | rows inserted and updated, the file node | a change of the last seconds, sent when the session that wrote goes idle |
| ClickHouse | the table's uuid, the largest block of each partition, the last mutation (a merge changes none) | a table that is no MergeTree: a check counts for a day |
| SQL Server | rows, the last update | the last update before a restart of the server |
| Oracle, Trino, views, files elsewhere | nothing: a check counts for a day | |

## A result cache

An answer can be kept in the process and given again without the database, when the same statement is asked on the same
data. The cache is an object you create and pass; the engine has none of its own and keeps no state between calls:

```python
from maratus import Cache, Engine
cache = Cache(version=lambda: con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0])
engine = Engine.from_file("model.yaml", con=con, cache=cache)
```

The key is the SQL text and what `version()` returns: the data's version as you know it (a DuckLake snapshot, a file's
modification time, a counter your load increments). There is no invalidation of its own: a new version makes the old
answers unreachable, and the least recently used leave first (`max_entries`, 256); an answer of more than `max_rows`
rows (100 000) is not kept. The key does not name the connection: one cache serves one database. Safe for threads; `cache.info()` counts hits and misses. A hit costs what compiling the request costs (0.3-1.2 ms
on the test shop, `bench/cache.py`), against 21-50 ms on the database for a million orders.

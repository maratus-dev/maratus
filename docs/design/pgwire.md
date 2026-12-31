# Design: a PostgreSQL endpoint for BI tools

The code is
`src/maratus/pgwire/`; the command `python -m maratus serve MODEL DATABASE`; the user's side in
docs/outputs.md ("For BI tools: a PostgreSQL endpoint").

## How others do it

| tool | what a BI tool sees | how a measure is asked for | what else |
|---|---|---|---|
| Cube, SQL API | a table per cube or view; dimensions, measures and segments are its columns (`information_schema`, `pg_catalog`) | `MEASURE(count)`, or the aggregate function that matches the measure's type (`SUM` of a sum, `COUNT(DISTINCT ...)` of a distinct count, any for `number`); a mismatch is refused: "Measure aggregation type doesn't match" | PostgreSQL's protocol on port 15432, a user and a password, any database name; a "regular query" (dimensions, measures, filters, limit) is the REST API's query; post-processing (an outer SELECT) and push-down run the rest in DataFusion or the source |
| Databricks metric views | a view | `MEASURE(revenue)` | SQL over the view, Databricks' own warehouse protocol |
| Snowflake semantic views | a view | `AGG(revenue)` (or `SEMANTIC_VIEW(...)`) | Snowflake's own protocol |
| Looker, Open SQL Interface | an Explore as a table | ``AGGREGATE(`orders.count`)`` in SELECT, HAVING and ORDER BY | JDBC, SELECT only |
| Malloy Publisher | models over REST and MCP | a Malloy query | no SQL wire protocol |

PostgreSQL's protocol reaches the most tools at once: Power BI's and Excel's PostgreSQL connector (Npgsql inside),
Tableau's (its JDBC driver), Superset, Metabase, Grafana, DBeaver, psql. Cube chose it for that reason; so do we.

## Decisions

1. **One table per model**, named after the model, in schema `public`; any database name is accepted (Cube: "any valid
   string"). Its columns: the model's dimensions, every key of `by` the catalog lists (`day` ... `year`, the model's
   calendar periods, `cohort_*`, steps of life, stages, the entity's axes), then the measures. A table per fact was the
   other choice; one table keeps a report's fields in one place and lets a visual mix facts, which the engine computes
   without multiplying rows. A column's type is the one the database gives the engine's answer, read once at start
   (DuckDB's `DESCRIBE` binds a statement without running it): a sum of DECIMAL is `numeric`, a count `bigint`, a
   ratio `double precision`, a month `date`.
2. **A measure is asked for as Cube asks**: `MEASURE(x)` always (also `AGG(x)`, Snowflake's, and `AGGREGATE(x)`,
   Looker's); or the aggregate function that gives the measure back: `SUM` of a sum, `COUNT(DISTINCT x)` of a distinct
   count, `MIN`, `MAX`, `AVG` of their own kind, any of `SUM`, `AVG`, `MIN`, `MAX` of a formula (Cube's `number`) or of
   another aggregate (a median, a quantile). One step from Cube: `SUM` of a count is taken too (counts add up, and SUM is
   the default summarization of Power BI and Tableau). A mismatch is refused with SQLSTATE 42803 and the function to write:
   `SUM(buyers)` of a distinct count would count a buyer once per group in other tools; here it is an error, not a
   number. A reference with modifiers is a column of its own inside `MEASURE("arpu@D7@no_whales")`.
3. **A SELECT becomes one request.** GROUP BY's columns are `by`; a SELECT without GROUP BY and without an aggregate
   (Power BI's import of chosen columns) is grouped by the keys it shows; arithmetic over measures (`SUM(revenue) /
   SUM(orders)`) is a formula of the request, so the engine's rules hold for it (a modifier goes down to base measures).
   `fill: false`: SQL's GROUP BY has no row for a period without data. The model's guards and `min_group` stay on: they
   are the model's, not the tool's.
4. **WHERE keeps SQL's three-valued logic.** A condition on dimensions becomes `filters` (values as literals, names checked
   against the model): `country <> 'DE'` is `{"not": ["DE"], "empty": false}`, since SQL drops the rows without a
   country, which the request's `not` alone keeps (Looker's and Power BI's habit); NOT is pushed down to the comparisons.
   `=`, `<>`, `<`, `<=`, `>`, `>=`, `IN`, `NOT IN`, `BETWEEN`, `IS [NOT] NULL`, `LIKE` of `'text%'`, `'%text'`, `'%text%'` (`starts_with`, `ends_with`,
   `contains`; `ILIKE` with `case_sensitive: false`; a wildcard after the escape is a letter), `AND`,
   `OR`, `NOT`; anything else is refused.
5. **Dates of calendar keys are the period.** A condition on `day`, `month`, ... (`cohort_month` ...) joined by AND
   narrows `period` (`cohort`) to the days whose period passes it: `month > '2026-03-15'` starts on 1 April,
   `month = '2026-02-01'` is the whole of February, `month = '2026-02-15'` matches no month (no rows), as in SQL. An open
   side is 1900-01-01 or 2299-12-31 (ClickHouse's Date32 holds both). `<>` or OR on a calendar key is refused: the period
   is one range. `date_trunc('month', day)` is the key `month` (Tableau writes it so).
6. **HAVING** on measures becomes `having`; **ORDER BY, OFFSET, LIMIT and DISTINCT** are applied to the answer's rows (a
   key or a measure not shown may order them); Power BI's `limit 1000001` costs nothing. A SELECT over a SELECT (Power BI
   wraps its queries) is merged by sqlglot's optimizer when it can be, else the outer one may pick, rename, order and
   cut the inner's columns, and what else it does is computed from the inner's rows (decision 15). Joins, window
   functions, UNION and expressions over keys other than `date_trunc` are refused (Cube runs them in its own engine). A
   clause the translation does not read (`pgwire/clauses.py`: TABLESAMPLE, DISTINCT ON, a DISTINCT inside SUM, a time
   zone in `date_trunc`) is refused, never read past.
7. **A slicer's list**: a SELECT of one dimension without a measure gives its values as written in its own table
   (`engine.values`, at most 1000, with a notice when cut); other keys without a measure, the keys the first measure that
   reaches them has rows for.
8. **Notes reach the tool as notices** (`NoticeResponse`, the code first: `NO_LINK: ...`), as the MCP server writes them.
   Power BI and Tableau do not show notices; psql and DBeaver do. An error has a SQLSTATE (42703 unknown column, with the
   closest name as its hint; 42803 a measure where a key belongs or a mismatched aggregate; 0A000 what is not supported;
   25006 anything that writes) and the engine's code in its text.
9. **The catalog** (`pg_catalog`, `information_schema`) is an SQLite database in memory per connection, the standard
   library's, filled from the model's table and the built-in types; a catalog query is translated by sqlglot from
   PostgreSQL's SQL to SQLite's, with PostgreSQL's functions a tool asks for given by Python (`version()`,
   `format_type()`, `current_setting()`, casts to `regclass`, `col_description()`: a column's label). Npgsql's type query
   (Power BI) and psql's `\dt` run; a catalog query SQLite cannot run is refused with the query in the error's detail.
   The catalog is read-only once filled, and a statement that writes (`WITH a AS (SELECT 1) DELETE FROM pg_type`, a
   `DELETE` inside a CTE, `SELECT INTO`) is refused (25006) before it reaches SQLite.
10. **The protocol**: version 3, the simple and the extended query protocol (Npgsql and libpq use the extended one),
    text and binary formats (Npgsql reads every column in binary), `SET`, `SHOW`, transactions, which hold the settings
    alone (an error aborts the transaction until ROLLBACK, as PostgreSQL does), `EXPLAIN` that shows the request and
    the engine's statement. No TLS (an `SSLRequest` is answered `N`: the client goes on in clear), no COPY, no
    cancel. A password is asked for in clear text; it is compared in constant time, and so is the user name of
    `--user`, after the password is read: a wrong user and a wrong password get the same answer (28P01 "password
    authentication failed"), as PostgreSQL answers a role that does not exist. A message that breaks the protocol ends
    its connection with 08P01; its traceback goes to the logger `maratus.pgwire.server` at DEBUG, never to
    stderr. Text that is not UTF-8 (a query, a statement or a portal's name, a parameter sent as text) breaks no
    protocol: as PostgreSQL, the server answers it with an error of that statement, 22021 `invalid byte sequence for
    encoding "UTF8": 0xff`, and the connection stays usable (it was closed with 08P01 until 10 Dec 2026); a password
    is compared as bytes, so one not UTF-8 is a wrong password (28P01).
11. **Safety**: bound to 127.0.0.1; another address needs `--allow-remote` and a password, else the command refuses to
    start. The password comes from an environment variable named by
    `--password-env`, never from the command line, which other users of the machine see. `--user` limits the user name.
    Every statement only reads; the endpoint keeps no state but each connection's settings.
12. **No new dependency**: asyncio and sqlite3 of the standard library, sqlglot (already in the core).
13. **What one client may take** is bounded (`pgwire.Limits`, added 9 Dec 2026 after a review found that one client
    could stop the others), with PostgreSQL's defaults where it has one, far past what a driver sends:

    | bound | PostgreSQL | here |
    |---|---|---|
    | connections at once | `max_connections` 100; one more: 53300 "sorry, too many clients already" | 100, the same answer (after the startup message, so that libpq shows it) |
    | time to log in | `authentication_timeout` 60 s | 60 s, then the connection is closed |
    | the first message | 10 000 bytes (`MAX_STARTUP_PACKET_LENGTH`) | the same |
    | the password message | 65 535 bytes (`PG_MAX_AUTH_TOKEN_LENGTH`); other messages before login 10 000 | 65 535 |
    | a message after login | 1 GB | 16 MiB: a BI tool's longest query is a few hundred kilobytes |
    | the rest of a message once begun | none (`tcp_user_timeout`, keepalives) | 60 s |
    | between two messages | `idle_session_timeout` 0 (none) | none: tools keep idle connections in a pool |
    | a statement | `statement_timeout` 0 (none) | a catalog query 10 s (57014); a request runs on the model's database, under its own limits |
    | a catalog answer | none | 100 000 rows, 64 MiB (54000); a text of a catalog query 1 000 000 characters |
    | text not UTF-8 | an error of the statement, 22021 "invalid byte sequence for encoding", the connection goes on | the same |
    | threads | a process per connection | a thread per connection allowed, the endpoint's own pool: a connection runs one statement at a time, so none waits for a thread (ClickHouse serves its introspection ports so: "a dedicated thread pool ... sized by max_connections") |

    **Regular expressions** (`~`, `!~` in catalog queries, psql's `\d` patterns) are matched by an automaton in time
    linear in the text (`pgwire/regex.py`: Thompson's NFA run as a lazily built DFA), never by backtracking. Python's
    `re` backtracks while it holds the interpreter's lock: `'aaa…a!' ~ '(a+)+$'` with 27 letters stopped every
    connection for 8 s, doubling per letter. Of the three ways (a match cut by time, a restricted syntax, refusing
    patterns that backtrack), a time limit cannot stop `re` inside one call, and a test for "patterns that backtrack"
    misses the polynomial ones (`.*.*.*.*x` on a long text); an automaton is the way DuckDB and ClickHouse (RE2), Go
    (CockroachDB) and Rust's regex crate (Materialize) take, and PostgreSQL's own engine checks for a cancel while it
    matches. The syntax is the part of PostgreSQL's that tools send: literals, escapes, `.`, brackets with ranges and
    `[:classes:]`, `\d \w \s`, anchors, groups, `|` and every quantifier with bounds up to 255; a back reference, a
    lookaround or an embedded option is refused (2201B). A pattern has at most 20 000 states and one match at most
    2 000 000 steps of building the automaton, so a pattern cannot make it slow either. As in PostgreSQL, `.` matches a
    line break and `^`, `$` only the ends of the text.

14. **`as_of` is a setting of the connection** (`pgwire/settings.py`): `SET as_of`, `SET semantic.as_of`, `set_config()`,
    or a parameter of the startup message (`options=-c as_of=...`); else the server's `--request`, else today minus the
    model's `as_of_lag`. PostgreSQL's rules hold: undone with a transaction rolled back, `SET LOCAL` until its end,
    `RESET` and `DISCARD ALL` (what a driver's pool sends between two reports) back to what the connection started with,
    the statements of one simple query one transaction. A prepared statement is answered as of the day in force when it
    runs. A list of PostgreSQL's settings that drivers and tools send is taken: none changes a number here, and TimeZone,
    which PostgreSQL would count days in, is answered with a warning that says so. Every other name is refused with
    42704, a dotted one too (PostgreSQL keeps those as placeholders): a misspelt `as_off`, `min_group`, or a tenant's id
    for row-level security that nothing here reads would be a report of another number than the one asked for. So is a
    `SET ROLE` to another user. Until this rule `SET` took any name: `SET as_of` was shown by `SHOW` and used by nothing.

15. **Over an inner SELECT** the endpoint computes itself (`pgwire/over.py`, `outer.py`; Cube: post-processing in
    DataFusion): WHERE, GROUP BY, HAVING, ORDER BY, the five aggregates, arithmetic, CASE, COALESCE, NULLIF, casts
    between numbers and dates, with PostgreSQL's meaning, over the rows in memory; WITH is read as SELECTs in
    parentheses. Not in SQLite, as the catalog: its dates are texts, its decimals floats. The rows are those of the
    inner GROUP BY, so SUM over them is SQL's own sum; of distinct counts it comes with `NOT_ADDITIVE`. An inner SELECT
    without GROUP BY gives each value of its keys once and the measures of each (Power BI's import): an aggregate over
    its measures, or a count of its rows, would be a number of nothing, and is refused.
16. **MIN, MAX, COUNT(DISTINCT ...) of a key** are such an outer SELECT over the values of the key: those the first
    measure that reaches it has rows for, as of the day and under the WHERE of the statement, with the notice
    `KEYS_WITH_ROWS` that names the measure. Each output is asked by itself, so the key beside it changes nothing.
17. **A top N** goes to the engine as `sort` and `limit` when a measure leads the order. The engine puts empty values
    last in both directions, PostgreSQL first when descending: a flag of the empty ones (`pgwire_empty_1`) leads the
    sort then, but for counts, which are never empty. A key that leads the order stays here (databases sort texts by
    their own rules), as do DISTINCT and a server whose `--request` has its own `sort` or `limit`. The top
    10 of 300 000 values of a dimension (3 million rows, DuckDB, 2 threads): 1.35 s before, 0.25 s after.

## Open questions

- A report that needs another day per query, not per connection, has no way yet (a pseudo-column in WHERE, as Power BI's
  parameters would write).
- Power BI's default summarization is SUM: a distinct count or an average is refused until the column's summarization is
  changed (Count (Distinct), Average). Cube does the same. An option to read any aggregate of any measure as the measure
  itself would save that step, and would let `AVG(revenue)` mean the revenue, not the average order: kept strict.

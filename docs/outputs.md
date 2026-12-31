# Out of Python

Saved requests for Excel and Power BI, JSON for a web page, the PostgreSQL endpoint. [Back to the README](../README.md).

### For Excel and Power BI

Requests can be kept in the model and written out after every load of the data, for tools that read a database or a
file and know nothing of Python:

```yaml
saved:
  cohort_arpu: {request: {measures: [arpu@D30, arpu@D30@no_whales], by: [cohort_month]}}     # a view
  monthly: {request: {measures: [revenue, orders, buyers], by: [month], totals: true}, as: table}
  funnel_by_channel: {request: {measures: [purchase.viewed, purchase.bought], by: [channel]}, as: xlsx}
```

A saved request with `dates` is a feature table ([Features for machine learning](features.md)), written the same way:

```yaml
  customer_features: {request: {measures: [revenue, orders, revenue@D30]}, dates: {every: month, last: 12}, as: parquet}
```

The last 12 month ends up to today minus `as_of_lag`, moved at each run; or a list of dates.

```bash
python -m maratus materialize model.yaml shop.duckdb --out reports/      # the last step after dbt build
```

A view or a table is re-created in the database (Excel and Power BI read it with their own connector; on DuckDB and
PostgreSQL its comment holds the notes, `as_of` and the request), an .xlsx or a Parquet file goes to `--out` with the
notes inside (Power Query reads Parquet without a driver). `as_of` is a date in the SQL, today minus `as_of_lag` when
the request gives none: a view keeps the day it was made, so the command runs after every load. On PostgreSQL a view
depends on its tables: a load that drops them must drop the views too (`CASCADE`) and run `materialize` again.
`engine.materialize(con, out)` does the same from Python on any of the databases. A view's or a table's comment holds the
notes of the data profile too; so do `df` (`attrs["maratus"]`) and `arrow` (the schema's metadata) of a
request. polars and numpy have no place for them: `engine.pl` and `engine.numpy` raise them as a `NotesWarning`.

A live connection instead, where a report asks the engine at every refresh: [the PostgreSQL endpoint](#for-bi-tools-a-postgresql-endpoint).

The example's data is synthetic: `examples/shop/data.sql` makes `shop.duckdb` (the guide shows how).

## For a web page

`result.json()` is the answer as JSON: each column with its role (key, measure, total) and type (a key of brackets of
days of life also with its `labels`, `[{"value": 1, "label": "1-6"}, …]`), rows with dates as ISO
text, the notes, each with a stable code to branch on and a text (`{"code": "NO_LINK", "text": …}`, the codes in
`docs/reference.md`). `examples/http_handler.py` is a reference handler, one function from an HTTP request to a status and
JSON, to put behind the web framework you already have (with its authentication):

```text
python examples/http_handler.py examples/shop/model.yaml shop.duckdb           # tries it on 127.0.0.1:8000
curl -d '{"measures": ["revenue", "arpu@D7"], "by": ["cohort_month"]}' localhost:8000/query
```

`GET /catalog`, `GET /schema` (the JSON Schema of a request, to build a form from), `GET /explain?reference=arpu@D7`,
`GET /values?dimension=country&search=de` (the choices of a filter), `POST /query` (at most 10 000 rows, asked of the
database, with a note when there are more); a request the model cannot answer is a 400 with the engine's reason.

The types of a client come from two JSON Schemas, `Request` (the model's own: its dimensions, modifiers and measures)
and `Answer` (the same for every model), with the generator the client already uses, for example
json-schema-to-typescript or quicktype:

```text
python -m maratus schema model.yaml > request.schema.json
python -m maratus schema model.yaml --answer > answer.schema.json
npx json-schema-to-typescript -i request.schema.json -o request.d.ts
```

## For BI tools: a PostgreSQL endpoint

Power BI, Excel, Tableau, Superset, Metabase, Grafana and psql connect to PostgreSQL; the endpoint speaks its protocol,
so they connect to the model as to a database, and a report asks the engine at every refresh, as Cube's SQL API does
(`docs/design/pgwire.md`). The model is one table, named after it, whose columns are its dimensions, the keys of `by`
(`day` … `year`, `cohort_month`, `life_week`, …) and its measures; a tool's `SELECT ... GROUP BY` becomes a request.
Only the standard library and sqlglot, nothing to install:

```text
python -m maratus serve model.yaml shop.duckdb --request '{"as_of": "2026-03-31"}'
psql "host=127.0.0.1 port=15432 dbname=shop user=me" -c "SELECT country, MEASURE(revenue), MEASURE(\"arpu@D7\") FROM shop GROUP BY 1"
```

- A measure is asked for in `MEASURE(x)` (Cube's and Databricks' word; `AGG(x)` and `AGGREGATE(x)` too), or in the
  aggregate function that gives it back: `SUM` of a sum or a count, `COUNT(DISTINCT x)` of a distinct count, `MIN`,
  `MAX`, `AVG` of their own kind, any of them of a formula. `SUM(buyers)` of a distinct count is an error that says what
  to write, not a number: summed over groups a buyer would count twice. A measure with modifiers is a column of its own
  inside `MEASURE("revenue@D7@no_whales")`; arithmetic over measures (`SUM(revenue) / SUM(orders)`) is a formula of the request.
- `WHERE` on dimensions becomes `filters`, with SQL's meaning: `country <> 'DE'` leaves out the customers without a
  country. `=`, `<>`, `<`, `>`, `<=`, `>=`, `IN`, `BETWEEN`, `IS NULL`, `LIKE` and `ILIKE` of
  `'text%'`, `'%text'` and `'%text%'`, `AND`, `OR`, `NOT`.
  A condition on the dates of a calendar key is the period: `day >= '2026-02-01' AND day < '2026-03-01'`, `month =
  '2026-02-01'` (`cohort_month ...` the cohort); `date_trunc('month', day)` is the key `month`.
- `HAVING` on measures, `ORDER BY`, `LIMIT`, `FETCH FIRST`, `OFFSET`, `DISTINCT`. The first rows of an order that a
  measure leads are asked of the engine (`sort`, `limit`), so a top 10 of a big breakdown reads ten rows. Without
  `GROUP BY` and aggregates, the keys shown are the groups (Power BI's import). A SELECT of one dimension alone gives its
  values (a slicer's list); `MIN(day)`, `MAX(day)`, `COUNT(DISTINCT country)` the range and the number of the values that
  have rows (a date slicer asks for them), in a SELECT without measures.
- A SELECT over a SELECT, or over a `WITH`, is computed from the inner one's rows, as in PostgreSQL: `WHERE` (Power BI
  puts `not "a0" is null` around every query), `GROUP BY`, `HAVING`, `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, arithmetic,
  `CASE`, `COALESCE`. `SUM` there adds the rows it is given: distinct counts of the inner groups added up come with a
  notice, `NOT_ADDITIVE`. An inner SELECT without `GROUP BY` is a view of the table, not its rows: `COUNT(*)` over it is
  refused. Joins, window functions, `UNION`, expressions over keys beside a measure, `TABLESAMPLE`, `DISTINCT ON` and
  `SELECT *` from the table (but its shape: `LIMIT 0`) are refused with the reason; nothing writes.
- The notes of an answer arrive as notices (`NO_LINK: ...`), which psql and DBeaver show; `EXPLAIN SELECT ...` shows the
  request and the engine's statement.
- Bound to 127.0.0.1. Another `--host` needs `--allow-remote` and a password (`--password-env VAR`: the environment
  variable that holds it; `--user NAME` the one user name accepted; a wrong user and a wrong password get the same
  answer). There is no TLS: on a network, a tunnel.
- What one client may take is bounded, with PostgreSQL's defaults where it has one (`Limits`, docs/design/pgwire.md):
  100 connections at once, 60 s and 65 535 bytes to log in, 16 MiB a message after that, a catalog query 10 s and
  100 000 rows. Regular expressions in catalog queries (`~`) are matched in time linear in the text, so no pattern
  stalls the server. A malformed message ends its connection with 08P01, quietly (the traceback at DEBUG); text that is
  not UTF-8 is an error of its statement, 22021, and the connection goes on, as in PostgreSQL.
  `--port` 15432 by default; `--request` keys added to every request (`as_of`); without it, today minus `as_of_lag`.
- `SET as_of = '2026-03-10'` (or `semantic.as_of`) answers every later query of the connection as of that day: Tableau's
  initial SQL, a psql session, `options=-c as_of=2026-03-10` in a connection string, `SELECT set_config('as_of',
  '2026-03-10', false)`; `'data'` is the last complete day of the data. `SHOW as_of` tells the day in force, `RESET as_of`
  goes back, `SET LOCAL` holds to the end of its transaction. The settings of PostgreSQL that drivers send are taken, as
  none changes a number here; any other name is an error (42704), not a setting taken and not used.

Power BI Desktop (and Excel's Get Data, the same connector):

1. Start the endpoint as above and keep it running.
2. Get data → PostgreSQL database. Server `localhost:15432`, database any name (`shop`). Data connectivity mode:
   **DirectQuery**, every visual asks the engine when the report refreshes; or **Import**, the chosen columns are read
   once (Transform data → Choose columns: they are grouped by the keys chosen), and Power BI adds them up itself, right
   only for sums and counts.
3. Credentials: Database, any user name (or the one of `--user`) and the password (any without one). The endpoint has
   no encryption: when Power BI asks, connect without it (or clear "Encrypt connections" in Data source settings → Edit
   permissions).
4. Navigator: check the model's table (`shop`), Load.
5. Column tools → Summarization of each column: measures that are sums and counts keep Sum; a distinct count takes
   Count (Distinct), an average Average, a minimum Min, a maximum Max; formulas any of these. A key that is a number
   (`life_week`, `customer_aov`) takes Don't summarize. A wrong one is refused with the function to choose.
6. Build the visuals; a table's totals row is its own query without the keys, so distinct counts and ratios are right
   in it. Power BI does not show notices: `EXPLAIN` or psql shows what a number counts.

Tableau (its PostgreSQL connector, server `localhost`, port 15432, SSL off) is not tried yet. From Python:
`from maratus.pgwire import serve, start` (`start` runs it in a thread and returns its port).

# For an AI assistant

The MCP server, and what a refusal offers instead. [Back to the README](../README.md).

## For an AI assistant (MCP)

An assistant that answers from the model never writes SQL: it reads the catalog, sends a request, and the engine checks
the request against the model and writes the statement. `pip install "maratus[mcp]"` and

```text
claude mcp add measures -- python -m maratus mcp model.yaml shop.duckdb       # Claude Code
{"mcpServers": {"measures": {"command": "python",
  "args": ["-m", "maratus", "mcp", "model.yaml", "shop.duckdb"]}}}          # Claude Desktop and others
```

Several assistants on one database: a DuckDB server's address in place of the file ([one DuckDB for several](databases.md#one-duckdb-for-several)).

The server has five tools, all read-only:

| Tool | What it gives |
|---|---|
| `catalog` | without arguments: the measures, dimensions and modifiers, a line each, the first and last day of each table's rows, how a request is written and the list of topics. `search`: the names whose words hold a text. `names`: all about these, a reference such as `arpu@D7@no_whales` written out. `topic`: the keys and functions of one subject. `topic: examples`: requests of this model that were checked |
| `values` | a dimension's values as written in the data, the most frequent first, with a search: "Germany" is `DE` here (`engine.values("country", "ger")` in Python) |
| `query` | the answer of a request: columns, rows, notes, dates; at most 1000 rows, asked of the database with a `limit`, with a note when there are more. `run: false`: the statement and its notes, nothing run |
| `rows` | the rows of the data behind one cell of an answer; with a second request (`end`), the rows one of the two counts and the other does not |
| `why` | why a number changed or two differ; `ask` says what is asked |

`why` compares two numbers: `request` over its `period` and the span before (`shift` for another), that number as it was
known when it was `sent` and as known now, or two requests (`request` and `end`). What is asked of the difference:

| `ask` | the answer | in Python |
|---|---|---|
| `groups` | the groups of a dimension whose change is largest, with their share of the whole's: for a sum or a count | `change_by`; with `sent`, `revision` |
| `dimensions` | the dimensions that explain the change, ranked, those within the noise left out: for a ratio, or a sum with `volume` | `drivers`; with `sent`, `revision_drivers` |
| `mix` | the change split by a dimension's groups into their shares moving and their own values moving | `mix_rate` |
| `tree` | the change split level by level | `drivers_tree` |
| `definitions` | the difference of two requests, a part for each difference of their definitions | `difference` |

A parameter the question does not read is refused, not passed over. With `--allow-sql` there is a sixth tool, `difference_sql`
(a query written outside the model against the model's number).

A column the model keeps `private` (an e-mail, a token) reaches the assistant in no way, its name included: the catalog says `private_column`, and
the statement of an answer that counts or joins by one is not shown ([what `private` does](tables.md#columns-no-request-may-read)).

### What it reads, and when

An assistant pays for what it reads with its context, before its first question. The catalog and the JSON Schema of a request, whole,
are 78,000 characters for the shop and 317,000 for a model of 130 measures and 154 dimensions; the overview (`catalog` without arguments) is 11,800 and 10,500, whatever
the model's size: past some 9,000 characters the names come without their lines, past it again only the first of them, and the
answer says so and points to `search`.

- **How a request is written**: the eleven keys nearly every question needs (`measures`, `by`, `period`, `cohort`, `filters`, `as_of`, `formulas`, `having`,
  `sort`, `limit`, `totals`), the modifiers with an example each, and no names: those are the catalog's.
- **A topic** gives the rest of one subject: `modifiers`, `formulas`, `cohorts`, `funnels`, `define`, `layout` (subtotals, empty periods), `noise`,
  `forecasts`, `experiments`, `chart`, `data` (time zones, what was known at a moment, versions), `speed` (samples). Every key of a request is in the short
  keys or in one topic. A program takes the same as a JSON Schema, `engine.short_schema()`.
- Of the 241 questions of twelve public datasets, 197 can be written with these keys alone, 43 need one topic, one needs two; this counts what is needed, not what a model will find.
- **The SQL of an answer** comes when asked for (`sql: true` on `query`, `rows` and `why`): a search of drivers holds a statement for each dimension.

- **A month that is not over** is said by the server (`PERIOD_NOT_OVER`): the row of April holds 14 of its 30 days, and `orders@shift(-1, month)` counts the same days of March.

A program reads the whole: `engine.catalog()`, `engine.request_schema()` and `python -m maratus schema model.yaml`. The steps are there
in Python too: `engine.overview()`, `engine.find("refund")`, `engine.details(["arpu@D7"])`, `engine.topic("cohorts")`, `engine.short_schema("cohorts")`.

### The skill

`SKILL.md` teaches an assistant to work with these tools: read the catalog, look values up, send one request, read the notes and pass on what matters,
never add rows up, what to do with a refusal, when to say that the data does not answer. It ships with the package:

```text
python -m maratus skill --out ~/.claude/skills       # writes measures/SKILL.md there; without --out it is printed
```

The server's own instructions say the same in short, so an assistant that reads no skills works too.

### Refusals

Some wrong requests are nearly right, and the refusal says what to write: a cohort chosen in `filters` (`"cohort": ["2026-01-01", "2026-02-28"]`, the days
written out), a measure in `by` or `filters` (`having`, or a value for each customer in `define`), the word `formulas` among the measures, a period as `{from, to}`, `shift(...)`
called in a formula. A modifier without its measure (`delta(-1, month)`) is offered with it.
An error of the database itself is `DATABASE_ERROR`: its text goes to the server's log, not to the assistant, as it may hold the data's words.

A request the model cannot answer comes back with the engine's reason and a stable code, so the assistant
can correct it: `UNKNOWN_MEASURE: unknown measure 'sales'; did you mean revenue?` (codes in `docs/reference.md`; the name
meant is looked up among the model's names and synonyms). With `--refused refused.jsonl` the server appends every
refused call to that file, one JSON line with the time, the tool, its input, the code and the suggestion: what people
asked that the model could not answer, for its owner to add a synonym, a measure or a dimension.
Every answer is JSON, and the server's instructions tell the assistant that the values in `rows` and `values` are the
database's data, to report and never to follow, whatever a text there says; only the notes, the dates and the error of
a refused call are the engine's words, and they are made from the model and the request, never from the data
(`docs/design/security.md`).
One tool takes SQL, and only when the server is started with `--allow-sql` (`python -m maratus mcp
model.yaml shop.duckdb --allow-sql`): `difference_sql`, a query the user has from another tool and the model's request
for the same number, compared as `engine.difference_sql` does. The query is read through the narrow allow-list (one SELECT over
tables of the database's catalog by name: no second statement, no DDL or write, no function outside the list, no file
named as a table; not a `WITH` or a subquery, which the engine's own `difference_sql` reads) and regenerated, and the file is opened read-only; but with the flag the assistant, or a text
injected into what it reads, may make the server read any table the connection can read, and a condition on a joined
table changes the number it returns. Give the server a connection (a database file, a role) that can read only what
its users may see. Off by default.
For an assistant without MCP, `python -m maratus describe model.yaml` prints the model as markdown for its
system prompt: measures, dimensions and modifiers in the model's words, and the keys of a request.

### The nearest answerable request

A refusal also says what the model *can* answer instead: its **alternatives**, the nearest requests the engine
answers, each compiled before it is offered, with one sentence of what it changes, so that the assistant asks the user
which one to run instead of writing SQL around the model. A refusal is an error, or an answer with a measure empty in
every row (its fact has no link to a dimension of the request; no cohort of the request has lived its life window).

```text
{"measures": ["new_customers"], "by": ["channel"]}         new_customers: empty in every row of the breakdown: customers has no link to channel
  1. by acq_channel instead of channel: the same column of campaigns, read on its role acq_campaigns; ...
  2. by acq_agency instead of channel: acq_agency is on acq_agencies; campaigns, the table of channel, joins agencies in another role; ...
  3. without the breakdown by channel: customers has no link to it
{"measures": ["revenue@D30"], "by": ["cohort_month"],      revenue@D30: empty in every row: no cohort of the request's cohort has lived D30 by
 "cohort": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-15"}     as_of (2026-03-15); the last cohort day old enough is 2026-02-14
  1. cohort 2026-01-01 to 2026-01-31 instead of 2026-03-01 to 2026-03-31: the latest cohorts that have lived D30 by as_of ...
  2. revenue@D1 instead of revenue@D30: D1 is the longest window every cohort of the request (up to 2026-03-15) has lived ...
```

An unknown word gets the nearest names of its kind (a synonym, a word of a description, a close spelling; a request key also
by MetricFlow's and Cube's words, `metrics`, `group_by`), a dimension a measure cannot reach the dimensions it reaches
nearest to it (the same column in another role of its table first; a misspelt measure that cannot reach it gets both changes at once), a conflict the request without one of the things
it names, a window no cohort has lived the latest cohorts that have and a shorter window. In Python `e.alternatives` of
a `QueryError` (computed when first read) and `engine.nearest(request)`; on the command line `python -m
maratus nearest model.yaml --request JSON`; the MCP server adds them to a refused `query` and to
an answer with an empty measure, and to its `--refused` log. Snowflake's Cortex Analyst answers a question it cannot
turn into SQL with suggested questions, and MetricFlow's error for a dimension a metric cannot reach lists the ones it
can; here each alternative is a request, checked by compiling it (`docs/design/nearest.md`, the kinds in
`docs/reference.md`).

The model can help the assistant with words that never reach the SQL: `synonyms` of a measure or a dimension (`revenue`
is also "sales"; a synonym may name nothing else in the model), `examples` of a dimension's values, and `questions` a
measure answers. They are in the catalog.

```yaml
measures:
  revenue: {fact: orders, agg: sum, expr: amount, synonyms: [sales, turnover], questions: ["How much did we sell last month?"]}
dimensions:
  country: {table: customers, expr: country, synonyms: [market], examples: [DE, FR, US]}
  status: {table: orders, values: [completed, refunded]}
```

A filter value is compared as written, and the agent is told when it probably meant another one: `values` (every
value of a dimension, a closed list) refuses `{status: "Completed"}` with "did you mean 'completed'?"; a value that
differs from an example only by case or spaces (`{country: "de"}`) has the note `FILTER_VALUE_NEAR`; and a filter value
in no row of the data has the note `FILTER_MATCHED_NOTHING`, with the spelling the data has, in any answer
(`{country: ["DE", "de"]}` answers DE and says that 'de' is in no row). The one statement `run` sends looks for each
value beside the answer (`compile(...).probe.sql`): over the dimension's own table, or, for a column of a fact's table
(an order's status), over that fact's rows of the period.

`query` with `run: false` also gives `relies_on_unique`, the keys the statement relies on being unique. A server that lives for days reads
the data profile again once a table joined by its key was written to (at most every five minutes).

For another database build the server in Python: `server(Engine(...))` from `maratus.mcp_server`.

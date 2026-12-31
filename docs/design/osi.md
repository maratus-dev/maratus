# Design: reading and writing Apache Ossie models

The code is in `src/maratus/osi/` (`write.py` a model as a document, `read.py` a document
as a model, `metrics.py` a metric's expression as measures, `sql.py` the expression language); the command is
`python -m maratus osi export MODEL` / `osi import FILE`; the tests are in `tests/test_osi.py`.
The version written is Ossie 0.3.0.dev0 (`version: "0.3.0.dev0"`, the JSON Schema of `core-spec/ossie-schema.json`).

## How others do it

| tool | what it does | what we took |
|---|---|---|
| Cube (export and import) | its cubes and views as datasets and metrics; what has no form in the core is kept in Cube's own extension; problems are listed as ERROR, WARNING or INFO; a warning where a join could fan out | the extension that carries what the core cannot, a list of what was not portable |
| Snowflake semantic views | `dimension` marks the fields that are dimensions, facts are left unmarked; features with no Ossie equivalent preserved in a vendor extension | the `dimension` marker as the line between a model's dimensions and its columns |
| dbt (v1.12, reads Ossie 0.1.x) | a document read into semantic models; an unsupported construct is dropped with a warning (I078) | not taken: here nothing is dropped without a note, and a refusal is the default where a number would change |
| Databricks metric views | export to and import from Ossie YAML, with error classes for each direction | the two directions under one command |
| Ossie's own plan | open items: entity and grain (#12), cumulative metrics (#39), semantic filters (#5), universal calendars (#44), verified queries (#82), a date spine (#47) | the proposals below are written as answers to these items |

## What maps

| model | Ossie | notes |
|---|---|---|
| a table (fact, entity, dimension table, bridge) | a dataset, `source` its table, `primary_key` its key | a role (`table: source`) is a dataset of its own over the same source; a source that differs from the dataset's name becomes the model's `source:` key (`tables:` or `facts:`), so an imported model runs from the command line without `Imported.tables` (docs/design/sources.md) |
| a join (`joins:` of a table or a fact, a fact's entity) | a relationship `{from}_to_{to}`, ManyToOne; OneToMany when the target is a bridge | |
| a dimension over one table | a field with `dimension: {is_time: false}` | its `description`, synonyms and questions as `ai_context`; its `caveat` as `ai_context.instructions`, `Caveat: ...` (a fact's on its dataset) |
| a dimension of `type: date` | a field with `datatype: Date` and `dimension: {is_time: true}`, after the fact's main date | `is_time: false` where the dataset has metrics and the fact no date that is a column: it would be the first time field and date the rows |
| a fact's dates | fields with `dimension: {is_time: true}`, the fact's main date first | where the main date is SQL and no column, the other dates are not marked, for the same reason |
| a base measure (sum, avg, min, max, count, count_distinct, median, quantile, stddev) with `where` | a dataset-scoped metric: `SUM(x) FILTER (WHERE ...)`, `COUNT(*)`, `COUNT(DISTINCT x)`, `PERCENTILE_CONT(q) WITHIN GROUP (ORDER BY x)`, `MEDIAN(x)`, `STDDEV(x)` | `stddev` is the sample's, `quantile` interpolates |
| a derived measure | a model-scoped metric over `AGG(dataset.metric)` | a derived measure it reads is put in parentheses; a `guard` becomes `CASE WHEN guard THEN ... END` |
| a column a measure or a join reads | a helper field named after the column, marked in the extension (`column: true`) | not a dimension on import |

Expressions go out in `OSSIE_SQL_2026` when every function in them is one the language has (`sql.py`, `PORTABLE`);
otherwise in the dialect entry `DUCKDB` only, which other tools may skip. `sql.py` writes the language's forms where
DuckDB's differ: `DATEDIFF('day', a, b)` with the part first, `DATE_TRUNC('month', x)`, `POSITION(a IN b)`,
`PERCENTILE_CONT(q) WITHIN GROUP (ORDER BY x)`, and reads them back (with `IFF`). `CONCAT` is read as DuckDB's, NULL
as an empty string; the language leaves it to the engine.

## What does not map, and where it goes

Everything below is written into the model's extension (`vendor_name: MARATUS`, `data: {format: 1, model:
...}`), whole, and listed in the notes the command prints:

- the entity (whose lives are counted): cohorts, life windows, steps of life, anchors, a second time axis;
- facts: their dates, entities and intervals (the datasets and relationships hold only their tables and joins);
- measures that are not a plain aggregate of a fact's rows: nested measures (an aggregate over values per entity,
  dimension or period), measures of a fact of intervals (a state read on days), a measure that follows another date
  of its fact (a dataset has no date of its own per metric), a measure that reads a placeholder or the previous or
  following row, a guard on a base measure, a derived measure over modifiers or funnel steps;
- dimensions from a measure (`kind: measure`, `fact`, `facts`);
- modifiers (filters, trims, caps a request adds), funnels, the calendar (first day of the week, fiscal and retail
  periods), parameters, controls, saved requests, rollups, `min_group`, watermarks, `as_of_lag`.

Each base and derived measure that the core does hold also carries its entry and the core's SQL in its own extension
(`{entry, sql}`): read back, the extension's entry is used while the core's SQL is the same as when it was written,
so a round trip (read with `trust=True`, below) gives the same model, key for key. When another tool changed the core's expression, the stored entry
is no longer what the document says, and the metric is read from the core, with a note. Labels and synonyms are always
read from the core: a tool that edits a description should see it take effect.

## Import

A document without our extension is read as far as the core allows, and what cannot be read is refused with the reason:

- each dataset becomes a table, a single-column primary key its key. A composite primary key is noted and its dataset
  becomes a table without a key: the engine joins by one column, so no relationship onto it is read (the note names
  the dataset and the key; a view with a single key or a single-column relationship is the fix); `unique_keys` are
  noted;
- a dataset's metrics count its rows: the dataset becomes a fact dated by its first time field that is a plain column
  (`is_time`, or a temporal datatype), or the column `--date DATASET=COLUMN` names. A dataset with metrics and no time
  field of its own is read as an undated fact (docs/design/undated-facts.md), with a note giving the exact advice: its
  rows are on no day (`period`, `cohort`, calendar keys and windows have no link to it), a date table it joins still
  breaks it down by its date column, and `--date DATASET=COLUMN` or a view with a date column dates it. The engine has
  no date through a join (as MetricFlow, a semantic model needs its own time dimension), so the date table's column is
  not taken as the fact's date: importing it undated tells no lie. A table of sales that joins a date table by its number is this case;
- relationships become joins; OneToMany is read as the reverse join when its target is a fact, otherwise the target
  becomes a bridge; a join of several columns and a join by a column that is not the target's key are noted and not
  read. A self-relationship and a second relationship from one dataset to the same dataset become roles of the target
  table, with a readable name (the relationship's name, made a model name; made unique if it clashes) and a note that
  names the relationship and the role (`employees_manager`, `orders_bill_address`): the second join goes to the role,
  the first to the table, and the role's dimensions are read as `role__dimension` (docs/design/joins.md). A target
  whose key is composite or absent cannot be a role and is noted;
- fields become dimensions; if the document marks any field as a dimension that is not a time, unmarked fields are read
  as columns only (the Snowflake convention); a name two datasets share becomes `{table}_{name}`, and so does a name the
  model reserves (grains, `period`, `as_of`, `cohort_...`);
- a metric's expression becomes measures (`metrics.py`): each aggregate a base measure of its dataset's fact, the
  arithmetic around them a derived measure; `FILTER (WHERE ...)` its `where`; `AGG(dataset.metric)` the measure that
  metric became. `APPROX_PERCENTILE` and `APPROX_COUNT_DISTINCT` are read as the exact ones, with a note. Refused, never
  approximated: `STDDEV_POP`, `VARIANCE`, `VAR_POP`, `PERCENTILE_DISC`, `SUM(DISTINCT ...)`, a window function, a field
  outside an aggregate, an aggregate over two datasets at once, a measure of the dataset's source;
- a field of `datatype: Date` is a dimension of `type: date`; `is_time: true` alone says the field's role, not its type (the
  specification), so a quarter written `Q1` stays a text;
- instructions that begin with `Caveat: ` are the author's `caveat`; other instructions (`ai_context`, another tool's
  words to an assistant) have no key in a model: a note names the objects that have them;
- a field with a window function or an aggregate is refused (a field is a value of a row here).

The model is then checked as any model.

## A document is read untrusted

After a review found that an imported document ran its own SQL: a field
`(SELECT COLUMNS('content') FROM read_text('local_secret.txt'))` imported cleanly and the dimension's values were the
file's text; a `source` with a line break added a live `controls:` section (with its own SQL) to the YAML written. A
document comes from elsewhere, so `from_osi` reads it untrusted unless `trust=True` (`--trust`):

- every expression of a field or a metric is parsed by sqlglot and checked against a list (`sql.ALLOWED`): columns
  (`field` or `dataset.field`, no schema), literals, arithmetic, comparisons, `IN` and `BETWEEN` over values, `LIKE`,
  `CASE`, casts, intervals, the functions of OSSIE_SQL_2026 (`PORTABLE`), the scalar ones of DuckDB this library writes
  in the dialect `DUCKDB` (`strftime`, `epoch`, `concat_ws`, `dayofweek`, ...), aggregates with `FILTER` and `WITHIN
  GROUP`, and windows (whose field or metric is then not read, with a note, as before). Anything else (a subquery,
  `EXISTS`, a table, a table function, a function not on the list such as `read_text`, `getenv`, `current_setting`,
  `query`, a struct, a parameter, a column of another schema) is an `OsiError` that names the field or the metric; no
  model is written. The text the model gets is written by sqlglot from the checked tree, with the comments dropped;
- a dataset's `source` is a table's name, `[catalog.][schema.]table`, since it reaches SQL as the table read and as
  the model's `source:` key;
- this library's extension is read untrusted too: every SQL
  key of the extension is parsed and checked against the same list as a field or a metric (`sql.checked`), with
  placeholders such as `{dimension}`, `{as_of}`, `{day}` and, in a control's whole query, `{table}` allowed. The keys
  are the expressions and conditions of tables, facts, dimensions, measures, modifiers, funnels, experiments and
  entities' axes, `min_group`, the stored entries of a metric or a field in its own extension (checked before they
  replace the core's), and a control's query (a single SELECT checked against the same list of functions and
  constructs, with only `{table}` placeholders or CTE names as tables). What passes is kept, its SQL written back
  canonically by sqlglot (comments and the document's text dropped); what does not is left out with a note that names
  it (`measure mrr: expr: the function READ_TEXT ...; left out`). An entry that reads a left-out part goes with it, and
  an entry that only fails because a part was left out is left out with a note too. `extends`, `map` and `except` are
  not read from an untrusted extension at all: they would read files from the machine. An exported document keeps its
  entity, windows, modifiers, funnels, controls and saved requests without `--trust`, and a document whose extension
  has a hostile key keeps the parts that passed.

With `trust=True` the document is read as a model file is: its SQL as written, its extension whole, as before. A document this library exported is the usual case. Either way:

- the document may hold at most `MAX_NODES` (1 000 000) values with its YAML aliases expanded, and may not refer to
  itself: an alias bomb of 631 bytes took 2.4 s and 52 MB, ten times more per line; JSON has no aliases;
- names become the model's names through `ident` (letters, digits, underscores), texts reach the YAML through
  `yaml.safe_dump` (quoted), and the comments at the top of the YAML (the notes, and a legacy physical table that is
  not a table's name) have line breaks and other control characters escaped (`\n`), so nothing in the document adds a
  key to the written model;
- the notes are printable text (a document's name cannot send escape codes to a terminal).

The physical table of a dataset whose source is not its name is the model's `source:` key now (tables and facts; a
role reads its table's source); `Imported.tables` is empty for such a document and remains only for a trusted
document whose source is not a table's name (a query), which a model cannot hold.

## Decisions

1. **One vendor token, `MARATUS`**, at the model and on each metric; to be renamed with the library and
   registered in `extensions/vendors.md` when the library is public.
2. **The extension holds sections whole**, not translated into a schema of their own: its `format` number says how to
   read it, and a document written by this library and read back is the model it came from.
3. **The core wins over the extension when they disagree**, entry by entry, with a note (above).
4. **Refuse rather than approximate** where a number would change (`STDDEV_POP` is not `stddev`); read the approximate
   aggregates as exact ones with a note, since the exact answer is the one they approximate.
5. **`DUCKDB` as a dialect token** for expressions outside the portable language; the specification accepts any
   non-empty string, the registry does not list it yet.

## What to propose to the specification

The gaps above are where measures with context live; each would make a document carry its meaning instead of an
extension:

1. **An entity and life windows**: a dataset declared as the entity, a fact's link to
   it, and a metric that counts within N days of the entity's start (`revenue` in the first 7 days of a customer's life).
2. **Mature cohorts**: a cohort's metric is not shown before the window closed for all of it (today: silently low).
3. **Trims and caps**: a metric over the rows of each group with the top or bottom share left out or capped, as a
   modifier a query applies, not a copy of the metric (semantic filters, #5).
4. **States and intervals**: a dataset of intervals (from, to) and metrics read on days (count, sum at the day's end,
   on average), which a plain aggregate of rows is not.
5. **A date per metric**: a metric following another date of its dataset (`refunded_at` rather than `ordered_at`),
   and a conformed time dimension across datasets (universal calendars, #44; a date spine, #47).
6. **Nested metrics**: an aggregate over values per entity, field or period (the median of customers' revenue).
7. **Verified queries with their answer** (#82): our controls, a query and the same rows written by hand.
8. **A registered DuckDB dialect token.**

## Decisions

6. **A dataset without a time field of its own is an undated fact**, with a note that gives `--date` or a view as the
   advice (and names a date table it joins); a date through a join is not built in the engine, so taking the date
   table's column as the fact's date would be a lie.
7. **A self-relationship or a second relationship to one dataset makes a role** named after the relationship, with a
   note that says so; composite keys and composite relationships are stated and not read.
8. **The extension is read untrusted key by key**: the parts whose SQL passes the same list are kept in canonical SQL,
   the rest are left out with a note naming them; `extends`, `map` and `except` are never read untrusted.

## Not done

- A date for a fact through a join to another table (the day of a date table as the fact's own date): the same limitation
  as MetricFlow; the fact is imported undated, with its join to the date table read for breakdowns, and `--date` or a
  view dates it.
- A model key for a physical query (not a table's name): `Imported.tables` holds it only for a trusted document and in
  Python; a model reads a view or `Engine(tables={...})` instead.

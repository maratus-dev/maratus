# Reference: every key of a model and a request

A model is a YAML file and a request is a mapping (JSON from a client). This page lists every key either one takes.
A model with a key not listed here is refused when it is loaded, with the keys it takes. A request with one is refused
when it is compiled. What the numbers mean in every corner is in SEMANTICS.md; [the tour](tour.md) shows the main features at work.
`tests/test_reference.py` holds this page to the code: a key added there and not described here fails the tests.

## The core, and what is experimental

The library is early, and any name in it may still change. The **core** is what we expect to keep as it is: tables, facts, dimensions and
measures, filters and modifiers, cohorts and life windows, trims, states, totals, notes, the seven databases. What is newer, or
serves fewer models, is **experimental**: its keys, its columns, its defaults or the whole of it may change between two versions, and
the changelog is where that is said. The word is about the shape and not about the numbers: SEMANTICS.md says what they mean and the tests
count them a second way, as they do the core's. Pin the version (`==`) where you build on one of these:

| what is experimental | its keys and commands | page |
|---|---|---|
| forecasts | `forecast`, `forecast_low`, `forecast_high`, `backtest_mase`, `backtest_mae`, `backtest_mape` in a formula | [formulas](formulas.md) |
| a sample of the entities | `sample` of a request, `samples` of a model, `sample_by` of a fact | [statistics](statistics.md#a-sample-of-the-entities) |
| intervals by a bootstrap | `intervals: {bootstrap: 200}` | [statistics](statistics.md#is-it-noise) |
| rollups | `rollups` of a model, the commands `rollup-sql` and `suggest-rollups` | [rollups](rollups.md) |
| packs | a pack's name in `extends`, the command `pack`, the packs' own measures | [tables](tables.md#packs-a-model-built-on-another) |
| Apache Ossie documents | the command `osi`, the module `maratus.osi` | [imports](imports.md#apache-ossie-models) |
| feature tables and series | `Engine.features`, `Engine.series`, `dates` of a saved request | [features](features.md) |

## A model

`Engine.from_file(path, ...)` reads it from a YAML file, `Engine.from_text(text, ...)` from the YAML itself and `Engine.from_dict(model, ...)` from a
Python dict of the same keys; the other arguments are the same (`tables`, `con`, `dialect` ...). Without a file, an `extends` of a file is looked for in
the current folder.

### model

The top level of the file.

| key | value | meaning |
|---|---|---|
| `extends` | pack name or file, or a list of them | the model this one is built on: a pack of the library (`shop`, `subscriptions`, `acquisition`) or a model file (`base.yaml`, relative to this file); a later one in a list wins; this file's entries are merged into it key by key (mappings merge, lists and values are replaced) |
| `map` | `table` or `table.column` → name or SQL | the base's tables and columns as this model's tables call them: `orders: my_orders`, `orders.amount: total_cents / 100.0`; a column read as a key or the entity's anchor maps to a column name; what is not mapped stays as the base writes it |
| `except` | section → list of names | entries of the base left out, before this file's own are merged in: `{measures: [aov], dimensions: [country]}` (an entry left out and written again is replaced whole) |
| `name` | text | the model's name, shown by the catalog and the MCP server; `model` when absent |
| `min_group` | SQL condition over measures | rows of a breakdown where it fails (`buyers >= 30`) are merged into one row flagged `is_other`, its measures counted again over the merged rows; dimensions and stages are merged, a calendar key, a cohort key or a step of life never (one `is_other` row per month); only in a request that reads a fact its measures are on |
| `watermark` | true or false | true: every fact without its own `watermark` is read up to the day of its latest row (`watermark: true` on each), where that comes before as_of: "as_of at the end of the data", read in the statement; false when absent |
| `as_of_lag` | whole number of days | a request without `as_of` is answered as of today minus this; 1 when absent (today is not complete), more when data arrives later |
| `timezone` | IANA zone name | the zone whose wall clock the columns that hold instants (a table's `zoned`) are read by: their days, hours, the period cut, life windows and as_of are those of `Europe/Berlin`; today is the day there; UTC when absent (today the machine's date); a bare offset (`+03:00`) is refused; columns without a zone are read as they are |
| `tables` | name → table | tables that dimensions are on and facts join to, with their keys |
| `entity` | mapping | whose life is counted: cohorts, life windows, trims and per-entity measures need it |
| `entities` | name → entity | other entities a request may pick by `entity` instead of the one above (`users: {table: users, key: user_id, anchor: joined_on}` beside organisations): each with the keys of `entity` below. Their cohorts, life windows, steps, trims and values per entity are then counted (SEMANTICS section 2); a table holds one entity |
| `facts` | name → fact | tables of dated rows that measures count |
| `dimensions` | name → dimension | what a measure can be broken down and filtered by |
| `measures` | name → measure | base, derived and nested measures |
| `funnels` | name → funnel | steps in order within a time limit; each step is a measure `funnel.step` |
| `modifiers` | name → modifier | context a request adds to a measure: `revenue@paid` |
| `controls` | name → control | requests checked against SQL written by hand or rows known from elsewhere (`reconcile`) |
| `saved` | name → saved request | requests `materialize` writes out after every load: views, tables, .xlsx or Parquet files |
| `rollups` | name → rollup | pre-aggregated tables of additive measures that the engine reads instead of the rows where they give the same numbers |
| `samples` | name → sample | samples of the entities kept in tables, which a request with `sample` reads instead of the facts |
| `parameters` | name → parameter | values a request chooses in its `filters` (the report currency), read where the model says, as literals |
| `calendar` | mapping | how dates fall into periods: the first day of the week, a fiscal year, a retail calendar of whole weeks; weeks from Monday and no fiscal or retail periods when absent |
| `experiments` | name → experiment | A/B tests: who was exposed to which variant when; a request with `experiment` reads one (docs/design/experiments.md) |
| `units` | name → unit | what holds for every measure in a unit: `{EUR: {round: 2}}`, the decimal places money is given with |

### calendar

The model's calendar (docs/design/calendars.md). It decides where `week` starts, and adds the keys `fiscal_quarter`,
`fiscal_year` (with `fiscal_year_start`) and `retail_week`, `retail_month`, `retail_quarter`, `retail_year` (with
`retail`) to `by`, with their `cohort_` and `stage_` keys; the same names are units of a relative `period`, of
`shift(n, unit)`, `last(n, unit)` and `to_date(unit)`. A key's value is the first day of its period, as for `month`. The answer
names a fiscal or retail period beside its first day (the column's `labels`, the text table, the Excel cell), and a filter takes
the name too: `FY2027`, `FY2027-Q1`; `2026`, `2026 Q2`, `2026 P04` (the fourth month), `2026 P04 W2` (its second week).

| key | value | meaning |
|---|---|---|
| `week_start` | a day of the week (`sunday`) | the first day of `week` (and of `week` in `shift`, `last`, `to_date`, relative periods and the spine of `fill`); `monday` when absent (Looker's `week_start_day`) |
| `fiscal_year_start` | a month: its name (`april`) or number (`4`) | the first month of the fiscal year: `fiscal_year` starts on its first day, `fiscal_quarter` every three months from it (Looker's `fiscal_month_offset`, Tableau's fiscal year start); the fiscal keys are refused without it. A shift by a fiscal quarter or year moves the date by 3 or 12 months |
| `retail` | retail calendar (below) | a calendar of whole weeks (the NRF's 4-5-4); the retail keys are refused without it |
| `year_named` | `end` or `start` | which calendar year names a fiscal and a retail year in their labels: the one it ends in, or starts in. The year from February 2026 to January 2027 is `FY2027` by its end (as Power BI's and dbt's examples), `FY2026` by its start (as Looker). When absent, `end` for a fiscal year, `start` for a retail one (the NRF's retail year 2026 starts in February 2026) |

### retail calendar

`calendar.retail`: years of 52 or 53 whole weeks (DAX's week-based calendars, SQLBI's 4-4-5 / 4-5-4 / 5-4-4), four
quarters of 13 weeks each, a quarter in three months of `weeks` weeks; the 53rd week of a long year is in its last month.

| key | value | meaning |
|---|---|---|
| `weeks` | `4-4-5`, `4-5-4` or `5-4-4` | the weeks of the three months of a quarter; `4-5-4` when absent (the NRF's) |
| `year_end` | a month: its name or number | the month the year ends in; `january` when absent (the NRF's year runs from February) |
| `week_start` | a day of the week | the first day of the retail weeks; `sunday` when absent (the NRF's); `week` follows `calendar.week_start`, not this |
| `year_ends` | `nearest` (default) or `last` | the year ends with the week that ends nearest the last day of `year_end` (the NRF's: the Saturday nearest 31 January), or with the last week that ends in `year_end` |

### table

An entry of `tables`. A table needs one when something joins to it (the entry gives its key), when it is a role, or when
it joins other tables; the tables of facts and of the entity are known without one. A fact reaches its own table, the
tables of its `joins`, the entity's row and, from each table it reaches, the tables of that table's `joins`, through any
number of tables (order -> campaign -> agency). A table reached in two ways, or again on the way (a circle), is refused
when the model is loaded: declare a role for one of them.

| key | value | meaning |
|---|---|---|
| `key` | column | the table's unique key, which facts and the entity join by; on a fact's table, the key of its rows (`orders: {key: order_id}`), which `check` and the contracts hold unique and `difference_rows` tells rows apart by. One column: of two that tell the rows apart only together, one is made in `columns`, on both sides of a join (docs/design/composite-keys.md) |
| `bridge` | column, or `{column, weight}` | instead of `key`: a bridge, several rows per value of this column (a product's categories, a customer's segments); a dimension reached through it has several values per row of a fact, which is counted once in the row of each, and once in a total (a state's row held on a day, a funnel's key by its start's values the same way). With `weight` the bridge is weighted: a row's share is the value of that column (the weights of each key add up to 1, checked by the data profile and `check`); additive measures (`sum`, `count`) are multiplied by it, the members add up to the total, and a note says `ALLOCATED`; when the weighted dimension is only filtered and not among the keys of the measure's rows, `count_distinct`, `median`, `quantile`, `min` and `max` count each row with a passing member once with no weight (the note says `WHOLE_ROWS`), `avg` and `stddev` stay refused with a formula of a sum and a count to write instead, and when the weighted dimension is among the keys (`by`, `per`) all except `sum` and `count` are refused |
| `table` | table name | makes this entry a role: the same physical table under another name, joined by another column (`acq_campaigns: {table: campaigns, key: campaign_id}`); a role joins only what its own entry says |
| `source` | table name | the physical table this table reads, when it is not the model's own name: one to three parts, each an identifier (`orders`, `sales.orders`, `lake.sales.orders`) or a name in double quotes, as in SQL (`'"Sales 2024"'`, `'main."Sales 2024"'`; no dot or slash inside), quoted by the dialect in every statement the engine writes; never a query, a function or a path. Joins, the data profile, `check`, `check_keys`, contracts, `rollup_sql`, invariants, reconcile and imported models read it; a role reads the source of its table |
| `hierarchy` | `{parent}` or `{closure, node, ancestor}` | on a role (`managers: {table: employees, key: employee_id, hierarchy: {parent: manager_id}}`): the role is every node above a row's node, itself included, at any depth, so its dimensions are the value with everyone under each (below) |
| `joins` | table → column | tables this one reaches: its column that holds their key (`campaigns: {key: campaign_id, joins: {agencies: agency_id}}`); on a fact's table, they are joins of every fact on it |
| `columns` | name → SQL over the row | columns the model gives the rows of the table: one of the database whose name is no plain word (`{client_id: '"Client ID"'}`), or a value made of others (`{line_id: "order_id \|\| '-' \|\| line"}`). A key, a join, a date, an entity, `row_number`, `pairs`, a dimension and a measure then name it as any column. It reads the row's own columns alone (no `{dimension}`, no aggregate, not another of `columns`, no column of `zoned` but to rename it), and its name is one the table does not have (`check` looks). A role reads those of its table; a table of `groups`, a `union` and a table given by `sql` name their own |
| `groups` | `{of, per, columns, where, order}` (below) | a table the engine makes from a fact's rows, one row per value of `per`, instead of a table built upstream (LookML's native derived table): an incident of its log, a customer of the purchases. Its key is `by`; it takes `joins` and `orphans` besides |
| `union` | `{column, columns, parts}` (below) | a table that holds the rows of several tables, each with the name of its part, instead of a view built upstream (DAX's `UNION`): a log per kind of event, a table per service. It takes `key`, `bridge`, `joins` and `orphans` besides |
| `sql` | one SELECT | the table is what this query gives, for what `groups` and `union` cannot say (Cube's `sql`, LookML's derived table): `nets: {sql: "SELECT order_id, sum(amount) AS net FROM {orders} GROUP BY order_id", key: order_id}`. It reads tables of the model, each in braces (declare them in `tables`), its own WITH, and `range()`; each column has a name. It takes `key` (checked as any table's), `bridge`, `joins`, `zoned`, `missing` and `orphans` besides. **What it loses**: `as_of`, `period` and filters do not reach inside (the whole query runs for every answer, and a sum made in it holds what came after `as_of` too: `SQL_AS_OF_NOW`); `zoned` and `missing` of the tables it reads do not apply inside; it is written in DuckDB's SQL and translated, and a function only one database has works on that database alone; a `map` cannot rename columns it reads; a document of another tool read untrusted never brings one in |
| `zoned` | list of columns | the columns that hold instants (TIMESTAMP WITH TIME ZONE, ClickHouse's DateTime64 with a zone): read everywhere, the model's SQL included, as their wall-clock time in the model's `timezone` (`events: {zoned: [event_time]}`), but a duration with one of them at an end (hours of an axis, a funnel's window) counts elapsed time, and so does the time between two of them in the model's SQL (`date_diff('minute', began, done)`, `done - began`), with the comparison of two; the other columns are read as they are |
| `zone` | column → SQL | columns of time that are each on a clock of their own: the zone (an IANA name) in a column of the row (`sales: {zoned: [sold_at], zone: {sold_at: tz}}`), in a table it joins, read as a dimension (`flights: {zone: {dep_at: "{origin_zone}", arr_at: "{dest_zone}"}}`), SQL over them, or one zone for every row in quotes (`"'Asia/Tokyo'"`). A column also in `zoned` holds instants; another holds the time the clock of its place showed. Its day, hour, `period` and `as_of` are those of that clock, whatever `timezone` says; `date_diff` in hours or finer, a difference (`arr_at - dep_at`) and a comparison of two such columns (or of one and a `zoned` one) are of the moments, as are the order of the rows, sessions, funnels and hours of life. A row whose zone is empty has no day when the column holds instants, and no moment when it holds a wall clock. Not on the entity's table, a role, a table the engine makes from a fact, nor for `from` and `to`; a value of `previous` or `next` that is such a column is a moment too ([why](design/row-zones.md)) |
| `missing` | column → a value or a list | the values of a column that mean there is no answer, as the column holds them: numbers, texts, dates (`answers: {missing: {spend: [-88, -99], note: "N/A"}}`). The column is empty where it holds one, wherever the model's SQL reads it: measures, conditions, dimensions, through each role of the table. `count` of the column (`{agg: count, expr: spend}`, in a request `define: {answered: {agg: count, of: spend, fact: answers}}` over a dimension `spend`) is the number of valid answers. Naming a code in a filter or a comparison is refused (`{"empty": true}` and `IS NULL` give those rows). A `CASE` with an `ELSE` answers for the rows without an answer too: ask for them first (`CASE WHEN level IS NULL THEN NULL WHEN level >= 3 THEN 'yes' ELSE 'no' END`; a note says where a text does not). Not for a key, an anchor or a date named alone, nor on a role (write it on its table). A column whose codes must be told apart (not asked, not answered) is left out of it |
| `private` | list of columns | columns no request may read (e-mails, names, tokens): in no answer, filter, breakdown, value list, row behind a cell, feature table, profile or error, and not named over MCP. A dimension, a measure or a condition whose SQL reads one is refused when the model is loaded; it may be counted (`count`, `count_distinct`), joined by, be an entity's key, and be asked whether it is there (`email IS NOT NULL`). What is made of it (`columns`, `groups`, `union`, `sql`, a session's key) or joined to it is private too. Added to the list of a model it `extends`. A guard against a leak through a request, not the database's rights ([design](design/private-columns.md)) |
| `orphans` | `warn`, `fail`, `accept` | what the contract `rows of F find T` (`contracts`) says of rows that point to no row of this table: `warn` (the default: they form the empty group of its dimensions), `fail` (they must not happen), `accept` (they are expected: the contract passes, with its numbers and a note; and answers count none, no `ORPHAN_ROWS`); dbt's `relationships` test, per table |

### table bridge

An entry of a `bridge` written as a mapping: a weighted bridge, instead of the plain column. Each row of the bridge table carries the share of the fact row it gives to its value.

| key | value | meaning |
|---|---|---|
| `column` | column | the column of the bridge table that a row of the fact joins by (product_id: each row of `product_categories` has one) |
| `weight` | column | the column of the bridge table with each row's share of the fact row; for each value of `column` the shares add up to 1 (within 1e-6), checked by the data profile and `check`; a row of the fact whose key has no row in the bridge is counted whole (weight 1), and a total counts each fact row once |

### table groups

A table made of the groups of a fact's rows: `incidents: {groups: {of: log, per: number, order: [version, changed_at], columns: {opened: {agg: min, expr:
changed_at}, state: {agg: last}}}}`. It is read as any table: by dimensions (`table: incidents`), by the `joins` of the facts that hold its key, as the
`entity`'s table (its `anchor` a column of it), as the table of a fact dated by one of its columns. The rows grouped are those known on the request's
`as_of`, so an answer for a past day never reads a later row; the request's `period` and filters do not change the groups. Not built: a rollup or a stored
sample that reads one, groups of a fact with `versions`.

| key | value | meaning |
|---|---|---|
| `of` | fact | the fact whose rows are grouped: one of dated rows or of intervals (not of changes), on the database's table or on another table of groups |
| `per` | column, `{dimension}` or list | the column of the fact's table a row is made per value of (the table's key; a `{dimension}` of a table its rows join gives a column of its name: `persons: {groups: {of: orders, per: "{person}", ...}}` has the key `person`), or several together (then nothing joins to the table by one column, and a fact may still read it); a row without a value of one is in no group |
| `columns` | name → `{agg, expr, where}` (below) | the table's other columns |
| `where` | SQL | the fact's rows that are grouped, a condition over the columns of its table (all of them when absent) |
| `order` | column or list | the order of a group's rows for `first` and `last`: columns of the fact's table, or SQL on a row, each maybe followed by `desc` (`[version, changed_at]`); the fact's date, then its `time`, then its `ties`, when absent |

### table groups column

| key | value | meaning |
|---|---|---|
| `agg` | `first`, `last`, `min`, `max`, `sum`, `count`, `count_distinct`, `end` | the value of the group's first (last) row that has one, in the `order`, of rows it leaves together the smallest (largest) value; or an aggregate over its rows. A sum is rounded to 6 decimal places. `end`, of a fact of intervals: the latest `to` (`last_day`) of its rows, empty while one of them still holds on the request's `as_of` (`max` would pass over it, and is refused) |
| `expr` | SQL | what is aggregated, over the columns of the fact's table and the values its rows have of the rows before them (`previous`, `counters`, `row_number`); the column's own name when absent, for `count` the rows |
| `where` | SQL | only the group's rows that pass this condition: the last resolution is `{agg: max, expr: changed_at, where: "state = 'Resolved'"}`; a group without one has 0 in a sum or a count, else an empty value |
| `skip_empty` | true or false | of `first` and `last`; true when absent: the first (last) row that has a value, past the rows where it is empty (the first known priority), as a first or last value (`take`) reads it; false: the value of the first (last) row, empty when it has none (the group an incident was opened in, with `missing: {assignment_group: "?"}`). The same word on a value of `previous` has the other default: that one is the row beside, and a step from a known group to an unknown one is a step |

### table union

The rows of several tables as one table: `trips: {union: {column: service, columns: [picked, fare, tip], parts: {yellow: {table: yellow_trips, columns: {picked:
pickup_at}}, green: {table: green_trips, columns: {picked: lpep_pickup, tip: null}}}}}`. A fact on it (`trips: {table: trips, date: picked}`) counts a
customer of two of the tables once, and finds the first row, the row before and the steps of a funnel across them. Rows that repeat are kept (`UNION ALL`).
The columns of one name must have types the database puts under one another: write a `CAST` where they differ.

| key | value | meaning |
|---|---|---|
| `column` | name | the column that holds the name of the part a row comes from (`source` when absent) |
| `columns` | list of names | the table's other columns, those each part gives a value for |
| `parts` | name → `{table, columns, where}` (below) | the parts, two or more; the name is the value of `column` on their rows |

### table union part

| key | value | meaning |
|---|---|---|
| `table` | table name | the table whose rows these are: one of the database or of the model (its `source` and `zoned` are read), a table of groups or another union too; the part's name when absent |
| `columns` | column of the union → SQL or `null` | what the part gives for a column: SQL over its table's columns, `null` for one it has no value of (empty, not 0); the column of the same name in its table when absent |
| `where` | SQL | only the table's rows that pass this condition |

### table hierarchy

A tree of any depth: people and their managers, a chart of accounts, categories in categories. The role is a bridge the
engine makes from the pairs of a node and each node above it, itself included: a row of a fact is counted once in the row
of each node above its own, and once in a total. `by: [employees__name]` (the table's own row) is a node's own value,
`by: [managers__name]` its value with everyone under it.

| key | value | meaning |
|---|---|---|
| `parent` | column | the column of the role's table with the key of the node above (`manager_id`); empty, or the node's own key: a root; a key that no row has: taken as a root, and the answer says so |
| `closure` | table name | instead of `parent`: a ready table of pairs, a row per node and node above it, itself included; a pair written twice counts once |
| `node` | column | the closure's column with the node |
| `ancestor` | column | the closure's column with a node above it, or itself |
| `distance` | column | the closure's column with the steps between them (0: itself), when it has one; without it, counted from the pairs |
| `max_levels` | whole number, 2 to 1000 | with `parent`, the deepest level read; 100 when absent. A way up that is longer, or a circle, ends there, and the answer says `HIERARCHY_BROKEN` |

Every hierarchy has three dimensions of its own, numbers: `managers__depth`, the level of the node named in the row (1 a root, 2 the
nodes right under one, DAX's `PATHLENGTH`; empty when its way up reaches no root); `managers__distance`, the steps from the row's node
up to that node (0 the node's own rows, 1 its direct reports'); `managers__is_leaf`, 1 when no node is under it, else 0.

### entity

| key | value | meaning |
|---|---|---|
| `table` | table name | the table with one row per entity (customers) |
| `key` | column | its key |
| `anchor` | date column, or a name of `anchors` | the day each entity's life starts (the first order); its cohort. The default when a request names no `anchor`. Absent: the entity has no life (a survey's respondents): distinct counts, nested measures, trims, intervals, samples and dimensions from measures work, and what reads a life (life windows, cohorts, steps of life, stages) is refused; `anchors` and `steps` need it |
| `anchors` | name → date column | other days a life can start (sign-up, subscription start), columns of the entity table; a request picks one with `anchor`. One name per column |
| `joins` | table → column | attributes of the entity kept in other tables: the entity's column that holds their key; the joins of the entity's table, which go on through the joins of those tables |
| `steps` | name → days or brackets | steps of life of the model's own, named `life_…`, next to the built-in `life_day` … `life_quarter` and `life_calendar_month` … `life_calendar_year`: a number of days in a step (`life_fortnight: 14`, steps 0, 1, 2…), or brackets of days of life (`life_bracket: [0, 1-6, 7-29, 30+]`: a day, days a-b, the last one open with `+`), each named by its first day and read by its label (`1-6`, `30+`: the column's `labels` in an answer, the Excel cell, the catalog's `steps`, `describe`); a day in no bracket is left out |
| `axes` | name → axis (below), or → a column | second time axes of the entity: `course: {since: course_start}` adds the keys `course_day` and `course_week` to `by`, a row's whole days (weeks) since that date of its entity, 0 on it and negative before it; `course: course_start` is the same |
| `present` | a fact of intervals with `entity` | presence for `@same_entities` is read from this state fact (open or closed per period): an entity is present in a period when a row of the fact is in force on a day of it, instead of a row of the measure's own fact (`present: subscriptions`) |
| `hash` | column | the column of the entity's table that holds the first 8 hex digits of the md5 of its key as text (`substr(md5(CAST(user_id AS VARCHAR)), 1, 8)`), computed when the table is loaded: a request with `sample` reads it instead of computing it for every entity; `check` compares it with the key's |

### axis

An entry of `entity.axes`: where a row lies in time relative to a date of its entity (Looker's duration dimension
group), a key of `by` named `<axis>_<unit>`. Not a life: no cohort is needed, a row before the date is on a negative
step, nothing is left out for being young. A row of a fact without an entity, or of an entity without the date, has
an empty key. Its keys go in `filters` and `@ignore(...)` too (whole numbers: `{"course_week": {"between": [-3, 0]}}`),
and `fill` adds the values between the smallest and the largest found (and every value of a filter bounded on both
sides). A state by a key of an axis in days or weeks reads each entity on its own days of each step it has lived by
`as_of` (an entity without the date: in the empty row, read as without the key); a filter on a key of the axis goes
with that key (or a finer one of the same axis) in `by`.

| key | value | meaning |
|---|---|---|
| `since` | column or SQL of the entity table, or a name of `anchors` | the date or time the axis counts from (a course's start, an admission); a row whose entity the table does not hold has none, also under SQL that fills an empty one (`coalesce(started, DATE '2026-01-01')`) |
| `units` | list of `hour`, `day`, `week` | the keys made, `[day, week]` when absent: `day`, the days between the row's date and that date (time of day dropped, as a day of life); `week`, those days divided by 7 and floored (week -1 is days -7..-1); `hour`, the whole hours from that moment to the row's time (`time`, else `date`; a date whose `time` is empty is at its midnight), floored |

### fact

| key | value | meaning |
|---|---|---|
| `table` | table name | the table of rows; the fact's own name when absent |
| `date` | date or timestamp column, SQL, or `{dimension}` | the date of a row: `period`, calendar dimensions and days of life use it; a `{dimension}` of a table the row joins is that row's value (`items: {date: "{order_date}"}`: a line has the date of its order; a line without its order has none), alone or in SQL, which `dates`, `time`, `from`, `to` and `last_day` take too (SEMANTICS section 1, columns through joins); a period then cuts the joined table, not the fact's own files; SQL over the fact's own columns as `from` is (`coalesce(resolved_at, updated_at)`), which no index, partition or file statistics can cut by, so on a huge table a column computed upstream is faster. A fact with neither `date` nor `from` has rows on no day (a list of accounts, of item versions): a request without `period` and `cohort` counts them all whatever `as_of`; a period, `cohort`, a calendar key, a part of a date, a cohort key, a step of life, a stage or an axis key has no link to it (empty, note `NO_LINK`); a life window, a shift, a window over dates, `before` and `after` on its measures are refused, and so are `time`, `dates`, `previous`, `next`, `ties`, `row_number`, `watermark`, `loaded_at`, `freshness`, `needs_period`, a funnel, a first or last value or a rollup of it, a dimension from a measure of it with a `period`, and a dimension of a state read on its rows (docs/design/undated-facts.md) |
| `dates` | name → date column or SQL | other dates of a row (`refunded: refunded_on`, `closed: "coalesce(refunded_on, delivered_on)"`) that a measure may follow instead of `date` (its `date`): DAX's inactive relationship that `USERELATIONSHIP` turns on, MetricFlow's `agg_time_dimension`; not on a fact of intervals |
| `from` | date or timestamp column, or SQL | instead of `date`: a fact of intervals, whose row holds from this moment until its end (a job, a subscription, a stay, a balance); SQL over the fact's table as `to` is (`greatest(registered_at, TIMESTAMP '2018-10-01')`), its earliest value the data start unless `observed_from` says another |
| `to` | date or timestamp column, or SQL | the first moment the row no longer holds, `[from, to)`; empty: still open |
| `last_day` | date column, or SQL | instead of `to`: the last day the row holds |
| `until_next` | column | instead of `to`: the row holds until the next row (by `from`, then `time`) with the same value of this column; the last one is open, and so is every row without a value of it |
| `open` | date | a value of `to` or `last_day` that also means "still open" (`9999-01-01`) |
| `latest_end` | SQL over the fact's columns, `{dimension}` for another table's | the last day a row may hold: an open row, or one that ends later, stops there (the end of a course run) |
| `observed_from` | date | the first day the fact's data is complete (a log that starts later than the rows it holds): a state is empty before it, and 0 from it where nothing holds; the day of the earliest `from` when absent |
| `time` | timestamp column, or SQL | the time of a row, which orders a funnel's steps (minutes of the day in a whole-number column order the rows of a day too, but have no hour: an answer that reads one is refused, and `check` says it; write `order_date + to_minutes(minute)`); `date` when absent (a timestamp there keeps the order within a day); a row with a date whose `time` is empty is at the midnight of its day by hours, and before every other row of its day in their order (`previous`, `next`, `take`), which may be any column that orders them (`order_id`) |
| `watermark` | true, SQL, or false | the last day of the fact's data, read in the statement (Rill's watermark, SQLBI's `DatesWithSales`): `true` is the day of its latest row (of `date`, or `from`), SQL is an aggregate over its table (`max(loaded_at) - INTERVAL 1 DAY`: the last complete day) or a constant (`DATE '2026-02-10'`, `current_date - 1`), and a column outside an aggregate is refused; where it comes before as_of, it is what as_of is for the fact in every rule: its windows, states, shifts and life windows stop there, the cells of a triangle are lived by it, `{as_of}` in a condition is that day, a forecast starts after it; its rows after it are not read and a row of the answer after it is empty for its measures (note `WATERMARK`); false: none, whatever the model's `watermark` |
| `loaded_at` | timestamp column, or SQL | the time a row was loaded, in UTC (dbt's `loaded_at_field`): the contracts tell the rows of a reported day loaded after the last run (late rows: their part of each cell, the rows themselves) and read the fact's freshness from its latest value; a request's `known_as_of` reads the rows loaded by a moment, `revision` the change since (two facts of one table give the same `loaded_at`) |
| `freshness` | `{warn_after: {count, period}, error_after: ...}` | how old the fact's latest row may be, as dbt writes it (`period`: `minute`, `hour`, `day`; one limit or both, `warn_after` the shorter): the contract `rows of F are fresh` warns past `warn_after` and fails past `error_after`; the latest row's time is `max(loaded_at)`, else the end of the last day with rows up to today |
| `needs_period` | true, or a number of days | a huge table: a request reading it must give `period` (`true`), of at most that many days (a number); refused otherwise, with the reason |
| `entity` | column, `{dimension}` or null | the column with the entity's key; without it the fact's rows are nobody's (ad spend): in a cohort and a life window (`@D30`) each is counted by its own date, in no day of life and under no trim. `null` says that this is meant, where the table has a column that looks like the entity's: else `check` and the note `ENTITY_NOT_DECLARED` ask about it. Only a written `null` says so: in a model's file `entity:` with nothing after it is a line not finished, read as no line (in a model that `extends` another, or in a file with a merge `<<`, both are `null`). In braces, a dimension of a table the rows join (`"{person}"`: a line belongs to an order, the order to a customer's row, that row to a person), as `date` takes one; a row that reaches none is of no entity |
| `entities` | name of the model's `entities` → column or `{dimension}` | the columns that hold the keys of the other entities (`{users: user_id}`); the fact is joined to the table of each by it, and without one for an entity its rows belong to none of them |
| `joins` | table → column | tables the fact reaches directly: the fact's column that holds their key; it reaches on through their `joins` |
| `previous` | name → column or SQL, or `{expr, where, skip_empty}` (below) | values of the entity's previous row (by `date`, then `time`, then `ties`) among all the fact's rows, read by its measures, and by dimensions (`from_plan: {table: events, expr: previous_plan}`), under these names: `{previous_mrr: mrr}` (SQL's LAG over the table, the dbt mrr-playbook's `previous_mrr`); empty for the entity's first row; needs `entity` or `previous_per` |
| `next` | name → column or SQL, or `{expr, where, skip_empty}` | as `previous`, values of the entity's next row (SQL's LEAD): `{next_plan: plan}`; empty for the entity's last row; a name in both is refused |
| `previous_per` | column, or a list of them | the columns whose rows `previous` and `next` go along instead of the entity's (SQL's `PARTITION BY`, DAX's `OFFSET` with `PARTITIONBY`): `previous_per: product_id` gives a product's previous price; a fact without an entity needs it for `previous`. With the fact's `date` among them (`[tail_number, flight_date]`, a date and not a time) the row beside is one of the same day, and only the days of the request are read |
| `ties` | SQL over the fact's columns, or a list of them, each maybe followed by `desc` | the order of the rows of one moment (`version`; `[version, amount desc]`), an empty value last either way, a column of instants by the instants: read after `date` and `time` by `previous`, `next`, `until_next`, by a first or last value without `ties` of its own and by a fact of `changes` without them; DAX's `ORDERBY` with several columns |
| `row_number` | name → column, or a list of them, or `{per, where}` (below) | the number of a row, from 1, among the fact's rows with the same values of the columns, by `date`, `time` and `ties`: `{nth_exposure: [user_id, campaign]}` (SQL's `ROW_NUMBER`, DAX's `ROWNUMBER` with `PARTITIONBY`); counted before any filter of a measure or a request; empty for a row without a date or one of the values. Read by measures and dimensions under its name |
| `pairs` | name → `{agg, expr, where}` (below) | what the row has of the other rows of the fact it makes pairs with: how many visits of the patient began within 72 hours of the end of this one, the next visit to another doctor, the departures a landing connects to. Read by measures and dimensions under its name; an aggregate over a condition on two rows (SQL's join of a table to itself, DAX's `EARLIER`), found before any filter of a measure or a request. Not with `ahead`, `versions`, `stored_totals`, `needs_one`; a table of groups does not read it |
| `counters` | name → `{of, reset}` | running totals read now and then (an energy meter, an odometer): under the name, how much the counter grew since the last reading of the same entity (`previous_per`) that has a value, a value of the row measures add up: `counters: {energy: {of: total_kwh, reset: restart}}`, `kwh: {fact: readings, agg: sum, expr: energy}`. `of`: the reading, a column or SQL over the fact's; `reset`, what a reading below the one before means: `restart` (the counter began again from 0), `ignore` (a wrong reading, nothing is counted there) or `refuse` (a value over one is empty). Growth over a gap is of the day the counter is seen again. The engine adds the measure `energy_falls`, how many readings are below the one before |
| `changes` | `{of, key, value, where, pick}` (below) | instead of `table` and `date` or `from`: a fact of changes, a fact of intervals the engine derives from a column of another fact's rows (dbt's snapshot with the `check` strategy): per value of `key`, a row at each moment the value seen changes, holding until the key's next change; its table has the columns `key`, `valid_from` and the values; its entity is the key when the key is the entity of `of`; it takes `joins`, `latest_end`, `observed_from`, `previous`, `next`, `previous_per`, `row_number`, `needs_period` and `watermark` besides (without it the watermark of the fact it reads: a price is known no further than the tags it is seen on; `true`, that or the day of the latest row of `of`; SQL, an aggregate over that fact's table; `false`: a value holds on up to as_of) |
| `not_null` | column or list | the columns of the fact's table that are never empty, as dbt's test of that name says it: a trim or a cap of the fact then has no note `NOT_RANKED` (nor one `per` such a column); `check` counts the empty ones and calls them a problem. It changes no number |
| `unlinked` | `empty` or `whole` | what a measure of the fact is by a dimension of the request it cannot reach: `empty` (the default; empty, the note `NO_LINK`) or `whole`, its value over all of it in each row, a filter on it not cutting it (`@total` and `@ignore` of it, DAX's date table): a calendar table's `days: {fact: days, agg: count}` is the days of the row's period by product or store too |
| `grain` | `day` (default), `week`, `month`, `quarter`, `year` (of the calendar year), or a fiscal or retail period of the model's calendar (`fiscal_year` for the budget of a year that starts in July) | the period a row stands for: a monthly statement dated on the 1st has `grain: month`. By a shorter key (`day`, `week`) or over a `period` that cuts a month its measures are empty, with a note; a month is known once it is over by `as_of` (the row of a running month is not read); a shift or a window takes whole months; a stock needs no `day` key by month; the data ends on the last day of its latest month. Not with `from`, `time` or `dates`, a funnel, a rollup or the entity's table |
| `gaps` | `zero` (default) or `empty` | what a sum or a count is in a period in which the fact has no row at all, for anybody: `zero`, nothing happened (the note `DATA_GAP` names the periods); `empty`, nothing was loaded (a service that did not report November): its measures are empty there, and so is a share of them. A group without rows in a period that has rows of others is 0 in both. A window over dates, a life window and a step of life are empty where every day they read is in a gap, and have the value of the days with rows where one is not. For a fact with a `date`; reads the fact's dates once more |
| `ahead` | true or false | the fact's rows are known before their day (a plan, a budget, bookings for later days): `as_of` does not cut them and its measures are not empty after it, while `period`, the calendar keys and the filters still cut them; a window over dates on it ends at the end of `period` and needs one; not with `from`, `dates`, `watermark` (the model's `watermark: true` leaves it out), `previous`, `next`, `loaded_at`, `freshness`, `changes`, a rollup, nor, in a request, with a life window, a cohort, a step of life, a stage or an axis key or a funnel. A nested measure over it goes over its groups after `as_of` too; a `sum` or `count` of a formula that also reads a fact known up to `as_of` needs a `period` that ends by it (SEMANTICS section 2) |
| `versions` | `{version, per, lines, values, default}` (below) | the fact holds several publications of a record (a budget adopted and modified, a statement restated, forecasts of one month): a measure reads one version of each, never their sum. Not with `from`, `changes`, `previous`, `next`; no funnel, first or last value or rollup over it |
| `stored_totals` | column → value, a list of values, or `{values, default}` (below) | the rows where the column has the value are totals of the fact's other rows (`{grade: All Grades}`): a measure never adds them to the others. By the column its rows are the parts; not named, the total is read (or the parts, `default: parts`). Not with `from`, `changes`, `previous`, `next`, `row_number`, `counters`, `sessions`; no groups, funnel, first or last value or rollup over the fact |
| `needs_one` | column or list | the column tells kinds of rows apart (`measure_name`, a month's figure and the year's to date): a measure reads one value of it, by a filter or a condition, or each on a row of its own by it; any other request is refused, one with total rows over it too. LookML's `always_filter`. Not with the keys `stored_totals` is not with |
| `sessions` | name → pause, or `{pause, per, where, cut}` (below) | a column the engine adds to the fact's table, the key of the session a row is in: rows of one user no more than the pause apart (`visit: 30 minutes`), as Mixpanel and Amplitude make sessions; of a fact of intervals its episodes, rows that overlap, touch or start no more than the pause after the latest end (`stay: 1 day`). Not with `changes`, `until_next`, `latest_end`, `versions`; no stored sample |
| `sample_by` | `hash(column)` | the table's own sampling key on ClickHouse (`SAMPLE BY intHash32(user_id)`), a hash of the fact's entity: `intHash32`, `cityHash64`, `xxHash64`, `sipHash64`, `murmurHash3_32` ...; there a request with `sample` reads only that part of the table, and every fact is cut by the same hash (one for the whole model). Another sample of the entities than on the other databases, which ignore the key: a note says so |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `survey` | `{weight, replicates, method, factor, waves}` (below), or a list of them | the rows are a survey's respondents: the weight each stands for and the replicate weights of the sample design, from which `intervals` takes the margin of a weighted sum, share or ratio. Not with `from`, `changes`, `versions` |

### fact neighbour

A value of `previous` or `next` with more than its SQL: `last_weight: {expr: weight, skip_empty: true}`.

| key | value | meaning |
|---|---|---|
| `expr` | column or SQL | the value, read in the row before (after) |
| `where` | SQL, with `{dimension}`s of the fact's table and of those it joins | the value of the nearest row before (after) for which it is true: `next_emergency: {expr: arrived, where: "class = 'emergency'"}` (SQL's `LAG` over a CASE with `IGNORE NULLS`, DAX's `OFFSET` over a filtered table); empty when no row fits, and when the value is empty on the nearest that does. About that row alone; a condition on the two rows is a measure's: `where: "next_emergency < left_at + INTERVAL 72 HOUR"`, the hours between them `expr: "(epoch(next_emergency) - epoch(left_at)) / 3600.0"` |
| `skip_empty` | true or false | true: the value of the nearest row before (after) that has one (and fits `where`), past the rows where it is empty (the last known weight; SQL's `LAG ... IGNORE NULLS`); false when absent: the row beside, whatever it holds |

The SQL may read a `row_number` of the same fact, the number of the row beside: `answers_before: {expr: "CASE WHEN kind = 'answer' THEN nth END", skip_empty: true}` with
`row_number: {nth: [user_id, kind]}` is how many answers the user had given before the row (empty before the first).

### fact row number

A value of `row_number` with a condition: `nth_paid: {per: user_id, where: "status = 'paid'"}`. The rows that fit are numbered among themselves; the others have no number.

| key | value | meaning |
|---|---|---|
| `per` | column or `{dimension}`, or a list of them | the rows with the same values of them are numbered together |
| `where` | SQL, with `{dimension}`s of the fact's table and of those it joins | which rows are numbered |

### fact pair

A value of `pairs`: `soon: {agg: count, where: "patient = this.patient AND came >= this.left_at AND came < this.left_at + INTERVAL 72 HOUR"}` (SEMANTICS section 1,
docs/design/pairs-of-rows.md).

| key | value | meaning |
|---|---|---|
| `agg` | `count`, `sum`, `min`, `max`, `first`, `last` | of the other rows that make a pair with the row: how many (0 when none), the sum, the least, the greatest of `expr`, or its value on the first or the last of them by date, `time` and `ties` (each empty when none) |
| `expr` | column or SQL | the value of the other row, over its own columns; not with `count` |
| `where` | SQL over the two rows | which other rows make a pair: a plain column is the other row's, `this.column` the row's own. It holds an equality of the two (`patient = this.patient`) among its parts joined by AND; the row itself is left out by the table's `key`, and without one the condition must not hold between a row and itself (`visit <> this.visit`, `came > this.came`) |

### fact sessions

An entry of a fact's `sessions`: `hits: {date: at, entity: user_id, sessions: {visit: 30 minutes}, joins: {visits: visit}}` (SEMANTICS section 1,
docs/design/sessions.md). The number of sessions is `{agg: count_distinct, expr: visit}`; what each has is a table of groups by it, `visits: {groups: {of: hits, per:
visit, columns: {started: {agg: min, expr: at}, landing: {agg: first, expr: page}}}}`, and a fact on that table counts each once, on the day it started. The
request's period and filters never cut a session in two.

Of a fact of intervals a session is an **episode**, a stay with its transfers or a subscription with its renewals: `stays: {from: admitted, to: discharged, entity: patient, sessions:
{episode: 1 day}}`. Its table of groups says when it ends by `{agg: end}`, and a fact on that table holds as the episode does:

```yaml
tables:
  episodes: {groups: {of: stays, per: episode, columns: {patient: {agg: min}, started: {agg: min, expr: admitted}, ended: {agg: end}}}}
facts:
  episodes: {table: episodes, from: started, to: ended, entity: patient}
```

| key | value | meaning |
|---|---|---|
| `pause` | `30 minutes`, `2 hours`, `1 day`; of intervals `0 days` too | the longest time between two rows of one session: exactly so long is one session, longer starts the next. The time is the fact's `time`, else its `date`, so that column holds a time of day; of a fact of intervals it is from the latest end of the rows before to `from` |
| `per` | column of the fact's table, or `{dimension}` | whose rows make sessions: a user, a device; the fact's `entity` when absent. A row without a value is in no session |
| `where` | SQL over the fact's columns | the rows that make sessions (`class = 'inpatient'`); the others are in none, and part none. All of them when absent. A `where` of the table of groups comes later: it leaves rows out of sessions already made |
| `cut` | `day` | a session ends at midnight too (as Mixpanel's do); without it a session goes on over midnight. Not of a fact of intervals |

### fact stored total

The rows of a published table that are totals of its other rows: `stored_totals: {grade: All Grades, revenue_category: {values: TOTAL REVENUES, default: parts}}`
(SEMANTICS section 1, "Rows of several kinds"). A request reads the total row by a filter on the column (`{"grade": ["All Grades"]}`); the note `STORED_TOTALS` says what was read.

| key | value | meaning |
|---|---|---|
| `values` | value or list | the values of the column in the rows that are totals; every other row, one without a value too, is a part. Several (a district and a city above the schools): each is read only when a condition names it |
| `default` | `total` or `parts` | what a measure that does not name the column reads: the total row (the default with one value: the publisher's own number, which may hold more than the parts published, and the only one right for a distinct count or an average), or the parts added up (the default with several values, and for a table whose totals are not always there) |

### fact versions

The value of a fact's `versions`: `budget: {date: month, versions: {version: published, per: [month, account]}}` (SEMANTICS section 1, docs/design/versions.md).

| key | value | meaning |
|---|---|---|
| `version` | column, SQL or list | what tells the versions of a record apart (a column of the fact's table, or SQL over them: `CAST(strptime(label, '%Y_%b') AS DATE)` where the names do not sort by time): a publication date, a number, a name (`adopted`, `modified`); several columns are compared in their order (`[uploaded, statement]`: statements uploaded on one day); not the fact's date, which is the period the row speaks of |
| `per` | column, SQL or list | the columns (or SQL over them: `year(stated_on)`) of one record: what a publication gives anew as a whole. A budget published whole is a record of the year (`per: fiscal_year`, its rows named by `lines`): a line the last one left out is gone; with the line in `per`, the line keeps its last value |
| `lines` | column or list | the columns that tell the rows of one version of a record apart; when absent a version of a record is one row. Records with more rows than that are counted by the data profile (note `VERSION_ROWS`) and are a problem of `check` |
| `values` | list of values | the versions from the first to the last, for names (`[adopted, modified]`), of one column in `version`; the order of the values themselves when absent. A value not listed is read only where a record has none that is |
| `default` | `last` or `first` | the version of each record a measure reads when a request names none (`last` when absent) |

A request reads another by `@version(first)`, `@version(previous)`, one named by a filter on a dimension over `version` (in `filters`, a modifier, a definition's `filters`),
each of them by that dimension in `by`; `x@total(published)` beside it is the version read by default over all of them.

### fact survey

The value of a fact's `survey`: `answers: {table: puf, survey: {weight: PWEIGHT, replicates: PWEIGHT1..PWEIGHT80, method: fay, factor: 0.5, waves: WEEK}}`
(SEMANTICS section 12, docs/design/survey-weights.md). A measure is weighted when it is a sum whose `expr` reads the weight: `PWEIGHT`, `HWEIGHT * spend`.

| key | value | meaning |
|---|---|---|
| `weight` | column | how many people (households) a row stands for. A list of designs has one each; an `expr` reads one of them |
| `replicates` | `W1..W80`, or a list of columns | the publisher's replicate weights, from 2 to 500 columns of the fact's table (in a file of their own: joined to it in a view). When absent, `intervals` takes the rows as independent draws and the note `SURVEY_NO_REPLICATES` says so |
| `method` | `brr`, `fay`, `jk1`, `jk2` | how they were made, which says what the sum of the squared distances is multiplied by: 1/R (also bootstrap weights), 1/(R (1 - factor)^2), (R - 1)/R, 1; required with `replicates` |
| `factor` | number from 0 to below 1 | Fay's: the part of its weight a unit left out keeps (0.5 in the US Census Bureau's surveys); with `method: fay` only, and required there |
| `waves` | column | tells samples drawn apart (a survey's waves, countries): their variances add up. When absent the rows are one sample |

### fact counter

A value of a fact's `counters`: `readings: {table: meter_log, date: read_at, previous_per: meter_id, counters: {energy: {of: total_kwh, reset: restart}}}`.

| key | value | meaning |
|---|---|---|
| `of` | column or SQL over the fact's columns | the reading, a running total; a row where it is empty is passed over |
| `reset` | `restart`, `ignore` or `refuse` | what a reading below the one before means, always said: the counter began again from 0 and the reading is what it grew by (Prometheus's `increase`); a wrong reading that adds nothing (ClickHouse's `deltaSum`); or it must not happen, and a value over one is empty |

### fact changes

The value of a fact's `changes`: `prices: {changes: {of: price_tags, key: product_id, value: price, where: "price > 0", pick: max}}`.

| key | value | meaning |
|---|---|---|
| `of` | a fact | the ordinary fact, written before this one, whose rows carry the values, read in the order of its `time` (else its `date`) |
| `key` | column of its table | whose values they are (a product, a customer); a row without one is left out |
| `value` | column, or name → SQL | the values whose change starts a row (`value: {category: "split_part(category_code, '.', 1)"}`); with several, a change of any; an empty value is a value (a change to empty starts a row) |
| `where` | SQL over its table | the rows that carry a value (`price > 0`); the others are not seen |
| `pick` | `max`, `min` or `avg` | which of a key's rows at one moment counts when they carry different values: the greatest (smallest) values, in the order written, an empty value below every other; `avg`: the mean of one number over them (empty values left out), rounded to 9 places. May be left out when the fact of `of` has `ties`: the last row of the moment in that order counts, the one whose values hold after it |

### freshness

The value of a fact's `freshness` (dbt's source freshness): `{warn_after: {count: 12, period: hour}, error_after: {count: 1, period: day}}`.

| key | value | meaning |
|---|---|---|
| `warn_after` | freshness limit (below) | the contract `rows of F are fresh` warns when the latest row is older than this |
| `error_after` | freshness limit (below) | ... and fails when it is older than this (longer than `warn_after`) |

### freshness limit

| key | value | meaning |
|---|---|---|
| `count` | whole number, 1 or more | how many periods |
| `period` | `minute`, `hour`, `day` | the unit |

### dimension

An entry of `dimensions` on a table.

| key | value | meaning |
|---|---|---|
| `table` | table name | the table the dimension is on; a fact reaches it directly, through its joins or through the entity |
| `expr` | SQL over that table's columns | the value; the dimension's own name (a column) when absent; a field of a column in brackets, `props['plan']` (a STRUCT, MAP or VARIANT), or `props->>'plan'` (JSON), not `props.plan`, which reads as a column of a table `props`; no `{dimension}`; empty for a row whose key finds no row of the table, whatever the expression makes of empty columns (`coalesce(channel, 'unknown')`) |
| `type` | `date` | the values are dates (a DATE or TIMESTAMP column), as a time dimension is declared in Cube, LookML and MetricFlow: a request's filter of it writes a date as `YYYY-MM-DD` text (JSON has no date), which is read as a date and reaches SQL as one; any other text is refused (`BAD_VALUE`). Without it a text compared with a date column is the database's: DuckDB, PostgreSQL, ClickHouse and SQL Server read it as a date, Trino refuses it (`TYPE_MISMATCH`), Oracle reads it by the session's date format (`ORA-01861`) |
| `bins` | numbers in ascending order, or `{width, from}` | puts a number column into bins: the dimension's value is the lower edge of the bin (lower edge in, upper not; a value a last digit of a double below an edge is on it, so 0.3 is in the bin of 0.3 with `{width: 0.1}`; below the first listed edge or `from`, minus infinity; an empty value, no bin), as of a dimension from a measure; it sorts and filters by the edge; takes no `values`, `type` or `longest` |
| `labels` | list of texts, `integer` or `interval` | how the bins read (LookML's tier): a text per edge of listed ones, or made: `integer` (whole values: `0-9`, `10-99`, `100+`), `interval` (`[0, 10)`, `>=100`); the bin below the first edge is `<0`. Bins of one width take `integer` (`{width: 500}`: `0-499`, `500-999`; a whole width) or `interval` (`[0, 500)`), each bin named by its edge, the labels of the bins the answer holds beside it. A row keeps its edge; the labels travel with the answer (`labels`, the text table, the Excel cell, the catalog); a filter takes the edge, not the label |
| `longest` | `30 minutes`, `2 hours`, `1 day` | the longest time from the first row of a value (a session) to its last, by the date of a fact on the table: a dimension from a measure `per` this one counts a value met in the request's period over its rows within that time of the period only, not over every row up to `as_of` (the model's promise: a row farther away is not counted) |
| `description` | text | what the dimension means, for the catalog and assistants |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `synonyms` | list of texts | other words people use for it (`sales`, `turnover`), for an assistant; a synonym may name nothing else in the model |
| `examples` | list of values | some of its values as written in the data (`DE`, `FR`), for the filters an assistant writes; a filter value that differs from one only by case or spaces has the note `FILTER_VALUE_NEAR` |
| `values` | list of values | every value it may have, a closed list (`[completed, refunded]`; `"fill": ["status"]` in a request gives each a row, with data or not): a filter value (`filters`, `in` and `not`) outside it is refused, with the listed value that differs from it by case or spaces; not for dates; `examples` must be among them |

### dimension of facts

An entry of `dimensions` that says which fact a row comes from, a column each fact has of its own (the channel of a
store, catalog or web sale). A measure over several of them (`sum(store) + sum(web)`) is broken down by it: each fact's
rows fall in its own value, as a conformed column of a union of the facts (Tableau's Measure Names).

| key | value | meaning |
|---|---|---|
| `facts` | fact → SQL | the value of the dimension on each fact's rows: SQL over that fact's own table (`'store'`, a column); a fact not named has no link to it (`NO_LINK`) |
| `type` | `date` | as a dimension's |
| `description` | text | what the dimension means |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `synonyms` | list of texts | as a dimension's |
| `examples` | list of values | as a dimension's |
| `values` | list of values | as a dimension's |

### dimension of a state

An entry of `dimensions` read from a fact of intervals: `plan_then: {fact: subscriptions, expr: plan}`. For a row of any
fact of the entity, the value on the entity's interval row that holds at the row's time (`time`, else `date`): of
several, the one started latest; none when none holds. With `per`, the interval rows of the row's value of a dimension
instead of its entity: `rate: {fact: rates, expr: usd_per_unit, per: currency}` is the rate of the row's currency in
force at the row's time (a currency without a rate then: none). A state read on one day reads it at the end of that day;
one read on several days (`touching`, `each_day`, `average`) at the end of each day, a row's days split where it changes. A row of
a fact of intervals read as `started` reads it when the row starts; read as `ended`, when the row ends: what follows it (a
paid stretch ended by a downgrade or a cancellation).

| key | value | meaning |
|---|---|---|
| `fact` | fact name | a fact of intervals with the entity (or any fact of intervals, with `per`) |
| `table` | table name | the value is on the row of this table that the interval's row reaches through its joins (the department's name, not its key; not through a bridge); the fact's own table when absent |
| `expr` | SQL over that fact's columns (or the columns of `table`) | the value; the dimension's own name (a column) when absent; no `{dimension}` |
| `agg` | `count` | how many of the entity's rows (the rows of `per`) are in force then, instead of the value of one: `runs_at_once: {fact: runs, agg: count, per: student}`, the course runs a student is registered in at the time of the row (of a row of that fact, itself among them; with `before: true`, without it); 0 where none is, nothing for a row without the entity (a value of `per`). Without `expr`, `table` and `type` |
| `type` | `date` | as a dimension's |
| `per` | dimension of a table, or a parameter | look the rows up by their value of this dimension (a currency), not by the entity; a dimension of the fact of intervals' table or of a table it joins, which the facts that read the dimension reach too. A parameter (`per: report_currency`): the rows of the request's value of it (of its dimension `of`), the same for every row, so any fact reads it |
| `before` | true or false | the value just before the row's time (from < the time ≤ to), not at it: the plan a cancellation left, the plan an upgrade came from; on an end, the row's own; false when absent. Where the fact's `from` is SQL of a day (`CAST(started_at AS DATE)`), just before the day of the row, not its time: else a row would find itself in force already |
| `description` | text | what the dimension means, for the catalog and assistants |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `synonyms` | list of texts | other words people use for it (`sales`, `turnover`), for an assistant; a synonym may name nothing else in the model |
| `examples` | list of values | some of its values as written in the data (`DE`, `FR`), for the filters an assistant writes; a filter value that differs from one only by case or spaces has the note `FILTER_VALUE_NEAR` |
| `values` | list of values | every value it may have, a closed list (`[completed, refunded]`; `"fill": ["status"]` in a request gives each a row, with data or not): a filter value (`filters`, `in` and `not`) outside it is refused, with the listed value that differs from it by case or spaces; not for dates; `examples` must be among them |

### first or last value

An entry of `dimensions` with `take`: the value of a column on the entity's earliest (latest) row of a fact, read up to
as_of: `first_plan: {fact: events, expr: level, take: first, ties: event_id}`. With `where` only the rows that meet the
condition are read: the category of the first product bought, not the first viewed. The same on every row of every fact
of the entity (a fact without it has no link to it); as a key, a filter and in conditions as any dimension; rows with an
empty value, without a date or without the entity are not read; an entity without a row by as_of (or without a row that
meets `where`) has none ([why](design/first-last-value.md)).

| key | value | meaning |
|---|---|---|
| `fact` | fact name | a fact with the entity (of events or of intervals: its `from` is the row's date) |
| `take` | `first` or `last` | the earliest row (by date, then `time`, then `ties`, then the smallest value) or the latest (by date, then `time`, then `ties`, then the largest value) |
| `table` | table name | the value is on the row of this table that the fact's row reaches through its joins (the category of the product; not through a bridge); the fact's own table when absent |
| `expr` | SQL over that fact's columns (or the columns of `table`) | the value; the dimension's own name (a column) when absent; no `{dimension}` |
| `where` | SQL condition over the fact's columns and `{dimension}` placeholders of tables it joins (and `{as_of}`) | only rows that meet it are read (`{status} = 'completed'`, `{country} = 'DE'`); checked at load as a measure's `where` (a dimension of a table the fact joins, not through a bridge, not a dimension from a measure, of a state, over dimensions or a first or last value); an entity with no row that meets it has the empty value |
| `ties` | SQL over the fact's columns, or a list of them, each maybe followed by `desc` | the order of the rows of one moment, the first of which is taken (`event_id`; `[amount desc, order_id]`), before the value's own rule; without it the fact's `ties`, which are an order in time (`last` takes the last row in it) |
| `period` | as of a dimension from a measure: `as_of` (default), `request`, two dates, or `{unit, from, to}` | the entity's rows read: those dated (by the fact's `date`, or its `from`) in these days, up to `as_of`; an entity without one there has the empty value. A request reads the dimension in another window by `define: {then: {of: last_plan, period: [2025-01-01, 2025-12-31]}}`; a rollup refuses one in (or around) the request's period |
| `type` | `date` | as a dimension's |
| `description` | text | what the dimension means |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `synonyms` | list of texts | as a dimension's |
| `examples` | list of values | as a dimension's |
| `values` | list of values | as a dimension's |

### dimension over dimensions

An entry of `dimensions` without `table` whose `expr` reads `{dimensions}`: its value on a row is the expression over
theirs, `segment: {expr: "CASE WHEN {frequency} >= 10 THEN 'frequent' ELSE 'other' END"}`. It reads dimensions of tables,
dimensions from measures, first or last values, dimensions of facts, other dimensions over dimensions and `{as_of}` (the
request's as_of); not a column, not a dimension of a state, not itself through others. A fact that does not reach
something it reads (or reaches it through a bridge) has no link to it. Not a `per`, a funnel's `hold` or step, a `cap`
or a rollup's dimension ([why](design/dimension-over-dimensions.md)).

| key | value | meaning |
|---|---|---|
| `expr` | SQL over `{dimensions}` and `{as_of}` | the value; an empty input is NULL in it |
| `type` | `date` | as a dimension's |
| `description` | text | what the dimension means |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `synonyms` | list of texts | as a dimension's |
| `examples` | list of values | as a dimension's |
| `values` | list of values | as a dimension's |

### dimension from a measure

An entry of `dimensions` that counts a measure per entity: `orders_d7: {measure: orders@D7}`, `customer_aov: {measure: aov}`,
or per value of another dimension: `visit_orders: {measure: orders, per: visit}`. A value that may come from adding floats
(a `sum`, `avg` or `stddev`, a cap, a formula or nested measure over one) is rounded to 6 decimal places; a count, `min`,
`max`, median or quantile is kept as it is (SEMANTICS.md, section 1).

| key | value | meaning |
|---|---|---|
| `measure` | measure reference | any measure (base, derived, nested) whose facts have the entity, with filters, a life window, a trim, a cap, a shift or `@anchor(name)` (counted from that anchor whatever the request's; a state: on as_of, or over the data start to as_of); with `per`, whose facts reach it, no life window or anchor; no window over dates, `@total` or `@ignore` |
| `per` | dimension of a table | count the measure per value of this dimension (a session) instead of per entity; the dimension is then on its table |
| `peers` | `{alike_in, nearest, within, same, among}` | the value is not the entity's own but its peers' put together by `agg`: the other entities most like it by a number. `alike_in`: the dimension that holds the number; `nearest`: how many (1 to 1000; every one as near as the last is in, so maybe more); `within`: the largest distance, alone or beside `nearest`; `same`: dimensions they share with the entity; `among`: filters the peers pass (the entity itself need not). `{measure: tested, agg: sum, peers: {alike_in: need, nearest: 40, same: [kind]}}`. All of them are values of the entity (of its table, from a measure per entity, a first or last value). The entity itself is never its peer, the request's filters choose none, a peer without rows of the measure adds nothing; one without peers has no value (the note `PEERS`). Not with `per`, `bins`, `labels`. A rate of all the peers together: two sums over the same peers, divided |
| `agg` | `sum`, `avg`, `count`, `min`, `max`, `median`, `stddev`, `quantile(q)` | beside `peers`, and needed there: how the values of the peers are put together (`avg` counts each peer once) |
| `period` | `as_of` (default), `request`, two dates, or `{unit, from, to}` | the rows the measure counts: every row up to `as_of` (and the rows without a date); those of the request's `period` (up to `as_of`; every row up to it when the request has none), as a Tableau FIXED expression under a date filter in context; dates of its own, `[1999-01-01, 2001-12-31]` (both included, up to `as_of`), whatever the request's; or whole units around the request's period, `{unit: year, from: -2, to: 0}`: from the start of the unit `from` units after the one its first day is in to the end of the unit `to` units after the one its last day is in (the request's year and the two before; DAX's PARALLELPERIOD when `from` = `to`; unit `day`, `week`, `month`, `quarter` or `year`; every row up to `as_of` when the request has no period); any of these but `as_of` takes a measure without a life window, and a rollup holds no dimension of (or around) the request's period |
| `bins` | numbers in ascending order, `{width, from}`, or `{quantiles, among}` | the value is the lower edge of the bin the measure falls in (`[0, 1, 100, 500]`: 0, 1, 100 or 500); below the first edge, minus infinity (it sorts first; `"-Infinity"` in JSON), except for a count binned from 0 or less; an empty value, no bin. Bins of one width, `{width: 50}`: every multiple of 50 is an edge (floor(value / 50) * 50, negative ones too), as Tableau's and Power BI's bins of a size; `{width: 50, from: -25}`: the edges are -25, 25, 75, ... (round(value / 50)), a value below `from` in the bin minus infinity. **Groups by quantiles**, computed from the data: `{quantiles: 4}` (quarters; 2 to 100 groups) or `{quantiles: [0.8, 0.95]}` (up to the 0.8-quantile, up to the 0.95-quantile, the top 5 %): the value is the number of the group, 1 the lowest. Every entity with rows of the measure in its days is ranked (one without rows has no group), whatever the request's filters keep; equal values are in one group (NTILE splits them), so a group may be larger or have nobody; the note `QUANTILE_GROUPS` says so. `among`: only the entities that pass these conditions are ranked, as `filters` of the entity's own values (`{quantiles: 4, among: {country: [DE], orders_d7: {gt: 0}}}`). The threshold of a group is the least value in it: a nested measure `{agg: min, of: revenue, per: entity}` by the dimension |
| `labels` | list of texts, `integer` or `interval` | how the bins read, as of a `dimension` |
| `description` | text | what the dimension means |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `synonyms` | list of texts | other words people use for it (`sales`, `turnover`), for an assistant; a synonym may name nothing else in the model |

### base measure

An aggregate over the rows of one fact.

| key | value | meaning |
|---|---|---|
| `fact` | fact name | the fact whose rows are counted |
| `date` | a name of the fact's `dates` | the date of a row this measure follows instead of the fact's `date` (`refunds: {fact: orders, date: refunded, ...}`): `period`, the calendar keys, windows, shifts, days of life and the spine read it; rows without it are in no period (they count only where no date cuts them: a request without `period` and without calendar keys). The fact's `previous` still orders rows by `date` |
| `via` | table → role of it | the relationship this measure reads a table of dimensions by (`arrivals: {fact: trips, agg: count, via: {zones: dropoff_zone}}`): the dimensions of `zones`, and of the tables it joins, are read on the row the fact joins as `dropoff_zone`, in breakdowns, filters, modifiers and the measure's own `{dimension}`s. So `arrivals - departures` by `zone` is one request over one fact (DAX's `USERELATIONSHIP`, Snowflake's `USING`). The role must be one of the same table that the fact reaches; not for the fact's own table or the entity's |
| `agg` | `sum`, `count`, `count_distinct`, `min`, `max`, `avg`, `median`, `quantile(q)`, `stddev` | the aggregate; `stddev` is the sample standard deviation, empty with fewer than two values |
| `expr` | SQL over the fact's columns | what is aggregated; every aggregate except `count` needs it; a column named by a reserved word of SQL is written in quotes, as in SQL (`'"group"'`), here and in every SQL of the model; `{dimension}` reads a dimension's value on the row (`amount * {rate}`), one the fact reaches; a value of a coarser table alone (`{review_score}` on order items) counts once per row of the fact, a nested measure per that table's rows counts each once; `{day}`, in a measure of a fact of intervals read `closing`, `opening`, `each_day` or `average`, is the day the state is read on (a date: the last day, the day before the first, each day held): tenure `date_diff('day', hired_on, {day})`, what is outstanding that day |
| `where` | SQL condition | only rows where it holds; `{dimension}` reads another table's value (a boolean one may be the whole condition; `{role__dimension}` reads it through another role of its table); `every(c)` (SQL's EVERY): true when `c` is true with each of the values a row reaches through a bridge (`every({segment} <> 'b2b')`); `{as_of}` is the request's as_of, a date (`order_date > {as_of} - 30`), or the last day of the fact's data when its `watermark` comes before it |
| `life` | true (default) or false | false: the measure's rows belong to their own day, not to the entity's cohort, and life windows (`@D7`, `@life(a, b)`) are refused on it |
| `read` | `closing` (default), `opening`, `touching`, `average`, `each_day`, `duration`, `started`, `ended` | a measure of a fact of intervals: the rows that hold at the end of the answer row's last day, at the end of the day before its first (the opening), on any of its days (each row whole, not cut to them), the value averaged over its days, summed over (row, day) pairs, the rows that start in it, that end in it (on the day of `to`), on its days up to `as_of` as the states; `opening` + `started` − `ended` = `closing`; `each_day` and `average` take `sum` or `count`, `each_day` also `count_distinct` (each value once a day, added up over the days: agent-days); `duration` is the time the rows hold inside the row's days, each row cut to them (an open one to the end of `as_of`), in the `unit` it needs (`hours`): `agg: sum` adds it up, `agg: max` is the longest, no `expr` (SEMANTICS 10); with `cohort` or a cohort key, a measure read on several days reads only the days from the entity's anchor on (a day before it has no cohort), the opening (`opening`) counts the entities in the cohort on its eve, and `started` also counts, on the anchor day, a row already held when that day comes (an arrival, note `ARRIVALS`), so the flows of a cohort add up. On a fact with rows on a date, `closing` and `opening` read the last value known of each key (`previous_per`, else the entity): `closing: {fact: readings, agg: sum, expr: total_kwh, read: closing}`, a level that holds until the next reading that has a value |
| `merge_overlaps` | `entity`, or a dimension | on a measure read `duration`: the time several rows of one value hold at once counts a single time (two stops of one turbine that overlap: `merge_overlaps: turbine`), each value's time added up; with `agg: max` the longest stretch the rows of one value make together. The dimension is one of a column, with one value per row of the fact; a row without it is in no union (note `PER_EMPTY_LEFT_OUT`). By another dimension and in the total rows it is counted again, as a distinct count; no window over dates, no trim or cap by it |
| `one_entity_per_value` | `true` | on a `count_distinct` of a fact with an entity: each value belongs to one entity (an order id, a session id), so the count adds up over the entities: a sampled request scales it by `1 / f` with the interval of a count, and `intervals` reads each entity's distinct values as its total; without it such a count is empty under `sample` (`NOT_ESTIMATED`). Refused on another aggregate and on a distinct count of the entity itself |
| `never_negative` | `true` | on a `sum` (`avg`, a quantile, `min`, `max`): no value it reads is below 0 (an amount without refunds), so its interval by the delta method (`intervals`) and that of a formula of such measures by `+`, `*`, `/` keep their low bound at 0, and `@relative_change` of it at -1 (clipped, with the note `INTERVAL_CLIPPED` in the rows where the normal interval passed it). Counts and distinct counts are never negative already (refused there); without the key an engine's data profile marks a sum whose plain `expr` has no negative value in the data. False when absent |
| `kind` | `flow` (default), `stock`, `rate` | what the value is (Lenz and Shoshani 1997): a flow happens over a period and adds up over time (orders, revenue); a stock is a level on one day (a balance, an inventory, a snapshot's rows) that adds up over entities but not over days; a rate is a value per unit (a price, an exchange rate) that adds up over nothing. `rate` with `agg: sum` is refused; a `sum` or `count` of a `stock` is refused in a row of the answer that holds more than one day (no `day` key, a step of life or an axis of one day, nor a `period` of one day; the total rows of such an answer too), under a window over dates (`@last`, `@to_date`; not under a nested measure per the day, or per the `grain` of its fact: `avg_headcount@last(5, quarter)` is the mean of five quarter ends), in `running` and `payback` along a date or a step, and in a nested `sum` per a period longer than a day; it takes `avg`, `min`, `max`, a quantile or `count_distinct` over days, or its fact made a fact of intervals (`from`, `until_next: KEY`) read `closing`. A measure of a fact of intervals read `closing`, `opening` or `average` is a stock, one read `each_day`, `started`, `ended` or `touching` a flow: `kind` may say so or `rate`, not otherwise |
| `unit` | a word or a few (`EUR`, `items`, `page views`) | what the values count or measure. A formula (of the model or of a request, a guard too) adds, subtracts and compares (`=`, `<`, `BETWEEN`, `coalesce`, `greatest`, `least`, the branches of a `CASE`) only equal units, a number fitting any; a product multiplies them, a quotient divides them (`revenue / items`: EUR / items), `@share` and `@relative_change` are pure numbers, a calculation over the rows (`running`, `previous`, `forecast` ...) has the unit of its measure. Two declared units that differ are refused; without a unit a measure is a count (`count`, `count_distinct`, a funnel's step, a nested `count`) or a value (any other aggregate), and a count against a value, or a pure number against either, gets the note `UNITS_MIXED`. A funnel's time has the unit of its `unit` (`hours`). A measure read `duration` needs one, `seconds`, `minutes`, `hours` or `days` (of 24 hours; `hour` too), and is given in it. None when absent |
| `round` | 0 to 6 | the value rounded to so many decimal places in the answer, once it is computed (`round: 2` for money): a half away from zero, the same on every database; `sort`, `limit`, `having` and `rank` read the rounded value, formulas and nested measures the value as computed; a total is counted, then rounded; `@share` and `@relative_change` are not rounded. Not on a count |
| `ended_by` | `latest_end`, `itself` | a measure read on ends (`read: ended`) of a fact with a `latest_end`: only the rows it ended (still open at the midnight that ends the day of its `latest_end`, or ending later: a course run over), or only those whose own end (`to`, `last_day`, the next row) came first, a tie at that midnight included (a withdrawal); without it, both. Refused on a fact without a `latest_end`, and `itself` on one with nothing else |
| `at` | `"HH:MM"` in quotes | a measure read on days (`closing`, `opening`, `touching`, `each_day`, `average`): the rows that hold at this time of each day (from ≤ the moment < to) instead of at its end or on any part of it; the census at the 07:00 handover, patient-days counted at midnight (`"00:00"`); `opening` reads it on the day before; opening + starts − ends = closing holds only without it (SEMANTICS 10) |
| `description` | text | what the measure means |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `guard` | SQL condition over measures | where it does not hold, the measure is empty (`buyers >= 20`); counted in the measure's context; a trim, a cap or a dimension from the measure asks it per entity, and one it hides is not ranked |
| `volume` | measure reference | a sum's volume, the quantity it is a rate of (`revenue`'s: `items`): `mix_rate` and `drivers` split the sum's change into volume, mix and rate against it when the call names none, the request's modifiers going down to it (`revenue@electronics` against `items@electronics`); only on a sum, a count or a distinct count; the volume a sum too, untrimmed, not the measure itself |
| `drill` | list of dimensions | the measure's default `columns` for `rows`: the dimensions shown on each row of a cell (Looker's `drill_fields`, Cube's `drill_members`); checked at load (known dimensions of `dimensions`, one value per row of the fact, not through a bridge); a request's own `columns` wins; refused on a nested measure |
| `synonyms` | list of texts | other words people use for it (`sales`, `turnover`), for an assistant; a synonym may name nothing else in the model |
| `questions` | list of texts | questions it answers, in the words of the people who ask them |

### derived measure

A formula over other measures: `arpu: {expr: "revenue / nullif(new_customers, 0)"}`.

| key | value | meaning |
|---|---|---|
| `expr` | SQL over measure references | the formula; a reference may carry modifiers (`revenue@paid`); a division (`/`, `//`, `%`) is empty where its divisor is 0 or empty, `nullif` or not |
| `round` | 0 to 6 | the value rounded to so many decimal places in the answer, once it is computed (`round: 2` for money): a half away from zero, the same on every database; `sort`, `limit`, `having` and `rank` read the rounded value, formulas and nested measures the value as computed; a total is counted, then rounded; `@share` and `@relative_change` are not rounded. Not on a flag, a text or a payback |
| `description` | text | what the measure means |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `guard` | SQL condition over measures | as for a base measure |
| `volume` | measure reference | as for a base measure; on a sum or a difference of sums and counts (times a number) |
| `drill` | list of dimensions | as for a base measure: the default `columns` for `rows`; the formula's base measures must read one fact, and each dimension must be reachable by it |
| `synonyms` | list of texts | other words people use for it (`sales`, `turnover`), for an assistant; a synonym may name nothing else in the model |
| `questions` | list of texts | questions it answers, in the words of the people who ask them |

### nested measure

An aggregate over the values of another measure per entity, per value of a dimension or per calendar period.

| key | value | meaning |
|---|---|---|
| `agg` | `sum`, `count`, `min`, `max`, `avg`, `median`, `quantile(q)`, `stddev`, `mix`, `rate` | the aggregate over those values; `mix` and `rate`: `of` is the change of a ratio (`pay@delta(-1, year)`), and the measure is the part of it that comes from the shares of the groups of `per` moving (`mix`: people of other grades were hired) or from each group's own ratio moving (`rate`: pay itself moved). The two add up to the change in every row and in the total; by a key of `per` the rows add up to the total. With `per: grade` a department's row splits that department's change, with `per: [department, grade]` it is the department's part of the whole's ([why](design/change.md)) |
| `of` | measure reference | a base measure (a state and a funnel's step too), a derived one (its formula computed per group) or another nested measure (its value per group), with modifiers if needed (`revenue@D30`, `aov@paid`; a window over dates, here or in the formula: with a calendar grain in `per` it ends at each group's period, `{agg: avg, of: "revenue@last(7, day)", per: day}` the average over the row's days of the 7 days up to each; without one, the groups are those of the row's window, as with the window on the nested measure) |
| `per` | `entity`, a dimension, `day`, `week`, `month`, `quarter`, `year` or a period of the model's `calendar` (`fiscal_quarter`, `retail_month`), a cohort key (`cohort_day` … `cohort_year`, `cohort_fiscal_quarter`), or a step of life (`life_week`, one of the model's `steps`); or a list of them | what the values are counted per; a list (`[class, month]`) makes a group of each combination of their values, a row without a value of one of them in no group; a cohort key makes a group of each cohort (the average cohort), counted in a life window or a step of life once the whole of it has lived it by `as_of`; the groups of a step of life are the steps the row's cohorts have lived through by `as_of`; a measure under `of` read with the step taken out (`cac@total(life_month)`) is the row's value in each step, and a calculation over the rows in `of` (`payback`) goes along the step (by another step of life or axis in `by`: refused), so a payback per cohort is `{of: payback_curve, per: life_month, agg: max}` |
| `round` | 0 to 6 | the value rounded to so many decimal places in the answer, once it is computed (`round: 2` for money): a half away from zero, the same on every database; `sort`, `limit`, `having` and `rank` read the rounded value, formulas and nested measures the value as computed; a total is counted, then rounded; `@share` and `@relative_change` are not rounded. Not on a count |
| `description` | text | what the measure means |
| `caveat` | text | the author's warning ("excludes test accounts since 2025 only"): every answer that reads it, through formulas, modifiers and nested measures too, carries it as the note `CAVEAT`, once; the catalog, `describe` and the OSI export carry it |
| `guard` | SQL condition over measures | as for a base measure |
| `volume` | measure reference | as for a base measure; on a nested `sum` or `count` |
| `drill` | list of dimensions | refused when not empty: the rows of a nested measure are its inner groups, which take no columns |
| `synonyms` | list of texts | other words people use for it (`sales`, `turnover`), for an assistant; a synonym may name nothing else in the model |
| `questions` | list of texts | questions it answers, in the words of the people who ask them |

### funnel

An entry of `funnels`: `purchase: {fact: events, within: 1 day, steps: {viewed: "event_type = 'view'", bought: "event_type = 'purchase'"}}`
gives the measures `purchase.viewed` and `purchase.bought`, the keys that reached each step (SEMANTICS, section 4).

| key | value | meaning |
|---|---|---|
| `fact` | fact name | the fact whose rows are the steps (a fact of intervals: its rows when they start) |
| `per` | `entity` or a dimension | whose steps they are: the entity (when absent) or a value of a dimension (a session) |
| `within` | `n minutes`, `n hours`, `n days` (n: a number, or a `{parameter}` with `values`) | required: the time from the first step to the last; elapsed time when the fact's `time` is a `zoned` column (a day is 24 hours, across a change of the clocks too) |
| `steps` | name → SQL condition | in order, two or more; a condition on a row of the fact, `{dimension}` for a dimension |
| `order` | `ordered`, `strict`, `any` | ordered (when absent): other rows between the steps are fine; strict: no other row of the key between a step and the next; any: after the first step, the others in any order within `within` |
| `exclude` | name → SQL condition or exclusion | rows the journey must not pass through: no row meeting the condition strictly between two steps (the first and the last when not said); the key stops at the step before |
| `times` | name → time to convert | measures `funnel.name`: the time between two steps of the keys that reached the later one, aggregated over them |
| `hold` | dimension | every step's row has the same value of it (the product viewed, carted and bought); a row without a value is no step, nor an excluded row |
| `description` | text | what the funnel means |

### funnel exclusion

An entry of a funnel's `exclude`: `looked_again: {where: "event_type = 'view'", between: [carted, bought]}`, or only the
condition (`looked_again: "event_type = 'view'"`: between the first step and the last).

| key | value | meaning |
|---|---|---|
| `where` | SQL condition | a row of the funnel's fact the journey must not pass through, `{dimension}` for a dimension |
| `between` | two steps | the earlier step first; a row strictly between their times (not at the same time as either) stops the key at the step before the later one; refused in any order, where an exclusion stands between the first step and each later one |

### funnel time

An entry of a funnel's `times`: `hours_to_buy: {agg: median, unit: hours}` gives the measure `purchase.hours_to_buy`.

| key | value | meaning |
|---|---|---|
| `agg` | `median` (when absent), `avg`, `min`, `max`, `quantile(q)` | over the keys that reached `to`, each once, in the row of its best start |
| `from` | step | the step the time is counted from; the first when absent (in any order, always the first) |
| `to` | step | the step the time is counted to; the last when absent (in any order: the time to the latest of the steps up to it) |
| `unit` | `second`, `minute`, `hour`, `day` | the unit of the value; the unit of `within` when absent |

### filter modifier

| key | value | meaning |
|---|---|---|
| `filters` | dimension → values | as a request's `filters`, without `or` and `and` (a modifier joins conditions in `where`): a list of values or `in`, `not`, `between`, `gt`, `gte`, `lt`, `lte`, `starts_with`, `ends_with`, `contains`, `case_sensitive`, `empty`, `every` |
| `where` | SQL condition | over `{dimension}` placeholders only (`{orders_d7} >= 2`), since a modifier applies to every fact; `{as_of}` is the request's as_of, a date (`{last_order} <= {as_of} - 90`), or the last day of data of the fact of the measure it is applied to when its `watermark` comes before it |
| `description` | text | what the modifier means |

### trim modifier

| key | value | meaning |
|---|---|---|
| `trim` | mapping (below) | leave out the entities with the most (or least) of a measure, in each row of the breakdown |
| `description` | text | what the modifier means |

### trim

| key | value | meaning |
|---|---|---|
| `measure` | measure name | the measure entities are ranked by: a `sum` or `count` of a fact with the entity (a state: read on the row's days) |
| `drop_above` | number from 0 to 1, or `"{parameter}"` | leave out the entities above this quantile (`0.99`) |
| `drop_below` | number from 0 to 1, or `"{parameter}"` | leave out the entities below this quantile (`0.99`: the top 1 % stays) |
| `drop_largest` | whole number, or `"{parameter}"` | leave out this many entities with the most (not with `drop_above` or `drop_below`) |
| `per` | dimension, or `entity` | rank the values of this dimension instead of the entities: an order, a seller (`per: order`); `measure` reaches it once per row; a fact that cannot reach it is taken whole, with a note; `entity` when absent |
| `unranked` | `keep` or `drop` | the rows without an entity (a guest's order) or a value of `per`, which no trim ranks: kept whole (`keep`, when absent) or left out (`drop`). Either way the note `NOT_RANKED` says so |

### cap modifier

| key | value | meaning |
|---|---|---|
| `cap` | mapping (below) | count an entity above a quantile of a measure as that quantile, in each row of the breakdown; nobody is left out |
| `description` | text | what the modifier means |

### cap

| key | value | meaning |
|---|---|---|
| `measure` | measure name | the measure that is capped per entity: a `sum` or `count` of a fact with the entity (a state: read on the row's days); other measures are unchanged |
| `quantile` | number from 0 to 1, or `"{parameter}"` | the quantile each entity's value is capped at (`0.99`) |
| `per` | dimension, or `entity` | cap the values of this dimension instead of the entities (an order); as a trim's `per`. A row without one is not capped |

### control

| key | value | meaning |
|---|---|---|
| `request` | request | what the engine answers |
| `sql` | SQL | the same rows written by hand: the `by` columns, then the measures, then `is_total_<dimension>` if `subtotals`, then `is_total` if `totals`; `{table}` stands for a model table |
| `expect` | list of rows, or a number | instead of `sql`: the rows themselves, each a list of values in the same order (`[[2026-01-01, 1250.5], …]`): numbers from a report the model must reproduce; one number (a golden number: `expect: 1250.5`) when the request answers one (one measure, no `by`, `formulas`, `totals`, `subtotals`) |
| `tolerance` | number | the relative difference allowed between numbers; 1e-9 when absent |
| `source` | text | where the expected rows come from (`Stripe payouts export, March 2026`): shown when they are missed, and in the worked examples |
| `description` | text | the question the control answers, for the worked examples (`engine.examples`, the MCP tool `catalog` with `topic: examples`) |

When the engine misses a control's `expect`, `reconcile` asks the variants of its one measure (each modifier of the
reference left out, each filter modifier of the model added, each other base measure of the same fact and
aggregation in its place; at most 24) and names those that meet the rows (`met by revenue@completed: with
@completed`), or, for one number, the nearest (docs/design/difference.md, "Golden numbers"). `engine.examples(con=None,
search=None)`: the controls that pass on this database and the saved requests whose compile empties no measure, each
`{name, kind, question, request, checked}`, with notes (docs/design/nearest.md, "Worked examples").

### saved request

An entry of `saved`; its name becomes the name of a view, a table or a file (`name.xlsx`).

| key | value | meaning |
|---|---|---|
| `request` | request | what the engine answers; without `as_of`, today minus `as_of_lag` at each run |
| `as` | `view`, `table`, `xlsx`, `parquet` | what `materialize` writes: a view or a table of the database (re-created; its comment holds the notes, `as_of`, the keys its statement reads one row per value (`one_row_per_key`) or relies on (`relies_on_unique`) and the request on DuckDB and PostgreSQL), or a file in `--out` with the notes inside; `view` when absent |
| `description` | text | what the request is for |
| `dates` | a list of dates, or `{every: day\|week\|month\|quarter\|year, last: n}` | a feature request (`engine.features`): the request as of each date, every fact read up to it, one row per entity and date; `{every, last}` the last n days (1 to 120) that end a period of `every` on or before today minus `as_of_lag`, moved at each run; the comment of a view or table holds the dates; the request is checked as a feature request at load |

### parameter

An entry of `parameters`: `report_currency: {of: currency, default: USD}`, a value the request chooses, as Looker's
`parameter` and SQLBI's report-currency slicer: `filters: {report_currency: EUR}` (one value), else `default`. It is no
column: not in `where`, and in `by` only with its `values` listed (a row per value, below). A dimension of a state reads it as `per` (`report_rate: {fact: rates, expr: usd_per_unit,
per: report_currency}`: the rate of the report currency in force at each row's time), and a measure divides by it:
`revenue_report: {fact: orders, agg: sum, expr: "amount * {usd_rate} / {report_rate}"}`. The value reaches SQL as a
literal (design: docs/design/parameters.md). `{name}` reads it in the SQL of the model, as Looker's `{% parameter %}`:
in a base measure's `expr` and `where` (`big_orders: {fact: orders, agg: count, where: "amount >= {min_amount}"}`), a
filter modifier's `where`, and a dimension's `expr` (a dynamic dimension: `CASE {split} WHEN 'size' THEN ... ELSE
status END`), the request's value (else the default) as an escaped literal. A parameter that lists its `values` is read too
in the formula of a derived measure, the numbers of its modifiers with it (`early: {expr: "revenue@D{window}"}`), in the
`of` of a nested measure, in a funnel's `within` (`"{window} days"`) and as the whole `drop_above`, `drop_below` or
`drop_largest` of a trim or `quantile` of a cap (`drop_largest: "{dropped}"`): the model is checked with each value at load. Anywhere else (a guard, a fact's `latest_end`, a
dimension of a state) it is refused. A rollup holds the defaults; a request choosing another value reads the rows.

A parameter with `values` may be a key of `by`, as Cube's `switch` dimension: `by: [window, country]` gives the answer of
each value under it (`filters: {window: [1, 7]}` keeps some of them), `sort` and `limit` over all the rows. They count the
same rows of the data one way after another, so nothing adds them up: `totals`, `subtotals`, `candidates`, `chart` and
`experiment` are refused, and the note `PER_VALUE` says so. Several parameters give every combination, at most
`MAX_BRANCHES`. Changes, differences, drivers, feature tables and the rows behind a cell take one value, in `filters`.

| key | value | meaning |
|---|---|---|
| `of` | dimension of a table | the dimension whose values it takes: the rows a state per the parameter reads are those of this value; without it, a value of the default's kind (text, number, true/false), and no state reads it as `per` |
| `default` | text, number or true/false | the value when a request gives none in `filters` |
| `values` | list | the values a request may choose (Looker's `allowed_value`), the default among them, each of its kind: the catalog and the JSON Schema of a request show them as an enum, and another value is refused |
| `description` | text | what the parameter means, for the catalog and assistants |

### rollup

*Experimental ([what that means](#the-core-and-what-is-experimental)).*

An entry of `rollups`: `orders_daily: {measures: [revenue, orders], dimensions: [channel, country]}`. The library writes the
SELECT that fills it (`engine.rollup_sql(name)`, `python -m maratus rollup-sql MODEL NAME`) and reads it where it
answers a measure; dbt, an orchestrator or a script builds it (design: docs/design/rollups.md). A rollup that is not
read changes no number, so an answer has no note about it; `Compiled.rollups` (`engine.compile(request).rollups`) lists,
for every measure and each rollup that holds it, a `RollupUse`: `verdict` `read`, `smaller_read` (another that fits is
smaller), `stale` (built for an earlier day than the request reads, and holding none of its days, or holding a dimension
from a measure as of another day), `not_built`, `not_fit` (a dimension it lacks, a grain too coarse, a trim, or built
later than an `as_of` inside one of its periods: it holds the rest of that period; built by a key that repeats in the data, its comment not saying that it was read one row per key...), and `why` (for `read` from a
rollup built before the last day the request reads, or holding days after `as_of`: up to which day it is read, and from
which day the fact's rows are added). `engine.check()` says the same for the model's saved requests and controls, and names a rollup
none of them reads; a saved feature request as its feature table (`saved NAME (a feature table of N dates)`), each date
reading the rollups up to it, one read on some of the dates only named "on some dates" among those not read.

The engine reads the day each rollup was built as of from its table's comment, `__as_of=2026-03-19` anywhere in it, in
one query of the catalog for all rollups; from the column `__as_of` of a table without such a comment; `Engine(rollups=
{...})` gives the days instead (an orchestrator or dbt that knows them). `engine.rollup_comment_sql(name, as_of)`
(`python -m maratus rollup-sql MODEL NAME --comment`) writes the comment: run it after the table is built
(a dbt `post_hook`). It names the keys the SELECT reads one row per value too (`__one_row_per=campaigns.id`): once one of them repeats in the data, a rollup without that word is not read
(of one with `partition`, write it after the whole of it was built so; the comment is read of a table named without its schema). `python -m maratus suggest-rollups MODEL LOG [--max N]` reads a log of requests (JSON
Lines, a request or `{"request": ..., "ms": 40}` per line) and prints the `rollups:` that would answer them, the heaviest
(by the time the log says, else by their number) first; with `--max`, narrower ones are first folded into wider ones.

| key | value | meaning |
|---|---|---|
| `measures` | list of base measures | measures of one fact whose parts add up again. Of a fact of events: `sum`, `count`, `min`, `max`, `avg` (kept as its sum and the count of its values, `__n_<measure>`: Looker's rule) and `stddev` (kept as its count `__n_<measure>`, mean under the measure's name and sum of squared deviations `__m2_<measure>`, merged by Chan, Golub and LeVeque's formula, empty below two values); their `where` included, and a value read through a dimension, not one from a measure; distinct counts, medians, quantiles and `var` are not aggregates of a rollup (distinct counts, medians and quantiles are read from the rows). Of a fact of intervals: `sum` and `count` read `closing`, `opening`, `average` or `each_day` (a daily snapshot) |
| `dimensions` | list of dimensions | dimensions of tables the fact reaches; a dimension from a measure (`orders_d7`) holds its values as of the day the rollup is built, so a request broken down or filtered by it reads the rollup only as of that day; a request broken down or filtered by a dimension the rollup lacks reads the rows. Grouped by the key of a table T (a dimension whose expression is T's key), it answers the plain dimensions of T and of the tables T joins to by a join on the key, in `by`, `filters`, when the engine's data profile (`check_keys`) checked T's key as unique (not checked, or repeating: not read, and `RollupUse.why` names the key); rows whose key finds no row of T are in the empty group and counted in `ORPHAN_ROWS` as from the rows; hidden columns `__orphan_<dimension>_<hop>` hold those counts for stored dimensions (and the measures' value, `where` and `per` dimensions) |
| `grain` | `day`, `week`, `month`, `quarter`, `year`, or a period of the model's `calendar` (`fiscal_quarter`, `retail_week`) | the fact's date truncated to it; a request by a period made of whole ones (a fiscal year of fiscal quarters), or a `period` of whole ones, can read it; `day` when absent |
| `cohort` | true or false | also the anchor day of the row's entity (`cohort_day`), so life windows, cohort keys, steps of life and stages are answered from it; needs `grain: day` |
| `table` | table name | the table (or view) it is stored in; the rollup's name when absent |
| `description` | text | what the rollup is for |
| `partition` | `month` | the table is rebuilt a month at a time (`rollup-sql MODEL NAME --month 2026-03`), each month held up to its own day, read from the column `__as_of`; grain `day` or `month`, no dimension that changes with `as_of` |

### sample

*Experimental ([what that means](#the-core-and-what-is-experimental)).*

An entry of `samples`: `tenth: {fraction: 0.1}`. The rows of the sampled entities kept in tables, one per fact, named
`<sample>_<fact>` (`tenth_orders`). The library writes the SELECT that fills each (`engine.rollup_sql("tenth_orders")`,
`rollup-sql MODEL tenth_orders`) and the comment with its day, as for a rollup; dbt, an orchestrator or a script builds
it. A request with `"sample": "tenth"`, or with a plain fraction at most the table's, reads it instead of the fact, with
the same numbers; one built as of an earlier day than the request's, or not built, is not read (`Compiled.rollups` says
which and why).

| key | value | meaning |
|---|---|---|
| `fraction` | a number between 0 and 1 | the fraction of the entities it holds, chosen by the hash of their key as `sample` in a request does |
| `facts` | list of facts | the facts whose rows it holds; every fact of the entity when absent. A fact whose rows are read beside those of other entities (`previous_per`, `until_next` along another key) cannot be in it |
| `whole` | mapping (below) | the entities kept whole beside the sampled ones; their keys go to one more table, `<sample>_whole`, built as of the same day |
| `description` | text | what the sample is for |

### unit

An entry of `units`: `EUR: {round: 2}`, by the name the measures declare (`unit: EUR`). It holds for every measure of the model whose value is in that unit: a base measure
that declares it, a nested measure over one (the average revenue of a customer), a formula that adds, scales or picks such measures (`revenue - spend`, `0.8 * revenue`). Not for a price
(EUR / items), a share, a count, nor a formula that reads a value (not a count) without a declared unit. A formula of a request writes its own `round(x, 2)`.

| key | value | meaning |
|---|---|---|
| `round` | 0 to 6 | the decimal places of the measures in this unit, as each measure's own `round`, which wins where it is written |

### sample whole

The entities a sample keeps whole, here (sized over every day up to the one the table is built as of) and in a request's `sample`
(sized over its `period`): `{measure: revenue, above_quantile: 0.99}`.

| key | value | meaning |
|---|---|---|
| `measure` | measure | the measure that sizes an entity, with modifiers or without |
| `above_quantile` | a number between 0 and 1 | keep whole the entities above this quantile of the entities' values |
| `above_value` | number | ... or above this value; one of the two |

## A request

A mapping of the keys below. A Python call takes it shorter too: the measures first, one name or a list, and the other keys by name, where `by` may be
one name: `engine.run("revenue", by="month", limit=3)` is `engine.run({"measures": ["revenue"], "by": ["month"], "limit": 3})`. So do `show`, `sql`, `compile`,
`df`, `pl`, `arrow`, `numpy`, `nearest`, `series` and `compile_series`; not both forms at once, and not the methods with a request and more (`rows`,
`difference`, `features` ...), the JSON of a server or the command line.

### experiment

An entry of `experiments`: an A/B test whose unit is the entity. Its name is the variant's key of `by` and the anchor
of its requests, so it is no dimension, measure, modifier, anchor or funnel of the model. Checked when the model is
loaded: the model has an entity, the shares add up to 1, the control is a variant.

| key | value | meaning |
|---|---|---|
| `table` | table name | the rows of exposures: who saw which variant when; several rows per entity are fine (the first exposure counts) |
| `entity` | column | the column with the entity's key |
| `variant` | column | the column with the variant, text |
| `exposed` | date or timestamp column | when the row's entity saw the variant: its first exposure starts its life in the test (the anchor of every measure of the request), counted by day; a fact with `time` is read from the exposure's moment (a row timed before it is not counted, also when it is dated on its day or later), a fact with dates only from its day (`EXPOSURE_DAY`) |
| `control` | a variant | the variant the others are compared with |
| `split` | variant → share | the planned share of the units of each variant (at least two, each above 0, adding up to 1): the sample ratio check reads it |
| `where` | SQL over the table's columns | keeps the rows of this experiment, where one table holds the exposures of several (`experiment_id = 'new_checkout'`) |
| `ends` | date | the planned last day: a request as of a later day reads up to it (`EXPERIMENT_ENDED`) |
| `cuped` | days, 1 to 3650 | CUPED: each measure read per unit is also given adjusted by each unit's value of it in these days before its exposure (`<measure>__cuped`, `<measure>__cuped_lift`, their intervals; note `CUPED`) |
| `sequential` | units, 2 or more | the lifts' intervals always valid (mSPRT, Johari et al. 2017), tightest at these units (the units planned): they hold however often the test is read (note `SEQUENTIAL`); without it, a request before `ends` says its intervals are for one reading (`PEEKING`); `intervals: {bootstrap}` is refused then |
| `loaded_at` | timestamp column, or SQL over the table | the time a row of exposures was loaded, in UTC: a request of the experiment with `known_as_of` reads its exposures loaded by that moment (without it the exposures are read whole, noted in `KNOWN_AS_OF`), as the facts of the model are by their own `loaded_at` |
| `description` | text | what the variant is, for the catalog |

### request

| key | value | meaning |
|---|---|---|
| `measures` | list of measure references | what to answer: `arpu@D7@no_whales` |
| `by` | list of dimensions | the breakdown: model dimensions, `day` … `year` (and the periods of the model's `calendar`: `fiscal_quarter`, `retail_week` …), `hour` and `minute` (the start of the hour or minute a row's time is in, on the clock of the zone, a timestamp: the row's day at the hour of the fact's `time`, else of its date), `cohort_day` … `cohort_year`, the steps of life `life_day`, `life_week`, `life_month`, `life_quarter` (steps of 1, 7, 30, 90 days since the anchor day, the first step 0: `life_week` 1 is days 7 to 13), the steps of life by the calendar `life_calendar_month`, `life_calendar_quarter`, `life_calendar_year` (0 the month, quarter or year the anchor lies in, 1 the next one, by the boundaries crossed: from 31 January to 1 February is step 1; a step is a row once its month is over for the whole cohort) and the entity's own `steps`, `stage_day` … `stage_year` (new, returning), `lifecycle_day` … `lifecycle_year` (new, returning, resurrecting, dormant: PostHog's lifecycle; the dormant rows need the period key next to it and a filter on it that lets `dormant` through, see `filters`), the keys of the entity's `axes` (`course_week`), the parts of a date `day_of_week` (1 Monday .. 7 Sunday), `day_of_month`, `month_of_year` and `hour_of_day` (0 .. 23) of the date a calendar key reads (of the row's time for the hour), on every dated fact; `role__dimension`: a dimension read through another role of its table (`acq_campaigns__channel`, the channel of the campaign that brought the customer), in `filters`, `@total(...)` and `@ignore(...)` too |
| `period` | [from, to], or a relative period | dates of the facts, both included; for life windows, the cohort days. Relative to `as_of`: `last 7 days`, `last 3 months` (complete months), `this month` (to `as_of`), with day, week (from the calendar's first day, Monday by default), month, quarter, year, and the periods of the model's `calendar` (`last 2 fiscal quarters`, `this retail_year`) |
| `cohort` | [from, to], or a relative period | anchor dates: which entities to count |
| `entity` | a name of `entities`, or the table of the model's `entity` | whose lives, cohorts, stages, trims, intervals and values per entity the whole request counts (Amplitude's and Mixpanel's group type of a report); the model's `entity` when absent |
| `anchor` | a name of `entity.anchors` | the day each entity's life starts, for the whole request: cohort dimensions, `cohort`, life windows, steps of life, stages, trims and dimensions from measures follow it; the entity's `anchor` when absent |
| `filters` | dimension → values, `or`, `and` | every entry must hold. A list of values, or a mapping of `in`, `not`, `between` (both ends included, `null` for an open end), `gt` (greater than), `gte` (or equal), `lt` (less than), `lte` (or equal), `starts_with`, `ends_with`, `contains` (a text or a list of texts, one of which the value begins with, ends with or has anywhere, case-sensitive: SQL's `LIKE 'Unknown%'`, with `%` and `_` as letters), `case_sensitive` (`false`: the texts of these three, `in` and `not` match whatever their case, Looker's and Cube's word) and `empty` (all must hold); with `every: true` next to them, each value of a row must pass, not one of them (a dimension through a bridge: `{not: [vip], every: true}` keeps the customers none of whose segments is vip); a parameter of the model takes one value (`report_currency: EUR`), which chooses it rather than keeping rows; a key of the entity's `axes` takes whole numbers (`course_week: {between: [-3, 0]}`), a list of them, `not`, `gt`, `gte`, `lt`, `lte`, `empty`, and keeps the rows of the facts of the entity whose key passes (a fact without the entity is empty, with a note); a part of a date (`day_of_week: [6, 7]`) takes whole numbers of its range, a list of them, `not`, `between`, `gt`, `gte`, `lt`, `lte`, `empty`, and keeps the rows of every fact whose part passes (a value outside the range is refused); a calendar key (`month: ["2026-01", "2026-03"]`, `quarter: 2026-Q1`, `year: 2026`, `week`, `day`, the model's fiscal and retail periods) takes the first day of a period or those short forms, in a list, `in`, `not` also a period counted back from `as_of` (`last 3 months`), `between`, `gt`, `gte`, `lt`, `lte`, `empty`, and keeps the rows of every fact whose date is in such a period (after a shift, the date the row is moved to); a lifecycle key (`lifecycle_month: {in: [returning, dormant]}`) takes `new`, `returning`, `resurrecting`, `dormant` (a list, `in`, `not` or `empty`) and keeps the fact's rows of these values, whatever its period: a filter that lets `dormant` through asks for the rows of the dormant entities (SEMANTICS section 5), and needs the period key of its grain and the lifecycle key in `by` (with no other period or lifecycle key, step of life, axis key or part of a date beside them), refused otherwise. Conditions over several dimensions: `or` and `and`, each a list of mappings of dimension → values, `or` and `and` again, to any depth: `{"channel": "web", "or": [{"country": "DE", "status": "refunded"}, {"country": "FR"}]}`; under them the names are the model's dimensions (and `role__dimension`). A measure with `@ignore(d)` reads them without their parts on `d` (an `or` with such a part cuts nothing). Values reach SQL as literals |
| `as_of` | date, or `data` | the last complete day: no measure reads a row dated after it (a row without a date stays), a `period` or `cohort` that starts after it is empty, and it decides which cohorts are old enough for a life window; today minus the model's `as_of_lag` when absent. `data`: the last complete day of the data the request reads, so `last 7 days` are the last seven days there is data for: the earliest `watermark` of its facts, or of the days of their latest rows when none has one, never after the day of a request without `as_of`; read by one small statement first (the engine needs a connection), the note `AS_OF_DATA` says the day and the facts that decided it |
| `sort` | column, [column, `asc` or `desc`], or a list of such pairs | a requested measure or dimension; descending when only a column is given. A list (`[["revenue", "desc"], ["country", "asc"]]`): the first pair decides, the next where rows are equal on the ones before; no column twice; empty values last in every direction, then the keys of `by` that are not named. With `subtotals`, a named key above the deepest subtotal only takes its direction; with `sort_groups` (the first pair a measure) the groups are ordered by their subtotals' values of the measures, in order; `candidates` chooses by the first pair |
| `limit` | whole number up to 100 000 | at most this many rows; the totals row still covers them all. With `subtotals`, the rows of the breakdown in the answer's order, each with the subtotals of its groups (a subtotal still covers the rows past the limit) |
| `others` | true or false | with `limit`: true for one more row over everything it leaves out, flagged in `is_other`, after the others (Cube's Top N with `Other`): its measures are counted again over those rows, never added up, and a share (`revenue / revenue@total`) has its value there. With a date (a step of life, an axis key) in `by` there is one such row per period, and `limit` counts the groups, chosen over the whole request and the same in every period: `{"by": ["month", "country"], "sort": ["revenue", "desc"], "limit": 5, "others": true}`. Periods without rows are not added (`fill`). Empty in that row, with a note: a window over dates, a calculation over the rows, a measure of another anchor. Refused with `having`, `subtotals`, `candidates`, a list in `fill`, a parameter in `by` and the model's `min_group`; false when absent |
| `totals` | true, false or `"shown"` | one more row: the request without `by`, flagged in `is_total`; it counts every row, also those `having` and `limit` leave out. `"shown"`: over the rows they keep alone, computed again from their rows (`{"by": ["country"], "sort": ["revenue", "desc"], "limit": 5, "totals": "shown"}`: the buyers of the five countries, each once); a trim still ranks over every row, `revenue@total` still reads every row, so `revenue / revenue@total` is their share of the whole; a window over dates is empty there, with a note. Refused with `subtotals`, `intervals`, by a cohort or a step of life, for a level (a state, a stock) by a key of time and where the model's `min_group` merges groups |
| `subtotals` | list of dimensions of `by`, true or false, `"cube"`, or a list of subsets of `by` | a subtotal row for each value of these dimensions (and of the dimensions before them in `by`), adding up the dimensions after them: the request with `by` cut after the dimension, computed again, not summed; flagged in one column per dimension rolled up, `is_total_<dimension>`, true where that dimension is added up (and in the totals row); after the rows it adds up. `true`: every dimension of `by` but the last (each level, as SQL's `ROLLUP` with `totals`). `"cube"`: a level for every subset of the keys of `by` but the whole and the empty one (SQL's `CUBE` with `totals`: totals by rows and by columns); a list of subsets (`[["channel"], ["country", "status"]]`, SQL's `GROUPING SETS`): those levels, each the request by its keys; at most 30 levels (a cube over 5 keys), refused with `sort_groups` and `projected(...)`; the rows key by key along `by`, the ones that add a key up after the ones with its values. `sort` orders the rows within the deepest subtotal; `limit` counts the rows of the breakdown. With plain sums, counts, minimums, maximums and averages of one scan, the total rows come from that scan (`GROUPING SETS`) |
| `sort_groups` | true or false | with `subtotals` and `sort` on a requested measure: the groups of every subtotal ordered by their subtotal's value of it (Power BI's matrix), the rows within each by their own; false when absent (the groups in the order of their values) |
| `fill` | true or false | rows for every period of `period` (`cohort` for a cohort dimension; several grains of one date, or several steps of life: the combinations a day makes), every lived cell of a triangle, every key of an axis between the smallest and the largest found for the other keys (every one a filter on it bounded on both sides lets through; not next to a calendar key of the row's date, a step of life or another axis key), also without data (0 for sums and counts, empty otherwise; after `as_of` empty for all: nothing is known there yet, and so is a sum or a count without rows of its own in any row after `as_of`); false: only the rows with data; true when absent; a list of dimensions of `by` (`["priority"]`): as true, and every value they declare (`values` in the model) is a row too, found or not, but for those the request's filters rule out (not with a merge of small groups or `candidates`) |
| `min_group` | true or false | false: the small groups are shown as they are, not merged; true when absent |
| `formulas` | name → formula | measures of this request only: arithmetic and comparisons over the model's measures (with modifiers), other formulas of the request and numbers (a division, `/` or `%`, is empty where its divisor is 0 or empty, as DAX's `DIVIDE`), with `nullif`, `coalesce`, `greatest`, `least`, `abs`, `round`, `power(a, b)`, `sqrt`, `ln`, `exp` (empty outside their domain: `sqrt` below 0, `ln` of 0 or less, `power` of a negative number to a fraction or of 0 to a negative one, `exp` from 701; at most 4 of the four inside each other), `CASE` (its branches may be words, `CASE WHEN revenue > 100 THEN 'big' ELSE 'small' END`: a column of text, every branch text or NULL; `having` takes words, `sort` orders them; no share, comparison, intervals, sample or chart), `BETWEEN`, and `running`, `first`, `previous`, `next`, `rank`, `payback`, `average` (`average(x, w)`: over the complete cohorts, weighted by w; with several cohort keys in `by` at once, over the cells of all of them) over the rows of the answer, `complete` (true in a row whose cohorts have lived x's life windows), `lived` (`lived(x, w)`: the share of the row's cohort, counted by w, that has lived the life window of x by `as_of`, `new_customers@D30 / nullif(new_customers, 0)` written out; only the life windows of x are read, and life windows of w are replaced by x's), `survival` (`survival(x, n)`: the Kaplan-Meier curve along the step of life, or a key of an axis that counts from the anchor in use, over the cohorts of the cohort key that have lived each step, n being x before the first step; without n it starts at 1) `projected` (`projected(x)`: x, and in the cells of the triangle the cohorts have not lived, rows the answer adds with `is_estimate` true, the chain-ladder estimate from the older cohorts' shares; every other measure is empty there; `projected(x, tail, n)`, n from 1 to 100, adds n steps past the largest found from the tail factor: a straight line of ln(f - 1) over the step fitted to the factors above 1, as ChainLadder's `tail = TRUE`, empty with fewer than two of them or a product above 2, 1 when the last two factors multiply to at most 1.0001; in a total or subtotal row the sum of the cells under it, a formula of projections computed over the sums, `is_estimate` when an estimate is under it; refused with a merge of small groups, `"fill": false`, `all_levels`, two numbers of tail steps, a tail along brackets of days, and with totals when the measure mixes projected(...) with other measures), their bands `survival_low(x[, n][, 0.8 | 0.9 | 0.95 | 0.99])`, `survival_high` (Greenwood's variance through log(-log); empty from a share above 1 on) and `projected_low(x[, tail, n][, level])`, `projected_high` (the estimate ∓ z Mack's standard error, in the rows `is_estimate`; in tail steps with sigma and the factors' standard errors from straight lines of their logarithms, as ChainLadder extrapolates them; in a total or subtotal row the sum ∓ z Mack's error of the total, with the covariance of the cohorts and of a cohort's cells at several steps) `elapsed` (`elapsed(key)`, `elapsed(x, key)`, key a calendar key of `by`: the share of the row's period gone by as_of, 0 before it and 1 once it is over, evenly by day or by x's profile a year back, `x@shift(-n, key)` over `x@parallel(-n, key)` with n the key's periods in a year; refused by `day` with a profile, by a retail month or quarter, and with a `period` that starts inside a period of the key, or ends inside one before as_of or while the request reads a fact dated ahead; empty in a total row without the key) and `shrunk` (`shrunk(x, n)`, `shrunk(x, n, key, ...)`: the rate x / n pulled towards the rate of the rows of the same date, of every row when `by` has no other key, or of the same values of the keys named, by beta-binomial empirical Bayes with its prior from the method of moments over those rows; empty where n is 0 and in the totals row), `streak` (`streak(late_share > 0.3)`: for how many periods in a row, up to the row's, the condition has held; 0 where it does not hold, empty where it is empty or the period is not over; a period without a row ends a run; per flight or customer the longest run is a nested measure, `{agg: max, of: late_run, per: month}`) and `current_streak` (the run the last whole period ends, in every row): `rank(x, key, ...)` ranks within those keys of `by`; `running(x, key, ...)`, `first`, `previous` and `next` restart on those keys only (a running total per category over months and items) rather than on every key but the one they go along and its names: they go along the finest key of the date, and by `[year, month]` the year is only a name of the month, so `running(x)` runs over New Year and `running(x, year)` starts again in January; `[year, month_of_year]` names the months too, and has the same values (week and month at once are refused: they cut each other); `previous(x, n)`, `next(x, n, key, ...)` look n rows away; `rank(x)` ranks within each value of the date or step of life in `by`, over every row when `by` has no other key or only longer periods and parts of that date (`[month, quarter]`, in any order; the place in the quarter is `rank(x, quarter)`); `rank(x, all)` ranks over every row of the answer; `rank(x, ..., all_levels)` with subtotals or totals ranks the rows of every level at once (SQL's rank over a `GROUP BY ROLLUP`: a subtotal outranks its rows; a row that adds a key of the rank up ranks among the rows that do, not with the rows where the key is empty, as with `GROUPING()` in `PARTITION BY`), `having` on it keeps rows of every level, and it is ranked before `limit` cuts the rows; `forecast(x, n, moving, k)`, `forecast(x, n, smooth, alpha)`, `forecast(x, n, holt, alpha, beta)`, `forecast(x, n, winters, alpha, beta, gamma)`, `forecast(x, n, winters_mul, alpha, beta, gamma)` (Holt-Winters, a season of 7 days, 52 weeks, 12 months or 4 quarters, two fitted at least), `forecast(x, n, linear)`, `forecast(x, n, naive)`, `drift`, `snaive` (the season as winters, one fitted at least), `linear_season` (two), `log_linear`, `forecast(x, n, theta, alpha)`, `forecast(x, n, croston, alpha)`, `croston_sba`, `forecast(x, n, damped, alpha, beta, phi)` carry x n periods past the last one `as_of` completes along the date key of `by` (their rows added past `period`, which every measure still counts alone, the rows flagged in the column `is_forecast` after the measures); the word `auto` in place of the factors (`forecast(x, n, holt, auto)`) chooses them for each series from 0.1 to 0.9 (`damped`'s phi from 0.8 to 0.98) by the smallest sum of squared one-step errors, in the columns `<measure>__alpha`, `__beta`, `__gamma` (`__phi`) after the measures' intervals (for smooth, holt, winters, winters_mul, theta and damped; for croston and croston_sba one factor of the values, `__alpha`, and one of the periods between them, `__beta`, each from 0.10 to 0.30); the words `season, auto` after the factors of winters, winters_mul, snaive or linear_season find the season's length in each series (from 2 to a third of the whole periods, 60 at most, by the corrected Schwarz criterion of a line with a level for each place in it; none: the method without a season), in the column `<measure>__season` (`forecast(x, n, winters, auto, season, auto)`, any key of dates, six whole periods at least); the word `auto` in place of the method (`forecast(x, n, auto)`, `forecast_low(x, n, auto[, level])`) chooses it for each series among naive, snaive, drift, linear, log_linear and linear_season by the smallest mean absolute error on the last min(n, half the whole periods) whole periods held out (fitted on those before; ties to the earlier in that order; a method whose estimate is empty in a period held out or forecast leaves the race for that series), forecasts with it fitted on every whole period, and names it in the column `<measure>__method` (refused in `backtest_*`, and with `auto` after it); `forecast(x, n, auto, smoothing)` has smooth, holt, damped and winters in that race after those six, their factors chosen, those of the method chosen in `<measure>__alpha`, `__beta`, `__gamma`, `__phi`; `forecast_low(x, n, M, ...[, 0.8 | 0.9 | 0.95 | 0.99])` and `forecast_high` bound the prediction interval (the lines' with Student's t, the benchmarks' from Hyndman's table 5.2, smoothing's from the mean squared one-step error and its first states the simple formulas of the method (initial states estimated by least squares were measured and not built: docs/design/forecasts.md); winters_mul's from the relative ones, the variance of ETS(M,A,M); refused for moving, croston and croston_sba); `backtest_mae(x, h, method, ...)`, `backtest_mase` and `backtest_mape` (any method of `forecast`, with `auto` too) hold out the last h whole periods before the first one a forecast would fill, fit the method on the whole periods before them and give, on every row of each series, the mean absolute error of its h estimates against their values (whole, not empty), that over the mean absolute step between neighbouring periods fitted (MASE), or the mean |error / value| as a fraction (MAPE, empty for a series with a 0 held out): no rows added, the note `BACKTEST`; with `folds, k` last (`backtest_mae(x, h, holt, auto, folds, 4)`, k from 2 to 20) the average of the errors of k such backtests, the last k * h whole periods held out h at a time (empty when a fold has none), refused as a forecast without `period`, with `"fill": false` or without a date key; `zscore(x, n)` scores x against the n rows before it (mean, sample standard deviation), `zscore(x, n, mad)` against their median and median absolute deviation, and `anomaly(x, n, k[, mad])` is true where that score is beyond k either way (a flag; `anomaly(x, n, k[, mad], above)` above k only, `below` below -k only); `expected(x, n[, mad])`, `expected_low(x, n, k[, mad])` and `expected_high` are that flag's band: the mean (median) of the window, minus and plus k deviations, with a value exactly where the flag has one; named in `measures` like a measure, with modifiers too |
| `having` | measure → condition | only the rows where the measure's value holds: a number, a list, or a mapping of `in`, `not`, `between`, `gt`, `gte`, `lt`, `lte` and `empty` as in `filters`; before `sort` and `limit`; the totals row counts every row (but a `rank(..., all_levels)` keeps or drops the total rows too); a `payback` is compared with numbers along a step of life or an axis (its value is the step) and with dates (`YYYY-MM-DD`) along a date or a cohort (the period's first day). The measure need not be in `measures` (computed, not shown); a flag (a formula that compares) takes true or false |
| `timezone` | IANA zone name | the zone whose wall clock this request reads the model's columns that hold instants by (`America/New_York`): its days, hours, period, `as_of` and today are that zone's (Cube's, Looker's and Malloy's query time zone); the model's `timezone` when absent; a bare offset is refused; a rollup (built in the model's zone) does not answer a request in another one; SQL Server refuses a zone it cannot convert |
| `guards` | true or false | false: the model's guards are off, and the notes say so; true when absent |
| `snapshot` | whole number | read every table as of this snapshot of a DuckLake catalog (time travel, `AT (VERSION => n)`); the answer carries it. DuckDB only: on PostgreSQL, ClickHouse, SQL Server, Trino and Oracle refused (`CONFLICT`); the model's tables must be read by name (`lake.orders`) |
| `known_as_of` | a moment (ISO date and time) or a date | read each fact's rows loaded by this moment, by its `loaded_at` (system time; `as_of` is valid time, the days of the rows), as SQL:2011's `FOR SYSTEM_TIME AS OF`: a row loaded at the moment or before it, or without a load time, is read; the facts' tables are read as subqueries of those rows, in every part of the statement (a watermark, a dimension from a measure, an inner statement), and no rollup is read. In a request of an experiment the exposures are cut by the experiment's `loaded_at` too (read whole, with the note, when the experiment has none). A moment without an offset is a wall-clock time in the request's `timezone` (else the model's, else UTC); a date alone is the end of that day there. `as_of` absent: the moment's day less the model's `as_of_lag`, the request as it was asked then; so the answer of a request with `known_as_of` the moment a report was sent is that report's numbers, as long as rows are only added (a row changed or deleted in place, or a dimension's value rewritten, is read as it is now). A fact without `loaded_at` is read whole and the note `KNOWN_AS_OF` names it; the dimensions' tables are read as they are. Refused with `snapshot` and in a feature table; a `bridge` takes it as one difference |
| `approximate` | true, false, or a list of `counts`, `quantiles` | what is read from a sketch in place of exactly, faster or in less memory on large data; true: `counts` alone. `counts`: the distinct counts of the measures (DuckDB's and pg_duckdb's `approx_count_distinct`, HyperLogLog, a few percent off, before DuckDB 2.0 too far off and counted exactly; ClickHouse's `uniq`, exact up to 65 536 values, then about 1 % off; SQL Server's `APPROX_COUNT_DISTINCT`, within 2 % with 97 % probability; Trino's `approx_distinct`, about 2.3 % off; Oracle's `APPROX_COUNT_DISTINCT`, a few percent off); PostgreSQL has none built in and counts exactly. `quantiles`: medians and quantiles (DuckDB's `approx_quantile`, Trino's `approx_percentile`, ClickHouse's `quantilesGK`, SQL Server's `APPROX_PERCENTILE_CONT`, Oracle's `APPROX_PERCENTILE`), refused on PostgreSQL and pg_duckdb, with `sample` and with `intervals`. The columns `<measure>__low` and `<measure>__high` after the measures hold the value within the sketch's error (a count's 95 %, the values at the two ends of a quantile's rank error, the errors of a formula's parts added up; an exact measure's value twice), empty where the database states no error (Oracle, Trino's quantiles), for a quantile in a cell of fewer than 500 values, a nested measure over approximate values, one of another anchor and a calculation over the rows; with `intervals` they are the entities' noise. With `sample`, only the distinct counts the sample cannot estimate are read, over every entity. A note (`APPROXIMATE`) names the measures and says how; a dimension from a measure and a trim's threshold are always exact. No such columns in `change_by`, `bridge`, `revision` and a feature table. False when absent |
| `candidates` | `{sample, keep}` | the largest groups of one dimension chosen on a sample, then counted exactly in the same statement: `by` is that dimension alone, `sort` a measure from the largest (`desc`), `limit` the rows shown; `sample` as the request's `sample` (a fraction, a name, `{fraction, whole}`; not an `error`), `keep` how many groups are counted (from `limit` to 100 000; ten times `limit` when absent). The values are exact, over every row; a group that is not among the `keep` largest of the sample is not shown, and the note `CANDIDATES` says how many were counted. Refused with `sample`, `totals`, `subtotals`, `having`, the model's `min_group`, a dimension through a bridge, a measure with `@total`, `@by` or `@ignore`, a calculation over the rows, and a `sort` measure the sample cannot estimate or that has no link to the dimension. None when absent |
| `chart` | `{"width": 800}` | the answer as the points of a line chart whose plot is that many pixels wide (1 to 10 000): along the one key of a date in `by` (`day`, `hour`, `minute` ...), of each line (a combination of the other keys) and pixel column the first and the last row and those with the smallest and the largest value of each measure (M4), at most 4 rows a measure, none averaged: the line drawn covers the same pixels as from every row, once the first row is drawn at the left edge of the plot and the last at the right. A line of at most 4 x width rows is whole; the totals row and rows without a date are kept; an empty point keeps a break in a line (a break inside one pixel column may be closed, or take pixels beside it with it). The column `chart_rows` (before the flags of the total rows): how many rows the answer has. `sort` orders the rows kept; not with `limit`, `candidates`, `sort_groups`, `experiment` |
| `sample` | a number above 0, at most 1; `{fraction, whole}`; `{error, pilot, whole}`; or a name of `samples` | read a sample of the entities: those whose key's md5 (its first 8 hex digits) falls in this fraction of its range, each with all of its rows (rows without an entity are left out; a fact without an entity is read whole). Sums, counts and distinct counts of the entity are divided by the fraction, each with its 95 % interval in the columns `<measure>__low` and `<measure>__high` (from the entities' own totals: cluster sampling); averages, ratios, quantiles, minimums and maximums are read from the sample as they are, a distinct count of other values is empty (its rows kept; with `approximate`, read over every entity by a sketch); a nested measure per a dimension aggregates its groups' values as a sampled answer has them; guards and the model's `min_group` read the sample as it is, not scaled. At 1, every entity of the entity table (rows without one still left out). A note (`SAMPLED`) lists the measures by how they were read; no rollup is read. The interval columns come after the measures, then `is_few_sampled`: true in a row where a measure with an interval has fewer than 30 sampled entities with a total other than 0 in its cell, or fewer than 25 g1^2 of them (Cochran's rule, g1 the skewness of the totals pooled over the answer's rows), false where each has enough (and at 1), empty when no measure has the sample's interval; with `intervals` (the delta method) it judges every measure with an interval whose parts keep the answer's keys by each unit's linearised value (a ratio's, an average's too), empty with the bootstrap's; then `is_forecast`, `is_other`, `is_estimate` and the total flags; a calculation over the rows (`forecast`, `projected`, ...) reads the sampled values and has no interval. Refused in a feature table. `{"fraction": 0.1, "whole": {"measure": "revenue", "above_quantile": 0.99}}`: every entity whose `measure` over `period` is above that quantile (`above_value`: above a value) is read and weighs 1, only the others are sampled and scaled (a skewed sum's interval then holds: docs/design/sampling.md); averages are the ratio of the weighed sum and count, a quantile, a standard deviation and a nested measure per a dimension other than a sum are empty (`NOT_ESTIMATED`), a trim, a cap and `bootstrap` are refused. `{"error": 0.01}`: as many entities as keep the half width of the 95 % interval of the sample's error within 1 % of the value in every row of the breakdown, found in the same statement by a pilot (`pilot`, the fraction it reads, 0.01 when absent, at most 0.5) and rounded up to 0.01, 0.02, 0.05, 0.1, 0.2, 0.5 or 1 (every entity where the pilot has too few to tell); the fraction read is in the column `sample_fraction` after `is_few_sampled`; refused for a measure without an interval (a quantile), with `bootstrap`, and for a ratio with `whole`. A name: the model's stored sample, its fraction and its `whole`. Every entity when absent |
| `intervals` | true, false, a number from 0.5 to 0.999, or a mapping `{level, bootstrap, scale}` | each measure's interval (95 % for true, else that level) in the columns `<measure>__low` and `<measure>__high` after the measures, from the replicate weights of its fact's `survey` for a weighted sum, share or ratio (### fact survey), else from the entities' own totals in the row: each entity one draw (a total's variance the sum of the entities' squared totals in the row, a count of the entity a Poisson count), a measure of several instances (a ratio, an average, `@share` of a filter, `@delta` and `@relative_change` of a shift, a share of all `x / x@total`) by the delta method over the entities' cross moments, so with the covariance of its parts; a row without an entity is a draw of its own. A measure of a fact without an entity is exact (its value in both columns). A trimmed or capped measure counts its threshold's own noise (each entity's pull on the quantile: Yuen's winsorized variance for a trimmed mean). A measure that cannot be negative (a count, a distinct count, a sum marked `never_negative` or found so by the data profile, and a formula of them by `+`, `*`, `/`, `nullif`, `coalesce`, `CASE`) keeps its low bound at 0, `@relative_change` of one at -1 (note `INTERVAL_CLIPPED`); with `scale: log` (`value` when absent; not with `replicates`, a difference, `mix_rate` or an experiment) its interval is taken on the logarithm instead, above that bound by itself and longer upwards, closer to its level for a few skewed values, and any other measure keeps the normal one (`NOISE` names both); the bootstrap's interval stays in range by itself. A window over dates (with a trim too; of a state), a state read on a day or on days, a funnel's step, a nested measure per entity (of a sum, a count or an average) a nested sum, average or count of the groups' values per another dimension (each entity's pull on the groups, a formula's too), and a measure of another anchor read each entity's own rows the same way. A distinct count of other values (the campaigns used) counts for each entity the values that no other has (under a trim its threshold is taken as given, which `NOISE` says). None (empty, the reason in the note `NOISE`): a measure under a trim or a cap `per` a dimension, a quantile, a minimum, a maximum, a standard deviation (the bootstrap gives these one, except a minimum and a maximum, and except a median, another quantile or a standard deviation of a nested measure's groups), every measure in the row merged by `min_group`, and a formula with another function than `nullif`, `coalesce`, `CASE` or arithmetic. A measure whose formula is `shrunk(x, n)` gets its credible interval (the prior fitted to the rows beside it, its own error counted; the same with `replicates`, none with `sample`), a formula of one shrunk and numbers (`100 * shrunk(x, n)`, `1 - shrunk(x, n)`) that interval through the formula, a sum or a difference of two the root of their squared distances (wider for two outcomes of the same trials); a shrunk beside a measure, a product or a ratio of two or a function have none; nor by the delta method a formula that holds payback, a score, a forecast or survival. With `sample`, one interval with the sample's error in it (the entities' squared totals over f^2). A mapping with `replicates` (a whole number from 20 to 1000; `level` as above, 0.95 when left out) takes the Poisson bootstrap instead: in each replicate every unit (an entity, a row without one) weighted by a Poisson(1) count drawn from its key's md5 and the replicate's number, the interval the replicates' order statistics at the level's two tails, the same on every database. It takes any formula of the row's values (`greatest`, `round`) and also a quantile, a median and a standard deviation (from the rows, each repeated by its unit's weight; a quantile q only in the cells of 8 / min(q, 1 - q) entities or more, 16 for a median, 80 for 0.9, counted as (sum m)^2 / sum m^2, m the rows of each; a minimum and a maximum have no interval by either method, for no replicate has a value beyond the last one found; of a nested measure per entity, from the entities' values; of one per another dimension a sum, an average or a count of the groups only: a minimum, a maximum, a median, another quantile or a standard deviation of the groups' values has no interval by either method, for the bootstrap's does not hold its level where the groups' values are close, small or skewed, which `NOISE` says; under a trim or a cap, or one `per` a dimension, the outliers ranked again in each replicate); a calculation over the answer's rows too (`running`, `rank`, `previous` ...: computed again over each replicate's rows), and `payback`, `survival`, `forecast`, `projected` and `expected` (their sums and fits computed again per replicate: a forecast's is the interval of the fit, not of the value to come; a replicate without a payback ranked after every key), but not a score, its flag or band, or a backtest, nor a distinct count of other values under `sample`. `engine.run` adds `WITHIN_NOISE` for a comparison (`@delta`, `@relative_change`) whose interval holds 0 in some rows. No rollup is read. In a request of `difference`, the difference's intervals (below; by either method). In `mix_rate` the parts' intervals (the delta method only), in `drivers` and `drivers_tree` the noise check (true by default there). Refused in a feature table, `changes`, `difference_rows`, `difference_sql`. None when absent |
| `experiment` | a name of `experiments` | read the request as that A/B test (docs/design/experiments.md): a row per variant (the key named after the experiment, then the other keys of `by`), each unit (the entity) counted from its first exposure (the anchor: a life window counts from it, a measure without one from the exposure day to `as_of`, never a row before it) and in no variant when its exposures up to `as_of` name two; the column `<experiment>.units`, the units exposed; each measure per unit (over the units it counts: those that lived its life window, kept by its trim and by its filters on the entity's own dimensions) where it adds up over units (a sum, a count, a distinct count of the entity, a formula of degree one in them), as it is where it is a ratio (degree zero: `aov`, `@share`, an average); then `<measure>__lift`, (variant − control) / control in each group of the other keys (0 in the control's row); then their intervals (`__low`, `__high`, `__lift_low`, `__lift_high`; 95 % unless `intervals` gives a level or `{bootstrap}`); a trim or a cap ranks the units of every variant together. With the experiment's `cuped`, after them `<measure>__cuped` (the measure per unit adjusted by the units' values of it before their exposure), `<measure>__cuped_lift` and their intervals (`_low`, `_high`), for each measure read per unit without a trim or a cap. `run` adds the sample ratio check (`SAMPLE_RATIO`, `SAMPLE_RATIO_MISMATCH`), `VARIANTS_MIXED`, `UNITS_UNKNOWN` and `WITHIN_NOISE` for a lift whose interval holds 0, from columns of the statement it then leaves out. Not with `period`, `anchor`, `totals`, `subtotals`, `having`, `sort`, `limit`, `sample`, `min_group`, `timezone`, `snapshot`, `define`, `intervals: false`, a filter on the variant; a measure not with a shift, a window over dates, `@before`, `@after`, `@anchor`, `@total`, `@by`, `@ignore`, `@delta`, `@relative_change`, `@same_entities` (each unit is read from its own exposure on, with no answer periods to compare entities across), a fact without the entity, a distinct count of other values, a formula of mixed degree, a trim of a window without the exposure day or under a filter the units have no link to. With `known_as_of`, the exposures (by the experiment's `loaded_at`) and the facts are read as loaded by that moment, as of its day |
| `define` | name → definition | measures of this request only, made from the model's parts (Looker's custom fields, DAX's `DEFINE MEASURE`): a measure's values on fewer rows or by another aggregation, a dimension's values on a fact's rows, or a fact's rows counted; or values per entity in a window the request chooses, read in `filters` and `by` as dimensions (`{"q1": {"measure": "orders", "period": ["2026-01-01", "2026-03-31"]}}`); named in `measures`, `formulas`, `having`, `sort` and other definitions like a measure, with modifiers too; never SQL; the answer's notes say so (`DEFINED`). Each key is below (### definition); `python -m maratus define MODEL --request JSON` (`Engine.define_yaml`) writes them as entries of the model's `measures:` |


### definition

A definition of a request's `define`, written with the model's own keys; it is built by the loader's own code for a
measure, so it passes every check a model's measure passes, and an error names it (`define.NAME.KEY: ...`). With `measure` or `period` it is a
group of entities by what they did in a window, a dimension of this request: had a dose in the first quarter and none in the second is
`"define": {"q1": {"measure": "doses", "period": ["2026-01-01", "2026-03-31"]}, "q2": {"measure": "doses", "period": ["2026-04-01", "2026-06-30"]}},
"filters": {"q1": {"gt": 0}, "q2": 0}` ([why](design/define-groups.md)).

| key | value | meaning |
|---|---|---|
| `of` | a base measure, a dimension, another definition; with `per`, a measure reference | a measure: its values on its own rows, its `where` kept and the definition's `filters` added (`AND`), its date, `read`, `window` and guard kept (the guard reading the definition); a dimension: its value on each row of `fact` (a bridge's dimension, several values a row, takes `count_distinct` only: each value of the rows counted once); absent: the rows of `fact`. Not a derived or a nested measure, a funnel's step or a column |
| `agg` | one of `sum`, `count`, `count_distinct`, `avg`, `min`, `max`, `median`, `stddev`, `quantile(q)`; with `per` also `mix`, `rate` | how the values are aggregated: needed with a dimension and `per`; with a measure, another aggregation of its values (refused on a measure that counts rows: it has no values); a date dimension takes `count`, `count_distinct`, `min`, `max` |
| `fact` | a fact | the rows read: needed with a dimension and without `of`; with a measure, its own fact only |
| `filters` | dimension → values, `or`, `and` | as the request's `filters`, over dimensions the fact reaches; values reach SQL as literals; a part with `every: true` is read on all of a row's values |
| `per` | `entity`, a dimension or a list of them | a nested measure: `agg` over the values of `of` per entity or dimension value (`fact` and `filters` refused: they belong to `of`) |
| `measure` | a measure reference | the definition is a dimension, a value per entity: this measure (of the model or of `define`, with modifiers) counted per entity in the days of `period`, as a dimension from a measure of the model is; named in `filters`, `by`, and the `filters`, `of` and `per` of other definitions. Beside it `period`, `bins`, `peers` with `agg`, and `description` only: a condition on the rows goes on a measure of its own. An entity without rows in the window has 0 for a count or a sum (`{"q2": 0}` keeps it), no value for an average (`{"empty": true}` does) |
| `period` | two dates, `last 3 months`, `request`, `{unit, from, to}`, `as_of` | the window of `measure` (every day up to `as_of` when absent), or, beside `of`, another window of a dimension of the model from a measure or of a first or last value (`{"of": "last_plan", "period": "last year"}`). In words it counts back from `as_of`. The request's `period` cuts the measures of the answer, not this. A window that ends after `as_of` is counted up to it (`WINDOW_SO_FAR`), one that starts after it is refused |
| `bins` | as of a dimension from a measure | beside `measure`: the value is the lower edge of its bin, or with `{quantiles: 4}`, `{quantiles: [0.95]}` the number of its group (`among` may name other definitions) |
| `peers` | as of a dimension from a measure | beside `measure` and `agg`: the value is that of the entities most like it by a number put together; `alike_in`, `same` and `among` may name other definitions |
| `description` | text | the definition's label, shown with its name |

A name of a definition is a new name: one of the model's measures, dimensions, modifiers, parameters or axes, a word of
SQL or of the calculations, or a column the answer adds (`is_total` ...) is refused, as is a definition that adds
nothing to its `of` and one that names itself through others. A refused definition has no nearest alternatives (it is
the request's own text: the error says what to change).

### a measure reference

`measure@modifier@…`: the model's modifiers and these built-in ones. Ordinary modifiers (filters, life window, shift,
scopes, window, anchor, cuts, trim) make one context whatever their order; a comparison of two contexts, `share(X)`,
`delta(n, unit)` or `relative_change(n, unit)`, names what it compares with and may stand anywhere among the others, at most one
per reference and never together with another comparison. Without their brackets the three are refused, with the reference to write.

| modifier | meaning |
|---|---|
| `D<n>` | the first n days of each entity's life, days 0 to n − 1: a length, the only number of a life window that is one; only cohorts that have lived n days by `as_of` |
| `DAY<n>` | exactly day n of life: n days after the anchor day, which is day 0 (`DAY7` is Amplitude's Day 7; `D7` ends the day before) |
| `DAY<n>+` | day n and every later day up to `as_of`, only cohorts that have reached day n; in a formula a space, `@` or `)` follows the plus (`buyers@DAY30+ / new_customers@DAY30+`) |
| `life(a, b)` | days a..b of life, only cohorts that have reached day b (`life(1, 7)`: back within 7 days); a < 0 reaches before the anchor day (day −1 the day before it): `life(-28, -1)` the 28 days before the anchor (a fact with an entity, not a state, not by a step of life) |
| `life(a, b, hour)` | hours a..b from the anchor's moment: hour 0 starts there, hour −1 ends there: `life(-24, -1, hour)` the 24 hours before it; a row at its fact's `time` (else `date`), whatever day its `date` names (a sale after midnight booked on the day before), a date, and a date whose `time` is empty, at its midnight; the cohorts are still days, old enough when the last hour has passed for an anchor at any time of its day (a fact with an entity, not a state) |
| `shift(n, unit)` | the measure n days, weeks, months, quarters or years earlier (n < 0) or later, in the row of the current period; a unit of the model's `calendar` too: `fiscal_quarter`, `fiscal_year` (3 and 12 months), `retail_week` (7 days), `retail_year` (the same day of the retail year n years away, its last day where that year is shorter); not `retail_month` or `retail_quarter`; as every measure it counts no day after as_of, by the moved dates (the row as_of cuts is compared with the same days of the period it comes from); shifted forward, it is empty where the days it asks for start after as_of (note `AFTER_AS_OF`), and a state is read on as_of at the latest, an end counted up to it; over a life window, a window over dates or by a step of life it holds what the measure without the shift holds in the later row: the cohorts old enough by their own dates, a window that ends on as_of at the latest |
| `parallel(n, unit)` | the whole period n units away (DAX's `PARALLELPERIOD`; `PREVIOUSMONTH` is `parallel(-1, month)`): the days of each row moved by n units and filled out to whole units, read up to `as_of`; a state is read on the last of those days (the close of the previous month in a month that `as_of` cuts); units as for `shift` but `day`; refused when a calendar key of the request is shorter than the unit, with a life window, a window, a funnel's step, a step of life in `by` (one that `@by` or `@total` keeps out of the measure is no reason, where another measure of the answer is broken down by it), and before `delta` or `relative_change` |
| `shift(n, period)` | `shift` by n lengths of the request's `period` (Rill's previous period, MAQL's `PreviousPeriod`): whole calendar months by months (the first quarter against the last quarter of the year before), any other period by days (1-20 March against 9-28 February); refused without `period` |
| `before(date)`, `after(date)` | only the days before `date` (not `date` itself), or `date` and later, inside `period`; in place of a date, a period in the words of `period` (`before(this month)`, `after(last 7 days)`, `before(last quarter)`) stands for its first day, counted back from `as_of` (with `as_of: data`, from the data's end): two halves of one period in one request (`revenue@before(2000-03-11)`, `revenue@after(2000-03-11)`); `after(a)@before(b)` keeps a .. b − 1; with a life window it cuts cohort days, with a shift the moved dates |
| `last(n, unit)` | a rolling window: the n units up to the last day of each row (a unit of the model's `calendar` too, but `retail_month` and `retail_quarter`); with a life window, of cohort days (`retention@D30@last(7, day)`: the cohorts of the 7 days up to each day), with a trim, outliers ranked in each window; with a shift too (`buyers@D30@last(7, day)@shift(-1, month)`); on a nested measure over a formula (or in its formula), the groups of each row's window (`median_aov@last(28, day)`: the customers with an order in those 28 days; `daily_revenue@last(7, day)` by day: a moving average; `avg_headcount@last(5, quarter)` for a year: the mean of its opening end and its four, `{agg: avg, of: headcount, per: quarter}`); a key the window holds rows for is a row of the answer, also with no row in the period |
| `to_date(unit)`, `to_date` | from the start of the row's week, month, quarter or year (or of its period of the model's `calendar`: `to_date(fiscal_year)`; or of the data) up to its last day; with a life window or a trim as `last` |
| `total(d, …)`, `total` | the total over these dimensions of this answer: not broken down by them (by none), the value repeats in their rows. The request's filters cut it, those on the same dimensions too (`ignore(d)` lifts them) |
| `by(d, …)` | broken down only by these dimensions of the breakdown (a dimension `by` has not changes nothing): `total` of the others |
| `ignore(d, …)` | the request's filters on these dimensions do not cut the measure; `ignore(period)`: nor does `period` (the whole history next to the period; when every measure of the request has it, by dimensions alone, the rows are those without `period` too, and so are the groups of a nested measure under it: the average per customer over every customer; a state: the whole period of each calendar key, up to as_of; a funnel's step: every start up to as_of) |
| `anchor(name)` | every life of the measure starts on this anchor of `entity.anchors`, whatever the request's `anchor` (DAX's `USERELATIONSHIP` in one measure): its life windows, cohort keys, steps of life and trims; the other measures keep the request's |
| `each(measure)` | the life window it stands with is counted around each event, the rows a count measure counts, not from one anchor per entity: `songs@each(downgrades)@life(-7, -1)` the songs of the 7 days before every downgrade, a row in two windows counted with both (DAX's `SUMX` over the events of `CALCULATE`); `period` and calendar keys read the event's day, filters cut the counted rows |
| `version(last)`, `version(first)`, `version(previous)` | of a fact with `versions`, the version of each record that is read: the latest, the first, the one before the last (a record with one version has none, and is not counted): `amount - amount@version(previous)`. Not by a key that tells versions apart, where each row is one: there `amount - amount@total(published)` compares each with the last |
| `share(X)` | the measure with X (one modifier: a filter, life window, shift, shift by period, window, `ignore`, trim, cap, cut, anchor or `same_entities`) divided by the same measure without X, whatever the order of the other modifiers: `revenue@D7@share(paid)` is `revenue@D7@paid / revenue@D7`, the share of paid in the first 7 days' revenue; X already in the context is removed once from the whole (`revenue@paid@D7@share(paid)` is `revenue@paid@D7 / revenue@D7`). Empty where the whole is 0 or empty. `share(total(country))` and `share(by(channel))` are refused (the total over the row): the part of the row is `share(country)`, the dimensions the total is over. Refused too, as `delta` and `relative_change`, on a formula whose value is a comparison (true or false) |
| `share(d, …)` | d dimensions of the model or of the calendar: the part of the row in the total over them, `revenue@share(country)` is `revenue / nullif(revenue@total(country), 0)` with the other modifiers and the request's filters on both sides; a measure that does not add up is divided by its own value over all the rows, so its shares need not add up to 1; 1 in a total row, and in every row of an answer without d in `by` (note `SHARE_ALWAYS_ONE`). A model's modifier cannot have the name of a dimension |
| `delta(n, unit)` | the measure minus itself shifted n units (`delta(-1, month)`: this month's revenue minus last month's), in any order among the other modifiers; unit as for `shift`, or `period` for n lengths of the request's `period`. The other modifiers hold on both sides, and both sides read their rows up to `as_of` (the same days; the measures under a nested measure too); a trim or a cap by a quantile is cut at one threshold on both sides, its quantile read over both sides' scores, in a nested measure's groups too (`TRIM_POOLED`; SEMANTICS 6). Refused with `parallel(n, unit)`, with another shift than its own, or with a life window that does not go with a shift (as `shift`) |
| `relative_change(n, unit)` | `(the measure - the measure shifted n units) / the measure shifted n units`, a fraction (0.25: 25 % more), empty where the shifted value is 0 or empty (Looker's `relative_change`, Power BI's `DIVIDE`), in any order among the other modifiers; `revenue@relative_change(-1, period)` compares with the period of the same length before `period` |

### limits

How much one request may ask for, in `maratus/limits.py`. Past one the request is refused with a
`QueryError` (`BAD_VALUE`, or `BAD_FORMULA` for a formula) before it is compiled, by the engine itself and so by the
MCP server, the HTTP example and the PostgreSQL endpoint alike: a request comes from outside, and is compiled in the
caller's process (docs/design/security.md: what each one stops, and the times measured without it).

| limit | number | what it counts |
|---|---|---|
| `MAX_LIMIT` | 100 000 | rows of an answer (`limit`) |
| `MAX_MEASURES` | 500 | measures one request names: `measures`, `formulas` and `having` together |
| `MAX_VALUES` | 10 000 | values of `filters` together, those of the definitions too |
| `MAX_BRANCHES` | 50 | values of a parameter in `by` (of several: their combinations), each an answer of its own in the statement |
| `MAX_TEXT` | 4 000 | bytes of one text value in UTF-8 (a filter, `contains`, a parameter, a cell of `rows`, a `values` search): Oracle's longest literal |
| `MAX_DEPTH` | 32 | nesting of a formula of the request (parentheses, `CASE`), of `filters` (`or`, `and`), and of formulas that name formulas |
| `MAX_NESTING` | 128 | lists and mappings of a request, one inside another |
| `MAX_TOKENS` | 1 000 | names, numbers and signs of one formula of the request |
| `MAX_SQL` | 20 000 | characters of a query from outside (`difference_sql`, `read_sql`) |
| `MAX_REFERENCES` | 1 000 | measures a formula of the request reads once the formulas it names are written out (`f2 = f1 + f1` doubles) |

A number in a request is finite and has at most 38 digits (NaN and the infinities have no SQL literal); a text holds no
NUL and no lone surrogate. Dates are those of the years 1 to 9999, also the ones the engine counts from them (as_of
`0001-01-01` with `D7` is refused). `values` takes `limit` up to 1 000, `rows` up to 10 000, `change_by` up to 1 000.

## An answer

### notes

Each note of an answer has a code and a text: `{"code": "NO_LINK", "text": "..."}` in JSON (`result.to_dict()`, the
Parquet metadata, a materialised view's comment); in Python a note is its text, a string, with `.code`. The code is
stable, the text may change between versions.

| code | when |
|---|---|
| `NO_LINK` | a measure is empty in the rows broken down by a dimension its fact has no link to (a funnel's step, by a step of life or the life stage): a total or subtotal row that adds that dimension up has its value; in every row when the dimension is one of a filter, a modifier or the measure itself |
| `NO_ROWS` | the request has no rows: no measure makes rows of the breakdown; the note names measures of the model that have a link to it, and for a count of the rows of a table that others join (orders by the category of their lines) the measure that counts them there |
| `GUARD` | a measure is shown only where the model's guard holds |
| `GUARD_OFF` | a measure is shown without its guard, which the request turned off; or the groups of `engine.lifetime` without the model's `min_group`, which a fit does not apply |
| `NOT_TRIMMED` | a measure of a fact without an entity (with a trim's `per`, without a link to that dimension) is not trimmed: it is taken whole |
| `CAP_OTHER_MEASURE` | a measure under a cap of another measure is not changed by it |
| `TRIM_POOLED` | a trim or a cap (a quantile, not `drop_largest` nor `per`) inside `@delta` or `@relative_change`: its threshold in each group is read over the scores of both sides compared (this period's entities and those of the one compared, an entity of both counted on each side), so both are cut at one value (Wang and Burke); a side's value can differ from the measure asked alone, which keeps its own row's threshold. In the groups of a nested measure too, and in the change that `change_by` shows |
| `TRIM_KEYS_DIFFER` | a trimmed measure falls in other rows of the breakdown than the ones its outliers are ranked in |
| `SHARE_ALWAYS_ONE` | a share whose part and whole are the same, or `share(d)` in an answer that is not broken down by d: always 1 |
| `COMPARE_SAME` | a shift (`@shift`, `@parallel`, `@delta`, `@relative_change`) that brings no other period into a row, so that the measure is beside itself. The context already has that shift (a formula shifted from outside): always 0. From `engine.run`: neither `period` nor a calendar key says which days to compare, and the latest row of the fact, by the data profile, moved, is still not after `as_of` (`revenue@relative_change(-1, month)` by country, the data ending two months ago): always 0; not where `as_of` cuts days off the shifted side, a difference that is right. A breakdown, or a filter, by a column read from the row's own date (the month of a joined table of dates), or by the cohort over a life window, which a shift does not move: February is beside February. The note names what to add: `period`, or the calendar key (`month`) |
| `WATERMARK` | a fact with a `watermark` is read up to its own last day of data where that comes before as_of: its windows, states, shifts and life windows stop there, the cells of a triangle are lived by it, a row after it is empty for its measures, and so is every row when `period` starts after it |
| `AS_OF_DATA` | the request has `as_of: data`: the day it is as of, the last day of data of each fact that decided it, and the facts read that have no `watermark` and did not. A fact without one ends on the day of its latest row, taken whole; the note gives the time of that row when the column holds one, as the day may be loaded in part |
| `SQL_AS_OF_NOW` | the answer reads a table given by `sql` whose query makes a row of several rows (an aggregate, a window, a join), as of a day before the last complete one: as_of does not reach inside the query, so the row is made of everything the tables hold now, what came after as_of too |
| `YOUNG_ENTITIES` | a dimension from a life-window measure has no value for entities too young for the window |
| `LEFT_OUT` | a dimension from a measure has no value (not 0) for the entities its measure leaves out (a trim, a condition on the entity's own dimensions): they are in its empty row |
| `QUANTILE_GROUPS` | a dimension in groups by the quantiles of a measure (`bins: {quantiles: 4}`): which entities are ranked (every one with rows of the measure, or those of `among`; not those the request's filters keep), and that equal values share a group, so a group may be larger than the others or have nobody |
| `PEERS` | a dimension from a measure put together over the entities most like the row's (`peers`): who they are, never the entity itself; those as near as the last are all in, and one without rows of the measure adds nothing |
| `MIN_GROUP_MERGED` | rows of small groups are merged into the row is_other |
| `OTHERS` | everything `limit` leaves out is one row, is_other (`others`): which groups were kept, and by what |
| `EMPTY_IN_OTHER` | a measure has no value in the row is_other (in the totals row of the rows shown, `totals: shown`) |
| `SPINE_TOO_LONG` | too many periods to fill in: only the rows with data are shown |
| `CALC_NOT_IN_TOTALS` | running, first, previous, next, payback, average, forecast, backtest, zscore, anomaly, survival, shrunk and streak are empty in the totals row (and in subtotal rows without the key they go along): they go along the rows of the breakdown. A rank there is 1, the one row of its level |
| `SERIES_PER_PART` | a calculation along a date beside a part of it that names no period with it (`day_of_week` by `month`) makes a series of each value of the part: the Mondays of one month, then those of the next. A year and `month_of_year` name a month, a month and `day_of_month` a day: there the calculations go from one to the next, as by `month` or `day` |
| `STREAK_FROM_PERIOD` | `streak(...)` reads the rows of the answer: a run that began before the start of `period` is counted from there, so it may be longer than it shows. Start `period` earlier to count it whole |
| `HAVING_NOT_IN_TOTALS` | the totals row (and the subtotal rows) count the rows that `having` leaves out (not for a `rank(..., all_levels)`, which keeps or drops them too) |
| `TOTALS_SHOWN` | the totals row counts the rows shown alone (`totals: shown`), those `having` and `limit` keep, computed again from their rows |
| `LIFE_UNBOUNDED` | a breakdown by a step of life without a cohort key, `cohort` or `period` shows only the steps that every cohort up to as_of has lived: the youngest is as_of itself |
| `NOT_COHORT_SIZE` | a measure of a fact on the entity's own table, whose `date` is SQL over the anchor (`coalesce(signed_up, imported)`), is read by steps of life or over a life window that starts after day 0: it counts the entities in the step of that date, the first, so it is not the size of the cohort and what is divided by it is empty in the later steps; the size is a fact dated by the anchor's column |
| `DATED_BEFORE_ANCHOR` | a fact the answer counts from the anchor's day on (a life window from day 0 or later, `cohort`, a cohort key, a step of life) has rows dated before their entity's anchor (what a customer looked at before the first order), or of an entity whose anchor is empty (who never ordered), by the data profile and over the whole history: no cohort and no day of life counts them (added by `run`); not for a window of days before the anchor. And a window in hours (`life(0, 23, hour)`), found by the `time` of a row, is broken down by a step of life, which is one of dates: there may be rows dated before their entity's anchor, which lie in no step and are left out, so the steps may add up to less than the window |
| `TOTALS_WIDER` | the totals row (a subtotal row) of a breakdown by cohort or step of life also counts rows no row of the breakdown shows, when the cohort or the step is added up |
| `STATE_DAY` | a state (a measure of a fact of intervals) without a calendar key is read on one day, which the note names |
| `STATE_DAYS` | a state read over days (`touching`, `each_day`, `average`) without a calendar key and without `period` is read from the first day of its fact's data to as_of, which the note names |
| `STATE_AXIS` | a state by a key of a second time axis is read on each entity's own days of each step, and counted for an entity once it has lived the whole step by as_of |
| `WHOLE_TABLE` | a measure of a table taken whole (`unlinked: whole`: a calendar's days) read without `period` and without a calendar key counts every row of the table up to as_of, also the days before the other measures have rows: an average per day divides by them all; give `period` |
| `ARRIVALS` | the starts of a fact of intervals (`read: started`) counted by a cohort (`cohort`, a cohort key) also count, on its entity's anchor day, a row that started before that day and is still held when it comes: the opening plus the starts less the ends is then the closing in every row of a cohort |
| `AFTER_AS_OF` | nothing after as_of is known, and no row dated after it is read: a measure is empty, not 0, in a row `fill` adds after as_of (`period` or `cohort` reaching past it), in every row when `period` or `cohort` starts after it, and, shifted forward, where the days it asks for start after it; a window over a life window is empty in the rows after the last cohort day old enough for it; a life window, in the rows whose cohorts are all too young for it |
| `CHART_POINTS` | the rows are the points of a line chart (`chart`), so many for so many rows of the answer: to be drawn, not added up or averaged |
| `HOUR_OF_DATE` | an answer by `hour`, `minute` or `hour_of_day`, or under a filter on `hour_of_day`, reads a fact that names no `time`: its rows are at the hour of its date column, and where that holds dates alone every row of a day is at 00:00 (hour 0). Not said when the engine has read the column's type and it holds times |
| `HOUR_TWICE` | an answer by `hour` or `minute` reads rows at instants (`zoned`) over a day the clocks go back: the hour that comes twice is one row, which counts both |
| `TIMEZONE_UNUSED` | the request names a `timezone`, and no row the answer reads holds an instant (a column of its table's `zoned`): days and times without a zone are read as written, so the zone says only which day is today |
| `ROW_CLOCKS` | the answer reads a fact whose rows are each on the day of their own zone (`zone` of its table), and the request names a `timezone`, which does not move them, or the last day read is not over in every zone of the world yet |
| `BY_CLOCKS` | the SQL of a measure, a dimension or a funnel the answer reads, or a formula over two measures that are times (`last_seen - first_seen`), takes the time between two moments (columns of `zoned` or `zone`) in a form the engine reads by the clocks on the wall (`began - date_trunc(...)`, `age(a, b)`, `{dimension}` of a moment): the form, and how to write it; where the zone's clocks change; `check` says it too |
| `HOURS_SO_FAR` | an answer by `hour` or `minute` with `as_of` today: no row is added after now, and the row of now counts a part of its hour |
| `DORMANT_SO_FAR` | the answer has dormant rows of a period not over by `as_of`: they count the entities active in the period before and not back yet, so the number can only fall until the period ends; it does not say how many went dormant in the period |
| `LIFE_MIXED` | a measure of the request (a formula of the request or of the model, a share such as `revenue@share(D7)`) reads measures with a life window and measures without one (or a shorter one): in a row with cohorts too young for the window its two sides count different cohorts; also when the window is a parameter in `by`: the rows of a longer one leave out younger cohorts |
| `VALUE_REPEATED` | a measure's value is read through a dimension of another fact's table, or a dimension from a measure (an order's review on its items): a row of that table is counted once per row of the fact, not once per row of the answer. Not for a lookup table no fact is on (a campaign's channel, a currency), nor where a value is read by one row at most (a value per entity on the table of the entities, or on a table keyed by them) |
| `NOT_IN_FORCE` | a measure's value reads a dimension of a state (a rate at the row's date): a row with none in force has no value |
| `MANY_VALUES` | a breakdown by a dimension reached through a bridge: a row with several of its values is counted in each, so the rows add up to more than the total |
| `ALLOCATED` | a dimension reached through a weighted bridge (`bridge: {column, weight}`), for a weighted measure (`sum`, `count`): a row with several values of it is split among them by its share, so the rows add up to the total (a total counts it once, a filter only the share of the values it keeps, and a row whose key has no row in the bridge is counted whole) |
| `WHOLE_ROWS` | a measure over a weighted bridge (`bridge: {column, weight}`) that a weight has no meaning for (`count_distinct`, `median`, `quantile`, `min`, `max`) when the weighted dimension is only filtered (`filters`, a filter modifier or the measure's `where`) and is not among the keys of its rows (`by`, `per`): each row with at least one member that passes is counted once, with no weight, as over a bridge without weights, while sums and counts over the same bridge still read its share (so a sum divided by such a count is a share over whole rows); the note names the measures, the filter and the bridge |
| `ROWS_CUT` | only the first rows are shown: of an answer (the MCP server's limit), of the rows behind a cell (its `limit`) |
| `APPROXIMATE` | the request asked for sketches in place of exact distinct counts or quantiles: the note names the measures read so, how large the error is, and which have no interval and why (or says that the database computes them exactly) |
| `CANDIDATES` | the largest groups were chosen on a sample of the entities and then counted exactly: how many were counted, on which sample they were chosen; a group the sample missed is not shown |
| `CHANGE_NOT_ADDITIVE` | the members' changes of a measure that is not a sum or a count do not add up to the whole's change: no share is given |
| `CHANGE_COMPARED` | which period the changes compare `period` with |
| `DIFFERENCE_PARTS` | how the parts of a difference are computed: each difference's change averaged over every order of the differences (its Shapley value), from how many steps; they add up to end - start |
| `DIFFERENCE_JOINED` | a difference takes the measure's differences (its name, its modifiers) as one part: a step taking them one at a time cannot be computed (the note gives the reason), or its share or comparison (`@share`, `@delta`, `@relative_change`) differs; between two models, differences of the model joined because a model in between does not load or cannot answer |
| `DIFFERENCE_EMPTY` | a step of a difference has no value in some rows (empty, not 0: a ratio over no rows, a value the step leaves empty): the parts of those rows are empty; the note names the first such step |
| `DIFFERENCE_SPLIT` | a difference's parts split inside the measure (by the terms of its formula, or the totals row into mix and rate), and the rows where the split is not given, with the reason |
| `DIFFERENCE_OUTSIDE` | a query from outside read as a request of the model (`difference_sql`): the request, and what the query counts otherwise (the gaps, the part `the query -> its reading`); what the query does that is easily missed (a LEFT JOIN that counts as an INNER JOIN, `count(column)`, a DISTINCT that takes out rows), with the rows it is true of; and rows where the reading differs from the query with no gap found |
| `DIFFERENCE_PAIRED` | a filter modifier on one side of a difference and the same condition as a filter of the request on the other: one part, `where: ... -> @modifier`, or none where both count the same rows; the note says which, and what may make them count different rows |
| `DIFFERENCE_NOISE` | a difference with `intervals`: what the intervals of its start, end, parts and whole difference are (the delta method over every step's entities' totals side by side), with `split` those of its terms' or mix and rate's rows (the delta method over every step's terms), or by the Poisson bootstrap (each number computed per replicate, the same weights in every step), and which numbers have none, naming the step and why |
| `DIFFERENCE_ROWS` | the rows a difference's two requests count on one side only: how many on each side and the sum of their values (the end's less the start's is the cell's difference) |
| `SPLIT_COMPARED` | which periods a split into mix and rate compares (the start, the end), and what its parts are |
| `SPLIT_NOT_ADDITIVE` | a split's groups do not add up to the whole (a row in several groups: a distinct count over a dimension of the rows, a dimension through a bridge; or no link to the dimension), or the measure is not its numerator over its denominator: the groups and their values are shown, every share and part is empty; the note gives both numbers |
| `SPLIT_EMPTY` | a split's denominator (or volume) is 0 over all the groups in a period: no group has a share, no part is given |
| `SPLIT_ONE_PERIOD` | groups of a split with a denominator in one period only (new or gone): no rate in the other, so their whole part is mix; the note names them |
| `SPLIT_NO_BASE` | groups of a split with a numerator but no denominator in a period (revenue with no new customer): no share times rate, their parts are empty and their part of the change is in none of the parts of the totals row; the note says how much |
| `SPLIT_SIMPSON` | every group's rate moved one way and the whole's the other (Simpson's paradox): the note gives the mix and the rate |
| `DRIVERS_CHANGE` | the change a search for its drivers explains: the measure over both periods, the change, what the columns are |
| `DRIVERS_OWN` | ranked dimensions whose value is a measure made of the same base measures as the measure searched (orders per visit against revenue over orders): they explain the change by construction |
| `DRIVERS_NOTHING` | dimensions that explain less than `min_share` of the change, each with its score, or that have one group |
| `DRIVERS_SKIPPED` | dimensions the search leaves out, each with its reason: more than `max_groups` groups, no link to the measure's facts, groups that do not add up, refused |
| `DRIVERS_CUT` | the search took the first `max_dimensions` dimensions; the note names the others |
| `DRIVERS_TREE` | the nodes of a decomposition tree (`drivers_tree`): each split by the dimension that explains most of its own change, every part in the whole's units (`weight`), so that a node's mix and rate add up to its part and its children's parts sit inside its rate |
| `DRIVERS_TREE_SKIPPED` | a node of a decomposition tree is not split: filtered to its group, its numerator or denominator is not the group's (a guard, a dimension through a bridge), so its parts would not add up to its group's |
| `NOT_RANKED` | a trim or a cap does not rank the rows without an entity (a guest's order) or without a value of its `per`: a trim keeps them whole, or leaves them out with `unranked: drop`; a cap leaves them as they are. Said of every trimmed measure of a fact other than the entity's own table by a compiled statement, which does not know whether there are such rows, unless the fact's `not_null` names the column; `run` counts them among the rows the answer reads and leaves the note out where there are none (where it cannot count, by a rollup or in a merge of small groups, it asks the data profile for the rows without an entity) |
| `PARTLY_LIVED` | not finished: a life window counts only the part of a row's cohort old enough for it by as_of (the cohort period that holds the last day old enough): complete(x) marks such rows; `run` leaves it out when the answer does not have the row it names, and adds `YOUNG_COHORTS` for the cohorts after it that have no row |
| `SERIES_CUT` | a series (`engine.series`) leaves out the rows it cannot place: the periods where a measure is not whole (as_of, the start of `period` or a fact's last day of data cuts through them, or their cohorts have not lived a life window: a part of a period reads as a drop) and the rows without a date |
| `FORECAST` | a forecast's values in the rows flagged `is_forecast` are estimates: the note names the periods (or says how they follow from a fact's last day of data), the method and the periods fitted, the whole ones; another note says when rows were added past `period` to hold them (the measures still count `period` only, and are empty there) |
| `FORECAST_FACTORS` | the smoothing factors a forecast with `auto` chose for each series (the values of the other keys of `by`), read from the answer's rows: the same numbers as the columns `<measure>__alpha`, `__beta`, `__gamma`, `__phi` |
| `FORECAST_SEASON` | the length, in periods, of the season `season, auto` found in the values of each series, read from the answer's rows: the same numbers as the column `<measure>__season` (or that none was found) |
| `FORECAST_METHOD` | the method `forecast(x, n, auto)` chose for each series (the values of the other keys of `by`), read from the answer's rows: the same names as the column `<measure>__method` |
| `BACKTEST` | a backtest's values are the error of a forecast method on the series' own last periods: the note names the periods held out (or says how they follow from a fact's last day of data), the method fitted on the periods before them, and the error; the same on every row of a series |
| `ANOMALY` | how a `zscore`, an `anomaly` or a line of its band (`expected`, `expected_low`, `expected_high`) of a formula was decided: the n rows before the row (not the row itself) along which key, mean and sample standard deviation or median and median absolute deviation (× 1.4826), the threshold, where it is empty |
| `PROJECTED` | projected(x) adds the cells of the triangle the cohorts have not lived by as_of (up to the largest step found), marked by the column `is_estimate`: projected(x) there is an estimate (the cohort's last lived cell times the older cohorts' growth from step to step), every other measure and calculation is empty; with `projected(x, tail, n)` n steps past the largest are estimate rows too; with totals or subtotals, how a total row sums the cells under it |
| `SAMPLED` | the request read a sample of the entities: the note says which, and lists the measures scaled with an interval, scaled without one, read as they are, and read in full; which entities are kept whole; on ClickHouse with `sample_by`, that the sample is another than md5's; and, with an error target, how the fraction was found |
| `NOT_ESTIMATED` | a measure a sample of entities cannot estimate (a distinct count of other values than the entity; with entities kept whole, a quantile and a standard deviation) is empty: ask without `sample` |
| `PADDED` | the database compares text with its trailing spaces cut (SQL Server, ANSI padding): a filter value that ends with a space is the same value there as without its trailing spaces |
| `YOUNG_COHORTS` | a nested measure per a cohort key (the average cohort) counts a cohort in a life window or a step of life once the whole of it has lived it by as_of: a cohort a part of which has is no group yet. And of a life window (`arpu@D30`) the cohorts too young for it that the answer leaves out where no row and no other note says so (alone by `cohort_month`, by country, in one number): after which day; `run` says it only when the data has such cohorts, where the data profile knows it |
| `NOISE` | the request asked for `intervals`: what they are (the entities' own totals, the delta method with the covariance), the level, what the interval is clustered by (`clusters: <entity table>`), the measures with one, the exact ones, and those without one with the reason; a measure that is an average over rows that repeat the entity says that the dependence within another dimension (a product) is not counted; in `mix_rate`, `drivers` and `drivers_tree`: the parts' intervals, or why there are none (then a search ranks by the values) |
| `SURVEY_INTERVALS` | the request asked for `intervals` of measures weighted by the sample design of a fact (`survey`): which, from which replicate weights, by which method, how the variance is summed, where both ends are empty |
| `SURVEY_NO_REPLICATES` | the interval of a measure weighted by a survey's weight whose fact gives no replicate weights: the rows are taken as independent draws, so it is not the survey's margin of error |
| `WITHIN_NOISE` | from the rows (`engine.run`): a comparison (`@delta`, `@relative_change`) whose interval holds 0 in some rows, how many of how many: there the change is within the noise, not a rise or a fall; in `mix_rate`: the change and the groups' rate parts that hold 0; in `drivers`: the change within the noise and the dimensions not ranked for it; in `drivers_tree`: the groups not split for it; in a difference with `intervals`, each part and the whole difference whose interval holds 0 |
| `FDR` | in `drivers`, `drivers_tree` with the noise checked: how many tests the search tried (every group's lift, each dimension's mix), how many would look real by chance, how many pass unadjusted and the Benjamini-Hochberg correction; a group that does not pass is not named as a cause (its q-value is the column `top_q`) |
| `REGRESSION_TO_MEAN` | in `drivers`: the top group moved the way of the change and had been the furthest against it at the start (the lowest, then rising): part of its move is expected, not a result |
| `INTERVAL_CLIPPED` | from the rows (`engine.run`, the delta method's intervals): a measure that cannot be negative (a count, a distinct count, a sum marked `never_negative` or found so by the data profile, a formula of them by `+`, `*`, `/`) whose interval passed below 0, or `@relative_change` of one below -1, in some rows, how many of how many: its low bound is clipped at that bound there, so the interval is approximate in those rows; `NOISE` names the measures kept in their range |
| `INTERVAL_FEW_ENTITIES` | from the rows (`engine.run`, the delta method's intervals): a nested `sum` or `avg` (`avg` of `aov` per country) whose interval stands in some rows on fewer than 100 entities with a value there, all the groups of the row together, and of a formula or a comparison the side with the fewest: it may be too narrow there, how many rows of how many; with `bootstrap` or total rows `NOISE` says the rule instead, with `sample` the column `is_few_sampled` marks the rows |
| `INTERVAL_FEW_ALONE` | from the rows (`engine.run`, the delta method's intervals): a distinct count of other values than the entity (`campaigns_used`) or a count of groups, where none of them is held by one entity alone and nothing else moves the measure: no interval, both ends empty, in how many rows (by every method; not where there are 30 entities or more to a value: all of them are found); and where fewer than 5 are: nearly every value has been found, and the interval may be too narrow, in how many rows; with `bootstrap` or total rows `NOISE` says the rule instead |
| `INTERVAL_TIED_THRESHOLD` | from the rows (`engine.run`, the delta method's intervals): a measure under a trim or a cap whose threshold sits, in some rows, between two or three scores that many entities share (a count of rows per entity: 3 for 81 % of the entities, cut at 0.8): with another draw of the entities it jumps, so the interval may be far too narrow there, how many rows of how many; or near a gap in the scores, which it may jump; not in a comparison, whose sides are cut at one threshold; with `bootstrap` (which holds no better) or total rows `NOISE` says the rule instead |
| `UNUSED_NAME` | a formula of `formulas` or a definition of `define` that nothing names: `measures`, `having`, `sort`, `sample.whole.measure`, or a formula that is itself named. It is not in the answer; put it into `measures` |
| `DEFINED` | the measures the request defined in `define`, each in words (`brands_bought (count_distinct of brand over purchases)`): in no model, so no one owns their definitions yet; the command `define` writes them as entries for the model |
| `WINDOW_SO_FAR` | the `period` of a definition (`define`) ends after `as_of`: the value per entity is counted up to `as_of`, so a 0 is not yet "did not" |
| `SPINE` | a feature table over a spine: each row as of the day before its `spine_date`; the spine's keys are rows of each day's answer: where the measures have no row of the key, a sum or a count 0 and a derived measure its formula over those, a window over dates, a measure that ignores a filter or `@total` what it reads; in every row, empty for the entity before its anchor, too young for a life window, left out by a condition on its own dimensions or by a trim (ranked among every entity of the day); a calculation over the answer's rows named, empty in an added row; or empty with `"fill": false` |
| `SPINE_LEFT_OUT` | how many pairs of a spine have a key its table does not hold (the entity table, or the table of the dimension `by` names): they have no row |
| `FILTER_VALUE_NEAR` | a filter value (`filters`) is not one of its dimension's `examples` but differs from one only by case or spaces: it is compared as written; the note names the example |
| `FILTER_MATCHED_NOTHING` | a text value of a filter (`in` or `not`, under `or` and `and` too) is in no row of the data: of the dimension's table (a table with a key), or of the fact's rows of the period (a column of a fact's table, a dimension of facts; up to as_of without `period`); one note per filter, naming the values and a spelling the data has case and spaces aside. The exact match is plain equality on the column; a conclusion about the measures ("every measure it cuts is 0 or empty", "it leaves out no row") is left out when the probe looked only at the rows of the period and a measure of the request reads rows outside it (a shift, a window over dates, `@ignore(period)`, a life window, a state, a funnel's later step, or a fact of another date). A state, a first or last value is looked for in the rows it is taken from, a column of a table of groups or of a fact of changes in the rows the table is made of, up to as_of. Not looked for: dimensions from measures, over dimensions, behind a bridge, of columns of groups that count or add up, of dates, with `values`, calendar keys; at most 50 values a request, of whole filters in its order. Added by `run` from the one statement it sends, `Compiled.probe.sql` (the answer with the presence of each value); `Compiled.sql` is the answer alone |
| `PERIOD_CUTS_TOO` | `period` and a filter on another date (the day a ticket was opened) ask for the same days: `period` cuts the fact's rows by the fact's own date too, so what happened after it to those the filter keeps is not counted; leave `period` out to count it |
| `KEY_REPEATED` | a table with a key has rows that repeat a value of it, and the answer counts them as they stand: a fact's own rows (a key declared on a fact's table that is not one), or a table no one row per key can be made of on this database (a column of a type without a maximum, or not known to the catalog): the numbers over those rows are too large; read in the engine's data profile, once, when it is made with a connection (`engine.read_profile(con)`, `Engine(..., profile=...)`) (added by `run`) |
| `KEY_ROWS_DIFFER` | first of the notes: a filter, a condition or value of a measure, `by`, a cohort or a life window reads a column on which the rows of a repeated key differ (stores.city is Moscow in one row of store 1 and Kazan in the other): it is empty for them, so a condition leaves out the rows joined to that key, and a breakdown has them in the empty group. The note names the column, what reads it, how many keys, and how many rows of each fact are joined to them (over all its history, where the profile's budget let them be counted), by the data profile; not said where no row is |
| `KEY_READ_ONCE` | a table the answer reads by its key (a dimension's table, the entity's) has rows that repeat a value of it, by the data profile: it is read one row per value, so nothing is counted twice; a column has the value every row of the key has, and is empty where they differ. So too where the key repeats only as a join compares it, the two sides being of different types ('1' and '01' beside a number), and of a column that names the entity, then read in one writing. `engine.check()` names the table |
| `KEYS_NOT_CHECKED` | the engine has no data profile (made with `check_keys=False`, or without a connection and given one only in `run`), or its profile did not check these keys (its budget spent, `profile_seconds=0`), and the answer reads tables by their keys: without a profile a repeated key would go unnoticed, with one that did not reach it the table is read one row per key, the same numbers slower; so too a table written to since the profile read it, by the catalog (added by every way of asking that returns numbers: `run`, `rows`, `features`, `series`, `bridge`, `mix_rate`, `drivers`; a profile given to an engine counts only for the tables it read as that engine reads them: the same relation, database and size by the catalog) |
| `HIERARCHY_BROKEN` | the data of a hierarchy the answer reads is no tree, by the data profile: nodes in a circle or under one, a way up longer than `max_levels`, a node in several rows (two parents), a parent that is in no row; of a closure table, a node with no pair with itself, two ways up or a pair missing, an end of a pair that is no node. The note says how many nodes, and what the numbers do with them |
| `HIERARCHY_NOT_CHECKED` | the answer reads a hierarchy whose data was not looked at: no data profile, or its budget spent |
| `DATA_ENDS` | the request's `period` runs past the last day with rows of a fact it reads (the data profile's freshness), and the fact has no `watermark`: its measures there count no rows because none are loaded (added by `run`); of a fact of intervals, that after the latest start those still in force are counted, and to which day; of a fact on a table of groups or of changes, where the data of the fact it is made of ends; of one on a union, also each part the answer counts that ends before the others, unless another part goes on from there within a week (one log cut into yearly files); of rows on a few regular dates (a snapshot a year), once the next date is due; of one read for a dimension only (a value per entity counted up to `as_of`, a first or last value, a state made of changes), that its values are those known by that day; of one a value per entity counts in days of its own (dates in the model, a window of `define`) that run past the data, that an entity with nothing in them may only have no row loaded yet (where the request's `period` ends says nothing of it); of measures in days of life (`arpu@D90`, a breakdown by `life_month`) where the data ends before `as_of`, with a `period` or without: from which day on the cohorts shown as whole are not |
| `DATA_GAP` | a fact the answer reads (of one on a table of groups, the fact it is made of) has no row at all, for anybody, in a period of the answer, inside its data or before its first day (by the days the data profile found rows on); of a fact on a union, also a part the answer counts that has none there while others have: a sum there is 0 whether nothing happened or nothing was loaded. The note names the periods: those of the calendar key up to a month, else the whole months inside `period`; by day or week a gap shorter than a week only for a fact with rows on nine days of ten. Of rows on a few regular dates (a week or more apart, four distances of five within a fifth of the usual one) the periods between two dates are no gap, a missing date is; by a calendar key that shows them as 0 the note says so once (added by `run`) |
| `ROWS_WITHOUT_DATE` | a fact the answer reads has rows without a date (by the data profile, over its whole history: they are of no period), and `period` holds none of them, nor does a life window, `cohort`, a step of life or a cohort key of an entity: without the date the measure follows (one of the fact's `dates`), and of a fact on a table of groups the groups without it (added by `run`) |
| `ROWS_WITHOUT_ENTITY` | a fact the answer counts per entity (a cohort, a life window, a trim, a value per entity), or whose rows it filters or breaks down by a dimension from a measure (a value per entity), has rows without an entity, or with one the entity's table does not hold: no such count holds them. The number is of the fact's whole history (by the data profile), not of the request's rows, and the note says so (added by `run`) |
| `OTHER_ENTITY` | the request picks one of the model's `entities`: which names of the answer (a trim, a median per entity, a dimension from a measure) are values of each of them and not of the model's `entity`, and which facts name none of them and are read by their own date in a cohort or a life window |
| `ENTITY_NOT_DECLARED` | a measure in a cohort or a life window (`@D30`) reads a fact that declares no `entity`, so its rows are counted by their own dates, while its table has a column named as the entity's key (by the data profile's catalog), or, where that is a name every table may have (`id`, `uuid`, `key`), one named after the entity's table and it (`user_id` for `users` or `dim_users`), or another fact of the same table names the entity: likely `entity` was forgotten, and the number is another than the one with it. The note gives the line to write, or `entity: null` when it is meant; a measure with `life: false` has said so already, and a fact whose table has no such column (ad spend) has no note (added by `run`; `check` says the same of the model) |
| `PROFILE_NOT_CHECKED` | the data profile did not read a fact the answer reads (its budget spent, `profile_seconds=0`), or read it before the table was written to, where the three notes above would speak (added by `run`) |
| `ORPHAN_ROWS` | rows the answer reads have a key that finds no row of the table joined by it, where the answer reads a dimension through that join (in `by`, in the request's filters, in a condition or value of a measure the request computes): every value read through it is empty for them (its dimensions' empty group); counted in the statement `run` sends, on DuckDB, PostgreSQL, pg_duckdb and Oracle; not for a join no dimension is read through, nor for a table with `orphans: accept` (added by `run`) |
| `EXPERIMENT` | a request of an experiment: what each column is (the units counted from their first exposure, the measures read per unit and those read as ratios, the lift against the control, the level of the intervals) |
| `EXPERIMENT_ENDED` | a request of an experiment as of a day after its `ends`: read up to that day |
| `SAMPLE_RATIO` | from the rows (`engine.run`): the units the experiment assigned to each variant (exposed up to `as_of`, in one variant) against `split`, Pearson's chi-square and its p-value, at or above 0.001 |
| `SAMPLE_RATIO_MISMATCH` | the same below 0.001 (GrowthBook's and Eppo's threshold): the comparison must not be read, the units that stayed in each variant are no random split; the numbers are shown as they are |
| `VARIANTS_MIXED` | from the rows: the units exposed to two variants or more up to `as_of`, counted in none |
| `UNITS_UNKNOWN` | from the rows: the units exposed that are not rows of the entity table, which no measure counts |
| `CUPED` | the measures of an experiment adjusted by each unit's value before its exposure, how, and those not adjusted with why |
| `EXPOSURE_DAY` | facts a request of an experiment reads that have dates, not moments (no `time`): the rows of a unit's exposure day are counted whole, those before the exposure too |
| `PEEKING` | a request of an experiment without `sequential`: before its `ends` (or without one) its intervals hold for one reading at a planned size, not for a test read every day; at `ends`, for this reading |
| `SEQUENTIAL` | a request of an experiment with `sequential`: its lifts' intervals are always valid (mSPRT), the values' are for one reading |
| `RUNNING_NOT_ADDITIVE` | `running` or `payback` over a measure whose values do not add up along the rows (a distinct count, a state, a ratio or another formula that is not a sum or a difference of sums, a median or a quantile, a nested measure): the sum of the rows' values is not the measure over the rows so far, which is `x@to_date` |
| `PER_EMPTY_LEFT_OUT` | a nested measure per a dimension counts the groups with a value of it: the rows of its fact without one (counted in the statement `run` sends, on DuckDB, PostgreSQL and Oracle, only when there are some) are in no group, though a breakdown by the dimension shows them as a row |
| `NO_ROWS_NO_GROUP` | a nested measure over a formula that tests a measure for 0 or empty (`{agg: sum, of: "CASE WHEN members = 0 THEN 1 ELSE 0 END", per: entity}`): a group is a value of `per` that a measure of the formula has rows for, so an organisation without members is not counted, though the formula is 1 there. Not when a measure of the table with every value is in the formula (`organisations > 0 AND members = 0`), nor when the formula is 0 or empty without rows (`live > 0 AND events = 0`). Of `streak(orders = 0)` its condition is asked: a month without orders is no group, and ends the run |
| `FILTER_DISJOINT` | a measure's own filter (a modifier) and the request's filters on one dimension (or two modifiers) have no value in common, and filters are ANDed: nothing can be counted; `@ignore(d)` before the modifier lets the modifier replace the request's filter |
| `SHARE_ABOVE_ONE` | from the rows (`engine.run`): a share (`x@share(…)`, a measure whose formula is one) or a rate of counts is above 1 in some rows: how many of how many, and the largest. A rate of counts: a count divided by a count of the same dates (or sums of counts, no number scaling them) whose name or label has the word share, rate, conversion, retention, percent, percentage, pct, proportion, fraction, ctr or cr, and not `per` |
| `START_COUNTED` | from the rows (`engine.run`): a distinct count of entities in the first n days of life over a count of the cohort (`players@D7 / new_players`, `players@D7 / new_players@D7`, `retention@D7`) is 1 in every row: day 0 is the day the life starts, on which whoever started is counted. The note names the window without that day (`players@life(1, 6)`) |
| `ROWS_ABOVE_TOTAL` | from the rows (`engine.run`): with `totals`, the rows shown of a `count_distinct` measure add up to more than its total: one met in several rows is counted in each and once in the total. The note gives both numbers |
| `SHARE_IN_TOTAL` | from the rows (`engine.run`): with `totals`, a product with a share of the whole (`staff / staff@total(grade) * (pay - pay@shift(-1, year))`, an effect per grade) whose rows add up to another number than the totals row, where the share is 1. The note gives both; the effect of all grades is the sum of the rows, and a nested measure with `agg: rate` or `agg: mix` gives it in the total too. Not with `having`, `limit` or `totals: shown` |
| `TOTAL_ROUNDED` | from the rows (`engine.run`): with `totals` or `subtotals`, the rounded rows of a sum (`round: 0`, or a formula `round(revenue, 0)`) add up to another number than the total, which is counted from the rows and then rounded: 927,142 beside 927,141. The note gives both; the total is the number. Not of an average or a ratio, nor with `having` or `limit` without `others` or `totals: shown` |
| `SHARE_OF_FILTERED` | a measure divided by its own total over a dimension (`revenue@share(category)`, `revenue / revenue@total(category)`, or a bare `@total` with the dimension in `by`) in a request with a filter on that dimension, under `or` and `and` too: the total counts only the categories the filter keeps, so the share is of those; `revenue / revenue@total(category)@ignore(category)` is the share of all. Not said of an experiment's lift, which divides by the control's value |
| `DISTINCT_SUMMED` | a nested `sum` of a `count_distinct` measure (`{agg: sum, of: players, per: day}`) is more than that measure in the same rows: one met in several groups is added once for each. Both numbers, counted in the statement `run` sends (DuckDB, PostgreSQL, pg_duckdb, Oracle; not with a sample, a window over dates, another anchor or a merge of small groups) |
| `EMPTY_SKIPPED` | an `avg`, a `median` or a `quantile` left out rows without a value, 5 % or more of the rows it reads: how many of how many, and in a breakdown the group whose value stands for the smallest part of its rows, where that is 5 points below the whole answer's (a group without any value is empty and not named), with how many groups have a value in less than half of their rows; counted in the statement `run` sends (DuckDB, PostgreSQL, pg_duckdb, Oracle; with total rows not on Oracle, nor with `totals: shown`; not in a sample, not of a column in `not_null`, nor where the measure's `CASE` has no `ELSE`: that is a condition). Of a measure of a column with codes of `missing`: any aggregate and however few the rows, with the codes |
| `MISSING_CODES` | a key of the breakdown reads a column with codes of missing answers (`missing` of its table): how many of the rows read have no value of it, counted as `EMPTY_SKIPPED` is; or, where nothing is counted (a sample, a nested measure, the other databases), the codes that the key or the measure reads as empty. Also a key or a measure whose SQL gives the rows without an answer a value: the `ELSE` of a `CASE` that compares the column, or `least` and `greatest`, which pass over an empty value; not when the text asks for it (`IS NULL`, `coalesce`) |
| `TIED_AT_CUT` | a trim's cut falls between entities (values of its `per`) of one score: a quantile keeps them all, `drop_largest` leaves out some of them by their key; how many, in how many of the groups it ranks in. Counted in the statement `run` sends (DuckDB, PostgreSQL, pg_duckdb, Oracle; not with a sample, nor of a cap; with total rows, of the breakdown's groups or a threshold pooled over a comparison). Or `limit`, with a `sort` by a measure, falls between rows equal in every column of `sort`: how many are equal, shown and not (on every database, among the 1000 rows after the limit; beside a totals row on DuckDB, PostgreSQL, pg_duckdb and Oracle, and not with subtotals) |
| `CAVEAT` | the model's author wrote a caveat (`caveat`) on a measure, a fact or a dimension the answer reads: the text as written, one note for each text, naming everything read that carries it |
| `PARAMETER_DEFAULT` | a parameter whose default is a day (`age_date: {default: '2021-11-19'}`) is read by the answer, the request does not give it, and the default is another day than `as_of`: the note names the day, who reads it and how to give it. Not of parameters of other kinds (a currency, a number): those are choices |
| `UNITS_MIXED` | a formula (of the request or of the model, its guard too) adds, subtracts or compares (`coalesce`, `greatest`, `least`, the branches of a `CASE`) a count with a value, or units that differ, where a side declares no `unit:`: the parts and their units; two declared units that differ are refused (`BAD_FORMULA`, or a model error) |
| `SNAPSHOT_SUMMED` | from the data profile (`engine.run`): a fact of events with an entity whose (entity, day) pairs are unique and whose entities have rows on nearly every day (90 %) from their first row to their last, a daily snapshot by its shape, read with a `sum` or `count` (a flow by `kind`) over rows of several days (no `day` key, step or axis key of a day, no `period` of one day; or a window over dates): the measures, the share of days; if its rows are levels, say `kind: stock` or make it a fact of intervals |
| `VERSIONS` | a fact holds several publications of a record (`versions`): which one each measure read (the last, the first, the one before the last, within each value of a key that tells them apart, among those the conditions on the version keep) |
| `VERSION_NOT_KEPT` | `@version(...)` of a measure whose fact declares no `versions`: it changes nothing |
| `VERSION_ROWS` | how many records of a fact with `versions` have several rows in one version (by the data profile, over the whole table), each of them counted: two publications `version` does not tell apart (add a column to `by`), or lines the model does not name (`lines`, or `per`) |
| `STORED_TOTALS` | a fact holds rows that are totals of its other rows (`stored_totals`): of each such column, whether each measure read the total, the parts, or each value on a row of its own |
| `TOTALS_LIKELY` | the data profile found a column of a fact with a value named as a total (All Grades, Total, Overall), at least as much as any other value on most days, that the model does not declare, and a measure of the answer adds its rows to the others: which column, and the two sums |
| `ROWS_UNORDERED` | rows of a fact are at one moment and nothing orders them, and the answer reads their order: a `row_number`, a value of the row before or after (`previous`, `next`, `counters`), the end of an interval by the next row (`until_next`). The number then follows the order the rows are stored in, and may be another after a load or on another database. How many such rows, over all the fact's history, by the data profile; `ties` on the fact (or a finer `time`) orders them |
| `SUM_REPEATED` | the data profile found that a sum adds up a value which is the same on every row of one key of its fact, all of one day (the freight of an order on each of its lines): the key, the sum by the rows and once per key, and the table of groups that counts it once |
| `COUNTER_FELL` | how many readings of a counter (`counters` of its fact) a measure compares are below the one before, and what `reset` makes of them; counted in the statement `run` sends, not with a trim or a window over dates |
| `COUNTER_GAP` | a counter's growth counts on the day of the reading that shows it: how many readings follow a gap that began before the period (of the request, or of a calendar key in `by`), with how much grew there, and how many counters were last read before the period's last day; counted as `COUNTER_FELL` is, not of a measure with a shift |
| `VERSION_ALONE` | how many of the records an `@version(previous)` would read have one version only, so nothing there: `x - x@version(previous)` takes them whole for a change; counted in the statement `run` sends, not with a trim or a window over dates |
| `SAME_ENTITIES` | a measure with `@same_entities` (like-for-like) counts the rows of the entities present in both periods (`@same_entities(n, unit)`), or of one set present in every period of the answer (`@same_entities(all)`); presence is a row of the measure's fact or, with `entity.present`, a row of that state fact in force on a day of the period. Others are left out of both sides of a comparison, or of every row with `all` |
| `SAME_ENTITIES_LEFT_OUT` | how many entities (in a period of the answer) a like-for-like measure counted and how many it left out: with rows or state in one period only for the pair form; with `all`, how many have presence in every period of the answer and how many have it in some periods only; counted in the statement `run` sends (not in `compile`) |
| `SAME_ENTITIES_PARTLY` | one measure of the answer is like-for-like (`register@same_entities(-121, day)`) and another, of another fact with entities, is not (`students@shift(-121, day)`): it counts all its entities, so the two columns are of different ones and neither is a part or a rate of the other. Two measures of one fact have no note: the level beside its like-for-like change is the comparison asked for |
| `KNOWN_AS_OF` | the request gave `known_as_of`: the moment, the facts read as known then, those read whole (no `loaded_at`), the exposures of an experiment read then or whole, and that the dimensions' tables are read as they are now |
| `REVISION` | in `revision` and `revision_drivers`: the measure as known at `sent` and now, as of the same day, the change; the rows loaded after the moment per fact in the request's period and filters, the groups with the largest changes; what neither reading holds (rows changed or deleted in place, a dimension's value rewritten) |
| `REVISION_NOT_ADDITIVE` | in `revision` by a dimension: the measure is not a sum or a count (or trimmed, or the dimension is read through a bridge), so no share is given |
| `ORPHANS_NOT_COUNTED` | nobody counted whether there are rows with a key that finds no row of the joined table, so there may be none: the database does not count orphans inside the answer's statement (ClickHouse, Trino, SQL Server), or a rollup answers a join whose count it cannot tell (its keys do not reach the joined table): the joins the answer reads a dimension through, whose orphans are not accepted (`orphans: accept`; a table of groups of the fact's own rows has none), have no count; where a rollup answers it the count is not known, and else such rows fall into the empty group of what is read through the joined table; one note naming each joined table (added by compiling) |
| `INTERVALS_ENDED_EARLY` | a fact of intervals the answer reads has rows that end before they start (by the data profile): they hold on no day (added by `run`) |
| `INTERVALS_OVERLAP` | a fact of intervals the answer reads has rows of one entity that hold at once (by the data profile), and the answer sums or averages a value of it: each is added (added by `run`) |
| `ROWS_REPEATED` | a fact the answer reads has rows that repeat another row in every column (read by the command `profile` only): a sum or a count counts each (added by `run`) |
| `COLUMN_TYPE` | a column of a fact the answer reads is kept in a type that does not fit the model's use of it, by the data profile: a date as text, a sum or average of text, a join key of another family than the key it is looked up by, a date of instants (TIMESTAMP WITH TIME ZONE) not declared `zoned`, cut into days in the database's session zone, a column of text the statement compares with a number, a day without a time (DATE, or SQL that casts to one) by whose pauses the sessions the answer reads are made: one a day, whatever the pause; or the start (DATE) of the rows a dimension with `before: true` reads just before a time of day: a row finds itself in force. Of a column of a union each part is looked at, and named (added by `run`) |
| `CASE_IGNORED` | the database's collation (DuckDB's `default_collation`, SQL Server's, Oracle's `NLS_SORT`) or a column's (SQL Server, PostgreSQL's nondeterministic ones) compares text without its case, and the statement compares such a column: values that differ by case only are one. Every way counts: `by`, `filters`, `where`, a modifier's filter or condition, a measure's own `where` (also through `formulas` and `define`), a funnel's step, a trim's ranking; a column a condition names itself needs a text literal in it (added by `run`) |
| `SERVER_DATE` | the request names no `as_of` and the database's current date differed from the engine's when the profile was read: `as_of` is the engine's (added by `run`) |
| `ORPHANS_IN_DATA` | a join whose orphans the answer's statement does not count (total rows, a funnel, a sample, an inner statement, a difference; ClickHouse, Trino and SQL Server), or that a filter of the request reads (`channel: paid`: no row without a campaign there passes it, whatever the value), has orphans over all the history, by the data profile (added by `run` and the other ways of asking) |
| `PER_VALUE` | `by` has a parameter of the model: the rows of each of its values are the whole answer with that value, over the same rows of the data; rows of different values are compared, never added up |
| `PRIVATE` | the rows behind a cell leave out what the model keeps private (`private` of a table): whose row each is, or the value a distinct count counts (1: the row has one); over MCP, a statement that reads such a column is not shown |
| `LIFETIME_FIT` | the parameters `engine.lifetime` fitted (BG/NBD; Gamma-Gamma with `money`), their log-likelihood, and the days its `expected_purchases` look ahead |
| `LIFETIME_UNSURE` | why a fitted lifetime is to be trusted less: fewer than 200 entities with a repeat purchase, a spread of values without a finite mean, or a value that goes with the number of purchases |

### errors

A request the model cannot answer raises `QueryError` (a `ValueError`) before anything runs. Its `code` is stable, its
text may change; `suggestion` is the name probably meant when an unknown name is close to one of the model or is a
synonym of one (`sales@D7` -> `revenue@D7`), else None; `alternatives` the nearest requests the model answers (below).
The HTTP example answers `{"error": text, "code": ..., "suggestion": ..., "alternatives": [...]}` with the status 400; the MCP server puts the code before the text (`UNKNOWN_MEASURE: ...`).

| code | when |
|---|---|
| `BAD_VALUE` | a key of the request has a value of the wrong kind or out of range (a date, a limit, a filter's values) |
| `UNKNOWN_KEY` | the request has a key requests do not have |
| `UNKNOWN_MEASURE` | a measure the model does not have |
| `UNKNOWN_DIMENSION` | a dimension the model does not have (or a step of life, a stage, in a model without an entity) |
| `UNKNOWN_MODIFIER` | a modifier the model does not have |
| `CONFLICT` | modifiers or keys that do not go together (two life windows, a window over dates with a trim and a shift, totals without by, sort_groups without subtotals) |
| `NEEDS_PERIOD` | a fact the model reads only for a period, asked without one or for a longer one |
| `BAD_FORMULA` | a formula of the request is not valid, or uses what a formula may not |
| `MODEL_MISFIT` | the database refused the statement because the model does not fit it: a table or a column that is not there, a date kept as text, an average of text (raised by a run, not before it; the database's own error is its `__cause__`). An engine made with a connection warns of the same when it is made (`ModelWarning`), and `check` reports it |

### alternatives

`QueryError.alternatives` (computed when first read; `alternatives_to(request)` of the request as the caller wrote it, when a server compiled a copy with its own `limit`), `engine.nearest(request)` (a `Nearest`: `refused`, each a code
and a text, empty when the request is answered as asked; `alternatives`), `python -m maratus nearest MODEL
--request JSON [--json]` (exit 1 when refused); the MCP tool `query` (a line `alternatives: [...]` after
a refusal's text, a key `alternatives` next to the notes of an answer with a measure empty in every row). An
alternative is a request the model answers, compiled before it is offered, near one it refuses: an error, or an answer
with a measure empty in every row (its fact has no link to a dimension it reads, `NO_LINK`; no cohort of the request
has lived its life window, `AFTER_AS_OF`). At most 3, the nearest first; each has `request`, `change` (what it
changes, in words) and `kind`. A malformed request, a formula of the request and a limit get none
(`docs/design/nearest.md`).

| kind | the request ... |
|---|---|
| `name` | with an unknown word replaced by the nearest name of its kind: other case, a synonym, a word of a description, a close spelling; a request key also by the words of MetricFlow and Cube (`metrics`, `group_by`, `dimensions`, `order_by`) |
| `dimension` | by (or filtered on) another dimension the measure reaches, the nearest to the one it cannot: the same column in another role of its table first, then a table its table joins |
| `whole` | with the measure not broken down by the dimension it cannot reach (`@total(d)`): its value over all of it in each row |
| `unfiltered` | with the measure not cut by the filter it cannot reach (`@ignore(d)`), the other measures cut |
| `without_measure` | without the measure that is empty, the other measures as asked |
| `without_dimension` | without a key of `by` the measure cannot reach, or the model has no name near |
| `without_filter` | without a filter the measure cannot reach, or the model has no name near |
| `without_modifier` | with a measure without one of its modifiers: one the error names, or whose dimension the measure cannot reach |
| `without_key` | without a key the error names (`totals`, `sort_groups`, `snapshot`, ...), or with `min_group: false` |
| `cohorts` | with `period` or `cohort` moved back to the latest cohorts that have lived the life window by as_of (whole months back when it is whole months) |
| `window` | with the longest life window every cohort of the request has lived by as_of (`D1` for `D30`) |
| `period` | with `period`, for a fact read only for one: the last days the model allows, or the period cut to them |

## Beyond a request

### rows

`engine.rows(request, cell, measure=None, columns=(), limit=100)`; the MCP tool `rows`; `python -m maratus
rows MODEL DB --request JSON --cell JSON [--measure M] [--columns a,b] [--limit N]`. The fact rows a cell's value adds
up (SEMANTICS section 12).

| argument | value | meaning |
|---|---|---|
| `request` | a request | the answer the cell is in; its sort, limit, totals, having and the like do not matter |
| `cell` | key → value | the cell's keys as the answer shows them (`is_total`, `is_total_<key>` for a subtotal or the totals row); a key of `by` left out means all its values; measure columns are ignored |
| `measure` | a reference | which of the request's measures, or a base measure of one (`revenue@D7@no_whales` of `arpu@D7@no_whales`); the first measure when absent |
| `columns` | dimension names | dimensions to show on each row: one value per row (a dimension through a bridge is refused); the measure's `drill` list in the model when omitted, an empty list for none (a request's own list wins) |
| `limit` | 1 to 10 000 | rows at most, a note `ROWS_CUT` when there are more |

The columns: the entity, the row's date, the anchor (when the measure counts from it), `days` for a state (how many
days of the cell the interval holds), the key of a funnel per a dimension when it is not asked for, `columns`, one
value per base measure the measure reads; by date, entity and values. A window over dates (`@last`, `@to_date`) gives
the fact's rows on the days of the cell's window, each once, with their own dates; a state gives the intervals in force
in the cell with the days each holds in it; a funnel's step gives the keys that reached it, the start's date, a column
named after each step with the time of its first row on the key's path, and 1; a nested measure over a formula gives its
inner groups (`per` keys, the formula's value named as `of` writes it), whose outer aggregate is the cell.

### changes

`engine.change_by(request, dimension, shift=None, limit=10)`; the MCP tool `why` (`ask: groups`); `python -m maratus change-by
MODEL DB --request JSON --dimension D [--shift N,UNIT] [--limit N]`. The members that explain a change.

| argument | value | meaning |
|---|---|---|
| `request` | a request with one measure and `period` | its filters and context are kept; it takes no `by`, totals, sort, limit, having |
| `dimension` | a dimension or a stage | the members the change is broken down by |
| `shift` | `[n, unit]` | the period compared with: `period` shifted by it (`[-1, "year"]`); by default as many whole months back when `period` is whole months, else as many days |
| `limit` | 1 to 1000 | the members with the largest changes |

The columns: the dimension, the measure, the measure `@shift`, `change`, `share` (where the members add up to the
whole), `is_total`; the largest absolute change first, the totals row last. Notes: `CHANGE_COMPARED`, and
`CHANGE_NOT_ADDITIVE` when there is no share.

### difference

`engine.difference(start, end=None)`; `engine.compile_difference(...)` (the statement only); the MCP tool `why` (`ask: definitions`); `python -m
maratus difference MODEL DB --request JSON [--to JSON]`. Why two numbers differ: the difference of the end
request's measure from the start request's, split into one part per difference of their definitions (SEMANTICS
section 12, docs/design/difference.md). One statement holds every step.

| argument | value | meaning |
|---|---|---|
| `start` | a request with one measure | the first number; or, without `end`, a request with two measures, the first against the second |
| `end` | a request with one measure | the second number |
| `split` | `"formula"` or `"mix"` | `formula`: each part split by the terms of the measure's formula (one row per term: `revenue`, `orders` of `aov`), a term that is itself a formula of measures split again (`roas > spend`; at most 3 levels and 8 pieces; a guard, a share or a comparison stays one piece); `mix`: with one dimension in `by` and `totals`, the totals row's parts split into `mix` and `rate`, as `mix_rate` splits two periods (the Owen value: the differences in every order, the terms within each). The command's `--split` |

What may differ, each one part: the measure's name; each modifier added or removed (two of one kind, `@D7 -> @D30`,
are one part); each condition of `filters` (a filter is a condition on one dimension; `or` and `and` are split at
their top AND; a condition on one dimension that changes is one part; a filter modifier without `where` on one side and
exactly its conditions on the other are one part, `where: ... -> @modifier`, or none where both count the same rows,
note `DIFFERENCE_PAIRED`); `period`, `cohort`, `as_of`, `having`, `anchor`, `snapshot`, `known_as_of`,
`sample`, `approximate`, `guards`, and a parameter's value. Equal in both: `by`, `totals`, `subtotals`, `fill`,
`min_group`. Refused: `sort`, `limit`, `sort_groups`; a model's `min_group` merging the rows (give
`"min_group": false`); a count against a value; more than 6 differences; a formula of the request with two texts; a
dimension of `by` named `step`, `part` or `value`.

The columns: the keys of `by`, `step` (0 the start, 1 to k the parts, k + 1 the end; with `intervals`, k + 2 the whole difference), `part` (in words: `start:
revenue`, `measure: @paid added`, `filters: country in (DE) -> country in (DE, FR)`, `period: ... -> ...`, `end: ...`),
`through` (with `split`: the term, `mix` or `rate` a row of a part goes through; empty in the start's and the end's
rows and in rows not split), `value` (a double), the total flags; `step`, `part` and `through` are keys. `split` is
refused for two measures, a base or nested measure, a share or a comparison, a formula with another
function than `nullif` and `coalesce`; `mix` without one dimension (not a calendar key) in `by` and `totals`, or with a
measure `mix_rate` refuses (a sum without a volume, a trim). A row a step has none of is 0 for a sum, a count or a
distinct count (and sums and differences of them), else empty. Notes: those of every step, each once; `DIFFERENCE_PARTS`
with two differences or more; `DIFFERENCE_JOINED`, `DIFFERENCE_EMPTY`; with `split`, `DIFFERENCE_SPLIT` (and `SPLIT_NOT_ADDITIVE`,
`SPLIT_NO_BASE`, `SPLIT_EMPTY` for a totals row `mix` cannot split).

`intervals` (true or a level, in either request, the same when in both; not `bootstrap`): the columns `value__low`
and `value__high` after `value`, each row's interval (the start's, each part's, the end's) by the delta method over
every step's entities' totals side by side, and one more row per row of the breakdown, step k + 2, `difference: end -
start`, the end less the start with its interval. Empty for a number one of whose steps has no interval (named in the
note `DIFFERENCE_NOISE`), and for the rows of `split`'s terms. Notes: `DIFFERENCE_NOISE`; `WITHIN_NOISE`, the parts and the
whole difference whose interval holds 0, in how many rows.

### difference_rows

`engine.difference_rows(start, end=None, cell=None, columns=(), limit=100)`; `engine.compile_difference_rows(...)` (the statement
only); the MCP tool `rows` with `end`; `python -m maratus difference-rows MODEL DB --request JSON [--to JSON] [--cell
JSON] [--columns a,b] [--limit N]`. For sums: the rows one request counts in a cell and the other does not, each with the
differences that leave it out of the other side (SEMANTICS section 12, docs/design/difference.md). One statement.

| argument | value | meaning |
|---|---|---|
| `start`, `end` | requests | as `difference` takes them; each step's measure a `sum` or a `count` (or a nested `sum` of one) of the same fact |
| `cell` | key → value | a row of the breakdown, as `rows` takes it (`step`, `part` and `value` of a row of the difference are ignored); the whole when absent |
| `columns` | dimension names | dimensions to show on each row (one value per row) |
| `limit` | 1 to 10 000 | rows at most, a note `ROWS_CUT` when there are more |

The columns: `side` (`start`: counted by the start only; `end`: by the end only), the entity, the row's date, `columns`,
`value`, `left_out_by` (the differences, as the difference names them, that alone leave the row out of the other side;
`two or more differences together` when none alone does); by side, date, entity, columns, value; a row is its values,
so two equal rows are two rows, and a row whose value changes (a cap) is on both sides. Refused: a distinct count, an
average, a ratio or a formula over several base measures, two facts, and what `rows` refuses. Notes: `DIFFERENCE_ROWS` (the
rows and the sum of their values on each side), `ROWS_CUT`, `DIFFERENCE_JOINED`, and those of every step.

With the key of the fact's table (`tables: {orders: {key: order_id}}`; the entity's key on the entity's table), a row is
its key: the columns `side` (`start`, `end`, or `changed`: both count the row, with other values), the key, the entity,
the date, `columns`, `value_start`, `value_end` (empty on the side without the row), `left_out_by` (for `changed`, the
differences that alone change its value); by side, date, entity, columns, key. A key on several rows of a side is
counted and its values added, with a note.

### reference evaluators

`tests/reference/` is the first reference evaluator (row by row, on the engine's model objects and compiled SQL
helpers). `tests/reference_cells/` is a second, independent one read from SEMANTICS.md and "Measures in SQL" (Hyde and
Fremlin 2024): for each answer cell it forms the evaluation context as a predicate on the fact's raw rows, takes them
by brute force in Python and evaluates the measure's expression over them. It takes the same call as the first:
`Evaluator(model, con, data=None).answer(request)` and `Data(model, con)`. It covers sums, counts, distinct counts,
minimum, maximum, average, median, quantile, standard deviation, formulas, filters with `or` and `and`, filter modifiers,
`@total`, `@by`, `@ignore`, life windows, cohorts, shifts, `as_of`, request formulas, `@share`, `@delta` and `@relative_change`;
anything else raises `NotCovered` naming the feature. `tests/test_reference_cells.py` holds hand cases and drawn
requests where the engine, the first reference and this one are compared.

### difference_sql

`engine.difference_sql(sql, request=None, con=None, dialect="duckdb", extended=True)`; `engine.read_sql(sql, con=None, dialect="duckdb",
as_of=None, extended=True)` (the reading alone: a `Reading` with `request`, `gaps`, `sql`, `missed`); `python -m maratus difference-sql
MODEL DB --sql FILE [--request JSON] [--dialect D]`. A number from outside: another tool's query read as a request of
the model, and the difference from the query's number through its reading to the request's (SEMANTICS section 12,
docs/design/difference.md). DuckDB only (the reader asks the tables' columns and keys). The MCP tool `difference_sql` (`sql`,
`request`, `dialect`) only when the server is started with `mcp MODEL DB --allow-sql` (off by default; the risk in
docs/design/difference.md, "SQL over MCP").

| argument | value | meaning |
|---|---|---|
| `sql` | the text of one SELECT | over tables by name, inner and left joins on equal columns, WHERE, GROUP BY of columns and calendar grains, HAVING (the request's `having`), aggregates (`sum`, `count`, `count(DISTINCT)`, `avg`, `min`, `max`, `median`, `quantile_cont`, `FILTER (WHERE ...)`) and arithmetic over them; one value for a difference. The reading has `"fill": false` (only the rows with data). A formula of the reading takes only the operators and functions `with_formulas` takes (arithmetic, comparisons, `BETWEEN`, `CASE`, `nullif`, `coalesce`, `greatest`, `least`, `abs`, `round`, `power`, `sqrt`, `ln`, `exp`, `%`, calculations over rows); any other (`//`, `||`, `CAST`, a string function, ...) is refused by name. With `extended` also a `WITH` or a subquery of `FROM` that picks rows and columns, `IN (SELECT ...)`, `EXISTS`, `NOT IN`, `NOT EXISTS` (as the drafts read them), a `UNION ALL` of selects over the same fact with the same keys and measures whose branch conditions are disjoint lists of values on one dimension (one filter of the reading; refused when the branches still give a key two rows), a view that aggregates (a nested aggregate, `per` a key: the model's nested measure, else a `define` of the reading), and a window for a running total along the query's date key (`running(x)`) or a share of a total (`x@total`, `x@by(k...)`); `LIMIT`, another `UNION`, `INTERSECT`, `EXCEPT`, another window function (a rank, `lag`, `lead`, `first_value`, a moving frame), a nested measure whose view is not one aggregate per a key, and a view with `HAVING` or a window are refused, named; every table the statement names must be in the catalog |
| `extended` | true (default), false | false: the narrow reader, one SELECT over tables (the MCP tool's) |
| `request` | a request with one measure | the model's number; absent: the query's own reading |
| `read` | a sqlglot dialect | the SQL of the query's text (`snowflake`, `postgres`, `tsql` ...); the command's `--dialect` |

The rows: as `difference`, with step 0 `start: the query` (the query's value), step 1 `the query -> its reading: ...`
(the reading's value less the query's; the gaps in words, or `nothing the model reads otherwise`), then the parts of
the reading against the request, then the end. A row the query lacks for a period the request fills starts at 0 and
step 1 is the gap `the model keeps a row for a period without rows`. Refused, the error naming it: what the reader does not read (a
subquery, a CTE, a UNION other than a UNION ALL of disjoint conditions, a window other than a running total or a share of a total, an operator or function a formula does not take, LIMIT, HAVING whose condition is not one measure against numbers, a nested measure the view cannot be, a function a model read untrusted may not call), a table no fact
reads, a table that is not in the connection's catalog (a file DuckDB would read for an unknown name, DuckDB's own
views), a query of more than 20,000 characters (`MAX_SQL`) or nested too deep for the parser, an aggregate no base
measure is, a key no dimension or calendar grain is, a query of several values, `totals`
or `subtotals` in the request, a reading whose `by` is not the request's. Notes: `DIFFERENCE_OUTSIDE` (the reading, the
gaps), and those of `difference`.

### model_diff

`model_diff(before, after, con=None, requests=None, tables=None, dialect=None)` in `maratus`; `python -m
maratus model-diff BEFORE AFTER [--data DB] [--requests FILE] [--json]`. A model before and after a change:
which requests change, by how much, and why (SEMANTICS section 12, docs/design/difference.md). No MCP tool: a model's
expressions are trusted SQL.

| argument | value | meaning |
|---|---|---|
| `before`, `after` | model files or parsed YAML mappings | the two models, `extends` resolved |
| `con` | a connection, or a DuckDB file (opened read-only) | the data; without it the statements are compared, nothing is run. The command's `--data` |
| `requests` | name → request | requests besides the saved ones of both models (a dashboard's); a name of a saved request is refused. The command's `--requests` (a JSON file) |

The answer (`ModelDiff`): `changes`, the model's differences (`measures.revenue.where added: status <> 'refunded'`,
`modifiers.paid.filters: {...} -> {...}`; `name`, `controls`, `saved`, `rollups` are not differences), and per request
(`RequestDiff`) its `status`: `unchanged` (the same SQL, not run), `sql changed` (without the data), `same numbers`,
`changed`, `added` or `removed` (a saved request of one model), `refused` (with `error`); a request `as_of: data` is as of the day each
model reads in the data (without the data the statements that read the day are compared too); a saved feature request
(`dates`) compared as its feature table, its rows (as_of, the key); its `changes` (those that
move its SQL; a saved request whose body or dates changed adds `saved.NAME`); `cells` (values that differ in rows of both
answers, within a relative 1e-9 the same), `only` (rows only before, only after), `largest` (the measure, the row's
key, before, after); `differences`, per measure whose values changed, the difference between the two models as `engine.difference`
gives it (its parts `model: <difference>`, the step names `(before)` and `(after)`), or the reason there is none (what
`difference` refuses; a saved request whose rows changed; a feature table whose dates changed). `changed` is true when a number changed (with the data) or a
statement did (without); `text()` is the report in markdown (a difference of more than 40 rows folded), `to_dict()` the
same as JSON. The command prints `text()` (`--json`: `to_dict()`) and exits 1 when `changed`.

### mix_rate

`engine.mix_rate(request, dimension, shift=None, volume=None)`; `engine.compile_mix_rate(...)` (the statement only); the
MCP tool `why` (`ask: mix`; beside other measures, by a breakdown, in a saved request: a nested measure with `agg: mix`, `agg: rate`, the same parts); `python -m maratus mix-rate MODEL DB --request JSON --dimension D [--shift N,UNIT]
[--volume M]`. Why a number changed: the change of a ratio between two periods split by a dimension's groups into mix and
rate (SEMANTICS section 12, docs/design/change.md). One statement holds both periods.

| argument | value | meaning |
|---|---|---|
| `request` | a request with one measure and `period` | the measure: a ratio `a / b` of sums, counts and distinct counts (a derived measure of the model or the request), or a sum with `per`; its filters and context are kept; it takes no `by`, totals, subtotals, sort, limit, having, fill, min_group. Its `intervals` (true or a level; not `bootstrap`) asks each part's interval from the entities' own totals |
| `dimension` | a dimension or a stage, or a list of two | the groups the change splits by; with two, a group is a pair of their values (two key columns) |
| `shift` | `[n, unit]` | the period compared with (the start): `period` moved by it; by default one unit back for `this month` (`this week`, ...), as many whole months back when `period` is whole months, else as many days. Both periods are cut to the days as_of reaches |
| `volume` | a measure reference | for a sum: what it is a rate of (`visitors`), taken as written; adds the part `volume`; replaces the model's `volume` of the measure, which is used when the call names none (the request's modifiers going down to it) |

The columns: the dimension, `start` and `end` (the measure in the group, as an answer shows it), `share_start` and
`share_end` (the group's share of the denominator or of the volume), `volume` (of a sum), `mix`, `rate`, `part` (the
group's parts added, its part of the whole's change; in the totals row the whole's change), `is_total`; by the
dimension's values, the totals row last. Refused: a sum without a `volume` in the call or the model (each group's change is `change_by`), `per` with
a ratio, an average (write it as a ratio), a median, a quantile, a minimum or maximum, a standard deviation, a
formula that is not a ratio of sums, a trim or a cap, a share or a comparison, a calendar
key or a step of life as the dimension, a dimension named as a column of the split. Notes: those of both requests,
each once; `SPLIT_COMPARED`; `SPLIT_NOT_ADDITIVE`, `SPLIT_EMPTY`, `SPLIT_ONE_PERIOD`, `SPLIT_NO_BASE`,
`SPLIT_SIMPSON`. With `intervals`: after `part`, each part's `__low` and `__high` (`volume__low`, ..., `part__high`; the
totals row's `part__low` and `part__high` the change's interval), from each entity's totals per group and period by the
delta method over their cross moments (a statement part of the same statement); empty where a part is, and every one
when the parts are not totals of the entities' rows (a fact without an entity, a window, a state, a nested measure),
the entities' totals do not add up to the groups' or the request is sampled (the note `NOISE` says which); the note
`WITHIN_NOISE` names the change and the groups' rate parts that hold 0.

### drivers

`engine.drivers(request, shift=None, volume=None, dimensions=None, max_dimensions=20, max_groups=50, min_share=0.1)`; the
MCP tool `why` (`ask: dimensions`); `python -m maratus drivers MODEL DB --request JSON [--dimensions D,...] [--shift N,UNIT]
[--volume M]`. Which dimensions explain a change: each candidate split as by `mix_rate`, one statement each (with the
noise checked a second one, the entities' totals, only for a candidate that can be split).

| argument | value | meaning |
|---|---|---|
| `request`, `shift`, `volume` | as in `mix_rate` | the change explained |
| `dimensions` | a list of dimensions, a pair of them as a list of two | the candidates (a pair: one candidate, its groups the pairs of values, named `a, b`); every dimension of the model, in its order, by default |
| `max_dimensions` | 1 to 200 | the candidates searched, the first ones; `DRIVERS_CUT` names the others |
| `max_groups` | 2 to 10 000 | a dimension with more groups in a period is left out (`DRIVERS_SKIPPED`) |
| `min_share` | 0 to 1 | a dimension that explains less of the change explains nothing (`DRIVERS_NOTHING`) |

The noise is checked by default (the request's `intervals`: true, 95 %, when it does not name it and the model has an
entity; a level; `false`: not checked, a note `NOISE` says so).

The columns: `dimension` (a key), `groups`, `volume` (of a sum), `mix`, `rate` (the sums over its groups), `top`
(the group whose rate moved most against the rest's the way the change went, as text; with the noise, among the lifts
beyond it when any is), `top_lift` (how much smaller the
change would be had it moved as the rest did), `explained` (the mix and `top_lift` taken the way the change went, over
the change, at most 1; with the noise, each only where its interval does not hold 0), then with the noise `volume__low`
(with `per`) ... `rate__high`, `top_lift__low`, `top_lift__high`, `top_q` (the top group's q-value: the
Benjamini-Hochberg adjusted p-value over every test of the search; above 1 - level it is not a cause and `explained`
does not count its lift); the most explained first. Notes: `DRIVERS_CHANGE`,
`DRIVERS_OWN`, `DRIVERS_NOTHING`, `DRIVERS_SKIPPED`, `DRIVERS_CUT`, each `SPLIT_SIMPSON` with its dimension, the notes of
the requests, each once; `NOISE` (what the intervals are, or why there are none) and `WITHIN_NOISE` (the change within
the noise; the dimensions that explain at least `min_share` by their values but not beyond the noise, not ranked);
`FDR` (the tests tried, how many would pass by chance, how many pass the correction) and `REGRESSION_TO_MEAN`. With
the noise checked, "beyond the noise" means passing that correction, not the interval alone.

### drivers_tree

`engine.drivers_tree(request, shift=None, volume=None, dimensions=None, depth=2, branches=2, max_dimensions=20,
max_groups=50, min_share=0.1, max_statements=60)`; the MCP tool `why` (`ask: tree`); `python -m maratus
drivers-tree MODEL DB --request JSON [--dimensions D,A+B,...] [--depth N] [--branches N] [--shift N,UNIT] [--volume M]`.
The decomposition tree of a change (SEMANTICS section 12, docs/design/change.md): the whole split by the dimension that
explains most of its change, each group whose own rate carries the change split again by the dimension that explains
most of that group's change.

| argument | value | meaning |
|---|---|---|
| `request`, `shift`, `volume`, `dimensions`, `max_dimensions`, `max_groups`, `min_share` | as in `drivers` | each node's search; a group goes down when its rate part goes the way of the whole's change and holds at least `min_share` of it |
| `depth` | 1 to 3 | the levels (1: the root alone) |
| `branches` | 1 to 5 | the groups that go down under each node, the largest parts first |
| `max_statements` | 1 to 500 | the statements of the whole tree (one per candidate per node); the nodes and candidates not searched are named in `DRIVERS_CUT` |

The columns: `level` (0 the root) and `node` (the path, `category = construction & weekday = 1`; `(all)` for the root),
the keys; `dimension` (the one it splits by, the first ranked that is not made of the measure's own parts; empty where
nothing explains its change), `groups`, `start` and `end` (the node's measure: the whole's, then its group's rate),
`weight` (the product of the groups' rate weights on its path), `volume` (the root's, with a volume), `mix`, `rate`,
`part` (the root's change; below, its group's rate part above), `top`, `top_lift`, `explained`; every part in the root's
units; with the noise (checked as by `drivers`), `volume__low` (of a sum) ... `part__high`, `top_lift__low`,
`top_lift__high`, each the node's own interval times its weight. A group goes down only when its rate part is beyond
the noise after the Benjamini-Hochberg correction over every group of that split. Depth first: a node, then its children. Notes: the root's search's, `DRIVERS_TREE`, `DRIVERS_TREE_SKIPPED`,
`DRIVERS_CUT`, `WITHIN_NOISE` (the groups that would go down but for the noise).

### revision

`engine.revision(request, sent, dimension=None, limit=10)`; the MCP tool `why` (`ask: groups` with `sent`); `python -m maratus
revision MODEL DB --request JSON --sent MOMENT [--dimension D] [--limit N]`. Why a number sent at a moment changed since
(SEMANTICS section 12): the request read as known at `sent` (`known_as_of`) and as known now, both as of the day it was
asked as of then (its `as_of`, else the moment's day less the model's lag; a relative period's dates fixed there).

| argument | value | meaning |
|---|---|---|
| `request` | a request with one measure | its period, filters and context are kept; it takes no `by`, totals, subtotals, sort, limit, having, fill, min_group, `known_as_of`, `snapshot`, `intervals` |
| `sent` | a moment or a date | the moment the number was sent, read as `known_as_of` reads it |
| `dimension` | a dimension or a calendar key | the groups the change is broken down by (`day`: the days the late rows were for); the whole only when absent |
| `limit` | 1 to 1000 | the groups with the largest changes |

The columns: the dimension (when given), `then`, `now`, `change`, `share` (a sum or a count by a dimension: each group's
part of the whole's change), `is_total`; the largest absolute change first, the whole's row last. Notes: `REVISION` (the
two readings, the change, the rows of each fact with `loaded_at` loaded after the moment in the request's period and
filters, the largest groups; a fact without `loaded_at` is read whole in both readings), `REVISION_NOT_ADDITIVE`,
`ROWS_CUT`, and the readings' notes (`KNOWN_AS_OF`). One statement.

### revision_drivers

`engine.revision_drivers(request, sent, volume=None, dimensions=None, max_dimensions=20, max_groups=50, min_share=0.1)`;
the MCP tool `why` (`ask: dimensions` with `sent`); `python -m maratus revision-drivers MODEL DB --request JSON --sent MOMENT
[--dimensions D,...] [--volume M]`. Which dimensions explain the change of a ratio (or of a sum against `volume` or its
model's `volume`) between the readings of `revision`, ranked as `drivers` ranks a change between periods: each candidate
split into mix and rate by change.py's split, the reading then in place of the period compared with. The request needs
`period`; a sum without a volume is refused (its groups' own changes are `revision` by the dimension); a calendar key is
skipped (`revision` by it). The columns and notes as in `drivers` without the noise, `REVISION` in place of
`DRIVERS_CHANGE`.

### contracts

`engine.contracts(con, request=None, previous=None, only=None, measures=None, sample=None, budget=None, today=None,
shown=10)`; `python -m maratus contracts MODEL DB [--request JSON] [--previous FILE] [--out FILE] [--only T]
[--measures M,...] [--sample N] [--budget SECONDS]`. The model's contracts on live data (docs/design/contracts.md): a
`Contracts` report, `ok` False (exit code 1) when one fails or cannot run.

| argument | value | meaning |
|---|---|---|
| `request` | `period`, `as_of` | the days checked: the facts' rows dated in `period` up to `as_of`, the invariants asked in them; a table something joins to is read whole; any other key is refused |
| `previous` | a report (`report.to_dict()`), or the path of its JSON | the last run's report, whose reported days are compared; a path not there yet is a first run |
| `only` | text or texts | the contracts whose name contains one of them |
| `measures` | measure names | only these measures, in the cells, the reported days and the invariants |
| `sample` | 1 or more | "total = groups" by at most this many dimensions, as `invariants` |
| `budget` | seconds | the contracts not started by then are `skipped` |
| `today` | a date | rows dated after it are in the future (today in the model's zone when absent) |
| `shown` | 1 or more | cells and rows kept per contract |

The contracts, each with a status `pass`, `warn`, `fail`, `error` (a statement failed, a request refused) or `skipped`:
`key of T is unique` (fail; every table with a `key` and the entity's table), `rows of F find T` (warn; a fact's rows
whose key has no row in a table on their way, not through a bridge), `no rows of F in the future` (warn; dated after
`today`), `reported days of F unchanged` (fail; each base measure of a fact of dated rows by day, against `previous`),
and the invariants by their names (fail). The JSON report (`report.json()`, `--out`): `format` (1), `model`, `database`,
`engine`, `started`, `seconds`, `today`, `as_of`, `period`, `status`, `counts`, `notes`, `contracts` (each: `name`,
`kind`, `status`, `seconds`, `numbers`, `cells` with `measure`, `keys`, `value`, `part`, `cause`, `expected`, `rows`,
`behind`; `rows`, `diagnosis`, `problems`, `notes`) and `reported` (per fact, per day: its rows and each measure's
value, with a fingerprint of each measure's definition), what the next run compares with.

### draft

`draft(log, con, dialect="duckdb")` in `maratus.drafts`; `python -m maratus draft LOG DB [--out
DIR] [--dialect D]`, or `draft DB --history SOURCE[=CONNECTION] [--since DATE] [--limit N]`, the log read from a
database by `read_history` (`duckdb`: DB's own log; `postgres=DSN`; `clickhouse=HOST:PORT/DB`; `snowflake=NAME`, a
connection of the Snowflake connector's `connections.toml`, so that no secret is on the command line). A draft model from a log of past SQL queries over the tables of `con` (a DuckDB connection or
file), with each query read as a control (docs/design/drafts.md). Not a model to use as it is: a person reads it, keeps
what is right and renames. The command writes `DIR/model.yaml` and `DIR/report.md` (without `--out`, the model on
stdout and the report on stderr); exit code 1 when a control differs, 2 when the log cannot be read.

| argument | value | meaning |
|---|---|---|
| `log` | a file, or a list of texts or mappings | `.jsonl`/`.ndjson`, `.json` (a list), `.csv` with a header, or `.sql` (statements separated by `;`, `-- author: NAME` before a statement); fields read by name, case ignored: the text (`query_text`, `query`, `sql`, `statement`, `text`), the author (`user_name`, `user_email`, `user`, `usename`, `rolname`, `author`, `userid`), the time, the id, the weight (`calls`); a query the log says failed (`execution_status`, `error_result`, `type` `Exception…`, `error_code`) is skipped |
| `con` | a DuckDB connection or file | the tables the queries read: their columns and types, keys checked unique, joins checked for rows that find none; the controls and differences run on it |
| `dialect` | a sqlglot dialect | the SQL of the log; a control's query is the query as sqlglot read it, written in DuckDB's SQL (a log's text is never run as it stands) |

`read_history(con, source, since=None, limit=10000)` in `maratus.drafts`: the log of a database read through
`con` (a clickhouse-connect client, or a DB-API connection: DuckDB, psycopg, Snowflake's), as the list of mappings
`draft` reads. `source`: `postgres` (`pg_stat_statements` of the current database, top-level statements, the most called
first; its texts have their constants as `$1`, which the draft does not read; `since` is refused, it keeps no time),
`clickhouse` (`system.query_log`, finished initial SELECTs of the current database, one row per text and user with its
count), `snowflake` (`SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY`, successful SELECTs of the current database), `duckdb`
(`duckdb_logs` of type `QueryLog`, after `CALL enable_logging('QueryLog')`). `since`: a date, the first day read;
`limit`: 1 to 1,000,000 statements. One fixed SELECT per database, its two values checked and written as literals.

What a query must be to be read: one SELECT over tables by name, inner or left joins on equal columns, `WHERE`, `GROUP
BY`, select items that group or aggregate (`sum`, `count`, `count(DISTINCT x)`, `avg`, `min`, `max`, `median`,
`quantile_cont`/`percentile_cont`, `stddev`, `FILTER (WHERE ...)`, arithmetic over them). A `WITH` or a subquery of
`FROM` or `JOIN` that only picks rows and columns is written into the query (an inline view). `HAVING` is the control's
`having`, `ORDER BY` its `sort` (the first column), `LIMIT` (after `ORDER BY` on a selected column) its `limit`. A
window function over the groups is a formula of the control's request: `sum(x) OVER (ORDER BY d)` `running(x)`,
`lag`/`lead` `previous`/`next`, `first_value` `first`, `rank() OVER (ORDER BY x DESC)` `rank(x)` (`rank(x, all)` by a date), `sum(x) OVER ()` and
`OVER (PARTITION BY k)` `x@total` and `x@by(k)` (x a sum or a count). Days from a date of another table to the fact's
date (`date_diff('day', a, d)`, `d - a`, `d < a + INTERVAL n DAY`) are a life window (days 0..6 are `@D7`), that table
the entity, a calendar grain of the date a cohort key, a bound of it the control's `cohort`; a CTE of the first day per
key is the entity table's column that holds it (checked in the data). A table joined by different columns is a role
per column (`acq_campaigns: {table: campaigns, key: campaign_id}`, named by the column without the key's name, or by the
role it is joined from: `acq_agencies`), the most joined keeping the table's name; the entity table's joins are the
entity's `joins`; the fact's own table joined by its key is a role (`parent_parcels`). A view that aggregates, read alone
by the query, is a nested measure (`avg(s)` over `SELECT customer_id, sum(amount) AS s ... GROUP BY customer_id` is
`{agg: avg, of: revenue, per: customer}`; the view's keys the query keeps are `by`). `x IN (SELECT k FROM T WHERE ...)`
and `EXISTS (SELECT 1 FROM T WHERE T.k = x AND ...)` are a join to T and its conditions (T a bridge when k repeats in it:
one row passing is enough); `NOT IN` and `NOT EXISTS` of one column equal to values are `{not: [...], every: true}`
(none of the rows), with the key present for `NOT IN`, and nothing at all `{empty: true}`. A moving frame over a
calendar key (`RANGE INTERVAL n DAY PRECEDING`, or `ROWS n PRECEDING` over months or days with none missing) is
`x@last(n + 1, unit)`, an average or extreme of the groups the nested measure per that unit over the window. Not read,
with the reason: a view of views, a subquery elsewhere in a condition (under `OR`, compared), a `NOT IN` whose
subquery gives an empty value (SQL keeps no row then), `UNION`, a moving frame of rows over missing days, from the
query's own period start or in a query without `count(*)`, `row_number`, `dense_rank`, a window next to `HAVING`, `LIMIT` without `ORDER BY`, `OFFSET`,
`GROUPING SETS`, a table twice in the same role, a self-join unique on neither side, parameters, a table function or
anything a model read untrusted may not hold.

The `Draft`: `model` (the mapping, only what loads), `built` (the `Model`), `yaml()` (the model file: a comment above
each entry with its queries and how sure it is: `high`, `medium`, `low`), `report()` (markdown: the disagreements with
their differences, every entry with its sources and certainty, the controls, the other readings of a query with their numbers
(each rule of its measure left out, the fact dated by each other date column of its table, over its period: never in
the model), what was not read or left out and why), `readings`,
`reconciliation`, `disagreements`, `said` (the certainty of each entry), `skipped`, `dropped`, `ok` (every control gives its
query's numbers). A name with two definitions or more is a disagreement: each a measure named after its author
(`revenue_alice`) or `_a`, `_b`, none under the plain name.

### features

*Experimental ([what that means](#the-core-and-what-is-experimental)).*

`engine.features(request, dates, snapshots=None, spine=None, lake=None)`; `engine.compile_features(...)` (the statement only);
`python -m maratus features MODEL DB --request JSON (--dates D1,D2 | --spine TABLE,KEY,DATE) [--snapshots JSON | --lake CATALOG] [--out FILE]`.
Point-in-time features: the request as of each date, every fact read up to it (SEMANTICS section 13), one statement.

| argument | value | meaning |
|---|---|---|
| `request` | a request | its measures, filters, `period` (a relative one counted back from each date) and context; `by` absent: the entity's key (a dimension of it, else one named after the key column); no `as_of`, `snapshot`, totals, subtotals, sort, sort_groups, limit; `min_group` false unless given |
| `dates` | a list of dates | the days the request is answered as of, at most 120 in one statement, sorted, once each |
| `snapshots` | date → snapshot | the DuckLake snapshot each date reads, every date named; `engine.lake_snapshots(catalog, dates)` (`--lake`) gives the last one made before the midnight after each date |
| `lake` | a DuckLake catalog | instead of `snapshots`: the engine finds each date's snapshot itself (`lake_snapshots`); with a spine, of each day before a date of the spine (of a spine table, its days read first); not with `snapshots` |
| `spine` | (key, date) pairs, or `SpineTable(table, key, date)` | instead of `dates` (Feast's entity dataframe): each entity as of the day before its own date (`as_of` = the date - 1 day: nothing of the label's day is read). Pairs: at most 10 000, a key a whole number or a text, a date a date, a datetime or an ISO text, at most 120 distinct dates. A table: its names plain identifiers, its date a DATE or a TIMESTAMP (read as its day); the engine reads its days first (`compile_features` then takes them in `dates`); `--spine TABLE,KEY,DATE`. `by` absent (the entity's key) or one dimension of a table whose values the keys are (a product: not a calendar key, a step of life, a stage, an axis key, a dimension from a measure, of a state, of facts or of dates); `snapshots` keyed by the as_of days; `having` and `min_group` refused (a row they leave out would read its value over no rows) |

The columns: `as_of`, the keys of `by`, the measures; by `as_of`, then the keys. With a spine: `spine_date`, `as_of`,
the key, the measures, a row per pair whose key its table holds, by `spine_date`, then the key; notes `SPINE` and
`SPINE_LEFT_OUT`. The spine's keys are rows of the answer of their day: where the measures have no row of a key up to
`as_of`, each is its value over no rows: 0 for a sum, a count or a distinct count, the formula over those for a derived
measure (a ratio of two zeros empty), what it reads for a measure that reads other rows (a window over dates, `@ignore`
of a filter), empty for another aggregate, a measure not broken down by the key or a calculation over the answer's rows; for the entity, empty
for a measure trimmed of outlier entities (not a cap),
while its anchor is after `as_of`, while it is younger than the measure's life window and where a condition on its own
dimensions leaves it out (SEMANTICS section 13); with `"fill": false`, empty. A measure shifted forward and a value of
the entity's next row (`next`) read no row after the date either: the later days known by it, a next row there by it.
`result.to_parquet(path)` keeps the notes in the file's metadata; `--out FILE` writes `.parquet` or `.xlsx`.
The rollups built are read, each date's rows cut at it (a rollup coarser than a day only for a date that ends one of
its periods); `Features.rollups` says which, as `Compiled.rollups`.

### series

*Experimental ([what that means](#the-core-and-what-is-experimental)).*

`engine.series(request)`; `engine.compile_series(request)`; `python -m maratus series MODEL DB --request JSON
[--out FILE]`. Each series' history in the long format of Chronos and AutoGluon, read up to `as_of` as a feature is.

| argument | value | meaning |
|---|---|---|
| `request` | a request | `by` with exactly one calendar key (the time) and any other keys (the item); no totals, subtotals, sort, sort_groups, limit |

The columns: `item_id` (the other keys' values joined by `/`, an empty one as `—`; `all` without other keys),
`timestamp` (the calendar key), the measures. Each item from its first period with a value other than 0 or empty, up
to the last complete period on or before `as_of`; the periods where a measure is not whole (`as_of`, the start of
`period` or a fact's last day of data cuts through them, their cohorts have not lived a life window) and the rows
without a date are left out with the note `SERIES_CUT`.

### Data profile

What the engine reads of the data once, when it is made with a connection (docs/design/data-profile.md):
`Engine(model, tables, con, ..., check_keys=True, profile=None, profile_seconds=1.0)`.

| argument | value | meaning |
|---|---|---|
| `check_keys` | true or false | false: nothing is read when the engine is made, neither whether the model fits the tables (`ModelWarning`) nor the profile (answers that join a keyed table have `KEYS_NOT_CHECKED`) |
| `profile` | a `Profile` | the profile to keep instead of reading one (`engine.read_profile(con)` of another engine, a server's); what it read of a table the engine reads from another relation, on another database, or whose size the catalog now gives otherwise is dropped and named as not checked |
| `profile_seconds` | a number from 0 | the budget of the exact checks; 0: the database's catalog only |

`engine.renewed()` gives the engine itself, or, once a table of the model was written to, a copy with the profile read
again (at most every five minutes), for a process that lives long. A statement compiled has `Compiled.assumes`: the keys it
relies on being unique (`regions.region_id`), but those the database enforces, a query makes unique or the statement reads one
row per key.

`engine.read_profile(con=None, seconds=1.0)` reads one now and returns it. `Profile`: `keys` ((table, rows that repeat
its key) of the tables checked), `facts` (`FactData`: rows, `undated`, `unowned`, `unknown` entities, `last_day`),
`values` ((dimension, its values) of the dimensions with at most 200 text values), `sizes`, `types`, `enforced` (tables
whose key a constraint makes unique), `weights` ((weighted bridge table, keys whose weights do not add up to 1 within
1e-6) of the weighted bridges checked), `unchecked` (`Unchecked`: kind, subject, why), `catalog` (the parts of the
catalog not read, and why), `seconds`, `budget`, `relations` ((table, the relation read)), `dialect`, `database`. `data_profile.describe(profile)` writes it in a few lines. The catalog
(`engine.catalog()`) gives a dimension's values in the data as `known`.

### Cache

`Cache(version, max_entries=256, max_rows=100_000)`, passed as `Engine(model, con, cache=cache)`: answers kept in the
process, by the SQL text and the data version. The caller's object, never a global; off when not given. The key does not name the connection: one cache per database.

| argument | value | meaning |
|---|---|---|
| `version` | a function of no arguments | returns the data's version (a DuckLake snapshot id, a file's time, a load counter); a new value makes the kept answers unreachable |
| `max_entries` | whole number from 1 | answers kept at most; the least recently used leave first |
| `max_rows` | whole number from 0 | an answer with more rows is not kept |

`cache.info()`: hits, misses, entries; `cache.clear()`. `run`, `rows` and `change_by` read it; `compile` runs nothing.

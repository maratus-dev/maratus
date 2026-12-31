# Semantics

What every answer means, stated without SQL. The compiler is one implementation of this text; `tests/reference/` is
another, written row by row in plain Python, and `tests/test_differential.py` checks on random requests that the two agree.
When they disagree, this file decides which one is wrong; when this file is silent, it is incomplete. `tests/reference_cells/`
is a second reference evaluator read afresh from this text and "Measures in SQL" (Hyde and Fremlin 2024): every cell's
context is a predicate on the fact's raw rows, filled by brute force in Python and then evaluated by the measure's
expression. It covers the core of sections 1-7 (base aggregates, formulas, filters with `or` and `and`, filter modifiers, `@total`,
`@by`, `@ignore`, life windows, cohorts, shifts, `as_of`, request formulas and `@share`, `@delta`, `@relative_change`) and raises
`NotCovered` naming anything else (`tests/test_reference_cells.py`).

## 1. Rows of a fact

A fact is a table whose rows are counted. Every row of a fact gets these labels:

| label | value |
|---|---|
| date | the fact's `date`, a column or SQL over the row's columns (below), as a date (time of day dropped; a column of instants by its wall clock in the model's zone, section 15); for a measure with a `date` (below), that other date |
| entity | the fact's `entity` column; none for a fact without an entity |
| anchor | the anchor date of the entity row with that key: its column of the request's anchor (section 2); none when the fact has no entity, the key is unknown, the column is empty or the entity declares no anchor (section 2) |
| a dimension | the dimension's `expr`, computed on the row of the dimension's table that this row reaches (below); none when there is no such row. Plain column names in `expr` are columns of the dimension's table; a column qualified by another table is refused |
| cohort date | see below |

A row reaches a table:

- its own table, directly;
- a table in the fact's `joins` (or in the `joins` of its table's entry in `tables`), by the fact's column = the table's key;
- the entity table, by the fact's entity column = the entity key (a fact with an entity only);
- from any table it reaches, a table in that table's `joins` (`entity.joins` are the entity table's): that table's
  column = the next table's key; so through any number of tables (order -> campaign -> agency).

A role (`tables: {acq_campaigns: {table: campaigns, ...}}`) is a table of its own for this purpose: the same rows, reached
by its own key column, joining only what its own entry says. A table or a fact may name the physical table it reads
with `source:` (`sales.orders`, `lake.sales.orders`): one to three parts, each an identifier or a name in double quotes (`"Sales 2024"`), never a query, a function or a
path; every statement reads that table (quoted for the database), while the model's own name is the one requests,
notes and errors use, and a role reads its table's source (docs/design/sources.md). A table reachable from one fact in
two ways, or again on the way (a circle; a fact joining its own table), is refused when the model is loaded, and so
are joins of `tables` that go round in a circle. Keys are unique: a row joins the one row of a table that has its key. The engine checks it in one step
of its own, as dbt's tests run apart from the models: an engine made with a connection reads its data profile when it
is made, counting for every table with a key (and the entity table) the rows that repeat a value of it (one
statement), and keeps it as an immutable part of itself, as the model; data loaded again means a new engine or a new
profile (`engine.read_profile(con)`, a value, given to an engine as `profile=`; a server reads it once and gives it to
every engine). **A key the profile found to repeat multiplies no row** (docs/design/safe-join.md): wherever a statement reads
the table by its key, it reads one row per value of it, in which each column has the value every row of the key has, and is
empty where two of them differ, one empty and another not among them. So a row of a fact joined to it is counted once; a
value on which the rows differ is empty for it, as any empty column is, in a group, a filter and a join to the next table.
The entity's table is read so as a fact too: an entity is one, however many rows it has (its rows without a key, which
repeat nothing, each stay). Any other fact's own rows are each counted, whatever key its table declares. A bridge has
several rows per key by design, and a hierarchy has its own notes. The answer says it (`KEY_READ_ONCE`, with the columns the model reads in which the rows of a key
differ and how many keys, or that there is none), and `KEY_REPEATED` where rows
are counted as they stand: a fact's own, or a table with a column the database takes no maximum of. An engine without a profile
(`check_keys=False`, or made without a connection) reads nothing: it joins the rows as they are, a key written twice
multiplies them (LookML trusts a declared primary key the same way), and the answer has the
note `KEYS_NOT_CHECKED`. A compiled statement has
no such note (nothing is run): it names the keys it relies on in `assumes`, and `engine.sql()` those nobody checked in a comment before the statement. **What the answer loses by it is said before all else** (docs/design/safe-join.md): where the answer reads a column on which the rows of a repeated key differ, itself or on the way to another table, the
rows joined to that key have no value there: a filter or a condition of a measure leaves them out, `by` has them in the empty group, a cohort or a life window has none of an entity with two anchors. The note
`KEY_ROWS_DIFFER`, the first of the answer's, names the column, what reads it, how many keys and how many rows of the fact are joined to them, by the data profile, over the whole tables; nothing is said where the rows agree on every column read, or no row is joined to such a key.
**A statement that is kept** (a saved view, the SELECT that fills a rollup or a stored sample) outlives every check, so it reads each table it joins by its key one row per key, repeated or not; but
for a key the database keeps unique, or the table's own query, and where the types of the columns are not known (an engine of another database than DuckDB without a connection): there it joins them as they
stand and names them. The comment of a view or a table says both, `one_row_per_key` and `relies_on_unique`.
**A check holds for the table that was checked**: at each answer the engine asks the catalog, in one statement, whether a table it joins by its key was written to since the profile read
it; that table is then read as one nobody checked, one row per key, with `KEYS_NOT_CHECKED` and why. Where the database does not tell (Oracle, Trino, a view), a check counts for a day. Nor is anything said of the rows of a table written to since that the profile read before (up to which
day its data goes, a period without a row, the values of a dimension, the rows without a date): the answer says that it is not known (`PROFILE_NOT_CHECKED`). DuckDB does not tell of a row changed in place: after
an `UPDATE` of a key the engine is made again, or its key is taken for unique as it was. The engine itself
stays as it was made; `mcp` and `serve`, which live for days, read the profile again then, at most every five minutes.
**A key is unique by the comparison the join makes**: where the two sides of a join are kept in different types and the database converts the
key (text beside a number, whole numbers beside rounded ones), '1' and '01' are one number and so one value of the key, and the table is read one row per value
as converted, for that join. The columns that name the entity (its table's key, each fact's, the key of a bridge one of them joins) are each compared with the others:
where two values of one of them are one, all of them are read in the one writing ('01' as '1'), so that an entity is one in a join, a lookup, a state until its next row and
a distinct count. Where all are text, '1' and '01' are two; 'a' and 'A' are one beside a column that compares without case. A database that refuses the comparison fails, aloud.
A table given by SQL whose query itself makes the key unique (GROUP BY that column alone, DISTINCT of it, the
first row of each value by `row_number() = 1`) is neither counted nor noted. The profile is read within a budget (`profile_seconds`, 1 s; 0: the catalog only),
the checks in order of value per row read (but for the keys a statement joins by, counted whatever the budget up to 20 million rows, 2 million on databases
that keep rows: no number may hang on the speed of a machine), and a constraint the database enforces (PRIMARY KEY, UNIQUE) stands for
the check of its key; a key left unchecked is read one row per value, as one that repeats, the same numbers slower, and has `KEYS_NOT_CHECKED` too, with why
(docs/design/data-profile.md). The tables an answer reads are recorded where its statement is built,
not searched in its text: a table read by an inner query (the lookup of a dimension from a measure) or as a fact (the
entity's table) counts as a joined one; every way of asking that returns numbers (features, series, difference, rows,
mix_rate, drivers) has these notes, not only `run`; and a profile given to an engine counts only for a table it read
as that engine reads it (the same relation and database, the same size by the catalog), the others not checked.

A row whose key finds no row of the table it is joined to (an order of a campaign `campaigns` does not hold) is a row
of the fact as any other: every value read through that table is empty for it, so it is in the empty group of those
dimensions, and a condition on them does not hold for it. So it is whatever the dimension's expression makes of empty columns:
`coalesce(channel, 'unknown')` and `CASE ... ELSE 'other' END` are 'unknown' and 'other' for a campaign whose channel is empty and
empty for a campaign that is not there. The statement an answer comes from counts such rows among
the rows each of its parts reads (one more aggregate of the scan), for a join the answer reads a dimension
through (in `by`, in the request's filters, in a condition or value of a measure the request computes),
and the answer has the note `ORPHAN_ROWS` with the largest count, unless the model accepts them (`orphans: accept`) or none can be (a table of groups made of every row
of the fact by the key it is joined by); on
ClickHouse, Trino and SQL Server, which would scan the fact again to carry the count, it is not counted, and the
compiled answer has the note `ORPHANS_NOT_COUNTED` naming those joins. When the answer's measures come from several parts
and a rollup is one of them, a part of the fact's rows counts the joins of every measure of the answer, while a rollup
part counts those its keys can tell (section 11); a join it cannot tell is named in `ORPHANS_NOT_COUNTED` (a rollup
answers it) and the count is not known, never left out. Where the statement does not count (there, in
total rows, a funnel, a sample's entity totals, an inner statement, a difference) the answer gives the data profile's count
over all the fact's history instead (`ORPHANS_IN_DATA`), as it does of a filter of the request that keeps no row without a value (`channel: paid`): the rows
whose key finds no row are then in no answer, whatever value the filter asks for; and drops `ORPHANS_NOT_COUNTED` when the profile
counted every such join. The profile also tells, about a fact the answer reads, intervals that end before they start
(`INTERVALS_ENDED_EARLY`) or hold at once for one entity (`INTERVALS_OVERLAP`), rows repeated whole (`ROWS_REPEATED`,
read by the command `profile`), rows at one moment that nothing orders where their order is read (`ROWS_UNORDERED`), a column kept in a type the model's use does not fit (`COLUMN_TYPE`), a collation that
ignores case (`CASE_IGNORED`) and a database whose today is not the engine's (`SERVER_DATE`); the numbers do not
change.

A fact may name **other dates** of its rows (`dates: {refunded: refunded_on}`, not on a fact of intervals), and a base
measure may follow one of them (`date: refunded`): for that measure every row's date label is the other column, so
`period`, the calendar keys, windows, shifts, days of life, cohorts of a fact without an entity and the spine of `fill`
read it, and a row without it has no date (DAX's `USERELATIONSHIP` in a measure, MetricFlow's `agg_time_dimension`). The
fact's other measures keep `date`; both kinds are counted in one statement. The previous row (below) is still the
previous by `date`.

**Another relationship** (docs/design/relationships.md). A base measure with `via: {T: R}`, where R is a role of the
table T that its fact reaches, reads T by the join of R: for that measure a row's row of T is the row of R it reaches, and the
tables T joins are reached from there; the fact's own way to T, if it has one, is not used, and every other table, R itself
included, is reached as before (`USING` of a metric in Snowflake's semantic views, DAX's `USERELATIONSHIP`). So everything
the measure reads through T follows it: a key of `by`, the request's `filters`, a filter modifier, `{dimension}` in its
`where` and `expr`. Two measures of one fact, `departures` by `{zones: pickup_zone}` and `arrivals` by `{zones: dropoff_zone}`, are
broken down by one `zone`, and a filter on the zone keeps the departures from it and the arrivals to it. A key of R that finds no row
is an orphan of that measure alone. A measure without `via` keeps the fact's own way; where the fact joins only the roles it has no
link to T (section 7). A formula has no `via` (its measures do), and the ranking measure of a trim reads T its own way, not
the trimmed measure's. The model is refused when R is no role of T's rows that the fact reaches, is joined by another key or
reached only through T, when either is a bridge, when T is the fact's own table or the entity's, and when the fact's `latest_end` reads T.

`date`, each of `dates` and `time` may be **SQL** over the row's own columns (`date: coalesce(resolved_at, updated_at)`: the day a
ticket was resolved, else the day it last changed), as `from` of a fact of intervals is (section 10). The row's date or time is the
value of the SQL on that row, and every rule of this text that reads the fact's date or time reads it, the order of rows, the last
day of the data and `as_of` too; a row where it is empty is a row without a date. It reads one row: no aggregate, and of another
table only what a `{dimension}` gives it (columns through joins, below). Columns of instants inside it are read by their wall clock in the zone the request reads; SQL that is a moment by its
form (`coalesce(resolved_at, updated_at)` of two columns of `zoned`, section 15) is an instant as such a column is, any other gives a wall-clock time. Two rules ask for a plain column and do not take SQL for one, even SQL that gives the
same values: a fact is dated by the entity's anchor only when it names the anchor's column, and only a fact dated by a plain column
of days tells its dormant rows.

**Columns of the model's own** (docs/design/names-from-outside.md). A table's `columns` (`{client_id: '"Client ID"', line_id: "order_id || '-' || line"}`) give each of its rows a column more: SQL over
the row's own columns, as the table keeps them but for codes of `missing`, which are empty. Wherever this text says a column of the table it may be one of these: a key, a join, a date, an entity, a dimension, a measure's SQL, a
role's row too. The SQL reads no other row, no other table and none of the other `columns`; its name is one the table does not have.

**Columns through joins** (docs/design/columns-through-joins.md). Where a fact names the date of its rows (`date`, each of `dates`, `time`, `from`, `to`, `last_day`), a `{dimension}` stands
for a column of the row: its value is the dimension's on the row this row reaches through its joins (`items: {date: "{order_date}"}`, where `order_date` is on `orders` and a line joins its
order), alone or inside SQL (`coalesce({approved}, {order_date})`); and so it does, alone, where a fact names a key of its rows: `entity`, one of `entities`, `per` of `previous_per`, `row_number` and
`sessions`, and `per` of a table of groups made of its rows (`entity: "{person}"`: a line belongs to the person of the customer's row its order names), whose column takes the dimension's name. Every rule that reads the column reads that value, and the row is as it would be had the value been copied to it before the model
was read: a row that reaches no row (a line whose order is not there) has an empty one, so it is a row without a date (section 4: in no period, and in the whole when nothing cuts it) or of no entity, never a
row left out. A table on the way whose key repeats is read one row per key, as in any join, so no row is counted twice, and a date on which the repeats differ is empty. What is loaded, in force or
known later is that table's: under `known_as_of` a line whose order was loaded later has no date yet. A column of instants (`zoned` of its table) stays one. The dimension is a
column of a table, or SQL over it, reached by the fact's joins with one row at each step. Refused when the model is loaded, by name: a dimension the row does not reach, or reaches through a bridge;
one counted from a measure, of a state, a first or last value, over dimensions, in bins or with a parameter; one of the fact's own table (write its SQL); one beyond the entity's table when the entity is itself read through a join; SQL over a column of instants (give the
column a dimension of its own); a column on a clock of its own; two facts on one table that reach it by other joins; and a table made of the rows it would date (a circle).

A row of a fact may stand for a **whole period** (`grain: month`; any calendar period of the model but `day`; docs/design/no-data.md): a monthly statement, a
weekly budget, whose `date` only names the period P it lies in, on whichever day of it. The fact is read by whole periods, since nothing says how the value lies within one:

- **Keys.** By a calendar key made of whole periods P (`month`, `quarter`, `year` for a month; `month_of_year` too) it is read as any fact. A finer key, or one not made of whole ones (`day`, `week` for a
  month), another part of a date, a key of the clock or of an axis, a step of life, a stage, a lifecycle, and for a measure of role *entity* a cohort key and `cohort`: the fact has no link to it (section 7: empty in the
  rows broken down by it, a total row has its value; by a filter, empty in every row; the note `NO_LINK` says why). A nested measure is so when every fact under it is.
- **A period that cuts one.** When `period` (or `cohort`, for role *event*) starts inside a period P, or ends inside one before `as_of`, the measure is empty in every row, with the note: a part of a month's
  value is not known, and the whole of it beside half a month of sales would be wrong. An end on `as_of` or later cuts none ("this year").
- **What is known.** The fact's last day known (section 2) is the end of the last period P that is over by `as_of`: as of 10 March the row of March is not read, and March is empty, not 0. With a
  `watermark` W, of the last one over by W too; `watermark: true` is the end of the latest row's period, and the note `DATA_ENDS` reads that day. A fact dated ahead is not cut by `as_of`, so a `period` that
  ends inside a P is one that cuts it.
- **Refused** (section 8): a life window; a shift, a window over dates or `@same_entities` by a unit not made of whole periods P; `@before(d)` and `@after(d)` where d is not the first day of one.
- **A stock** (`kind: stock`) is a level on one period P: by P, or over a `period` of one, it is not added up over time.

A fact may have **no date** (neither `date` nor `from`: a list of accounts, of item versions): every row's date label
is empty, so its rows are on no day. As rows without a date are (section 4), they count when the request has no
`period` and no `cohort`, and `as_of` never cuts them. What reads the row's date has no link to it (section 5: the
measure is empty, note `NO_LINK`): a calendar key, a part of a date, a cohort key, a step of life, a stage, a
lifecycle key or a key of an axis in `by` (empty in the rows broken down by it; a total row that adds it up has the
value), a filter on a part of a date or a key of an axis, `period` (unless in the instance's `ignore`) and `cohort`
(empty in every row). A dimension of a state, the row in force at the row's time, has no link to it either. Rules that
cannot be read without a date are refused (section 8).

A fact with an entity may name values of the **previous row** (`previous: {previous_mrr: mrr}`): for each name, the
expression computed on the row of the same entity just before this one among all the fact's rows, ordered by date, then
by `time` (empty for the entity's first row and for a row without an entity). In every order of rows by date and `time`
(this one, the next row of a key, `until_next` of section 10, the first and the last value of a dimension, below) a row whose `time` is
empty stands before every row of its day that has one, before one at 00:00 too. By `hour` the two share the
place 00:00 (section 5), as a key only says where a row is counted; an order has to say which comes first, a real 00:00 is a
time that is known and an empty one is not, and a tie between them would leave the choice to the smallest value. The `time`
of an order may be any column that orders the rows of a day (`time: order_id`), so no clock is read here. Rows of a day that
all lack a time are at one moment, where the rule for such rows decides.

The fact's **`ties`** order its rows of one moment (`ties: [version, amount desc]`: SQL on the row, the first key first, each
ascending, or descending with `desc`; an empty value after the others either way; a key that is a moment of a known zone goes by the instants,
not by the clock on the wall, section 15). They go on where the date and the
`time` stop, as if the clock were finer, in every order of the fact's rows named above: for the previous and the next row; for the
row that ends another one's hold (`until_next`); for a first and a last value without `ties` of its own (the first row in this order, the
last one from its end); and for a fact of changes without `pick`, which takes the last row of the moment, the one whose
values hold after it. Rows equal in all of it are at one moment still.

The previous row is found in the table before any condition of a measure or a request, so a filter never changes which
row it is. A row without a date stands after every dated one, so its previous row is the last one known as of `as_of` (section 2), not the last of the table. The fact's measures
read the name as a column. Rows of one entity at the same moment are in no defined order (`check` and the note
`ROWS_UNORDERED` of an answer that reads their order say when there are some: a finer `time`, or the fact's `ties`, orders them). `next: {next_plan: plan}` is the same with the row just after this one (empty
for the entity's last row); a name in both is refused. With `previous_per: K` (a column of the fact's table) the rows
are those with the same value of K instead of the same entity (a product's price before a change, on a fact without
an entity: SQL's `LAG` over `PARTITION BY K`, DAX's `OFFSET` with `PARTITIONBY`); a row without a value of K has none. K may be
several columns (`previous_per: [tail_number, flight_date]`: the leg before of the same aircraft on the same day, none for its first leg of a
day), and a row has a previous row among those equal to it in all of them, none when one of them is empty.

A value of the previous or the next row may **skip the empty ones** (`last_weight: {expr: weight, skip_empty: true}`): it is
the value of the nearest row before (after) this one, in the same order, whose value is not empty; empty when there is none. The
row's own value is never read (not where nothing orders the rows of a moment either: some other row is then the nearest), and which rows are skipped depends on that value alone (SQL's `LAG ... IGNORE NULLS`; a first or last value skips empties the same way). Without it
the row beside is read, and an empty value there is an empty value.

A value of the previous or the next row may be read among the **rows that fit** a condition (`next_emergency: {expr: arrived, where:
"class = 'emergency'"}`; docs/design/nearest-row.md): it is the value on the nearest row before (after) this one, in the same order, for
which `where` is true. `where` is about that row alone: SQL over the fact's columns and `{dimension}`s of its table and of the tables it joins,
true or not whatever this row is, so a row that does not fit has a nearest row that fits too, and a row that fits is not its own. A condition that
is empty on a row is not true there. The value is read as it is: when it is empty on the nearest row that fits, it is empty here. With
`skip_empty: true` the nearest row that fits and has a value is read. Several values read with one `where` are of one row. As every value of the rows beside, it is found
before any condition of a request: a row outside `period` is a nearest row still, one after `as_of` is no next row, and a condition that compares the two
rows (the next arrival within 72 hours of leaving) is written where the value is read, in a measure's `where`.

A fact may name the **number of a row** within a key (`row_number: {nth_exposure: [user_id, campaign]}`): 1 for the
first of the fact's rows with the same values of those columns, 2 for the next, in the order above (date, `time`, `ties`; rows it
leaves equal are numbered in no defined order, and `check` counts them). As the previous row, it is counted over all the fact's
rows before any condition of a measure or a request: the third exposure is the third the user had, whatever the request leaves of
the first two (Amplitude's event count within its history, SQL's ROW_NUMBER, DAX's with `PARTITIONBY`). A row after `as_of` moves no number, as it comes after
those known. A row without a date, or without a value of one of the columns, has no number and moves none. With a condition
(`nth_paid: {per: user_id, where: "status = 'paid'"}`) the rows for which it is true are numbered among themselves; any other has no number and
moves none (the number of paid orders before a row is `previous: {paid_before: {expr: nth_paid, where: "status = 'paid'"}}`).
A value of the previous or the next row may be that row's number, or be made of it (`last_answer: {expr: "CASE WHEN kind = 'answer' THEN nth END", skip_empty: true}`:
how many answers came before this row): the number it has there, counted over its own key.

The values a row has this way, of the previous and the next row and its numbers, are read by measures as columns are, and by a
dimension that names them in its `expr`: `from_group: {table: log, expr: group_before}` is a dimension of the fact that has the
value (of facts, below: the values of the fact's rows, no link for another fact that only joins the table), in `by`, in filters and in conditions. A filter on
one takes rows and makes none: steps from A to B are the rows whose previous value is A and whose own is B. A first or last value
and a dimension of a state on that fact read them too (the channel of the third exposure: `take: first, where: "nth = 3"`).

A row may have a value of the rows it **makes pairs with** (`pairs: {soon: {agg: count, where: "patient = this.patient AND came >= this.left_at AND came <
this.left_at + INTERVAL 72 HOUR"}}`; docs/design/pairs-of-rows.md): an aggregate over the **other** rows of the fact for which the condition is
true, a plain column the other row's, `this.column` the row's own (DAX's `EARLIER`, SQL's join of a table to itself). The row itself is never among them, whatever the
condition says; the engine leaves it out by the table's `key`, or the condition cannot hold between a row and itself. Among its parts joined by AND there
has to be an equality between the two rows. `count` is how many there are, 0 when there is none; `sum`, `min` and `max` are of `expr` on them, `first` and `last` its value on the first
and the last of them in the order above (a row without a date is neither), each empty when there is none. A condition that is empty for a pair is not true.
No row is made or multiplied: the value is one of the row, and two rows that make a pair both ways have each other. As every value of the
rows beside, it is found before any condition of a request: the others may lie outside `period`, and one dated after `as_of` is no row yet. So the number of connections through an airport is
the sum over the flights that land of what each makes. A value of the nearest row that starts after this one **ends** is a pair too (`{agg: min, expr: came,
where: "... AND came >= this.left_at"}`): where stays overlap, `next` finds a row that starts before the end.

A **counter** (`counters: {energy: {of: total_kwh, reset: restart}}`; docs/design/counters.md) is a running total a row reads: an
energy meter, an odometer, bytes sent. Its name is a value of the row, how much the counter **grew** since the reading known before it: x − p, where x is
the row's reading (`of`) and p the last one that has a value before it in the order above, among the rows with the same entity (`previous_per`), of rows still at one
moment the smaller reading first. So a row without a reading, without a date or without a key grew by nothing known (empty) and stands between no two
others, a key's first reading is empty (what it held before is not known), and what grew over a gap belongs to the row where the counter is seen again. As the previous
row it is read before any condition: the growth of April is the last reading of April less the last one before April, whenever that was, not less the first of
April; the growths of the days add up to the month's, and those of the keys to the total. What a reading below p means the model says, by `reset`:

| `reset` | the row's value where x < p | |
|---|---|---|
| `restart` | x | the counter began again from 0 (a new meter); what it grew by after p is not known |
| `ignore` | empty | a wrong reading: nothing is counted, the next row grows from x |
| `refuse` | empty | it must not happen: a base measure whose `expr` or `where` reads the counter is empty in every value over a row where it did |

For each counter the engine adds a measure `energy_falls`, the number of rows with x < p, and a measure over a counter that refuses has the guard (section 3)
`energy_falls = 0`, in its own context but without its `where`. The note `COUNTER_FELL` (section 9) says how many of the readings a measure compares are below
the one before, where the statement counts it (as `VERSION_ALONE`). Not on a fact of intervals, of changes, without a date, dated ahead or of versions; a counter that refuses is not
read by a measure with a `date`, a `via` or `life: false`. In values per group (of a trim, a cap, a dimension from a measure) and under a nested measure the guard is asked in each group (sections 3 and 6): the mean growth per meter is over the meters without such a reading.

**Codes of missing answers** (`tables: {answers: {missing: {spend: [-88, -99]}}}`). A value of a column that a table lists in
`missing` means that there is no answer: the column **is empty** on that row wherever the model's SQL over the table reads it, before any other
rule: in a measure's `expr` and `where`, in a dimension (its values, its filters, its first or last value), in a funnel's step, in `previous`,
in the values and `where` of a fact of changes, in a `date` written as SQL, through each role of the table. So an average is over the rows that have an answer, `count` of the
column is the number of valid answers, a condition on it does not hold (`spend < 100` is not true of -88), a breakdown puts the rows into the
group of the empty value, `empty: true` in a filter keeps them and `empty: false` leaves them out. A row without an answer is still a row: a
count without `expr` counts it. A code is a value of one column, equal to it as the database compares; another column's -99 is a number.

A code is then no value of the column, so a filter (`in`, `not`), a dimension's `values` or a comparison in the model's SQL (`=`, `<>`, `IN`) that
names one is refused: it would hold for no row, silently. Refused too are codes of a column the engine reads by its name: a key, a join's column,
an anchor, a fact's date or time named alone. A hand-written control reads the table as it is.

`EMPTY_SKIPPED` (section 9) says how many of the rows a measure of such a column reads have no value, for any aggregate and however few they are;
`MISSING_CODES` the same of a key of the breakdown. Where the statement counts nothing (a sample, a nested measure, the databases that
section names) it says which codes were read as empty. Where the model's SQL gives such a row a value (the `ELSE` of a `CASE` that compares the column, `least`, `greatest`) the number is
as the text says and the note says that these rows are in it. Sources: docs/design/missing-codes.md.

**Versions of a record** (`versions: {version: published, per: [month, account]}`). A fact may hold several publications of the same
period: rows with the same values of the columns of `per` (an empty one is a value) are one record, and `version` tells its versions apart: one column or
several, each of `version` and of `per` a column or SQL over the columns of the fact's table (`CAST(uploaded_at AS DATE)`), whose value is taken as a column's. A measure of the fact reads the rows of **one version of each record**, all of them, never of two:

- the last one (`default: first`: the first), or the one `@version(last)`, `@version(first)` or `@version(previous)` names, the one before the
  last. A record with one version has no previous one, and none of its rows count there;
- in the order of the values of `version`, of several columns the first, then among its equals the next, or in that of `values` (of one column); a value `values` does not name stands after those it does, whichever end is asked for,
  and an empty one after every other: read only where the record has nothing before it;
- among the versions of the record's rows dated up to `as_of` (and the fact's last day of data; a fact dated ahead: any day) or without a date,
  that pass the instance's **conditions on the version**: those that read a column of `version` (or of its SQL, unless `per` names the column: it is the same in every version), in the request's filters (not on a dimension in its
  `ignore`), in its filter modifiers, and in the measure's and the modifiers' own `where`, of which each part joined by AND is a condition.
  `published` up to 31 March reads what was published last by then. The version is chosen before every other condition, which then cuts the rows
  chosen: a line filtered by its category is not read from an older version because the last one put it in another;
- by a key of the breakdown (or of a nested measure's `per`) that tells versions apart (its expression reads a column of `version`, or it is on a table joined by one: the month a statement closes), within each of its values:
  by `published` a row is what was published then. These rows do not add up; a total row, a subtotal without the key and `@total(published)` choose
  again over all versions, so `x - x@total(published)` is a forecast against the last value of the same record. `@version` of another version than
  the one read by default is refused by such a key.

A version of a record is **one row**, or one row per value of `lines` (`per: fiscal_year, lines: [agency, object]`: each publication gives the whole
year anew, so a line it left out is gone; with the line in `per` it would keep its last value). Rows beyond that are counted all the same, as nothing
says which is right: two publications `by` does not tell apart, or lines the model does not name. The data profile counts the records that have
them, over the whole table (the note `VERSION_ROWS`; not counted: `KEYS_NOT_CHECKED`), and `check` calls them a problem, as for a key that repeats.

The note `VERSIONS` says which version each measure read; `VERSION_ALONE`, for `@version(previous)`, how many of the records whose last version the
measure's other conditions keep have no other, where the statement counts it (as `EMPTY_SKIPPED`; not with a trim, a window over dates, a
bridge, nor inside a nested measure over a formula). `as_of` cuts rows by their date, not by when they were published (`known_as_of` with
`loaded_at` does that). Decisions and sources: docs/design/versions.md.

**Rows of several kinds**. A published table often holds totals beside the rows they are totals of: "All Grades" beside each grade,
"Total" beside each source. `stored_totals: {grade: All Grades}` says that the rows of the fact where the column `grade` is `All Grades` are totals of its other
rows (**the parts**; a row whose `grade` is empty is one) over it. A column may have several such values (a district, a borough and a city above the schools), a fact
several such columns; each is read by itself. A measure of the fact never adds a total to its parts. What an instance reads of the column C:

1. Its conditions list values of C: the request's filters (not on a dimension in its `ignore`), its filter modifiers' and, of the measure's and the modifiers' `where`, the
   parts joined by AND. A filter lists values when it is a list (`in`) on a dimension that is the column itself, a part of SQL when it is `C = value` or `C IN (values)`; of
   several lists what is in all of them. **One total and nothing else: the rows of that total.** Without a total: the parts, as listed.
2. The list holds a total and something else; or there is no list, and a total is named in a condition of `or`, in another part of SQL than one that leaves it out
   (`C <> value`, `C NOT IN (values)`), or in the measure's `expr`: by a key that is the column itself the rows are those the conditions keep, each value on its own row;
   otherwise the request is refused.
3. Else, where a key of the breakdown (or of a nested measure's `per`, or the `per` of a trim) or any other condition, or `expr`, reads C (the expression of its dimension does, or
   its table is joined by C): **the parts**. By `grade` the rows are the grades'; `grade` between 3 and 5, or a stage made of grades, are parts.
4. Else what the model says, `default`: `total`, the rows of the total (the default when C has one), or `parts`, all but the totals (when it has several: nothing says which of
   them holds everything). A total is the publisher's own number: it may be more than its parts (values withheld, pupils in no group), and a distinct count or an average cannot be made
   of them, so it is read where there is a choice; `default: parts` is for a table whose totals are not always there.

So a total row, a subtotal without `grade` and `@total(grade)` read `All Grades`, which may differ from the sum of the rows above it, and `x@share(grade)` may add up to less than 1. The note
`STORED_TOTALS` says what each measure read. A total that is not in the table is not made of the parts: the measure has no rows there.

`needs_one: measure_name` (a column or a list): the rows are of different kinds by it (a month's figure and the year's to date, visits and money), and no total is among them. A
measure reads one value of it: its conditions list one (as in 1), or a key that is the column itself gives each value a row (or a group of a nested measure). Any other
request is refused, a total row over such a key too, as one without the `period` a fact needs (`needs_period`) is. Decisions and sources: docs/design/stored-totals.md.

A **dimension of facts** (`facts: {store_lines: "'store'", web_lines: "'web'"}`) has, on a row of each fact it names,
that fact's expression computed on the row itself (its own table's columns), and no value on a fact it does not name:
such a fact has no link to it (section 7). A measure that follows another date of a named fact reads the same rows, so the same expression. It is the column a union of the facts would have.

A **bridge** (`tables: {product_categories: {bridge: product_id}}`) has several rows per value of its column. A table
reached through a bridge gives a row of the fact a *set* of rows, and a dimension on it a set of values: the distinct
values of its `expr` over them, or one empty value when there is none. Sections 2 and 5 say how a set is read; a
dimension with one value per row is the case of a set of one. A row of a fact of intervals has such a set too: a state
(section 10) counts a row held on a day once under each of its values, and a funnel's key is counted under each value
of its start's row (section 4).

**A distinct count of a dimension through a bridge** (`{agg: count_distinct, expr: "{D}"}` of a measure, `{of: D, agg:
count_distinct}` of a definition) is the number of distinct values of D among all the values of the rows counted: a row
brings each of its values, a value that two rows bring counts once, a row without a value brings none. The filters and
conditions on dimensions behind D's bridge are read on the same rows of it as the values (section 2), so under
`segment in (a, b)` only a and b are counted, as DAX's DISTINCTCOUNT of a column under a filter on it; a filter on
another dimension keeps rows and leaves all their values; with `every` a row kept has only values that pass. A breakdown
reads the same way: by D, or by another dimension behind D's bridge, a group counts the values on the rows of the bridge
that carry its key, not every value of its rows (by D itself each group counts 1, the group of no value 0); by a
dimension behind another bridge, or of one value per row, a row brings all its values to each group it is in. No other
aggregation takes a dimension with several values per row, and no expression over it. A weighted bridge changes no
value, so no weight is read for it (broken down by that dimension it is refused, as any distinct count is, below). The
rows behind a cell list a row once per value it brings.

A **table of groups** (`tables: {incidents: {groups: {of: log, per: number, columns: {opened: {agg: min, expr: changed_at}, state:
{agg: last}}}}}`) is a table the engine makes from the rows of a fact F (LookML's native derived table): an incident
of its log, an order of its clicks, a customer of the purchases. It has one row per distinct value of `per` (a column of F's
table, or several columns together, each a column of the new table) and is read as any table is: joined to by its key, the
entity's table, a fact's own.

- **Which rows of F are grouped**: those that have a value of every column of `per`, pass `where`, and are known on the
  request's day: dated on or before `as_of` (and on or before F's last day of data, when F has a `watermark`), or without a
  date, which no day bounds. The request's `period`, filters, cohort and life windows do not change the groups: the
  state of an incident is its state on `as_of` in the rows of every month. A group none of whose rows is known by `as_of` is
  no row of the table, so an entity made this way is not there before its first row.
- **A column's value** is over the group's rows that pass the column's own `where` (all of them without one): `min`, `max`, `sum`,
  `count` (without `expr` the rows, with one its values that are not empty) and `count_distinct` of `expr`, empty values skipped. Over no such row a
  sum and a count are 0 and the others empty; a sum over rows none of which has a value is empty, as a measure's; a sum is rounded to 6 decimal
  places, as a dimension from a measure (it is a key and a condition).
- What a row of F has of the rows before it (a value of `previous`, a counter's growth, its `row_number`) is a value of the row here too, counted over all of F's rows; a value of `next` or of `pairs` is refused.
- **`first` and `last`** are the value of `expr` on the first (last) of those rows that has one: an empty value is skipped, as a first or last value
  skips it (above). With `skip_empty: false` they are the value of the first (last) of those rows, whatever it holds: empty when that row has none (the group an
  incident was opened in, unknown when its first row does not say), and of rows the order leaves together one that has a value. The rows are in the order of `order` (columns of F's table or SQL, each maybe `desc`), which replaces the order
  F's rows have without it (by the date, then the `time`, a row without its time before the others of its day, then F's `ties`); `last` is the end of the same order, not another one. A row whose place in the order is empty comes after the others whichever
  end is asked; of rows the order leaves together the smallest value is first, the largest last.
- **Groups of a fact of intervals**: the rows known are those that start by the day. `{agg: end}` is when the group ends: the latest `to` (`last_day`) of its rows that pass `where`, as the fact
  writes it, and empty while one of them still holds: it is open, or its end (of a `last_day` the day after it) is after the request's day, or after F's last day of data, and so not known on it. A row without a start is not read. A `max` or a `last` of
  that column is refused: it passes over the rows still open. Any other SQL over the column reads it as stored. A fact on the table with `from` the earliest start and `to` this end holds as the episode does.
- **A fact on a table of groups** dates its rows by its columns (`date: opened`, `dates: {done: resolved}`); a group without that date is on no day.
  Its last day of data is F's: no group is known after it.
- A table of groups may be made from a fact on another one, F written before the fact on the new table.
- Refused when the model is loaded: groups of a fact of changes or of one with `versions` (every version would be grouped), `agg: end` of a fact without `to` and `last_day` or with `latest_end`, a column the table does
  not have, a rollup or a stored sample that reads one.

A **union** (`tables: {trips: {union: {column: service, columns: [picked, fare], parts: {yellow: {table: yellow_trips, columns: {picked: pickup_at}},
green: {table: green_trips, columns: {picked: pickup_at, fare: null}}}}}}`) is a table that holds the rows of several tables (DAX's `UNION`
as a calculated table), and is read as any table is: a fact's own, joined to, the entity's, the source of a table of groups.

- **Its rows** are all the rows of the table of each part, or those that pass the part's `where`: a row that repeats counts again, within a part
  and between two. The order of the parts means nothing.
- **Its columns** are `column` (`source` when the model does not name it), which holds the name of the row's part, and those of `columns`: on a row
  of a part, the part's SQL over its own table, else the column of the same name there. A part that maps a column to `null` has no
  value of it: empty, not 0, so a sum over that part alone is empty and an average skips its rows.
- **Everything said of a fact's rows** (an entity's first, previous and next row, distinct counts, funnels, life windows, `watermark`) is said of the
  rows of all the parts together.
- **Instants** (section 15): a column that every part that has it takes as a column of instants of its table holds instants; else the instants of
  a part are read as local times.
- A part that has no row in a period, or ends before the others, changes no number: the answer counts the other parts, and the notes `DATA_GAP` and `DATA_ENDS` name it; not where another part goes on from its last day or it from another's, one log cut into files.
- A part may be a table of groups or another union, never the table itself.

A **table given by SQL** (`tables: {nets: {sql: "SELECT o.order_id, o.day, o.amount - coalesce(sum(r.amount), 0) AS net FROM {orders} AS o LEFT JOIN {refunds} AS r
ON r.order_id = o.order_id GROUP BY o.order_id, o.day, o.amount", key: order_id}}`) holds the rows its SELECT gives (Cube's `sql`, LookML's derived table), and is read as any table is.

- **What it reads** are tables of the model, each in braces: `{orders}` is the table as the answer reads it (its `source`, a role, a union, a table of groups, its rows at
  a snapshot or known by a moment), its columns as stored: `zoned` and `missing` of `orders` do not apply inside. A table without braces, `{as_of}`, SQL that gives
  other rows each time it is read (`random()`), a column without a name and a query that reads its own table are refused when the model is loaded.
- **Nothing of the request reaches inside**: not `as_of`, not `period`, no filter, cohort or life window. The rows it gives are cut by them as any table's are, when a fact dates
  them; a value made inside of several rows holds those after `as_of` too, and an answer as of a day before the last complete one says so
  (`SQL_AS_OF_NOW`), unless the query takes the rows of one table as they are. A table of groups is the one made of the rows known by `as_of`.
- **Its key** is what `key` says, unique as any table's is by the model's word and checked the same way.

**Sessions** (`sessions: {visit: 30 minutes}` of a fact, or `{visit: {pause: 30 minutes, per: device_id, cut: day}}`) add a column to the fact's
table: the key of the session each row is in. Every fact and dimension on that table reads it as a column of the table.

- **Which rows are in one session**: the rows with one value of `per` (the fact's `entity` when absent), in the order of their times, belong together until a
  pause longer than `pause`; rows exactly the pause apart are in one session, and so are rows of one moment. With `cut: day` a session also ends at
  midnight, in the zone the request reads; without it a session goes on over midnight.
- **All the rows of the fact** make the sessions. The request's period, filters and `as_of`, a measure's `where` and an experiment's exposure choose which rows
  are counted, not which session a row is in: a session with rows in two months is counted in each by a distinct count of its key, and once in all.
  A later row never changes the key of an earlier one. With `known_as_of` they are made of the rows known by then.
- **Where a row is** is its `time` (else its date); a dated row whose `time` is empty is at the midnight of its day (section 5). A pause between two instants is the
  time that passed (section 15). A row without a value of `per`, or without a date, is in no session: its key is empty.
- With `where`, only the rows for which it is true make sessions; the others are in none and part none (a visit to the doctor between two stays).
- **Of a fact of intervals** (section 10) a session is an episode: a stay with its transfers, a subscription and its renewals, outages a minute apart. The rows of
  one value of `per` go in the order of their starts F, and a row starts the next session when F is later than the **latest** end T of all the rows before it by more
  than `pause`: not than the end of the row just before, which may lie inside a longer one. With `pause: 0 days` those that overlap or touch are one (F = T is touching: a `to` of
  5 May and a `from` of 5 May, a `last_day` of 5 May and a `from` of 6 May; a `to` of 5 May and a `from` of 6 May are a day apart). While a row is open
  every later one is in its session. A row that ends when it starts, or before, stands at its start. A row without F is in none. Moments are
  read to the second, and the time between is the time that passed where F or T is an instant, as for a duration. The key of a row is the same on every day it is known: an end after `as_of` is after every start known by then.
- **The key** is the value of `per` as text, `#`, and the number of the session among those of that value, from 1.
- What a session has (its start, its first page, its count of rows) is a table of groups by the key.
- Refused when the model is loaded: a fact of changes, with `until_next`, `latest_end` or `versions`, or without a date; `cut` on a fact of intervals; a fact on the entity's table or on a table
  of groups; a stored sample of such a fact.

A **hierarchy** (`tables: {managers: {table: employees, key: employee_id, hierarchy: {parent: manager_id}}}`) is a role of a table that is a bridge the engine makes: from each node to every node above it, itself included.
A row of a fact joined to it by its node (`joins: {managers: employee_id}`) has the set of those nodes, and everything said of
a bridge holds: by `managers__name` a row counts once in the row of each node above its own (of two such nodes of one
name, once), once in the total, `@total` and a subtotal without the key; a filter `managers__name: [Bob]` keeps the rows of
Bob and of everyone under Bob, once each; a filter and a breakdown read the same node.

- **The way up.** From a node the engine goes to the row whose key is the node's `parent`, and on. It ends at a root: a
  node whose parent is empty, is the node itself, or is in no row (that one is said, and DAX's `PATH` refuses it). It ends
  too at a node it started from, and after `max_levels` nodes (100 when absent), on every database alike, so a circle never
  runs on. Two ways to one node count it once, at the shorter distance.
- **The level** (`managers__depth`) is that of the node in the row, 1 for a root, as DAX's `PATHLENGTH`; empty when the way
  up of that node reaches no root (it is in or under a circle, or deeper than `max_levels`). **The distance**
  (`managers__distance`) is the steps from the row's own node: 0 its own rows, 1 the rows of its direct reports.
  `managers__is_leaf` is 1 when no node is under the node, whatever the facts hold.
- **A fact on an inner node** (a department's budget beside its people's sales) has two numbers: the node's own (by the table's
  own role, `name`, or with the filter `managers__distance: [0]`) and the one with everything under it (by `managers__name`).
  Neither is guessed. DAX's `ISFILTERED` pattern hides the own row or shows it under the parent; here they are two measures.
- **A closure table** (`hierarchy: {closure, node, ancestor}`) is read as written, each pair once. The level of a node is the
  number of other nodes above it plus 1, or its longest `distance` plus 1 when the table has one. No pair is added: a node with no
  pair with itself does not count its own rows, and the answer says so.
- **Data that is no tree** is counted by the data profile and `check` (`HIERARCHY_BROKEN`; `HIERARCHY_NOT_CHECKED` when it
  was not looked at, as keys are): a circle (each node in it or under it counts once under every node it meets), a way up
  longer than `max_levels` (the nodes past it do not count the row), a node in several rows (two parents: under each of them),
  a parent in no row; in a closure, a node without itself, ancestors not one per level, an end of a pair in no row of the
  table. The answer is given with the note, as for a key that repeats, not refused as DAX does: the rest of the tree is
  right, and a report does not stop for one person's row.
- **A tree that changes.** The tree is the one in the table now: when a person moves to another manager, all their past sales
  move with them (Kimball's type 1). A table with a row per version of a person (type 2) repeats the key and is said to have
  nodes in several rows. For the tree as it was, give each version a key of its own that the facts carry, and let its parent
  be the manager's version of that time; or make the view of the current rows. The direct manager on the day of a sale is
  a dimension of a state (below).

A bridge may carry a **weight** (`tables: {product_categories: {bridge: {column: product_id, weight: share}}}`; Song, Rowen, Medsker and Ewen 2001, the weighting factor). The weights of each value of the bridge's
column add up to 1 (within 1e-6; checked by the data profile and `check`). A fact row is split among the rows of the
bridge by their weights, not repeated whole: an additive base measure (`sum`, `count`) is multiplied by the share, so
the values of a dimension through the weighted bridge add up to the total; a formula of such measures works. A total or
`@total(dimension)` that does not read the weighted dimension counts the row once (weight 1), and a row whose key has no
row in the bridge is one row with weight 1 in the empty group. A filter on a dimension through the weighted
bridge keeps only the share of the values that pass, whether or not the dimension is in `by` (a breakdown and a
condition behind the same bridge read the same rows); `every: true` reads as on an unweighted bridge. When the
weighted dimension is only filtered (a request's `filters`, a filter modifier or the measure's own `where`)
and is not among the keys of the measure's rows (`by`, `per`), a measure a weight has no meaning for is answered over
the rows that have at least one member that passes, each row once, with no weight, exactly as over a bridge without
weights: `count_distinct`, `median`, `quantile`, `min` and `max`. `sum` and `count` stay weighted in the same answer
and inside one formula, so a sum divided by such a count is a share over whole rows; the answer says so in the note
`WHOLE_ROWS`, naming the measures, the filter and the bridge. `avg` and `stddev` stay refused there, and the reason
says to write them as a formula of a sum and a count, which are both weighted. With the weighted dimension among the
keys (`by`, `per`), all of these except `sum` and `count` are refused (a weight has no meaning for them). For a weighted
measure, a state, a funnel, a window over dates, a trim or a cap, a nested measure over a formula, another anchor, a
sample, intervals and a second bridge with a weighted one are refused with the reason for now. An answer that read
weights for a sum or count says so in the note `ALLOCATED`.

A request may read a dimension through **another role of its table**: `role__dimension` (MetricFlow's
`entity__dimension`), where `role` is a table of the model whose table (the table it is a role of, or itself) is the
dimension's table, is the dimension's `expr` on the row of `role` that the row reaches (`acq_campaigns__channel`: the
channel, written once on campaigns, of the campaign that brought the customer). Every rule of this file reads it as a
dimension of `role`; a name the model gives a dimension of its own is that dimension, not a path. `role` names the
path: a fact reaches a table in one way only (above).

The **cohort date** of a row depends on the measure that counts it:

- the measure's role is *entity* when its fact has an entity and the measure has `life: true` (the default). Then the
  cohort date is the anchor, but only when the row's date is on or after the anchor; otherwise the row belongs to no cohort
  (in a life window that starts at a day a < 0, a window before the anchor: when its day of life is a or later).
  A window in hours, `life(a, b, hour)`, is read by the `time` alone: a row with a date has the anchor as its
  cohort date there, and belongs to the window when its hour of life is a to b, whatever day its date names. A sale at
  01:30 that the shop books on the day before is in the first hour of a customer who joined at 01:00 (before, this
  paragraph asked a date on or after the anchor of it, against section 3, and such a row was left out);
- otherwise the role is *event*, and the cohort date is the row's own date (ad spend belongs to the day it was spent).

The **anchor fact** is the entity table used as a fact and dated by the anchor column (one row per entity): the size
of a cohort. A fact on the entity table dated by another column is an ordinary fact with an entity; so with another
anchor (section 2) the entity table dated by the default anchor is an ordinary fact, and the one dated by the chosen
anchor, if the model has it, is the anchor fact. One dated by SQL over the anchor (`coalesce(signed_up, imported)`) is an ordinary fact too, in the first
step of life alone: read by steps of life the answer says that it is no size (`NOT_COHORT_SIZE`).

A **first or last value** (`first_plan: {fact: events, expr: level, take: first}`) is a value of the
entity, as a column of the entity table is: every row of every fact with the entity has its entity's value; a fact
without the entity has no link to it (empty, with `NO_LINK`). With a `period` (written and read as a dimension's from a measure, below) only the
entity's rows dated in those days are read, by the same date (`from` of a fact of intervals), and an entity without one there has none. The value is `expr` (on the row of `table` the fact's row
reaches, not through a bridge) on one row of the fact: of the entity's rows dated on or before `as_of` (and on or before
the fact's last day of data, its watermark) whose value is not empty, the earliest by the row's date (a fact of
intervals: its `from`), then its `time` (a row without one before the others of its day, section 1), then the `ties` of the dimension in their order (without them the fact's, above), then the smallest value (DAX's
FIRSTNONBLANKVALUE with MIN); `take: last` the latest, then `ties` as written, then the largest value (a state's rule on
a tie). With `where` only the rows that meet the condition are read: SQL over the fact's columns and `{dimension}`
placeholders of dimensions of tables it joins (and `{as_of}`), checked at load as a measure's `where` is (a dimension of a
table, not through a bridge, not a dimension from a measure, of a state, over dimensions or a first or last value); an
entity with no row that meets it has none (the empty group). Rows without a date or an entity are not read. The
request's `period` (but for a `period` of its own that follows it), `cohort`, filters and anchor do not change it; `as_of` does (a value after it is not known yet). It
differs from a dimension from a measure (a number aggregated over the entity's rows) and from a dimension of a state
(the value in force at each row's own time: one entity, several values over its rows).

A **dimension over dimensions** (`spender: {expr: "CASE WHEN {spent} >= 500 THEN 'big' ELSE 'other' END"}`, no `table`) is its expression over the values the dimensions it reads have on the row: dimensions of tables (through
the fact's joins), dimensions from measures, first or last values, dimensions of facts, other dimensions over
dimensions, and `{as_of}`, the request's as_of on every fact (not a fact's watermark: one entity, one value). A fact
labels its rows with it when it reaches each of those once; one that does not reach one, or reaches one through a
bridge, has no link to it (empty, with `NO_LINK`). An empty value of what it reads is SQL's NULL in its expression
(`CASE WHEN NULL >= 500` is not true): the model says what empty means. It changes with `as_of` when what it reads does.

A **dimension from a measure** (`orders_d7: {measure: orders@D7}`) is on the entity table: a row reaches it as it reaches
the entity table, and a row whose entity that table does not hold has none, whatever the measure counts for that key: a filter on the dimension leaves it out, and the note
`ROWS_WITHOUT_ENTITY` says how many rows of the fact there are (by the data profile, over all its history). Its value for an entity is the base measure, with the reference's filters and life window, over the
rows of that entity dated on or before `as_of` and its rows without a date (section 4 with no `period`, `cohort`,
`filters` or `by`: no date bounds an undated row there, as in an answer without `period`, where it is in the empty
calendar row; a life window needs a day of life, so it counts no undated row); an entity without such rows has the
value of the aggregate over none (section 6: 0 or empty). An entity the measure leaves out has no value (empty, not
0, as DAX's CALCULATE gives BLANK for a row its filters leave out): its anchor is empty or after `as_of` (an entity that
declares no anchor, section 2: never); it has not lived the
life window by `as_of` (anchor + the window's last day of life > `as_of`); or a condition of the measure (a filter of a modifier, a
`where` of the measure or of a modifier) that reads only the entity's own dimensions (of the entity table and the
tables reached through it, not a dimension of a state, nor a column of the fact) does not hold for it (the conditions of
a dimension from a measure read no dimension through a bridge, refused at load, section 8; the entity's rows of section
13 are left out by this rule too, and there a condition through a bridge holds for an entity when it holds for one of
the rows met there, with `every` as section 2 reads it: for each of them). A condition on the rows (the order's status)
leaves rows out, not the entity. The measure may be
of any kind (base, derived, nested) with any modifiers but a window over dates, `total` and `ignore`; every fact it counts
(its ranking measures' too) must have an entity, and it reads no dimension from a measure. In general its value for an
entity is the measure in the row of that entity of an **inner answer** (below) broken down by the entity alone, with no
`period`, `cohort` or `filters`, on the rows dated on or before `as_of` (with a shift, the moved date) and the rows
without a date, with every entity of the entity table as a row: a base measure is empty for an entity it leaves out
(above; a trim ranks every entity together there and leaves out the outliers, a cap nobody, so a whale's
`revenue@no_whales` is empty), else its value in the entity's row, or over no rows (0 or empty, as section 6 says)
when it has none; the formula is computed over those values; "not lived" counts the longest life window of the
reference, inside formulas and nested measures, from each anchor it counts from (the request's, and that of an
`anchor(name)`: an entity whose other anchor is empty or after `as_of` has no value there). When the measure may add
floats (a `sum`, `avg` or `stddev`, a measure with a cap, or a formula or nested measure over one of them), the value is
rounded to 6 decimal places, as a trim's score is (section 6): it is a key, a bin's edge, a condition and a state's
partition, read in several places of the statement, and a database that computes it again at each reading (Trino and
ClickHouse do) adds the floats in another order each time, so the last bit differed between two readings of one
entity and its rows split or went missing. A count, `count_distinct`, `min`, `max`, median or
quantile is exact and is kept as it is (a count stays a whole number); on PostgreSQL, which rounds only its NUMERIC,
a rounded sum of a column of integers is a double. With `bins: [b1, …, bn]` (ascending) the value v becomes the largest
bi ≤ v, and a v below b1 becomes −∞ (the bin below the first edge, which sorts first; the text "-Infinity" in JSON);
an empty v has no bin. A count with b1 ≤ 0 is never below b1 (no −∞, a whole number). A request that reads such a
dimension from an instance without a life window as long or longer (from the same anchor; a life window of the dimension
counted from another anchor always) has a note that the young entities have no value;
one that reads a dimension whose base measures leave entities out (a trim, a condition on the entity's own dimensions)
has a note (`LEFT_OUT`) that names the trim or the condition: those entities are in its empty row.

With `period: request` the rows are those dated in the request's `period` (with a time shift, the moved dates in it)
and on or before `as_of`, instead of every row up to `as_of`; rows without a date count only when the request has no
`period`, as in an answer. The inner answer has that `period`; it still has no `cohort`, `filters` or `by` of the
request. Such a dimension has no life window. Without a `period` in the request it is the dimension of `as_of`.
With `period: [a, b]` the period is a..b (both included) whatever the request's; with `period: {unit: u, from: m,
to: n}` it is, for a request's `period` [p, q], from the first day of the unit u holding p moved m units to the last
day of the unit u holding q moved n units (weeks from Monday; a move as `shift`); without a `period` in the request,
the dimension of `as_of`. Both count as `period: request` does (rows on or before `as_of`, none without a date, no life
window).
With `bins: {width: w}` the value v becomes w·⌊v / w⌋; with `bins: {width: w, from: f}`, f + w·⌊(v − f) / w⌋, and a v
below f becomes −∞; an empty v has no bin. A count binned with a whole w (and f) and no −∞ is a whole number. **A value on an edge is told as decimals are written**, as
whole numbers are in a formula ("Rounded values"): one that lies less than half a millionth below an edge, of bins narrower than 1 less than half a millionth of the
width (of listed edges, of the narrowest bin), is on it. So 0.3 with a width of 0.1 is in the bin of 0.3, though 0.3 / 0.1 is 2.9999999999999996 in doubles, and 0.1 added ten
times (0.9999999999999999) in the bin of 1; 99,999.99 stays below 100,000. An edge f + k·w is the double nearest to that decimal, so a filter by 0.3 meets it.

With `bins: {quantiles: g}` (a dimension from a measure only) the value is the number of a group, 1 the lowest, a whole number. The entities ranked are
those with a row of the measure in the days it counts (a row in the inner answer above) and a value: one without rows has no group, though its value without `bins` is 0 (as
section 6 scores no entity without rows). With n of them, v is above the q-quantile when more than q·(n−1) of their values are smaller than v (it is above the
interpolated quantile of section 6), and its group is 1 plus the number of the quantiles 1/g, 2/g, …, (g−1)/g it is above; with `{quantiles: [q1, …, qm]}`, of
q1 … qm. So equal values are in one group, and a group may have nobody. The request's filters, `cohort` and `by` do not change who is ranked. `among: {D: condition, …}`
ranks only the entities whose value of every D passes its condition (as a filter's; D a dimension of the entity table or of one joined from it, not through a bridge, a
dimension from a measure per entity or a first or last value; refused with `among` in D's own bins and with `per`); the others have no group. With `per: D` the values
of D with rows are ranked, all of them. The answer says who is ranked (`QUANTILE_GROUPS`).

With `peers: {alike_in: X, nearest: N, within: w, same: [S, …], among: {D: condition, …}}` and `agg: A` (per entity only, without `bins`) the value of an entity e is
the aggregate A of the measure's values of e's **peers**, not its own. X, every S and every D are values of an entity (as in `among` above, one over such dimensions too); X is a number, rounded to
6 decimal places. The candidates are the entities other than e with a value of X and of every S, whose S are e's and that pass `among`; e itself need not pass it. The
distance is |X(e) − X(o)|, rounded to 6 places. With `within` those farther than w are none. With `nearest` a candidate is a peer when fewer than N candidates are nearer to e than it: all
those as near as the N-th are in. The choice reads no value of the measure: a peer with no row of it in the days it counts (as above), or whose value is empty, adds nothing. A skips empty
values, as SQL's aggregates do (`sum` of none empty, `count` 0). An e without X or an S, or without a peer, has no value. The request's filters, `cohort` and `by` do not change the
peers. A value that may come from adding floats is rounded to 6 places (any A but `count`, `min`, `max`). A dimension with `peers` tells no other's peers or groups. The answer says who they are (`PEERS`).

A dimension of a table takes `bins` too: the same rule over the column's value v on the row of its table (v is not rounded, only read against the edges as above; no
inner answer; listed edges always have the bin −∞ below them). The bins' lower edges are the dimension's values
everywhere (rows, filters, `by`, a role's path), so they sort by the edge. `labels` name how each value
reads (a text per edge; `integer`: a-(b−1), b+; `interval`: [a, b), >=b; the bin −∞ is <a); of bins of one width w, a and w whole for
`integer`, a-(a+w−1) or [a, a+w), and no last open bin: an answer carries them beside the values, which they do not change.

With `per: D` (a dimension of a table, a session) the dimension is on D's table instead: a row reaches it as it reaches D.
Its value for a row is the base measure, with the reference's filters, over the rows up to `as_of` (and those without
a date) whose value of D is the row's (section 4 with no `period`, `cohort`, `filters` or `by`; rows without a value of D are not counted); a row
whose value of D has no such rows has the aggregate over none (0 or empty), a row without a value of D has none. The
measure's facts must reach D; no life window nor `anchor(name)` (a value of D has no anchor). A measure other than a base one with
filters is the value in an inner answer broken down by D alone, as above, but a value of D is not an entity: a trim
or a condition on the entity's dimensions leaves rows out of it, as a condition on the rows does (0 without rows).
When D says how long a value lasts (`longest: L`, the longest time from a value's first row to its last), the value of a
base measure with filters for a value met in the rows of a fact on D's table dated by the same column, from F to T
(the dates the request reads that fact on, its `period`), counts only its rows dated from F − ⌈L⌉ days to T + ⌈L⌉ days
(and up to `as_of`, and those without a date): the same answer while the data keeps the promise; a row of the value
farther away is not counted. Nothing in the data promises that a session ends: the model says it, as the analytics
tools that close a session after a time do. A request whose rows of that fact include rows without a date reads every
row up to `as_of`.

An **inner answer** is computed as section 5 says, with these differences: its rows are only those some instance has
rows for (no filling), it has no `sort`, `limit`, totals, `having` or merging of small groups, and a key added for a
nested measure or a dimension from a measure (the entity, D, a calendar grain) is not a key a trim ranks within
(section 6: the ranking instance is not broken down by it, as by a step of life).

A note says what a nested measure's groups leave out. `PER_EMPTY_LEFT_OUT`: a nested measure per a dimension D (`weakest_country`)
takes the groups that have a value of D, so the rows without one are in no group (decided, recorded in `test_engine.py`); a breakdown by D shows
them as a row of their own, so the two readings differ. The statement `run` sends counts them (the rows of the fact the part reads, in the period
and under the measure's conditions, whose D is empty: one more count over the fact's CTE, as `ORPHAN_ROWS`) and the note gives the count, only when
it is more than 0. Total rows beside the breakdown change nothing of it, as of `DISTINCT_SUMMED`,
`TIED_AT_CUT` and the others counted so: the breakdown is counted. Not counted, so no note: a request with a trim, a funnel, a merge of small groups, a nested measure over a formula
(an inner statement), ClickHouse, Trino and SQL Server (a CTE read again is planned again).
`NO_ROWS_NO_GROUP`: a nested measure over a formula that tests a measure (`=`, `<`, `IS NULL`, ...) and that, over no rows
at all (a count and a sum 0, the other aggregates empty, a measure that makes no groups there either nothing or a lot), is neither 0 nor
empty: the values of `per` without rows are no groups (section 5), so the ones such a formula asks for are not counted (`CASE WHEN
members = 0 THEN 1 ELSE 0 END` per entity counts no organisation that never had a member). No note when a measure of the
table with a row for every value of `per` (the entity's, the dimension's) makes groups in the formula (as one that lifts `period` does where all of them do), nor for a formula with a
function whose value over no rows is not worked out. Under a `period` and without a window over dates the groups stay those of the
period (section 5): `CASE WHEN orgs@ignore(period) > 0 AND members = 0 THEN 1 ELSE 0 END` is 0 over the organisations without a member in
the period, with this note, which names the window that makes them groups; `orgs > 0 AND members = 0` counts those of the period's own
rows of `orgs` (the ones that joined in it).

**An author's caveat.** A measure, a fact or a dimension with `caveat` has it said on every answer that reads it, as the note
`CAVEAT`, one for each text (docs/design/caveats.md): through formulas, nested measures, guards, the measures trims rank by
and dimensions made of measures; a fact also through the facts whose rows are made of its own. No number changes.

## 2. A request

`measures` (references, below), `by` (dimensions), `anchor` (below), `period` and `cohort` (closed date ranges; or `last n U`: the n days
up to `as_of` for U = day, else the n latest calendar periods U whose last day is on or before `as_of`; `this U`: the
days of the period U of `as_of` up to `as_of`; U is any calendar period of the model, below; weeks start on the
calendar's first day, Monday unless the model says otherwise), `filters` (dimension ->
allowed values, and `or` and `and`, conditions over several dimensions, below), `guards` (false turns the model's guards off, with a note), `min_group` (false: no merging, section 5), `others` (true: a row over everything `limit` leaves out, section 5), `as_of` (the last complete day; when absent, today minus the model's `as_of_lag`, 1 day unless the model says otherwise; or `data`, the last complete day of the data, below), `sort`, `limit`, `totals` (true, false or `shown`, section 5), `subtotals` (dimensions of `by`, true or false, "cube" or a list of subsets of `by`, section 5), `sort_groups` (true or false, section 5), `having` (a measure, requested or not, -> allowed values, section 5), `formulas` (name ->
a formula: a derived measure of this request only, resolved as one of the model's, section 3; only arithmetic,
comparisons, `BETWEEN`, numbers, `nullif`, `coalesce`, `greatest`, `least`, `abs`, `round`, `power`, `sqrt`, `ln`, `exp`, `CASE`
(text only as its branches, section 3; at most 4 of the four functions inside each other), `running`, `first`, `previous`,
`next`, `rank`, `payback`, `average` and `complete` around the references), `define` (name -> a definition: a measure
of this request only, built from the model's parts as an entry of the model's `measures:`, below), `snapshot` (a whole number: every table is read as it was at that snapshot of the
data, a DuckLake catalog's time travel; the answer is then the one this text gives for the tables at that snapshot, and
carries the number; refused on a database without time travel), `known_as_of` (a moment: each fact's rows loaded by
then, below).

**Units.** A formula (of a request or of the model, a guard too) adds, subtracts and compares only equal units (Lenz
and Shoshani 1997, section 3.2: the unit of a summary attribute). The units of a reference: `@share` and `@relative_change` give a
pure number; a base measure its `unit` when the model declares one, else "a count" (`count`, `count_distinct`, a count
read on days, a funnel's step) or "a value" (any other aggregate); a funnel's time its unit (`hours`); a nested measure
the units of its values (its `count`: a count). In a formula a number fits any unit; `+`, `-`, the comparisons
(`=`, `<>`, `<`, `<=`, `>`, `>=`, `BETWEEN`), `coalesce`, `greatest`, `least` and the branches of a `CASE` take equal
units and keep them; `*` multiplies them and `/` divides them (EUR / items, and a ratio of like units is a pure
number); a sign, parentheses, `abs`, `round`, `nullif` (its first part) and `running`, `first`, `previous`, `next`,
`average`, `forecast`, `expected`, `projected` keep them; any other function's value is not known and not checked. Two
parts whose units are both declared (made only of measures with a `unit`, and numbers) are compared by the declared
names: different ones are refused (a model error; a request's formula: `BAD_FORMULA`). Where a part has a measure
without a unit, only the kinds are compared, a count against a value or a pure number against either: answered, with the note `UNITS_MIXED` naming the
parts (refusing would reject a sum of a column of ones beside a count, which the engine cannot tell from a count).

`by` takes model dimensions (and `role__dimension`, section 1) and calendar dimensions: `day`, `week`, `month`, `quarter`, `year`, the
periods of the model's calendar (below), and the same with the `cohort_` prefix. A calendar dimension is a date
truncated to the start of its period. The model's **calendar** (`calendar:`) decides them: weeks start on `week_start`
(Monday when absent); with `fiscal_year_start` (a month F), `fiscal_year` starts on the first day of F and
`fiscal_quarter` on the first day of F, F + 3, F + 6, F + 9; with `retail`, a retail year is the 52 or 53 whole weeks
(from the retail `week_start`, Sunday when absent) after the end of the one before, ending with the week that ends
nearest the last day of the month `year_end` (`year_ends: nearest`; within three days of it) or the last week that ends on or
before it (`year_ends: last`); `retail_week` is its week, `retail_quarter` its weeks 13q … 13q + 12 (q = 0 … 3; the fourth also
holds a 53rd week), `retail_month` the weeks of its quarter from 0, a and a + b (`weeks: a-b-c`, 4-5-4 when absent).
A calendar unit of a fiscal year or retail calendar the model has not is refused (section 8). An answer carries the **label** of
each fiscal or retail period beside its first day, which it does not change; a filter on the key takes either. With Y the calendar year the
year ends in (`year_named: end`, a fiscal year's when absent) or starts in (`start`, a retail year's when absent; the year of the month it starts or ends
near, not of the day): FY`Y`, FY`Y`-Q`q`; `Y`, `Y` Q`q`, `Y` P`m` (m the month of the retail year, 01 … 12), `Y` P`m` W`w` (w the week of that month, from 1). A model
with an entity also has the **steps of life** `life_day`, `life_week`, `life_month`, `life_quarter`: a whole number from 0,
the step of 1, 7, 30 or 90 days of life a row falls in (section 5), the **steps of life by the calendar**
`life_calendar_month`, `life_calendar_quarter`, `life_calendar_year` (0: the calendar's month of the anchor, 1: the next
one), and the entity's own steps (`entity.steps`): steps of n days (`life_fortnight: 14`), or brackets of days of life (`life_bracket: [0, 1-6, 7-29, 30+]`), whose value is
the first day of the bracket a row falls in (shown to people as the bracket is written, `1-6`, `30+`: the label
of the value, not the value); the **stages** `stage_day` … `stage_year`: `new` or `returning`; and the
**lifecycles** `lifecycle_day` … `lifecycle_year`: `new`, `returning` or `resurrecting` (section 5). No model dimension may take one of these names.

`filters` keep, in every fact, the rows whose dimension values pass. A filter is a list of values (a single value is a
list of one) or a mapping of these parts, each of which must hold:

| part | a row passes when its value | a row without a value |
|---|---|---|
| a plain list, `in: [...]` | is one of them | fails |
| `not: [...]` | is none of them | passes |
| `between: [lo, hi]` | is ≥ lo and ≤ hi; a side given as null is open | fails |
| `gt: v` / `lt: v` | is > v / is < v | fails |
| `gte: v` / `lte: v` | is ≥ v / is ≤ v: one end of `between`, or both | fails |
| `starts_with: p`, `ends_with: p`, `contains: p`, or `[p, ...]` | is a text that begins with p, ends with p, has p anywhere (one of them), case as written; `%` and `_` in p are letters | fails |
| `case_sensitive: false` (next to a part that names texts) | the same with the value and the texts of `in`, `not`, `starts_with`, `ends_with` and `contains` in small letters, letter by letter; other parts as without it | as its part |
| `empty: true` / `false` | is missing / is present | passes / fails |
| `every: true` (next to another part) | (see below) | (see below) |

A row whose key finds no row in the dimension's table has no value of it. A row with several values of a dimension
(through a bridge, section 1) passes when one of them passes, and is kept once; with `every: true`, when each of them
passes (Mixpanel's "all in list"; one of them is its "any"): `{not: [vip], every: true}` keeps the customers none of
whose segments is vip, those in no segment too (their one empty value passes `not`), while `{not: [vip]}` also keeps a
customer in vip and in the newsletter. On a dimension with one value per row `every` changes nothing. The filters and conditions of an
instance on dimensions behind the same bridge are read on the same row of it, and a breakdown by such a dimension takes
only the values of the rows that pass (carts filtered to gifts by department: the department of gifts, not of the
product's other categories). `filters` take model dimensions (and `role__dimension`, section 1), and the model's parameters;
dates are cut by `period` and `cohort`. A parameter (`parameters:` in the model) keeps no rows: `filters: {P: v}` (one
value) chooses its value for the whole request, the model's `default` when absent; it is read only by a dimension of a
state per it (section 10), the same in every fact, life window and inner answer of the request (a dimension from a
measure too: a parameter is not a filter of the request, which those do not read). A value of another type than the dimension's is not refused by the request
check; the database reports it.

A parameter with `values` may be a key of `by`: the answer then has, for each of its values v (all, or those of `filters:
{P: [v1, v2]}`), the rows of the request with `filters: {P: v}` and without P in `by`, with v in the column P. So the filled
periods, small groups, ranks, shares and windows of a value are of its own rows. `having` cuts each value's rows; `sort` and
`limit` are of the rows of all of them together, P ordered as any key of `by`. Several parameters give the rows of every
combination. No row adds the values up, for each counts the same rows of the data (`totals`, `subtotals`: refused, section
8), and the note `PER_VALUE` says so. What `run` counts of the rows (section 9: empty values, ties, distinct counts added up) it
counts for each value on DuckDB, and says once where every value's says the same. Where a measure's life window is the value, each row counts the cohorts that have
lived its own window (section 4), and the note `LIFE_MIXED` names the `cohort` that keeps the same ones in every row.

On a dimension of `type: date` a text value is a date: written YYYY-MM-DD, it is
compared as a DATE literal on every database (a filter, a cell of `rows`); any other text is refused.

A filter value is compared as written: `country: "de"` keeps no row where the data writes `DE`, and a sum is 0 there.
Three things say so (after a review found a misspelt value answered 0 with no note):

- a dimension with `values` (every value it may have, a closed list) refuses another value of `in` or `not`, in
  `filters`, and names the listed value that differs from it only by case or spaces (Looker's
  `allowed_value` of a parameter, for a dimension);
- a text value that is not one of the dimension's `examples` but differs from one only by case or spaces (runs of
  spaces as one, at the ends cut) has the note `FILTER_VALUE_NEAR`, naming the example;
- each text value of a filter (of `filters`, under `or` and `and` too; of `in` and of `not`)
  that is in no row of the data has the note `FILTER_MATCHED_NOTHING`, in any answer (`{country: ["DE", "de"]}`
  answers DE and names 'de'), one note per filter, with a spelling the data has the same case and spaces at the ends
  aside. Where it is looked for: a dimension of a table with a key (the entity's, a dimension table, a role of one),
  every row of that table; a dimension of a fact's table (an order's status) or of facts (`facts:`), that fact's rows
  of the request's `period` (up to as_of without one; every row of a fact without a date), so a value the data had
  before the period and not in it has the note, which says "the data of the period". A state, a first and a last value are
  looked for in the rows they are taken from, up to as_of whatever the period. A column of a table of groups or of a fact of changes is looked for in
  the rows it is made of, up to as_of, where it holds a value of one of them (`first`, `last`, `min`, `max`, the key): a value in none of those rows
  is in no group, and one that some row has and no group is a true 0 without a note. Not looked for: a dimension
  from a measure, over dimensions, behind a bridge (its table is the bridge), of a column of groups that counts or adds up or of several of its
  columns, of dates, with `values`, and the calendar keys; at most 50 values a request, of whole
  filters in its order (a chain of thousands of OR is not looked for). A value of `in` in a filter every row
  must meet, none of whose values is in the data: "every measure it cuts is 0 or empty"; of `not`: "it leaves out no
  row"; those conclusions are left out when the probe looked only at the rows of the period and a measure of the
  request reads rows outside it (a shift, a window over dates, `@ignore(period)`, a life window, a state, a funnel's
  later step, or a fact of another date). The probe is in the one statement `run` sends (`Compiled.probe`: the answer's statement, `Compiled.sql`,
  numbered in its order and joined to one row: per value, whether it is among the distinct values of the rows looked
  in, and a spelling near it; an answer without rows is that one row, which is no row of the answer); `Compiled.sql`
  stays the answer's rows alone, the statement to materialize, compare or hand to dbt.

A value in the data but in no row of a fact the request reads (a country without orders) is a true 0. Cube, MetricFlow
and LookML compare as written and say nothing either.

**`or` and `and` in `filters`.** `filters` keeps, in every fact, the rows for which every one of its entries is true. An entry
`or: [c1, c2, ...]` is true when one of the conditions is, `and: [c1, c2, ...]` when all are. A condition is a mapping as `filters`
is, true when every entry is: a model dimension (or `role__dimension`) with a filter as above, `or`, `and`, at any depth; a
parameter, a part of a date, a calendar, axis or lifecycle key stands in `filters` itself only. A row with
several values of a dimension (a bridge) passes when the condition is true on one of the rows met through it, all of
its parts read on that row. A part with `every: true` on such a dimension is not read on one row met: it is true or false
for the row as a whole, true when each of the values the row reaches passes the part (a row without a value by its one
empty value), whatever the parts joined to it by `and` or `or` keep; so an `and` of one such part keeps the rows the
same filter beside it keeps. For an instance with dimensions in its `ignore`, every part of the condition on one of them
(a dimension's filter in a mapping) is true for every row: the rest of an `and` still holds, an `or` with such a part
is true. So `{"or": [{"country": "DE", "status": "refunded"}, {"country": "FR", "channel": "paid"}]}` reads, for
`@ignore(country)`, as refunded or paid; as DAX's REMOVEFILTERS of one column of a filter over several columns keeps
the filter on the others.

**`as_of` is the last complete day: nothing after it is known**. The rule has one exception,
a fact whose rows are known before their day (`ahead: true`, below):

- a row of a fact dated after `as_of` (its `date`, or `from`, as a day) is no row of the fact. Every rule of this text
  reads the fact without those rows, as the table stood on the evening of `as_of`: the measures, and whatever looks
  at other rows of the table: the row before and the row after (`previous`, `next`), the end that the next row
  gives (`until_next: K`, section 10), who was active the period before (a lifecycle, section 5), a first or last value and
  a dimension from a measure (section 1), the steps of a funnel (section 4);
- an instance counts a row only on a day up to `as_of`: the condition "date ≤ `as_of`" of section 4 reads the day the
  instance counts the row on. So a measure that follows another date of its rows (`date: refunded`) counts no refund
  dated after `as_of`, a measure read `ended` (section 10) no end after it, and a shifted instance no row moved past it;
- a row without a date is after no day: `as_of` does not cut it, and it counts where nothing needs a date (no `period`,
  no `cohort`: sections 1 and 4).

So a request as of a past day is the same request asked of the tables without their rows dated after that day
(`tests/test_point_in_time.py` holds every request of the differential test to it), and the two columns of a
comparison count the same days: `m@delta(-1, U)` is `m − m@shift(-1, U)` in every row. Rill reads a metrics view "as of" its watermark for
the same reason (only complete data); SQLBI's time intelligence stops at the last date with data; Feast reads a
feature row at or before the entity row's timestamp. Not cut, because no date says when they were written: a column a
row is given after its date (an order's status, an end date read in an expression) and the tables without a date (a
customer's country), read as they are now; `snapshot` reads every table as it was. A fact whose own `date` is SQL over such a column is dated by it as it is now too:
with `date: coalesce(refunded_on, order_date)` an order of February refunded in March is a row of March, and as of February it is no row at all.

**Known as of a moment** (bitemporal answers; Kulkarni and Michels 2012, SQL:2011's system time). `as_of` is valid
time: it cuts the rows by the days they are about. `known_as_of` T is system time: it cuts them by when they came into
the data, a fact's `loaded_at` (UTC without a zone, dbt's convention, or an instant of `zoned`). A row of a fact with
`loaded_at` is read when its `loaded_at` <= T, or is empty (a row without a load time came before any: the contracts
read it so, not late); SQL:2011's `FOR SYSTEM_TIME AS OF T` reads the rows whose system-time period starts at or
before T, so a row loaded at T itself is read. The cut is made where the fact's table is read: every part of the
statement (a watermark, an inner statement, a dimension from a measure, the rows behind a cell) reads the same rows,
a role of the table and a fact of changes derived from it too, and no rollup is read (one built after T holds later
rows). A moment without an offset is a wall-clock time in the request's zone (`timezone`, else the model's, else UTC);
a date alone is the end of that day there, as a feature's DuckLake snapshot of a date is. Without `as_of`, the request
is as of T's day less `as_of_lag`, the day it was asked as of at T, so a relative `period` means what it meant then:
the answer of a request with `known_as_of` the moment a report was sent is that report's numbers. A fact without
`loaded_at` is read whole, with the note `KNOWN_AS_OF` naming it, not refused: SQL:2011 writes `AS OF` on a
system-versioned table and reads a table without system time as it is, and a request that mixes such facts (revenue
over ad spend) still has an answer. What `loaded_at` cannot tell is not reconstructed: a row changed or deleted in
place since T and a dimension's value rewritten (a customer's country) are read as they are now; Snowflake's time
travel and a DuckLake `snapshot` read such changes too, from the database's own versions, so where the tables are a
lake's, `snapshot` is the exact reading and `known_as_of` the reading by load time (the two are refused together). Two
facts of one table that read its load time two ways are refused (give them one `loaded_at`); a feature table refuses
`known_as_of` (each date would need its own moment).

Where nothing can be known a value is **empty, not 0**: an instance is empty in an answer row one of whose calendar
or cohort keys (those it is broken down by; the period two of them tell together, as `year` and `month_of_year` the month, section 5, is one) starts after `as_of`, and in every row when `period` (unless in its
`ignore`), `cohort` or its own cut (`after(d)`, section 3; a window's and a nested measure's too) starts after `as_of`; 0 would say that nothing happened (DAX gives BLANK for a sum of no rows and
SQLBI hides such future dates; a MetricFlow metric has no value without rows unless it says `fill_nulls_with: 0`).
An instance shifted forward (`shift(n, U)`, n > 0, counted on its rows' days) shows rows dated later than the row's
days: it is empty where the first of the days those rows are dated on (the key's first day, or the start of `period`,
moved n units; the start of its unit for `parallel`) is after `as_of`. A `cohort_` key and `cohort` are not moved: they
read the rows' own cohorts (section 4), so a month ahead as of 20 March, February by cohort month holds in the March
cohort's row its orders of 1-20 March. No instance has a row after `as_of`, so an
answer has a row there only when `fill` adds it (`period` or `cohort` reaching past `as_of`, section 5) or a fact dated
ahead has rows there (below): the row stays, empty in every other measure, with the note `AFTER_AS_OF` (a forecast fills
such rows, section 5). An `as_of` later than the data changes nothing but the rows `fill` adds.

A fact **dated ahead** (`ahead: true` on the fact): a plan, a budget, bookings for later days, whose rows
are known before their day. `as_of` does not cut its rows, and its measures are not empty after `as_of` (0, not empty,
in a row `fill` adds there without its rows); `period`, `@before` and `@after`, the calendar keys, the filters and the
other modifiers cut them as any fact's, a window over dates ends at the end of `period` (and needs one), and a shift
reads the moved rows whatever their day. No `as_of` ends what is known of it: its last day counted (section 5, whole) is the end of `period`, none without one, so a forecast of a plan starts after
`period`, not after `as_of`, and a score or a run goes to its end; a measure that reads a fact known up to `as_of` as well is whole up to that day. In the rows a forecast adds past `period` it is
empty as every measure is (section 5). Every other measure of the request still reads up to `as_of`, so a request as
of 15 March shows each month's plan next to the revenue of 1-15 March, and April's plan next to an empty revenue. DAX
has no `as_of` and shows a budget's future months; Cube and MetricFlow read every row. Refused
on it, at load: `from` (intervals), `dates`, `watermark` (the model's `watermark: true` leaves it out), `previous`,
`next`, `loaded_at`, `freshness`, a fact of changes, a rollup; in a request: a life window, a cohort or a step of
life, `cohort`, a stage or an axis key, a funnel, a window over dates without `period`. A **nested measure** over it
goes over the groups its rows make, after `as_of` too, and a group's value is, as everywhere, the formula over the base measures as they are there: the average miss per account,
`abs(plan - paid)`, is empty in April as of 15 March, where nothing is known of what was paid, and the average plan is April's. Where every fact under it is dated
ahead, its `sum` and `count` without groups are 0 after `as_of`, as the plan's are. Where a fact known up to `as_of` is read too, a `sum` or a `count` is refused unless `period`
ends by `as_of`: with a value in no group it would say 0, that nothing was missed; `avg`, `min`, `max`, `median` and the others are empty there. Refused as well: one
from another anchor or in windows over dates. A
plan dated on the first day of its month is read as dated: by month (or a longer period) it is the month's plan, by day it stands on the 1st, unless
the fact says `grain: month` (section 1); to read a part of a month, spread it with `elapsed(...)` (section 5).

A fact with a **watermark** (`watermark:` on the fact, or `watermark: true` of the model for every fact without its
own) has a last day of data W, read from its table in the statement: the day of its latest row (`true`: the largest
`date`, or `from`), or the value of its SQL, one for the whole table: an aggregate over it (`max(loaded_at) - INTERVAL 1 DAY`) or
a constant (`DATE '2026-02-10'`, `current_date - 1`); SQL with a value for each row, a column outside an aggregate, is refused when
the model is loaded. None where that value is empty: for an aggregate over an empty table, or over a column no row has a value in. W is the fact's own `as_of`, when it comes first: for every instance of the fact each rule of this
text that reads `as_of`, the rule above first, reads the instance's **last day known**, the earlier of `as_of` and W
(for a life window up to day b: of `as_of` − b and W − b): the rows that are read and the rows that are
empty (above), the cohorts old enough for a life window, the cells lived through and `complete` (section 4), the last
day a window, a state, a shift, an open bracket and a funnel read, `{as_of}` in a condition (section 4), the entities
old enough for a dimension from a measure (section 1), the rows that are whole for a forecast, a score and a series
(sections 5 and 13). A measure counted by an inner answer (a nested measure over a formula, one of another anchor) and
a dimension from a measure read the earliest W of the facts under them: such a value is known only where all of them
are. Three things still count from `as_of`: the relative periods of `period` and `cohort` (from the data's end with `as_of: data`, below), those of `before` and `after` (section 3), and the rows `fill` adds. In
an answer row after W the measures of the fact are empty and the rows of other facts there keep their values; the
note `WATERMARK` says so.

**As of the end of the data** (`as_of: data`, docs/design/as-of-data.md). The request is as of the last complete day D of the data it reads, and is the
request with D written in it: `period: last 7 days` is D − 6 .. D, not the seven days before today. D is the earliest W (above) of the facts the request reads that
have a watermark. A fact without one says nothing of where its data ends (its last row may be of a quiet week), so it does not decide next to facts that have one; when none
of them has one, D is the earliest of the days of their latest rows. D is never after the day the request is as of without `as_of` (a row dated 2099, today's part of a day).
The facts read are those the request's measures count (through formulas, guards, `having`, nested measures, the rankings of trims, the events of `each`, the model's `min_group` where it merges the groups) and those the dimensions
it reads are made of (a dimension from a measure, a first or last value, a state, a column of a table of groups), wherever it reads them: in the breakdown, in a filter or a condition,
and in the value a measure adds up (`amount * {usd_rate}`: after the last day of the rates the value is not known). A filter that every measure ignores is not read. A fact made of another's rows (its changes, its groups) and without a
watermark of its own ends where that fact does. A fact dated ahead, one without a date and one without a dated row have no such day, and a request that reads none with one is
as of the day it is without `as_of`. For a fact with a `grain`, W is the end of its last whole period, its latest row's day the end of that
row's period. With `known_as_of` the rows loaded by then are read. D is read by one statement before the request's own; the note `AS_OF_DATA` names D and the facts that
decided it. Two requests compared (a difference) each read their own D. Refused where nothing can be read (no connection) and for the checks generated from a model, whose
requests read different facts and would each have a day of its own.

**No data is not zero** (docs/design/no-data.md). A sum or a count over no rows is 0, also in a period in which its fact has no row for anybody, where
nothing may have been loaded: the note `DATA_GAP` names those periods, and those a shift, a window over dates or a life window reads outside `period` (April's growth over a March
nobody loaded is all of April). A fact with `gaps: empty` says that such a period was not loaded, and its measures are **empty, not
0**, there: an instance is empty in an answer row when its fact has no row on any day the row reads. A period, a window or a life window with rows on some of its days has the
value those rows give, as a quarter without its February. The days a row reads:

- of an instance counted on the days of its rows, those of the periods of the calendar and clock keys the instance is broken down by (of an hour, its day), within `period`
  (unless in its `ignore`) and its own cut, up to its last day known; without such a key, all the days of `period`;
- of a window over dates (section 3), the days of the row's window, those before `period` too: `orders@last(1, month)` is empty in a month without a row, and `orders@last(3, month)` has
  a value two months after the last one with rows;
- over a life window or a step of life, from the first day to the last that the row's cohort days have in the window and the step: the cohort days its keys, `period` and `cohort` name, whether or not
  an entity's life starts on them, those old enough (section 4), up to the last day known. The February cohort's D7 reads 1 February to 6 March. With a window over dates beside it, the cohort days
  are those of the row's window. A row that reads no day so (a step no day of the window is in) keeps its value.

The fact's rows are looked for in its whole table, whatever the filters,
the conditions, the parts of a date and the other keys: a country without orders in a month that has orders of another is 0. A shift moves the fact's rows as it moves the
instance's (`parallel`: by its whole units). A nested measure and one of another anchor are empty when none of the facts under them has such a row, all of them with
`gaps: empty`. With a life window, a step of life or a window over dates, one of another anchor is judged by the days it reads, as above, with the cohort days of its own anchor; a nested measure, with
one of them by itself or in its formula, has the value its groups give, and they are judged by these rules. The row of an empty calendar key (rows without a date) is no gap.

`anchor` names one of the entity's `anchors` (a column of the entity table each); without it the entity's `anchor` is
used. It holds for the whole request, the totals row and every dimension from a measure in it: every rule of this file
that reads "the anchor" reads that column, so cohort dates, `cohort`, life windows, steps of life, stages and the
ranking of a trim all count from it. A name that is not one of `anchors` is refused. A reference with `anchor(name)`
(section 3) counts from another anchor: its instance is its measure in the row of an inner answer (section 5, below)
of the request's kept keys with the request's `period`, `cohort`, `as_of` and filters, under `anchor: name`; so a
cohort key of `by` is, for that instance, the cohort of its own anchor. Each answer row reads the instance's value at
its own keys, wherever it has one (under `@ignore(period)` the rows of the inner answer are those without `period`,
section 5). An answer row whose keys the inner answer has no value for reads the instance as over no rows: 0 for a count or a sum, but empty where this file makes a value empty
whatever its rows (a state whose day read is before the data start, section 10, as a state shifted before the first
row of its fact; a row after `as_of`). Such an instance makes rows as any instance does (section 5): the keys its inner
answer has a value for. A life window, a cohort or a step of life from another anchor counts only the entities that have
that anchor, so the keys of the others are no rows of it: a music service's songs in the weeks before a cancellation, by
`churned`, is one row, `churned` (the users who stayed have no cancellation); a measure next to it that counts every
user adds the row `stayed`, where the instance is 0.

**Several entities** (docs/design/entities.md). Beside `entity` a model may declare others in `entities` (organisations and their
users), each with a table, a key, and its own anchor, anchors, steps, axes and joins; a fact names the column that holds each one's key: `entity` for the
model's own, `entities: {users: user_id}` for the others. A request picks one by `entity` (the model's own when absent; its name is its table's), and
the answer is the one this file gives for the model whose `entity` is the picked one and whose facts' `entity` is the column they name for it: "the entity"
of every rule is then that one, in the whole request, the total rows, the inner answers, trims, nested measures `per: entity`, intervals, samples and dimensions
from measures, of a state and first or last values. So a name of the model whose value is one per entity has another value under another entity: the note
`OTHER_ENTITY` names those the answer reads. What does not depend on the entity is the same whichever is picked: a sum by month, `previous`, `next`
and `sessions` (they go along the column of the model's `entity`, or the one they name).
A fact that names no column for the picked entity is a fact without an entity (section 4): its cohort date is its own date; the note names it when the
answer counts it by lives. What the model cannot be loaded with for an entity (a trim by a measure of a fact that names none of them, `per: entity` of
one, and what reads it) is not in the model of a request that picks it: the request is refused with the reason. Rows with an empty key, or a key the entity's
table does not hold, belong to no cohort and no life (`ROWS_WITHOUT_ENTITY`). A fact that names several entities is joined to the table of each by the column it
names, and to an entity's table by that column only: the organisation of an event is the event's, not that of its user. Experiments, rollups and stored
samples are of the model's own `entity`: an experiment's request that picks one is refused, and another entity's request is read from the rows.

**An entity without `anchor`** (docs/design/no-anchor.md) has no life: a survey's respondents. Its rows are
counted, grouped, trimmed, sampled and nested over, and have intervals, as any entity's; a dimension from a measure
(section 1) and a feature table (section 13) have a value for every entity its table holds, on any day. What reads the
day a life starts is refused, never empty or 0. For a measure in the role *entity* (section 1): a life window, `cohort`,
a `cohort_` key, a step of life, a stage. For any measure of a fact with the entity: a lifecycle key or a filter on one. A measure is
refused also when the ranking measure of its trim is, or when it would be empty for another reason. The model is refused
when it is loaded for a measure or a dimension from a measure with such a window, a nested measure `per` such a key,
`entity.steps`, `entity.anchors`, and a rollup with `cohort`. Not refused: lives that start on events (`@each(M)`,
section 3) or on an exposure (`experiment`, section 16), which name their own start (CUPED then has no covariate "was
there before", nobody says since when); a key of an axis, which counts from its own `since`; a
measure in the role *event*, whose cohort date is its row's own.

**`every(c)` in a model's condition** (the `where` of a measure or of a filter modifier; SQL's aggregate `EVERY`) reads
`c` as a part of the request's `filters` with `every: true`: where `c` reads a dimension with several values per row, it is
true for the row when `c` is true with each of the values the row reaches (a row without a value: with its one empty
value), whatever the other parts of the condition keep (the values of dimensions behind one bridge are those of one row
of it together; behind two bridges, `c` is true with every combination of a row of one and a row of the other); where it
reads none, it is `c` itself, false when `c` is not
true. `every` inside `every`, and in a funnel's conditions, is refused at load.

**Defined measures.** A request's `define` adds measures (and dimensions, below) to the model it is answered by; the answer is the one this
text gives for the model with these entries in `measures:`, and its notes say so (`DEFINED`):

- `{of: M, filters: W, agg: A}`, M a base measure: M's entry with its condition `(M's where) AND (W)` and its aggregation A
  when given; every other key of M (fact, date, expr, read, window, at) as M has it; M's guard with M read as the
  defined measure. A must have values to aggregate: refused on a measure that counts rows.
- `{of: D, fact: F, agg: A, filters: W}`, D a dimension: `{fact: F, agg: A, expr: "{D}", where: W}`, the value of D on
  each row of F (section 1); refused when F does not reach D, and when it reaches several rows of it (a bridge) unless
  A is `count_distinct` (section 1).
- `{fact: F, filters: W}`: `{fact: F, agg: count, where: W}`.
- `{of: R, agg: A, per: P}`: the nested measure `{agg: A, of: R, per: P}`.

or dimensions, with these entries in `dimensions:` (a **group in a window**):

- `{measure: R, period: P, bins: B}`: the dimension from a measure `{measure: R, period: P, bins: B}` per entity (section 1): R is a measure of the
  model or another definition, with its modifiers. An entity with no row in P has R over no rows (0 for a count or a sum, empty for an average, a
  minimum, a formula that divides by 0), so `0` keeps those who did nothing in P and `{empty: true}` those R gives no value; one whose anchor is empty or after `as_of`, or whom a
  condition of R on its own dimensions leaves out, has none, and neither `0` nor `{gt: 0}` keeps it.
- `{of: D, period: P}`, D a dimension of the model from a measure or a first or last value: D's entry with this `period`.

P is a `period` as section 1 gives one (`as_of` when absent), or a period in words counted back from the request's `as_of` as the request's own is
(`last 3 months`: the two dates it stands for). The request's `period`, filters and breakdown do not change what the entity did in P, unless P is `request`
or around it. As every value of an entity it is read up to `as_of`: a P that ends after `as_of` is counted so far (note `WINDOW_SO_FAR`), one that starts
after it is refused (0 for every entity would say that they did nothing). Such a dimension is read wherever the request reads one: `filters`, `by`,
the `filters`, `of` and `per` of other definitions; its measure reads no other dimension from a measure (section 1).

W is a condition as those of the request's `or` and `and` (above), written as a condition over `{dimension}` placeholders; a part of it
with `every: true` is written `every(part)` (below). `of` may name another definition of the request. A name of the model (measure, dimension, modifier,
parameter, axis), a word of SQL or of the calculations, an answer's column (`is_total` ...), a definition the same as
its `of`, and definitions that name each other in a circle are refused.

## 3. References and context

A reference is a measure name followed by modifiers: `arpu@D7@paid@no_whales`. It is resolved into **instances**: a base
measure in a context. The context has eleven parts, all empty at the start:

- **filters** — a set of filter modifiers;
- **life window** — none, or the first and the last day of life kept. A **day of life is the number of days since the anchor day**
  (as Amplitude, Mixpanel and the axes of section 1 count; before, the anchor day was day 1): the anchor day is
  day 0, the day before it day −1. A number is a *position* (a day of life) in `DAY<n>` (day n), `DAY<n>+` (day n and every
  later day up to `as_of`: no last day) and `life(a, b)` (days a..b, a ≤ b), and a *length* in one form alone, `D<n>`: the
  first n days, 0..n − 1, n from 1 to 9999. So `D7` is `life(0, 6)`, `DAY7` is `life(7, 7)`, Amplitude's Day 7, which `D7` does not
  reach, and `life(1, 7)` is who came back within 7 days. In `life(a, b)` a day below 0 lies before the anchor day (from −9999:
  `life(-28, -1)` is the 28 days before
  an anchor, a music service's four weeks before a cancellation with the cancellation as an anchor; `life(-6, 0)` the seven
  days ending on the anchor day), only for a fact with an entity, not for a state and not by a step of life (its days
  before the anchor lie in no step; refused); `life(a, b, hour)` counts hours from the anchor's moment instead of days: hour 0 starts at the moment, hour −1 ends there, so `life(-24, -1, hour)` is the 24 hours before a
  cancellation (the lookback window of Mixpanel and Amplitude) and `life(0, 23, hour)` the 24 hours from it, a row at
  the moment itself in hour 0. A row is at its fact's `time` (else its `date`; an end at the moment the row ends), in
  whole seconds, elapsed time where a column holds instants (section 15); a date without a time is at its midnight, and
  so is a row with a date whose `time` is empty; a row without a date is in no hour. The row's date says only whether
  the row is known (up to `as_of`, and to the fact's last day of data), not which hour it is in: the hours of a window are those
  of an axis (section 1). The
  cohort is still the anchor's day: it is old enough when the window's last hour has passed for an anchor at any time
  of that day (`life(0, 23, hour)`: anchors up to the day before `as_of`; a window that ends before its anchor: up to
  `as_of`; for a window after the anchor in a model with instants in a `timezone` other than UTC, whichever fact it
  counts, an hour more: a day of 25 hours may lie in it, so the last hour ends an hour later on the wall, which is a whole
  day more only when b + 1 is a multiple of 24, and the measures of a ratio count the same cohorts), and a shift moves the days a row is counted on, not the time between two moments. Only for a fact with an
  entity, not for a state (read on whole days);
  `D`, `DAY` and `share` are case-insensitive, the model's modifiers are not; spaces inside the brackets are
  free (`life( 0, 6 )` is the same as `life(0, 6)`);
- **trim** — none, or a trim modifier together with the instance that ranks the entities;
- **time shift** — none, or `shift(n, unit)`: n a whole number from −9999 to 9999 other than 0, unit one of `day`,
  `week`, `month`, `quarter`, `year` and the model's calendar periods except `retail_month` and `retail_quarter`
  (case-insensitive); spaces inside the brackets are free (`shift(-1,month)` is the same); or `shift(n, period)`:
  n lengths of the request's `period` (refused without one), which is `shift(n × k, month)` when `period` is k whole
  calendar months (from the first day of a month to the last day of a month) and `shift(n × d, day)` otherwise (d: its
  days), so `shift(-1, period)` is the period of the same length just before it; or `parallel(n, unit)`: the same
  units but `day`, the whole periods the row's days move to (section 4);
- **total** — the dimensions of the breakdown the measure is not broken down by: none, some (`total(country, month)`: model
  or calendar dimensions) or every one (`total`). It is the total over them *in this answer*: the request's filters, on these
  dimensions too, cut the instance as they cut any (**ignore** lifts those);
- **by** — none, or the only dimensions of the breakdown the measure is broken down by (`by(country)`: model or calendar
  dimensions; one that `by` of the request has not changes nothing); every other one is as if in **all**;
- **ignore** — the dimensions whose filters in the request do not cut the measure (`ignore(country)`: model dimensions),
  and `period`: the request's `period` does not cut it (`ignore(period)`: as if the request had none);
- **window** — none, `last(n, unit)` (n from 1 to 9999; a unit as for a shift) or `to_date(unit)` (unit one of `week`, `month`, `quarter`,
  `year` and the model's calendar periods) or `to_date`: the days of a row's window (section 4); case-insensitive, spaces inside the brackets are free;
- **anchor** — none (the request's), or `anchor(name)`: one of the entity's `anchors` (section 2), case-insensitive;
  or `each(M)`, M a count measure of a fact with an entity: every row M counts up to `as_of`, an event of
  its entity, starts a life. The instance is a sum over events: each row of its fact is taken once per event of its
  entity, with the event's day (and moment, for hours) as the anchor, and the life window, which it must have, keeps the
  pairs in it, so a row in the windows of two events is counted with both (DAX's `SUMX(events, CALCULATE([x],
  DATESINPERIOD(...)))`), and a `count_distinct` counts a value once. `period`, `cohort`, calendar and cohort keys read
  the event's day, by its date, though its moment may lie on another day; an event is old enough as a cohort of that
  day is, and in hours the day of its moment must be too: dated 1 March and timed on the 4th at noon, its `life(0, 23, hour)` is over on the 5th and
  counts from then on (the note `PARTLY_LIVED`). The request's filters cut the counted rows, not
  the events, which M's own conditions choose (`orders@paid` as a measure too); a dimension of `by` is the counted row's.
  Dimensions from measures keep the anchor in use: they have a value per entity, not per event. A trim ranks the entities
  by their pairs. An entity without an event has no pair: 0 for a count or a sum. Refused: without a life window, for a
  state or a fact without an entity, with `anchor(name)` or another `each`, and an M that is not a plain count (a sum, a
  formula of several measures, a state, ends, a window, a trim or a shift of its own);
- **cut** — none, or the first and the last day kept: `before(d)` keeps the days before `d` (not `d` itself),
  `after(d)` keeps `d` and the later days (Looker's `before` and `after`), `d` written `YYYY-MM-DD`, or a relative period
  in the words of `period` (`before(this month)`, `after(last 7 days)`), which stands for its first day counted back from the
  request's `as_of` as `period` counts it (section 2): `before` leaves the whole period out, `after` keeps it and every later
  row. A measure's own `before` and `after` in the model read the same way (docs/design/relative-cuts.md);
- **version** — none (the one the fact reads), or `version(last)`, `version(first)`, `version(previous)`: the version of each record that is
  read (section 1); two different ones are refused; on a fact without `versions` it changes nothing (note `VERSION_NOT_KEPT`).

The modifiers of one reference are applied in order (the ordinary ones make the same context in any order; a named
comparison names what it compares with rather than relying on its place):

- a filter modifier is added to the set (order and repetition do not matter);
  it is ANDed with the request's filters (`filters`) on the same dimension, as in MetricFlow and Cube, and does not replace
  them as DAX's CALCULATE replaces the filter on a column: the measure's filter is part of its definition, so
  `revenue@de` is the German revenue inside whatever the request keeps, and never another country's. `revenue@de` under `country: FR`
  is empty, and the note `FILTER_DISJOINT` says that the two have no value in common (checked for lists of values, `not` and `between`;
  `@ignore(country)` makes the modifier's filter the only one on country, as DAX does by default);
- a life window is set; a different life window when one is already set is refused; the same one again changes nothing;
  a life window on a measure with `life: false` (or on a ranking measure with it) is refused;
- a time shift is set; a different one when one is already set is refused; the same one again changes nothing;
- `total(…)` and `ignore(…)` add their dimensions to the set (order and repetition do not matter); `total` takes every one;
  `by(…)` keeps only its dimensions of those kept so far (a second `by` keeps what both name);
- a window is set; a different window when one is already set is refused; the same one again changes nothing;
- an anchor is set; a different anchor when one is already set is refused; the same one again changes nothing; the
  request's anchor is no change (the same instance as without it);
- a cut keeps the days both it and the cut so far keep (`after(a)@before(b)`: a .. b − 1); a cut that keeps no day is
  refused;
- a trim modifier is set; a different trim modifier when one is already set is refused; the same one again changes nothing.
  The ranking instance is the trim's `measure` in the filters, life window, time shift and cut this reference ends with (so
  `x@no_whales@paid` and `x@paid@no_whales` are the same), without a trim.
- `@delta` and `@relative_change` (the brackets name the shift, so the order of the other modifiers does not
  matter): `m@A…@delta(n, unit)` is `m@A… − m@A…@shift(n, unit)` and `m@A…@relative_change(n, unit)` is `(m@A… − m@A…@shift(n, unit)) /
  m@A…@shift(n, unit)`, empty where `m@A…@shift(n, unit)` is 0 or empty. `n` and `unit` are those of `@shift` (`-9999` to
  `9999`, not 0; a unit of the model's calendar, not retail months or quarters; `period` for n lengths of the request's
  `period`); a shift other than this one in the context is refused, as is `@parallel(n, unit)`. The reference holds at most
  one comparison (`@delta`, `@relative_change` or `@share`), never two together. The words
  without brackets are refused. A context that has the shift already gives 0 (note `COMPARE_SAME`). A shift needs days to move: without
  `period` and without a calendar key the two sides are every row up to `as_of` and every row whose moved date is up to `as_of`, so the
  difference is what the last n units added, and 0 when the fact has no row in them (note `COMPARE_SAME`, as for `@shift` alone). A
  dimension is read from the row as it is (section 4), one told by the row's date too (the month of a table of dates joined on it): each row holds its own
  months on both sides (the same note), and the period before it is asked for with the calendar key. They are resolved in
  the context the reference itself is in, as `@share`: the same two instances a formula `m@A… − m@A…@S` reads, both counted
  up to `as_of` as every instance is (section 2), so the two sides count the same days. A trim or a cap by a quantile
  (`drop_above`, `drop_below`, `quantile`; not `drop_largest` nor `per`) in m@A… is cut at one threshold on both sides (section 6): its
  quantile in each group is read over the scores of both, so `x@no_whales@delta(-1, month)` is not `x@no_whales
  - x@no_whales@shift(-1, month)` written as a formula, whose sides keep their own thresholds (note `TRIM_POOLED`).
- `@same_entities` (like-for-like; `@same_entities(all)` and `entity.present`): the instance
  counts only the rows of the entities present in the compared periods. A cell is the period of the answer row's date key
  (the month of `by: [month]`), the whole `period` without one (the total row too: its comparison is that of the whole
  period, not the cells added up). Three forms: `@same_entities(n, unit)` (or `n, period`), the other period named, on
  either side of a comparison (`revenue@same_entities(-1, month)` and `revenue@same_entities(-1, month)@shift(-1, month)` are
  this month's and last month's revenue of the customers present in both); bare, in a reference with `delta` or
  `relative_change`, where the other period is that comparison's shift: `revenue@same_entities@relative_change(-1, month)` is `(revenue@same_entities(-1, month) -
  revenue@same_entities(-1, month)@shift(-1, month)) / …@shift(-1, month)`, both sides over the same entities, so
  new entities cannot hide a fall of the old ones (retail's same-store sales); and `@same_entities(all)`, DAX Patterns'
  like-for-like comparison, one set of the entities present in *every* period (cell) of the answer, used for every row, so
  the levels of the rows make one comparable series and their changes chain (`revenue@same_entities(all)` and
  `revenue@same_entities(all)@relative_change(-1, month)`; the total row is the whole period over the same set). With a date
  key the periods of the answer are the cells of its grain in the request's `period`, up to `as_of` (a month with no rows
  is still a period of the answer); without `period` they are the cells in which the fact has rows; without a date key the
  whole period is the one cell. The pair form compares each row's own two periods, so its change does not depend on which
  other periods the answer shows, its levels are of different entities and do not chain; `all` is the one set for all
  rows. Decisions: *present* is a row of the measure's own fact on a date in the period, whatever the request's filters and
  the measure's other modifiers (as for the lifecycle, section 5: filters do not change who was active; a customer with
  organic orders in February and a paid one in March is present in both under `channel = paid`); a model that means another
  thing writes a filter on the entity's attribute, which already is a condition on rows. With `present: <fact>` on the
  entity (a state fact: a fact of intervals with an entity), presence is read from that fact instead: an entity is present
  in a period when a row of the state fact is in force on some day of the period (up to `as_of`; a row that ends when it
  starts touches no day). The shift moves a row to its day as it does for `@shift` (so a month's 31st maps as `@shift` maps
  it), the rows are read up to `period` and `as_of` (and the fact's watermark). A trim or a cap in the context ranks the
  entities counted, those present in both (or in every period). It goes down to base measures; refused: a fact without an
  entity or a date, a fact of intervals or a state, a life window, a window over dates, `@anchor`, a funnel's step, a nested
  measure, `@parallel` with the pair form (the `all` form reads one set for every row), two different `@same_entities`, two
  date keys in `by` (one cell grain), and a bare one outside a reference with `delta` or `relative_change`. Notes: `SAME_ENTITIES` (the rule, at
  compile time) and, in the statement `run` sends, `SAME_ENTITIES_LEFT_OUT`: for the pair form how many entities (in a cell)
  are counted and how many are left out, with rows in the period only and in the other period only; for `all`, how many
  entities have presence in every period of the answer and how many have it in some periods only (left out of every row).
  A measure of another fact beside it is not cut: `students@shift(-121, day)` next to `register@same_entities(-121, day)`
  counts every school's students (note `SAME_ENTITIES_PARTLY`, for a fact with an entity).
  `mix_rate` and `drivers` take the explicit form (`aov@same_entities(-1, month)`) when it names the split's own shift,
  each period then having the other as its other period; their intervals are not built for it.
- `@share(…)` names what the share is of, in two forms: `m@A…@share(X)` has X one ordinary modifier (a
  filter, life window, shift, shift by period, window, `ignore`, trim, cap, cut, anchor or `@same_entities`) and is
  `m@A…@X / m@A…` when X is not already among A…; when X is among A…, one occurrence of X is the named one: the part is the
  whole context and the whole is the context without that occurrence (`revenue@paid@D7@share(paid)` is
  `revenue@paid@D7 / revenue@D7`). The order of the other modifiers does not matter: `revenue@D7@share(paid)` is
  `revenue@D7@paid / revenue@D7`, 0.474 on the shop, wherever `share(paid)` stands among `D7` and anything else; it is not
  the same question as `revenue@paid@D7@share(D7)` (`revenue@paid@D7 / revenue@paid`, 0.344), which is the share of the
  first 7 days in paid revenue. X cannot be a share, `delta` or `relative_change`, nor `total(…)` or `by(…)`
  (`share(total(country))` and, by country and channel, `share(by(channel))` would be the total over the row, the part of the row upside down: refused, it
  is `share(country)`, the total over the other keys, that is meant). The reference holds at most one share, never with
  a comparison; zero in the denominator gives an empty value. It is resolved in the context the reference itself is in.
  The other form names dimensions: `m@A…@share(d1, …, dk)` is `m@A… / m@A…@total(d1, …, dk)`, the part of the row in the
  total over them, whatever the order of the modifiers: model or calendar dimensions, as `total` takes them. Both sides are the
  measure in its own context, so a measure that does not add up (an average, a distinct count) is divided by its value over
  all the rows, not by the rows' sum, and its shares need not add up to 1; the request's filters cut both sides, one on d too (note
  `SHARE_OF_FILTERED`, below); in a total or a subtotal row without the dimensions it is 1. Which form a share is, its argument says: a modifier of the model or a built-in
  one is X, any other name, or several, dimensions. A modifier of the model with the name of a dimension or of a calendar key is refused at load; a dimension
  with the name of a built-in word (`total`, `D7`) in the brackets is refused where it is read. An answer broken down by none of the dimensions has 1 in
  every row, with the note `SHARE_ALWAYS_ONE`. `@share` without brackets is refused.
  A share whose part and whole resolve to the same context is 1 with the note `SHARE_ALWAYS_ONE`.
- `@share`, `@delta` and `@relative_change` of a flag (a formula whose value is a comparison, true or false) are
  refused: they divide and subtract numbers; the modifier goes on the measures the formula compares.

A **base measure** in a context is one instance; the same base measure in the same context is computed once. When the
context has a trim and the measure's fact has no entity, the trim is dropped for this instance, with a note.

A **derived measure** is its formula with every measure reference in it resolved in the current context: the context is
inherited, then the reference's own modifiers are applied on top. A trim inherited from outside keeps its ranking instance,
with the `total`, `by`, `ignore` and window of the instance it trims added to it (outliers are ranked in the rows the measure
is counted in: with a window, in the days of each row's window).
So the share of a category is a formula, `revenue / nullif(revenue@total(category), 0)`, or `revenue@share(category)`, the same. The total is counted under the request's
filters, as Malloy's `exclude`, Tableau's `EXCLUDE` and Cube's `grain` count it: under `category: [books, games]` it is the share of
books in books and games. DAX's `ALL` lifts the filter as well, which is `revenue / nullif(revenue@total(category)@ignore(category), 0)`
here, the share of books in everything. The note `SHARE_OF_FILTERED` names the second reading wherever a measure is divided by itself
over **total** dimensions (those named, or with a bare `@total` those of `by`) that a filter of the request reads, under `or` and `and` too, and the
divisor's **ignore** does not lift.
A measure that refers to itself, directly or through others, is refused.
A **division** in a formula (of the model, of the request, of a guard), `a / b`, `a // b` and `a % b`, is empty where b
is 0 or empty, as DAX's `DIVIDE` and the `nullif(b, 0)` of MetricFlow's ratio metrics (the databases differ: `inf` or NaN on DuckDB and ClickHouse, an error on PostgreSQL, SQL Server and Oracle). Writing
`nullif(b, 0)` changes nothing. A division inside a base measure's `expr` (over a row's columns) is the model's SQL, as
written.
**power, sqrt, ln, exp** in a formula (of the model, of the request, of a guard) are empty outside their domain, on every
database: `sqrt(x)` where x < 0, `ln(x)` where x <= 0, `power(a, b)` where a < 0 and b is no whole number or a = 0 and
b < 0, `exp(x)` where x >= 701 (the end of a DOUBLE). Other overflows are the database's.
**Text** (a request's formula): a CASE whose branches are words is a column of text. A text literal stands only as a branch
of a CASE that is the formula or a branch of one; every branch of it is text, NULL or a formula of text; such a formula is
read elsewhere only whole or as a branch. `having` compares it with words (a value, a list, `not`, `empty`); `sort`
orders it as text, empty last; a total row computes its CASE over the total's values. A share, a comparison, `intervals`,
`sample`, `approximate` and `chart` of it are refused. A CASE takes its ELSE where its condition is empty, as SQL's.

A measure with a **guard** (any kind: base, nested, derived) is its value where the guard holds and empty elsewhere. The
guard is a condition over measure references resolved in the measure's context, as a formula is, but without guards of
their own (so a guard may name the measure itself). False and unknown both leave the measure empty. A guard is applied
where its measure is referenced: in a formula, under `@share` (the part and the whole each in its own context), in the `of` of
a nested measure, whatever its `per` (asked in each group; the nested measure's own guard, in the answer's row), and where values are ranked or are a dimension: a trim or a
cap by a guarded measure (section 6), and a dimension from one, its bins and quantiles too (section 1), take the value as a row by that entity or value of `per` shows it, empty where
the guard does not hold there. A dimension is of its own context: the request's `"guards": false` does not change it.

## 4. Rows of an instance

An instance counts the rows of its fact (already cut by the request's `filters`, except those on dimensions in its
`ignore`, and by the `or` and `and` of its filters, read without their parts on those dimensions) that pass all of the conditions below; with `period` in its `ignore`, every condition reads the request as
if it had no `period` (a window then ends on `as_of`, a life window takes the cohorts of every day):

| when | condition |
|---|---|
| always | date ≤ `as_of`, or no date (section 2); shifted back, not asked of a life window of days a..b, whose cohorts are old enough (below) |
| no life window, `period` given | date in `period` |
| no life window, `cohort` given | cohort date in `cohort` |
| no life window, no `cohort`, role entity, `by` has a `cohort_` dimension not in its `total` | the row has a cohort date |
| life window (days a..b) | the row has a cohort date; cohort date in `period` and in `cohort` (those given); cohort date ≤ `as_of` − max(b, 0) (a window before the anchor is lived once the anchor is known) |
| life window (days a..b), role entity, not the anchor fact | a ≤ day of life ≤ b; day of life = date − anchor |
| life window (hours a..b), role entity, not the anchor fact | a ≤ hour of life ≤ b, by the row's `time` (section 3); its date, which may be another day, is asked only to be known (the first row); for the cohort's age, b is the day the last hour may lie on |
| open life window (`DAY<a>+`) | as days a..b with b = a for the cohort date (the cohort has reached day a); for the rows of an entity, day of life ≥ a and date ≤ `as_of` |
| no life window, a step of life in `by` (not in its `total`) | the row has a cohort date; cohort date ≤ `as_of`, in `period` and in `cohort` (those given) |
| a step of life in `by` (not in its `total`) | the row's cell is lived through (below) |
| a fact with `versions` | the row is of the version of its record that the instance reads (section 1) |
| a fact with `stored_totals` | of each such column, the row is of the total the instance reads, or a part (section 1) |
| the measure has `where` | the condition is true |
| every filter modifier of the context | each of its dimensions has one of its values, and its `where` is true |
| trim | the row is not an outlier's row (section 6) |
| trim with `unranked: drop` | the row has what the trim ranks: an entity, or a value of its `per` (section 6) |

In the `where` of a measure or a modifier, `{as_of}` is the last day known of the instance's fact (section 2): the
request's `as_of`, or the fact's last day of data when that is earlier (a date; with a time shift or in an inner
statement too, that same day): `{last_order} <= {as_of} - 90`. So "the last 20 days" of a fact loaded up to W are the 20
days up to W, not days it has no rows for (docs/design/comparisons.md: Rill resolves a relative
range `as of watermark`, SQLBI's reference date is the last date with data).
| cut, no life window and no step of life in `by` | date in the cut |
| cut, a life window or a step of life in `by` | cohort date in the cut |

With a time shift `shift(n, unit)` every row of the fact is first moved: its date and its entity's anchor date (so its
cohort date) become the date + (−n) units, a day past the end of the target month being the last day of that month
(31 January + 1 month = 28 February); a fiscal quarter or year moves it 3 or 12 months, a retail week 7 days, a retail
year to the same day of the retail year n years away (its day number in the year kept), the last day of that year when
it is shorter (the 53rd week of a long year, a year back). Every condition above and every key of section 5 then reads the moved dates, so the
row of March shows what happened in February. Day of life is counted on the row's own dates, as is whether a row is dated
on or after its anchor: an order of 31 January by a customer of the 30th is on day 1, though both move to 28 February (on the moved dates it would be on the first day, and an order two days before the anchor in its life). A cohort old enough on the moved dates has lived the whole of a closed window of days: all its rows count, those of
the last days too that move past `as_of` (as of 20 April, a month back, 22 February's 30th day is 23 March). Filters read the row as it is.
The cohort is not a date the shift moves but a filter it keeps, as DAX's `DATEADD` and `PARALLELPERIOD` move the date
filter and keep every other one (a filter on the customer's first-order month is such a filter): `cohort` and a
`cohort_` key read the entity's own anchor, a row of the fact being in the cohort when it is dated on or after the
anchor (before it, in none, as unshifted), and a state when the day it reads is not before the anchor (section 10).
A fact without an entity has no anchor: its cohort date is the row's own date, read unshifted by `cohort` and a
`cohort_` key, while the period, a calendar key and the enough-days test of a life window read the moved date. So
a shifted row of (cohort, month) is the unshifted row of (cohort, the month before): the March cohort a month back, in
April's row, is the March cohort in March; in March's row, the March cohort in February, when none of it was a
customer yet. Flows and states of a row agree on it, so `opening` + `started` − `ended` = `closing` holds shifted too (section
10). Shifted back, the cohorts old enough for a life window are counted on the moved dates, so by a cohort key the last
cohort day old enough moves back by the shift (`buyers@D7@shift(-1, week)` by cohort month as of 20 March: March's
cohorts up to 7 March, the note `PARTLY_LIVED` says so; by cohort week the row of 9 March is empty, not 0, and the
note `AFTER_AS_OF` names 7 March), and a `cohort_day` has its value on every day (30 March a
month back is the cohort of 30 March, not a day the shift finds no day for). Were the anchor moved with the date, a shifted row would show, for its flows, the cohort a period earlier, and for its states its own, which do not add up.

Shifted **forward** (n > 0, not `parallel`), a life window, a window over dates and a step of life are judged by the
rows' **own dates**, the days the answer row shows: the row holds what the measure without the shift holds in the later
row it comes from. A cohort is old enough when its own anchor is on or before `as_of` − b, so
`arpu@D7@shift(1, month)` by month as of 20 March shows in February's row March's cohorts up to 14 March (the note
`PARTLY_LIVED` names the day), and nothing in March's row; a window ends on the later row's last day, on the last day
known at the latest, and is empty where the later row starts after it; a step of life is
lived through when the later cohorts have lived it (`AFTER_AS_OF`); days of life are the rows' own, so a month end that
moves by fewer days changes none. This is DAX's order: `DATEADD` moves
the filter on the date table, and the measure under it, with whatever window it reads, is evaluated in that later
context.
Broken down by `day` (or by two keys that tell it, `month` and `day_of_month`, section 5) with a shift of months, quarters or years (fiscal and retail too), a day that the shift finds no day for
(30 March, a month back: there is no 30 February) has an empty value, not 0 (a window still counts its other days), while 28 February shows 28–31 January; the
days of a month still add up to the month before. This is Power BI's calendar `DATEADD` with its defaults (EXTENDING
and BLANKS); classic DAX and MetricFlow look each day up instead, so 29–31 March repeat 28 February and 29–31 January
are lost, and the days do not add up to the month.

`parallel(n, unit)` is DAX's `PARALLELPERIOD`: the row's days (its calendar key, cut by `period` and `as_of`) move by n
units as above, then fill out to whole units: from the first day of the unit the first moved day is in to the last day
of the unit the last moved day is in. A row of March cut by `as_of` on the 10th reads all of February; a row of 1-20
March (a `period` inside a month) reads all of February too; a quarter cut on 10 March reads the whole quarter before.
Of the moved rows, those whose unit starts by `as_of` are read (a row whose whole units come after `as_of` is empty). Without a
calendar key the row's days are `period` (or the days up to `as_of`). Each calendar key of the request must be made of
whole units of the shift (`month` or `quarter` for `parallel(-1, month)`, not `day` or `week`): DAX gives every day of a
month the whole month before, which adds up to many times the month; that is refused, as are a life window (cohort
days, not calendar days), a window over dates, a step of life or a funnel's step in `by`, and `delta` / `relative_change` after
it (a whole month against a cut one: write the formula). A step of life refuses the instances broken down by it: `orders@parallel(1, week)@by(country)` by
`country` and `life_month` is counted beside a measure broken down by both, whose rows the answer has, one value for the steps of a country. Alone it is
refused too: the rows would be those of `orders@parallel(1, week)` by the step (section 5).

The condition "date ≤ `as_of`" reads the moved date as every condition does (over a window in hours too: the `time` says which hour
a row is in, the moved date whether it is known, so June's lives beside July's are seen as they were known a month earlier), so the period that `as_of` cuts (March,
as of 20 March) is compared with the same days of the period it is moved from (1–20 February), as DAX's `DATEADD`
over the days up to the last complete day; whole periods before `as_of` are not changed. The rows themselves are
those the fact has up to `as_of` (section 2): a shift forward moves no row dated after `as_of` into the answer.

A window over a measure shifted by months, quarters or years does not read the moved rows (31 and 30 October would
both be on 30 November): it ends on the day the shift reads, the later of the window's end moved back and the day
before the day after it moved back (30 November, a month back: 31 October; 30 March: 28 February), and reads the
rows on their own dates from there. So `x@last(1, day)@shift(-1, month)` by month is x on the last day of the month
before, and `x@to_date(quarter)@shift(-1, month)` on 20 April is x from 1 January to 20 March: the quarter to date
of the day read, not the row's own quarter moved back (1 to 20 March). Shifted by days or weeks, nothing is clamped
and the moved rows are read as they are.
Over a life window, the window shifted by months reads the rows' own cohort dates the same way (March's row of
`x@D7@last(1, month)@shift(-1, month)` holds the February cohorts), while the cohorts old enough are
counted on the moved dates when the shift is back, on the rows' own when it is forward (above), and days of life on the rows' own; a trim in such a window ranks on the rows it counts.

With a **window** the condition on `period` is replaced: an answer row's value is counted on the instance's rows whose
date is in the row's window, with every other condition above. The window ends on the row's last day: the last day of
the period of each calendar key of the row (`day`, `week`, `month`, …; the earliest when there are several), but not
after the end of `period` and not after `as_of`; with no calendar key, the end of `period` or `as_of`. It starts:

- `last(n, unit)`: the day after the end moved n units back (`last(7, day)` ending on 10 March: 4–10 March;
  `last(1, month)` ending on 15 March: 16 February – 15 March). For months, quarters and years (fiscal quarters and
  years, retail years too; not retail weeks, which are 7 days), not before the day
  after the end, moved n units back: a window ending on a month's last day is n whole months (`last(1, month)` ending on
  28 February: 1–28 February, not 29 January – 28 February; on 30 April: 1–30 April), and one ending on 30 March is 1–30
  March (28 February + a day), not 28 February – 30 March (31 March − a month);
- `to_date(unit)`: on the first day of the end's week (from the calendar's first day), month, quarter or year, or of its
  period of the model's calendar;
- `to_date`: nowhere, every date up to the end.

A row whose calendar key starts after `period` or `as_of` has no window: its value is empty, not 0 (after `as_of`
as every measure's, section 2; after the end of `period` a window has no last day to end on). A partial window
(one reaching before the data) is computed on what is there. The rows without a date are in no window.

Over a **life window**, the dates a window reads are cohort dates, as `period` picks cohort days for a life-window
instance: an answer row's value is counted on the rows whose cohort date is in its window, with every other condition
(the days of life, `cohort`, the cohort old enough). The window ends as above, but not after the last cohort day old
enough, `as_of` − b (b: the life window's last day of life, its first for `DAY<a>+`, 0 for a window before the anchor), and a row whose calendar key starts
after that day has no window: empty, with the note `AFTER_AS_OF`. So `retention@D30@last(7, day)` by day is the 30-day
retention of the cohorts of the 7 days up to each day, empty for the days whose cohorts have not lived 30 days yet:
DAX's `DATESINPERIOD` on a measure that follows the anchor date, Amplitude's and Mixpanel's average over the cohorts of
a range, weighted by their size, over the complete ones.

Without a window over dates, a life-window instance is empty (not 0) in an answer row whose cohorts are all too young
for it: the row's cohort key or calendar key (a cohort date over a life window) starts after the last cohort day old
enough, `as_of` − b (b: the life window's last day of life, its first for `DAY<a>+`, 0 for a window before the anchor), not after the end of `period` (shifted
forward, of the later period the row comes from, for `cohort` and a `cohort_` key as well); or
`period` or `cohort` starts after that day. Nothing is known about those cohorts yet, as about a day after `as_of`;
a row partly old enough counts its old enough cohort days. The note `AFTER_AS_OF` names the day when the rows of other
measures (or of the date spine) may be there. Where there are none, or the answer has no cohort key, the younger cohorts
are left out of it whole, and the note `YOUNG_COHORTS` says after which day: one note per last cohort day old enough, only
where the request asks for later cohorts (up to `period`, `cohort` or `as_of`), not for an instance `AFTER_AS_OF` speaks of, for one
`PARTLY_LIVED` (below) speaks of only the cohorts after the row it names, when `run` finds no row after it, nor for a shifted one, a window over dates or a fact with a watermark. `run` says it only when the
data has such cohorts, where the data profile knows the last day a life starts on.

A row of a life-window instance is **complete** when every cohort day it counts is old enough: the earliest of the end
of `period`, of `cohort` and `as_of` is on or before `as_of` − b, or the period of one of its cohort keys (a
`cohort_` key; a plain calendar key of a life-window instance, or the period two of them tell together, section 5) ends on or before that day; it is not complete when it
reaches past it (the row's cohort counts only the customers who lived the window: a marketplace's June 2018 cohort, `@D90` as of
31 August, counts the 495 of 5,940 who came by 3 June). Under a shift back, `cohort` and a `cohort_` key
are the rows' own dates (above), so they are held to that day moved back as far: `arpu@D30@shift(-1, month)` as of 18 May counts the cohorts whose day a month
later is by 19 April, those up to 19 March, and the row of March is not complete. Its value stays, and a note (`PARTLY_LIVED`) names the life
windows and the rows of the cohort keys that hold that day (or says every row, when `period` reaches past it and no
cohort key splits it), as Amplitude and Mixpanel show such a cell with an asterisk. `complete(x)` in a formula is that,
for every life window x reads (section 5). As Amplitude and Mixpanel leave incomplete cohorts out of retention. A
measure of the request whose instances have different life windows (or one without) has the note `LIFE_MIXED`: in a row
with younger cohorts its sides count different cohorts. The instances decide, not where the text was written: a
formula of the request, a derived measure of the model and a share alike (`revenue@share(D7)` is
`revenue@D7 / revenue`, the note as for that formula).

A cell is **lived through** when its whole cohort has lived its step by `as_of`: take the last cohort day of the cell,
the earliest of the end of `period`, the end of `cohort`, `as_of` and the last day of every calendar key of the row read
from the cohort date (a `cohort_` key; a plain calendar key of a life-window instance or of the anchor fact); then that
day + the step's last day of life ≤ `as_of`, for every step of life of the row: k × size + size − 1 for step k of a step of
size days; for a bracket a..b, b; for an open bracket a+, a (as `DAY<a>+`: its rows only up to `as_of`). A step k by the
calendar is lived when the month (quarter, year) k after the one of that last cohort day is over by `as_of`
(ends on it or before): January's cohort has lived its `life_calendar_month` 2, March, on 31 March. With `cohort_month`, the cohort of
January 2026 has lived its `life_month` 2 (days 60–89) on 30 April (31 January + 89 days). For an instance of a
fact with a watermark, `as_of` in this rule is the instance's last day known (section 2), in both places. When the
instances of a request by a step of life have different last days known: a cell is a row of the answer once it is
lived by the latest of them (of the instances that make the answer's rows, section 5, counted by the step, the nested
ones and those of another anchor: one of them has the cell; `as_of` when one has no watermark; a measure counted by an
inner answer over several facts has the cell when all of them have lived it, by the earliest of theirs), an instance is
empty, not 0, in a cell not lived by its own, and a cell is an estimate's (`is_estimate`, section 5) once it is not
lived by the earliest of those `projected` reads. An instance that only gives values to the rows (`@total`, `@by`,
`@ignore`: section 5; the cohort size of another anchor, which keeps no step) makes no cell, as it makes no row: its
later last day known adds none. The cell judged for an instance is the row's: the row's cohort keys, also those the
instance leaves out (`revenue@total(cohort_week)` by `cohort_week` and `life_month` is empty in the rows whose own cohort
week has not lived the month by the last day of the orders: the orders know nothing of that row yet; it has its
value in the others), so a watermark that is not before `as_of` changes nothing.

An instance that leaves out a cohort key of the answer (`revenue@total(cohort_month)` or `revenue@by(life_month)` by
`cohort_month` and `life_month`) counts the rows of every cohort that has lived the step: each row of the fact is
judged in the cell of its own cohort, by every cohort key of the answer, kept by the instance or not. So its value is
the column of the triangle added up: as of 9 May, January and February in month 1 of life, which March has
not lived (its orders of that month so far are not counted). DAX's `CALCULATE(x, ALL(cohort))` under a month of life
adds the cohorts that have rows there the same way. A
measure counted by an inner answer (of another anchor, nested over a formula) is counted the same: the cohort keys it
leaves out go with the inner answer. With `cohort` or `period`, a cohort is the days of its period inside them.
Without a cohort key in `by` there are no cohorts to judge one by one: the step is lived by the cohorts of `period`
and `cohort` together, as before (the note `LIFE_UNBOUNDED`).

So for a life-window measure, and for one broken down by a step of life, `period` picks cohort days, not the days of the
events. For the anchor fact a life window
only keeps the cohorts old enough; for a fact without an entity it only keeps the days old enough.

A **funnel's step** (`purchase.bought`, step k of a funnel with steps s1…sn, a time limit w, per the entity or per a
dimension D) is an instance whose rows are its funnel's keys, not the fact's rows. Take the rows of the fact that pass
every condition above except the one on `period`, have a key (the entity, or a value of D), a time (the fact's `time`,
else its `date`), a date ≤ `as_of`, and meet some step's condition (or an exclusion's; in a strict order, every row).
The steps are found by their times, whatever their dates: a payment booked on the day before the order it follows is a
step after it; `period` reads the date of the start alone.
For every key:

1. a **start** is a row of s1 whose date is in `period` (when given) and whose time + w is no later than the end of
   `as_of` (midnight after it): a start whose window is not over yet is not counted, as a cohort not yet old enough;
2. from a start at time t1, its next steps are found greedily: t2 is the earliest time ≥ t1 of a row of s2, t3 the
   earliest time ≥ t2 of a row of s3, and so on; the start reaches step j when t2…tj exist and tj ≤ t1 + w. Rows at the
   same time count in either order, and one row may be several steps; other rows between the steps do not matter. This
   is ClickHouse's `windowFunnel`, Amplitude's and Mixpanel's ordered funnel with a conversion window. With `hold: H`,
   the rows of s2…sn are only those with the start's value of H, and a row without a value of H is no step at all;
   - an **exclusion** between steps a and b (`exclude`; the first and the last step when not said) is a condition on
     rows: when a row meeting it lies strictly between ta and tb (not at the same time as either), the start reaches
     no step from b on (Mixpanel's and Amplitude's exclusion steps: the key drops off there, its other starts may do
     better). The path is still the greedy one; with `hold`, only rows with the start's value of H count;
   - in a **strict order** (`order: strict`) every row of the key (that passes the filters; with `hold`, of the start's
     value) is excluded between each step and the next: a step is reached only when no other row lies strictly between
     it and the step before (Amplitude's "exact order"; ClickHouse's `strict_order` alike, though it stops a key's
     search at the first such row instead of trying its other starts; rows at the same time count in either order);
   - in **any order** (`order: any`) the start is still a row of s1, and tj is the earliest time ≥ t1 of a row of sj,
     whatever the other steps; the start reaches step j when t2…tj all exist and are ≤ t1 + w (Mixpanel's any order
     with the first step anchored; Amplitude's any order counts users whose first event is in the date range). An
     exclusion stands between the start and each step's row;
3. the key's row is its start that reaches the furthest step, the earliest of those (then the smallest keys of section
   5): the key is counted once, with the keys of that row (the month of its start, the channel of its first event). A
   key through a bridge (section 1: the categories of the product viewed) has a set of values on a start: the smallest
   keys are compared without it, and the key is counted once under each value of every start that ties there.

The step's value in an answer row is the number of keys whose row is there and that reached step k (0 over none, as
`count`). A **time to convert** (`times: {t: {agg, from: a, to: b, unit}}`, the measure `funnel.t`) is the aggregate
(the median when not said, `avg`, `min`, `max`, a quantile) over the keys whose row is there and that reached b of
tb − ta on the path of the key's start (in any order, from t1 to the latest of t2…tb), in the unit; empty over none.
When several starts tie as the key's best (at the same time, with other held values), each time is the shortest of
theirs. Mixpanel and Amplitude measure the time to convert the same way, from a step to a later one, one conversion
per user. A funnel's step takes filter modifiers, `@total`, `@ignore` and `@share`; a life window, a trim, a shift, a window
over dates or nesting is refused; a step of life or a stage in `by` leaves it empty with a note.

## 5. Keys and answer rows

Every row of an instance has a key: one value per `by` dimension, except the dimensions in its `total` and those its
`by` does not name.

- a stage (`stage_month`): `new` when the row's date and its cohort date are in the same period of the grain, `returning`
  when not; none when the row has no cohort date (it is in the empty group). The anchor fact is all `new`.
- a lifecycle (`lifecycle_month`, PostHog's lifecycle): none when the row has no cohort date or its date is before it;
  `new` when the row's date and its cohort date are in the same period of the grain; `returning` when the fact's table
  has a row of the same entity dated (up to `as_of`) in the period before the row's, whatever the request's conditions
  (filters do not change who was active); `resurrecting` when not; a shifted row keeps the lifecycle of its own
  date. A fact without an entity has none (empty, with a note); a fact of intervals is refused (section 8).
  **Dormant rows**: a filter on the lifecycle key that lets `dormant` through
  (`filters: {"lifecycle_week": {"in": ["returning", "dormant"]}}`, `{"not": ["new"]}`) asks for the rows of the dormant
  entities: those active in the period before and not in this one. With the period key of the grain and the lifecycle
  key in `by` (and no other period or lifecycle key, step of life, axis key or part of a date beside them), the fact's
  rows carry, next to its own rows, one row per dormant entity and period t: an entity active in t − 1 (a row of the
  fact's whole table dated in t − 1 up to `as_of`, whatever the conditions, as `returning` reads it), not active in t
  (no row dated in t up to `as_of`), its anchor known and before t, and t started by `as_of` (the first day of t is on
  or before `as_of`). A dormant row is dated on the first day of t (so `month` is t, and a `period` that reaches a day
  of t keeps it: a period cut inside a month keeps the month's dormant row); its entity is the dormant entity, its
  anchor the entity's, its dimensions those the entity's row gives (a dimension reached through the entity's row, a
  dimension of a state read at the first day of t, a dimension from a measure per the entity; a dimension of the fact's
  own tables or of the fact's own columns is empty), and every column of the fact's rows is empty. So a count (`orders`,
  `count(*)`) and a count of the entity (`buyers`, `count_distinct` of it) count the dormant entities, a sum, average,
  minimum or maximum of a column is empty (its rows' values are all empty: not 0), and a count or a distinct count of
  another column is 0. An instance that does not keep the lifecycle key (`@total(lifecycle_month)`), or has a life
  window, a step of life, a state or a funnel's step, forms no dormant row of its own: its value in a dormant row is the
  value of the key without the lifecycle key (over the fact's rows, with the filter). With whole periods, new +
  returning + resurrecting in t = active in t for a count of entities, and dormant(t) = active(t − 1) − returning(t)
  (the entities active in t − 1 with an anchor before t and no row in t). In a period not over by `as_of` the dormant
  rows count those not back yet: the number can only fall until the period ends, and a note says so (`DORMANT_SO_FAR`). A filter on a lifecycle key that lets
  `dormant` through is refused in the rows of the answer when `by` lacks the period key or the lifecycle key (section
  8); a total or a subtotal row, and an inner statement whose keys lack them (`@total(lifecycle_month)`), form no dormant
  rows: there the filter cuts the fact's rows as any filter does. A fact dated by SQL or by an instant (section 2)
  cannot tell its dormant rows: refused (section 8).

- a model dimension: the row's value of it (rows without a value form their own group); a row with several values
  (through a bridge, section 1) has a key for each of them that passes the instance's conditions, and is counted once
  under each (the same for `per` of a nested measure): the rows of the breakdown add up to more than the total, which
  counts the row once, with a note (`MANY_VALUES`), as DAX's many-to-many relationships and Looker's symmetric
  aggregates;
- a calendar dimension without the prefix: the row's date truncated — or, for a life-window instance, its cohort date;
- a `cohort_` dimension: the row's cohort date truncated;
- a step of life: ⌊day of life / size⌋, the day of life being date − anchor (section 3): the first step is 0, and step k is the days k × size to
  k × size + size − 1 (`life_week` 1 is days 7 to 13, Mixpanel's Week 1). Size 1 for `life_day`, 7 for `life_week`, 30 for `life_month`, 90
  for `life_quarter`, n for an entity's step of n days; for brackets, the first day a of the bracket a..b (or a+) that
  holds the day of life; by the calendar, the number of starts of a month (quarter from January, year)
  after the anchor's date and up to the row's, whatever their days (DAX's `DATEDIFF`, Mixpanel's retention
  by calendar intervals): an anchor on 31 January and a row on 1 February are in steps 0 and 1, so the first step is
  shorter for who came late in the month; a row whose day of life is in no bracket is left out, as a row booked before its
  anchor's day is by any step (a window in hours may count one: section 1; the note `DATED_BEFORE_ANCHOR` says that the
  steps may add up to less than the window; and of any answer that counts a fact by cohort or by days of life from 0 on, how many rows of the
  fact are dated so, by the data profile), as a row of no
  cohort;
- a key of an axis of the entity (`<axis>_day`, `<axis>_week`, `<axis>_hour`, `entity.axes`): for `day` the row's
  date − the axis's `since` date (the time of day dropped), for `week` ⌊that / 7⌋, for `hour` ⌊the seconds from the
  moment of `since` to the row's `time` (else its date, at its midnight: an order without a time, on the day of a
  sign-up at 14:00, is at hour −14, and so is a row of that day whose `time` is empty) / 3600⌋; negative before `since`
  (Looker's duration dimension groups, floored). A shift does not move a row on the axis: the key reads the row's own date. A row whose entity has no
  `since` or is not in the entity's table (whatever SQL in `since` makes of empty columns: section 1), and a row without a date (whatever its `time` says), has no value (the empty group); a fact without the
  entity, or a funnel's step, is not broken down by an axis
  (empty, with a note `NO_LINK`). A filter on an axis key (`filters: {account_week: {between: [-3, 0]}}`; a list is the
  values in it, as for any key) keeps the rows whose key passes, on every fact of the entity, by the same value as `by`
  (a shifted row by its own date); a row without a value fails it; a fact without the entity or a funnel's step is empty
  with `NO_LINK`, and `@ignore(account_week)` lifts it. `read: ended` by hours reads the moment the row
  ends: its `to`, the midnight after its `last_day`, the next row's start, the midnight after the day of its `latest_end` if that is
  earlier, never before its start (the day of an end was all it had before). A state by an axis key reads
  each entity's own days of each step (section 10). A state under `@total` or `@by` that drops the axis key
  is not broken down by it: it has its value there, in every row the other measures make. A state in a shape that is
  not built (by hours, two axis keys, with a calendar key ...: section 10) is refused, also when only its own rows
  without `@total` (without `@ignore` of a filter on an axis key) would make the answer's rows.
- a part of a date (`docs/design/date-parts.md`): `day_of_week` (ISO 8601: 1 Monday .. 7 Sunday, whatever
  the calendar's `week_start`), `day_of_month` (1 .. 31) and `month_of_year` (1 .. 12) of the date a calendar key of
  the instance reads (the row's date, or the measure's `date`; moved by a shift; over a life window the cohort date),
  `hour_of_day` (0 .. 23) of the row's time (its `time`, else its date: a date without a time is on hour 0, and
  so is a row with a date whose `time` is empty; a row without a date has an empty key of every kind, period, part or hour,
  whatever its `time` says), all in
  the model's or the request's zone. A key of every dated fact, with no table or join: a whole number. A filter on
  one (`filters: {day_of_week: [6, 7]}`) keeps the rows whose part passes, by the same value as `by`, on every fact;
  a value outside the range is refused (a Sunday written 0 would keep nothing), and so are the parts of a text (`starts_with`, `ends_with`, `contains`, `case_sensitive`) and `every`;
  `@ignore(day_of_week)` lifts it. A state by a part or under a filter on one is refused (a state is read on days and
  the days of a weekday are no period it has a last day of), and so is `hour_of_day` of a life window (a cohort starts
  on a day) or of `read: ended`; a measure that drops the part (`@total`) is answered, as for an axis key. A trim ranked by
  a state ranks it on the day it is read, and that day's parts label it: its weekday, and hour 0 as any date (an entity
  is left out where both fall in the same row, the note `TRIM_KEYS_DIFFER`).
- a **filter on a calendar key** (`filters: {month: ["2026-01", "2026-03"]}`; every calendar key of `by`
  from `day`: `week`, `month`, `quarter`, `year`, the model's fiscal and retail periods) keeps the rows whose period
  passes, by the value the key would have: the period of the date a calendar key of the instance reads (the row's date,
  or the measure's `date`; moved by a shift, so March's row beside `@shift(-1, month)` holds February; over a life window
  the cohort date), as a filter on a part of a date does. A value is the period's first day, as the key shows it, or
  `2026-03` (month), `2026-Q1` (quarter), `2026` (year); in a list, `in` and `not` also a period counted back from
  `as_of` of the same unit (`last 3 months`: each of them; `this month`). `between`, `gt`, `gte`, `lt` and `lte` compare periods. A day
  inside a period, the parts of a text and `every` are refused; `empty` keeps the rows without a date. `@ignore(month)` lifts
  it; a state under it is refused (`period` says which days a state is read on); a row without a date fails it. With
  `fill`, only the periods kept are added.
- a **key of the clock** (`docs/design/hours.md`): `hour` and `minute`, the calendar keys finer than a
  day. Its value is a time without a zone, the start of the hour (of the minute) a row is in: the day a calendar key
  of the instance reads (the row's date, or the measure's `date`; moved by a shift, or to its entity's anchor day for
  a row that arrives in a cohort, section 10) at the hour `hour_of_day` reads (of the row's `time`, else of its date:
  a date without a time is at 00:00, and so is a row whose `time` is empty: of another column's clock it would be a
  moment that is not its time). So `hour` cut to its day is `day` in every row, the hours of a day add up to the
  day, and a row whose `time` lies on another day than its date is on its date's day. A row without a date has an
  empty key. A fact that names no `time` is noted (`HOUR_OF_DATE`, by `hour_of_day` and under a filter on it too; an engine that read the type of its date column
  leaves the note out where the type holds times): a peak at midnight there is no measurement. Everything counted on
  the rows of a key is counted by it as by `day`: trims, nested measures, `@total(hour)`, totals, shifts by days or
  longer periods (`@delta` and `@relative_change` too), a cut (`@before`), running, first, previous, next, rank, zscore and
  anomaly. A row whose hour lies on a day after `as_of` is a row after `as_of`, as one of that day. Refused, by name
  (section 8): what is read on days (a state, the rows that end, a life window, a window over dates, `parallel`,
  `@same_entities`) and what has no meaning built for it (a forecast, a backtest, `payback`, `average(...)` over
  cohorts, `elapsed`). A dimension of the model named `hour` or `minute` is that dimension, in `by` as in filters; the
  key is not in a filter (`period` names the days, `hour_of_day` the hours of the day).

An instance of the anchor fact (the entity table, one row per entity on its anchor day) is not broken down by a step of
life: as if the steps were in its `total`, its value (the cohort size) repeats in each step's row, and it makes no rows.
The anchor is the instance's own: with `anchor(signup)` the entity table dated by the first order is an ordinary fact,
broken down by the step of life and making rows, as in a request with `"anchor": "signup"` (section 2).

The answer has one row per key that at least one instance (not empty, see 7) has rows for, counting only the instances
whose `total`, `by` and `ignore` change nothing in this request (they leave out no dimension of `by`, lift no filter,
no part of `or` and `and` and no `period`).
**A windowed instance has rows for the keys its windows hold rows for**: for every combination of periods of the
calendar keys of `by` that a day makes (a day of `period`, up to `as_of`; without `period`, a day from the first of its rows
up to `as_of`) the window is the one that ends there (section 4), and each value of the other keys that a row in it has, once the
trim's outliers of that window are out, is a key of the answer (of a nested measure, a row with a value of `per`: the others are in no group). So `spend@last(7, day)` by campaign over one day has a row for a campaign that spent only on the six
days before it, where `spend` is 0: what fell to zero is seen, and the rows of a sum add up to its total. A window that holds nothing makes
no row, nor does one in a period that starts after the last day it reads (`as_of`, the end of `period`, its fact's last day of
data). By a calendar key and a part of a date (`month` and `day_of_month`) only the combinations a day of those has are rows: the
30 January in the window of February is no 30th of February. Before, a windowed instance gave values to the rows of the
others and made none: a day's report lost the campaigns that had fallen to zero. DAX (`DATESINPERIOD` for each row of the axis) and MetricFlow's
cumulative metrics (joined to the time spine) have these rows. Where the model's `min_group` merges the small groups (below) a windowed
instance still makes none: a key only it has rows for is a small group, and in the merged row a window is empty.
When there is no instance that makes rows,
the rows are those of the same instances without `total`, `by` and `ignore` (and without the window where small groups are merged, or where `by` holds a step of life, an hour or a minute, by which
a window is not counted: `cost@last(7, day)@total(life_day)` by `life_day` has the days of life `cost` has rows of).
**When every instance of the answer lifts `period`** (`patients@ignore(period)`, `vaccinated@ignore(period)` by age group), the rows are
those of the request without `period`: `@ignore(period)` then takes nothing from the rows, and stays in the instances the rows come from when they
have `total` or another `ignore` too. Before, the rows were still those of the period: an age group nobody was born into in it had no row, and with nobody
born in it at all the answer was empty beside a total of 990. DAX has these rows (`REMOVEFILTERS` on the dates in every measure: a row for each value a measure is not blank for).
Not when a key of `by` is told from a date (a calendar or cohort key, a part of a date, a step of life, a stage: `period` chooses which of them are shown),
nor where groups are merged (`min_group`, `others`). The groups of a nested measure follow the same rule in its inner answer (below). Where one measure keeps the period, it makes the
rows and the others give values to them. In each row an instance
with `total` has the value of its key without the dropped dimensions: `revenue@total(country)` by month and country is the
month's revenue of every country, in each country's row. Without `by` the answer is one row, even when nothing is counted. A row with an empty date has an empty calendar key; `period` and the cohort conditions
leave it out.

**Filling** (unless the request says `"fill": false`; not with `min_group`'s merge). The answer also has a row for
every key made of:
- for a calendar dimension, every period of the grain that a day of `period` falls in; for a `cohort_` dimension, of
  `cohort`, else of `period` (with neither, or with more than 10 000 periods, a calendar key is treated as below, the
  latter with a note);
- for several calendar dimensions of one date (`month` and `week`; `cohort_month` and `cohort_week`), the combinations
  of their periods that a day of that span makes, no other: a week across two months is a row of each, and the week
  of 2 February is no row of January. They are the keys of a table of days grouped by each grain, not every period of
  one crossed with every period of another (crossed, a pair no day has would be a row with 0). The row's date and the cohort date are two dates, crossed as any two dimensions are.
  DAX does the same: group-by columns of one table (a Date table's Month and Week) give the combinations its rows
  have, columns of different tables are crossed (SUMMARIZECOLUMNS); MetricFlow reads every grain from one time spine
  of the finest one. When one key of a date has more than 10 000 periods, no key of that date is filled: not its
  other periods, nor the parts of the date and the hours of its days (each day found would stand beside every weekday).
  The periods counted are those of `period` (of `cohort`), however few of them a filter on a part of the date or
  `as_of` leaves; the keys of the other date are filled as they are without it;
- for a step of life, every step from 0 to the largest found in the rows above (the steps found beyond 10 000 too),
  for brackets every bracket whose first day is at most the largest found: a step nobody came back in, between others,
  is a row. Of several steps of life only the combinations a day of a life has, as for several calendar keys: each two counted in days have a day of life in common (the month 1 has the weeks 4
  to 8, the quarter 0 the months 0 to 2), and each two by the calendar are the steps of one day of a life that starts in the row's month (for a quarter and a year, quarter), where a `cohort_` key lies in one, else of a
  life that starts on any day; a step counted in days and one by the calendar are crossed;
- for a key of an axis, for each combination of the other keys (not calendar keys and steps of life,
  which are filled as above), every value between the smallest and the largest found with it (Tableau's "show missing
  values": a week nobody clicked in, between others, is a row; nothing before the first or after the last); with a
  filter on it bounded on both sides (`between`, a list, `gt` or `gte` with `lt` or `lte`), every value it lets through too, with every
  combination of the other keys found (more than 10 000 values: only those found, with a note). Not next to another key of
  the row's time (a calendar key of its date, a step of life, another axis key): there an entity's day fixes its value,
  and the values between those of different entities on one day are no series;
- for a part of a date, with `period`, the values the days of `period` up to `as_of` have (each of their
  hours for `hour_of_day`), together with the calendar keys of the same date as for several calendar keys: by month
  and `day_of_month` no 30th of February, and no day after `as_of` added with 0; in a request with a forecast every day of `period` and of the periods it fills, as for a calendar key,
  and the measures are empty in the rows after `as_of`;
  without `period`, only the values found. A filter on a part keeps the rows `fill` adds of the date's calendar keys
  too: with weekends only, a Monday is no row of `day`;
- for a key of the clock, with `period`, every hour (minute) of the days of `period` up to `as_of`, together
  with the other keys of the same date, an hour under its own day alone; only those the filters on parts of a date keep
  (`hour_of_day` from 9 to 17: nine rows a day). Not an hour the clocks of the zone skip, when a measure of the answer
  counts rows at instants (section 15): a 0 there would say that nothing happened in an hour that was not. An
  empty measure (section 7: no link to a dimension it needs, whatever the data) counts none and takes no hour from the
  others, whose clock nobody turns; one that only has no rows on that day counts. The measures of a nested measure
  are judged so in its inner answer. A measure read by a guard or by `having` alone counts as one shown; the one a
  trim ranks by does not, it gives the answer no row. Not an hour that
  starts after now, when `as_of` is today (the note `HOURS_SO_FAR`): a 0 there would be a fall nobody saw. More than 10 000
  rows (a week of minutes): only those found, with the note, and no key of that date is filled. Without `period`, only
  those found;
- for the other dimensions, every combination of their values found in the rows above;

where a key with a step of life is kept only when its cell is lived (section 4: the last day of its cohort period,
of `period`, `cohort` and `as_of`, plus the step's last day, is not after `as_of`). In a row added so, an instance has
its value over no rows (the table below: 0 or empty), except in a row whose calendar key (of the row's date or of the
cohort) starts after `as_of`: there every instance is empty, not 0 (section 2: nothing is known about that period yet,
and no instance has a row there; DAX gives BLANK for a sum of no rows, SQLBI hides such future dates; MetricFlow and
Looker show no row at all; Cube differs: its client fills the missing dates of the date range with 0 by default
(`fillMissingDates`), future ones as well, having no `as_of`), with a note (`AFTER_AS_OF`). The same holds for each
group of a nested measure (`per`): a customer has an empty value of a base measure in a week after `as_of`, so a
formula over it is empty for that customer and the customer is not aggregated. A windowed or `total` instance (one
broken down by fewer keys) is judged by the keys it keeps: a window by a cohort key after `as_of` is empty, not 0.

**Declared values**. `"fill": [d, ...]` names dimensions of `by` that declare `values` in the model: the answer is filled as
above, and each declared value of d is taken as found in the data, with every combination of the other keys some row found has
(for another named dimension its declared values too: they cross); where every other key is a named dimension or is filled from
`period` or `cohort` alone, also when nothing is found. So a priority nobody had is a row of 0 incidents. Left out are the declared values
that no row passing the request's conditions can have: each filter on d, and each part of `or` and `and`, is tried on the value, a
condition on another dimension taken to hold. A modifier's condition (`orders@paid`) leaves none out: its measure is 0 there. A value
the data has and the model does not declare keeps its row. Refused: a name not in `by` or without `values`, more than 10 000 combinations of declared
values, a merge of small groups (`min_group`: a value without rows is the smallest group), `candidates`, a feature table over a spine.
Without the list nothing changes: a declared value without rows is no row. (Power BI's "Show items with no data" is asked for per field so,
LookML fills a dimension of listed cases unless `allow_fill: no`; Cube and MetricFlow fill dates only.)

The rows are ordered by the `by` columns, ascending, empty values last. `sort: [column, asc | desc]` (a plain name means
`desc`) orders by a requested measure or dimension first, empty values last in both directions, then by the other `by`
columns. `sort` may be a list of such pairs, no column twice: the first decides, the next where the rows are equal on the
ones before it (empty equal to empty), each in its own direction with empty values last, and then the `by` columns that
`sort` does not name, ascending. `limit` keeps the first rows of that order.

With `totals: true` (a request with `by` only) the answer gets one more column, `is_total`: false in the rows above, and
one more row after them, true, with empty keys and the answer to the same request without `by`, `sort` and `limit`.
So the total covers every key, also those `limit` leaves out, and a trim ranks entities over the whole request in it.
Without `by` there is no cohort date to require and no step of life to be lived through: by a `cohort_` key or a step
of life the total also counts the rows of no cohort (before the anchor) and the steps not lived yet, with a note.

With `subtotals` (a list of dimensions of `by`, none of them the last; true: every one but the last) the answer gets a
**subtotal row** for every key of the same request with `by` cut after each listed dimension D (D and the dimensions
before it): the answer to that request, computed as a request of its own (sections 4–7, filling and merging
included), without `sort`, `limit` and `having`, its other keys empty. So a distinct count, a trim, a nested measure, a
window and a state are counted again over the rows the subtotal covers, never added up from the rows below. For every
dimension that some subtotal row adds up (those after the first listed one) the answer has one more column,
`is_total_<dimension>`: true in the rows where that dimension is added up (the subtotal rows of a dimension before it,
and the totals row), false in the others; `is_total` stays the last column. The rows come in the order of `by` with
each subtotal row after the rows it covers and the totals row last; `sort` orders the rows within each subtotal of the
last listed dimension (by a dimension of `by` before it: that dimension's order; in a list, such a dimension only takes
its direction, its place is the one it has in `by`). With `sort_groups: true` (the first column of `sort` a requested
measure) the groups of every listed dimension D (the rows with the same keys up to D) are ordered by the values that
the measures of `sort`, in their order and directions, have in their subtotal row, empty last, before the values of D; a
dimension of `by` without subtotals keeps the order of its values. `limit` n keeps the rows of the breakdown among the
first n of them in that order; a subtotal row is kept when a row it covers is kept (its value still covers every row
of its group), or, covering no row (`having` dropped them all), when fewer than n rows of the breakdown come before
it; the totals row is always kept. A state read
without a calendar key, `having`, and a breakdown by a `cohort_` key or a step of life that a subtotal adds up behave
in the subtotal rows as in the totals row, with the same notes. Calculations over the answer (below) are computed in
the subtotal rows of a level among the rows of that level.

`subtotals: "cube"` takes the levels over every subset of the keys of `by` instead of along its order, as
SQL's `GROUP BY CUBE` (Gray et al. 1996) and DAX's `SUMMARIZECOLUMNS` with `ROLLUPADDISSUBTOTAL` on every column: a level
of subtotal rows for each subset but the whole (the rows) and the empty one (the totals row, which `totals: true` adds as
before). A list of subsets (`[["channel"], ["country", "status"]]`, SQL's `GROUPING SETS`) takes those levels only; a list
whose subsets are all prefixes of `by` is the subtotals along `by`. Each level is the request by its keys, computed again
as above (a distinct count, a ratio, a trim, a nested measure, a life window and a state are what that request answers,
never sums of the rows below), its other keys empty; with `by: [country, channel]` the rows of a country, its subtotal,
the next country, then a row per channel over every country (the totals by columns of a pivot table), then the totals
row. A key some level adds up has its column `is_total_<dimension>`, true where it is added up, so an empty key that is
the group of rows without a value (flag false) is told from one that is every value (flag true); `is_total` is true only
in the totals row. The order is key by key along `by`: the rows with a value of the key (in its order), then the rows
that add it up; `sort` orders the rows by the last key within the others. `limit` n keeps the rows of the breakdown
among the first n in that order, and a subtotal row while a row it adds up (the same values of the keys it keeps) is
kept, or, adding up no row, when fewer than n rows come before it. At most 30 levels (a cube over 5 keys): each level is
a statement of its own wherever `GROUPING SETS` cannot serve (Oracle and SQL Server, where `GROUPING SETS` gives no totals
row over no rows, and any measure but a plain sum, count, minimum, maximum or average of one scan), and the answer
grows with each (Gray's cube of N keys of C values each has (C + 1)^N rows). Refused with subsets: `sort_groups` (a row of
a cube is in several groups, not nested in one), and `projected(...)`, whose total rows are summed along `by`.

With the model's `min_group` (a condition over measures, `buyers >= 30`), a `by` with a dimension or a stage (the
**merged keys**: not a calendar key, a key of the clock, a cohort key, a step of life, a key of an axis or a part of a date), and a request that reads a fact
the condition's measures are on (a base measure under a requested measure, its formula, guard, `of` or trim, or a
measure of `having`), the answer gets the column `is_other`. The condition is computed for every row of the breakdown
as a request of its measures with the same `by`, filters, `period` and `as_of` (so a row of a group that is
not small keeps its keys, whatever else the filters read: an order's agency under a filter on the customer's
acquisition agency, the same table joined twice; a measure that may add floats rounded to 6 decimal places first,
as a dimension from a measure is, section 1: every part reads the condition); the rows where it is false or empty are **small**. Every instance row
whose key is small takes empty merged keys, keeps its other keys, and goes to the row with `is_other` true of those
other keys (one row when `by` has none), after the rows with false; the instance aggregates there over all those rows (a distinct
count, a median or a nested measure counted again, not added up; a row in several small groups through a bridge once, section 1). A trim leaves out the outliers of each small row
before the merge, as in that row, and a cap scales the rows of each; a row in several small groups is there when one of them keeps it, with the largest of its factors in them. An instance broken down by fewer dimensions (`total`, `ignore`) or a window over dates
is empty in that row, with a note. A nested measure counted by an inner answer (over a formula, per a calendar grain, a
cohort key, a step of life or several keys) merges inside as the answer does: the rows of its inner answer whose key is small take
the empty merged keys and keep `per`, and the measures under it are counted again over them, so a group of the row
`is_other` is a value of `per` over all the small groups of that row (a customer with orders in two small channels is
one group, with the formula over both); a merged key that is a key of `per` too keeps its values inside (per country,
by country: each small country is a group of that row). A measure counted from another anchor, alone or under a nested
measure, is empty in that row, with the note. The totals row is not changed; `"min_group": false` turns the merge off.

**The others** (`others: true`; docs/design/others.md). The answer has the column `is_other` and one more row for everything `limit`
leaves out. The groups are the values of the merged keys (above); the groups **kept** are the first `limit` rows of the request with the merged
keys alone in `by`, without `totals` and filling, a window making no rows (as where small groups are merged), in the order of `sort` (its keys of time
left out, a sum rounded to 6 decimal places first), then of the merged keys, empty last. Where `by` has another key (a month), that request is
read as a subtotal row is, so the groups are chosen over the whole request, the same in every month. The rows of every group not kept go to the row
with `is_other` true of their other keys and are counted there as those of small groups are, a trim's outliers left out in the group's own row
of the breakdown; there is no such row where nothing is left out. An instance broken down by no merged key (`revenue@total`, or by month
and country `revenue@total(country)`) has in that row the value it has in the rows beside it; one by some of the merged keys, a window over dates by
them, a measure counted from another anchor and the calculations over the answer (a rank, computed over the groups kept) are empty there, with a note.
`limit` then cuts no row; the totals row is not changed, and nothing is filled.

**Rounded values** (`round: n` of a measure, n from 0 to 6, docs/design/rounding.md). In every row of an answer, total rows included, the value of a
requested measure with `round` is rounded to n decimal places once it is computed: a half away from zero, told in the value times 10^n rounded to 6 more places, but for a value of 2^52 / 10^n or more (45 trillion with two places), whose places a double does not hold and which stays as it is (1.005 to
two places is 1.01 on every database). It is a double. `sort`, `limit`, `others`, `having` and `rank(x)` of such a measure x read the rounded value. Everything else reads
the value as computed: a formula, a nested measure, a guard, `min_group`, a trim, a dimension from a measure, the other calculations over the rows; so a derived
measure is not made of rounded parts, and a total is counted from the rows, not added up from the values shown. A reference with modifiers rounds as its measure does, `@delta` the
difference of the values as computed; `@share` and `@relative_change` are ratios and are not rounded. An interval's ends are rounded as the value is. A formula of the request
has no `round`: it writes `round(x, 2)`, which gives the same number. A difference, changes, drivers, an experiment and the invariants read every value as computed.
`units: {U: {round: n}}` gives n to every measure of the model without a `round` of its own whose units (section 2) are U alone, every value it reads (a count aside) with a declared unit: not to a count, a price
(U over another unit), nor to a measure of the request.
In a formula (of the model, of the request, of a guard) `round(x, n)` (n a whole number from -15 to 15 written as such, 0 when left out; -3: to thousands) rounds by this very rule, for n
below 0 told in x over 10^-n rounded to 6 places; `floor(x)`, `ceil(x)` and `trunc(x[, n])`, functions of the model's formulas, read x (`trunc`: x times 10^n) rounded to 6 places, so that
`floor(0.29 * 100)` is 29 where the product of the doubles is 28.999999999999996. Each gives a double. In the SQL of a column (a measure's `expr` over rows, a dimension, a `where`) they are the
database's.

With `having` (a measure -> a condition, as in `filters` but on numbers) the answer keeps only the rows where
every condition holds on the measure's value in that row, `is_other` included; an empty value passes only `not` and
`empty: true`. The measure (a reference, with modifiers) need not be requested: it is computed as if it were, and left
out of the answer. A **flag**, a formula whose value is a comparison (`=`, `<>`, `<`, `<=`, `>`, `>=`, `BETWEEN`, `AND`,
`OR`, `NOT`, or another flag), is true, false or empty, a boolean column of the answer; `having` compares it with true
or false (`in`, `not`, `empty`; not `between`), any other measure with numbers. A `payback` has for a value the key it
goes along (below): along a step of life or an axis a step, compared with numbers (`{"between": [null, 5]}`: within 6
months of life, the months 0 to 5); along a date or a cohort the period's first day, compared with dates written `YYYY-MM-DD`
(`{"lt": "2026-04-01"}`: paid back before April), as a date is compared in `filters`; a value of the other kind is refused
(section 8). Rows are dropped after filling and merging and before `sort` and `limit`, so `limit` counts the rows
that are kept. The totals row is the request without `by` and without `having`: it counts the dropped rows too, and a
note says so.

**The totals of the rows shown** (`totals: shown`; docs/design/totals_shown.md). The totals row counts the rows of the answer alone, those
`having` and `limit` keep: of each instance broken down by every key of `by`, the rows whose keys are those of a row shown, all in one row and aggregated
there (a distinct count, a ratio, a median or a nested measure counted again, not added up; a row in several of the rows shown through a bridge once). A
trim leaves out there the outliers it has in the totals row of `totals: true`, ranked over every row of the request, shown or not; the groups of a nested
measure are those with a row left after that, not after the trim of each row shown. An instance with no link to a key of `by` is empty in the rows
shown and in their total, though the totals row of `totals: true`, a request without that key, has its value (0 where it counts nothing). An instance broken
down by no key (`revenue@total`) has the value it has in the rows; one by some of the keys, one that lifts `period` or a filter of the request (`@ignore`), a
window over dates and a measure counted from another anchor are empty, with a note; the calculations over the answer (below) are as in any totals row. With no row shown the row is there, a sum and a count 0. Without `having` and
`limit`, and with `others: true` (the rest is a row shown), it is the totals row of `totals: true`. A note says which rows are counted.

**Points for a chart** (`docs/design/sketches.md`). With `chart: {width: w}`, w a whole number from 1 to 10 000,
the answer is thinned to the rows a line chart w pixels wide needs, after every formula, `having` and total row is computed
and before `sort`. `by` has exactly one key of a date or of the clock (not of a cohort): the axis. A row with a value of
that key is a point; a row that adds it up (the totals row) or has none (rows without a date) is no point and is kept. The
line of a point is its values of the other keys, with the flags of the total rows and `is_other`. Let x be the place of a
point: the days (the hours, the minutes, for a key of the clock) from the first point of the answer, all lines together, to
it, and X the place of the last. The pixel column of a point is floor(w x / X), and w - 1 for the points at X. A line of at
most 4 w points is kept whole. Of another line, in each pixel column: its first and its last point, whatever their values;
and for each column of values the answer shows (every measure, and the low and the high end of an interval), the point with
the smallest and the one with the largest value that is not empty, the first along the axis of equal ones (false is below
true). So at most 2 + 2 n points a column for n columns of values, and every value is one the answer had: nothing is
averaged. A line drawn between the kept points covers the pixels the line between all points covers, where no column has an
empty value between two others; such a break is narrower than a pixel, and the picture may differ in that column: the
break may be closed, and where the empty point is kept (another measure has its largest value there) pixels may be lost: of 9, 5, empty, 1, 2 in
one column 9, empty, 1, 2 are kept, and nothing is drawn from 9 down to 5. A break that a column begins or ends with is
kept, by an empty point. The column `chart_rows`, after the other columns and before the flags of the total rows, is
the number of rows the answer had, the same in each row; the note `CHART_POINTS` says it too. `sort` orders the rows kept.
Refused with `limit` and `candidates` (a line with its rows cut is another line) and with `sort_groups`.

**Calculations over the answer** in a formula take the formula's value x in every row of the answer (after filling and
merging, before `having`, `sort` and `limit`). Let A be the finest step of life of `by`, or the finest key of an axis, wherever it stands
(`by: [cohort_month, life_week]` goes along the weeks of life of each cohort, `by: [month, course_week]` along the weeks of
the course in each month; with both, or keys of two axes, the finest of the steps of the life or the axis whose key stands first, and the others are other keys), else the finest calendar key of the rows' date (hour and minute too), else the finest `cohort_` key: the one no other key of `by`
tells, in whatever order they stand. A key that A **tells** (every period of A has one value of it: a month its quarter, its year and its number in the year, a
day its week, an hour its day; a month of life, 30 days, its quarter of life, 90) is a **label** of A and no key of its own here: "the other keys" below, and of every calculation of this section, are those of
`by` but A and its labels, so `running(x)` by `[year, month]`, by `[month, year]` and by `month` have the same values. A restart is asked by name: `running(x, year)`. Two keys of the date that cut
each other (week and month) leave no A: refused, but for `rank` and `shrunk`, which go within the values of both; in a subtotal level that keeps just such two,
empty with a note. **Two steps of one life** are judged the same way. Counted in days (steps of n days, brackets of days), one tells the other when none of its steps has days
of two steps of the other: the month its quarter, the day every other, a bracket 0-29 the month 0; not the week its month (the week 4 is the days 28 to 34), so these two cut
each other. By the calendar, `life_calendar_month` tells the quarter and the year (and `life_calendar_quarter` the year) only beside a `cohort_` key whose periods each lie in one month (quarter):
the month 1 of a life that starts in January is in its quarter 0, of one that starts in March in its quarter 1; without such a key they cut each other. A step counted in days and
one by the calendar cut each other. Of the keys of one axis the day tells the week; the hour, counted from a moment, tells neither. A calendar key and a part of the same date that numbers the finer periods inside
it **tell the finer period together**, when no period of the key has two of them with one number: `month_of_year` by year or quarter (fiscal ones too) the month, `day_of_month` by month or week and
`day_of_week` by week the day, `hour_of_day` by day the hour; so do `year`, `month_of_year` and `day_of_month` the day. That period is a key of `by` for the rule above, so by
`[year, month_of_year]` everything is as by `[year, month]`: December 2025 is followed by January 2026, `running(x, year)` starts again, and a row is whole when that month is (the same month a year before is
`x@shift(-1, year)`; the average of a month number over the years a nested measure per `year`). A forecast goes along that period too (below). A part that tells no period so (`day_of_week` by month,
`day_of_month` by year) is another key: the Mondays of one month are followed by the Mondays of the next, and the note `SERIES_PER_PART` says so. In the inner answer of a nested measure the calculations of this paragraph but `rank` are refused under a
window over dates written on that measure, under a shift that cuts the periods of `per`, and where `by` has a step of life and `per` a calendar key. `running(x)`: the sum of the non-empty x of the rows with the same other keys and A up to
this row's (empty while all of them are); `first(x)`: x of the row with the same other keys and the smallest A;
`previous(x)` and `next(x)`: x of the row with the same other keys and the largest A below this row's (the smallest
above it), empty when there is none (so with filling, the period before; with `"fill": false`, the last one with a
row); these are refused without A. With keys K1... of `by` after x (`running(x, K1, ...)`, `first`, `previous`, `next`), "the
same other keys" is the same K1... instead, and rows are ordered by A, then by the other keys as they stand in `by`, empty
last; A among the K is refused. `previous(x, n)`, `next(x, n)`: x of the n-th row before (after) in that order, n from 1
to 1000. `rank(x)`: 1 + the number of rows with the same A (all rows without A, or when `by` holds A and its labels alone: `[month]`, `[quarter, month]`, `[day, day_of_week]`)
whose x is larger; empty where x is. The place of a month in its quarter is `rank(x, quarter)`. `rank(x, all)`: the same among all
rows, whatever A is; not with a key beside it (refused). `rank(x, K1, ...)`: the same among the rows with the same values
of the keys K1... of `by`; a name that is not a key of `by` is refused. Equal values share a rank and the next one counts
them (1, 1, 3). A row `fill` adds is a row: a sum of 0 there is ranked as 0; an empty x has no rank and counts for none. `payback(x, t)`: the smallest A (a step of life or an axis from 0: a payback on the anchor day is day 0) among the rows
with the same other keys whose `running(x)` ≥ t of that row, both non-empty; the same in each of those rows, empty when
there is none; refused without A, along a key of the clock, and when x holds one of these functions (t may). In the subtotal rows that add up the
step of life or the axis A is (`by: [month, account_week]`, the rows by month), A would be a date where the other rows
have a step: payback is empty there, with a note, as one column has one type. `complete(x)`: true when the
row is complete (section 4) for every life-window instance x reads (true without one), in every row, the totals row
too. `lived(x, w)`: the share of the row's cohort, counted by w, that has lived the life window of x by
`as_of`: w read with the life window of x (the longest one x reads, the one `complete(x)` waits for last) over w read
without life windows, so `lived(arpu@D30, new_customers)` is `new_customers@D30 / nullif(new_customers, 0)` (empty
where the denominator is 0 or empty, and where no day of the cohort is old enough yet, section 4): 1 in a row all of whose cohort lived the window, a fraction where a part has;
Amplitude's "n of N users". Only the life windows of x are read, not its other modifiers (a shift, a window over dates,
an anchor or a comparison on x is refused, and a filter modifier of x is not w's): the cohort is w's, as `average`'s
weight is. The word is written out when the formula is read: the references of w take the window of x (or lose their
own), and the formula is that division, so a modifier on the measure it is part of goes down to its base measures.
`average(x)` and `average(x, w)`: let C be the `cohort_` keys of `by`, else its calendar keys (refused without
one); the average of x, or the sum of x × w over the sum of w, over the rows with the same other keys (every key of C and the labels it tells
dropped: by `cohort_month` and `cohort_week` at once, over the cells of both keys) where x
(and w) are non-empty and `complete(x)` is true: the bottom row of a triangle, Amplitude's and Mixpanel's average over
the complete cohorts weighted by their size. A row is **whole** for an instance when every day it counts there is
known, and it counts every day of the row. For an instance with a life window: the row is complete (section 4). For
another: each calendar key of the row it is counted by names a period that ends on or before the instance's last day
counted, which is the end of `period` (none with `@ignore(period)`), not after its last day known (section 2: `as_of`,
or its fact's last day of data; none for a fact dated ahead), and that does not start before `period` does (a window and a state read the days
before it: their first period is whole); for an instance shifted forward, the period it reads there ends by its last
day known too (the row of February that shows March is not whole in the middle of March), for a nested measure and
one of another anchor as for any other. A row is whole for x when it is whole for every instance x reads. `forecast(x, n, M, ...)`: A must be a
calendar key of the rows' dates (refused otherwise, with a part of a date in `by` that A does not tell, as `day_of_week` by month, without `period`, with `"fill": false` and with merged small
groups); let D be the earliest last day counted of the instances x reads (for a life window: the last cohort
day old enough for it, not after the end of `period` and `cohort`; without an instance: the end of `period`, not
after `as_of`; for a plan that ignores `period` its end), F the period of A that holds the day after D (the first one that is not whole) and P the n periods of A
from F; when `period` ends before the last day of P, `fill` adds the rows of the periods of A up to that day (a note
says so), but `period` stays as it is: every measure (x too) counts the days of `period` only, so it has the value it
has without the forecast, and in an added row it is empty; one that ignores `period` (`@ignore(period)`) has the value of
its rows there, whatever its anchor. Of the rows added past `period`, only those in the P of one
of the request's forecasts are rows of the answer (two forecasts of different lengths: the rows of the longer). For the rows with the same other keys in the order of A, the
values fitted are the non-empty x of the rows before F where x is whole (the first month of a `period` that starts on
the 15th is not): in rows before F the value is x, in rows of P an estimate, in the others empty. `forecast_low` and
`forecast_high`, of every method, have values in the rows of P only: empty in the rows fitted too. So a forecast starts
after the last day counted, not after `as_of`: with `period` ending in February as of 30 April it starts in March, as
of 10 April over orders loaded up to 9 March it starts in March too, and over `revenue@D30` as of 30 April it starts
in April, whose cohorts have not lived 30 days (Tableau and Power BI leave the last, partial periods out: "ignore
last"). `moving, k`: the average of the last k values fitted (of all of them when there are fewer); `smooth, α` (0 < α < 1): ℓ1 = y1,
ℓt = α yt + (1 − α) ℓ(t−1), the last ℓ; `holt, α, β`: ℓ2 = y2, b2 = y2 − y1, ℓt = α yt + (1 − α)(ℓ(t−1) + b(t−1)),
bt = β(ℓt − ℓ(t−1)) + (1 − β) b(t−1), at the h-th period of P the last ℓ + h × the last b (two values needed); `linear`:
with u the place of a row among the rows of its series (1, 2, ...), the least-squares line of the values fitted over
their places at the row's place (two values needed). `forecast_low(x, n, linear[, c])` and `forecast_high`: in the rows
of P that line ∓ t · s · √(1 + 1/m + (u − ū)² / Σ(u − ū)²), with m values fitted (three needed), s² the sum of the
squared residuals over m − 2 and t the quantile (1 + c) / 2 of Student's t with m − 2 degrees of freedom, c = 0.95 by
default (0.8, 0.9, 0.99); empty elsewhere. `winters, α, β, γ` (additive) and `winters_mul, α, β, γ` (multiplicative)
along a key of grain g with season m (a day 7, a week 52, a month 12, a quarter 4; a year refused), over every period
of the series from the first with a value: refused unless P is preceded by at least 2m periods of `period`; ℓm the
mean of y1..ym, bm = (Σ y(m+1)..y(2m) − Σ y1..ym) / m², si = yi − ℓm (yi / ℓm), then for t > m: ℓt = α(yt − s(t−m)) +
(1 − α)(ℓ(t−1) + b(t−1)), bt as Holt's, st = γ(yt − ℓ(t−1) − b(t−1)) + (1 − γ)s(t−m) (multiplicative: yt / s(t−m),
yt / (ℓ(t−1) + b(t−1))), at the h-th period of P ℓ + h b plus (times) s of the last season at h's place in it; an empty
value (and in `winters_mul` a value ≤ 0) makes the series' estimate empty. These first states are the simple formulas
above, not least-squares estimates: estimated initial states (Hyndman et al. 2008) were measured on 8 to 60 point series
and not built (`docs/design/forecasts.md`, "Estimated initial states: measured, not built"), because their
narrower intervals lost coverage. `auto` in place of the factors: each series
runs every set of 0.1, 0.2, ..., 0.9 (`winters`: γ ≤ 1 − α), its one-step errors et = yt − ŷt from the first period
after the first state, and keeps the set with the smallest Σ et² compared as round(Σ et² / the series' largest, 9),
ties to the smaller α, β, γ; a request with such a measure M gets the columns `M__alpha` (`__beta`, `__gamma`) after
the interval columns, each row the factors of its series (empty in the total rows), and `engine.run` the note
`FORECAST_FACTORS`; two in one measure refused. `forecast_low(x, n, M, ...[, c])` and `forecast_high` for M smooth,
holt, winters: the estimate ∓ z · √(σ² v_h), z the normal quantile (1 + c) / 2, σ² = Σ et² / the number of errors,
v_h = 1 + α²(h − 1) (smooth), 1 + (h − 1)(α² + αβ'h + β'²h(2h − 1)/6) with β' = αβ (holt), that plus γk(2α + γ +
β'm(k + 1)), k = ⌊(h − 1)/m⌋ (winters); for winters_mul the estimate ∓ z · √v_h of ETS(M,A,M), y = (ℓ + b) s (1 + ε), with q the mean
of (yt/ŷt − 1)² (empty when some ŷt ≤ 0): with X = ℓ + b and T = b after the periods before the h-th, each times what the
season of the h-th's place gained since the last state, v_h = s² ((1 + q) E[X²] − E[X]²), the moments carried from X = ℓ +
b, T = b a period at a time by X ← (X(1 + (α + β')ε) + T) w, T ← (T + β'εX) w, w = 1 + γε at the periods of the same place
in the season and 1 at the others, E ε = E ε³ = 0, E ε² = q, E ε⁴ = 3q²; refused for moving. `season, auto` after the
factors of winters, winters_mul, snaive or linear_season (along any key of dates, a year too): m of each series is the one of
1, 2, ..., min(60, ⌊W/3⌋) with the smallest round(N ln s_m + N (m + 1) ln N / (N − m − 3), 9), ties to the smaller, W the whole
periods of `period` before P (six at least, else refused), N the values fitted, s_m = max(round(SSE_m / Σ(y − ȳ)², 9),
10⁻⁹), SSE_m the residuals of `linear_season`'s least squares with that m (m = 1: `linear`'s); a length is tried where 3m is
at most the rows from the first value to the last, every place has a value and N > m + 3; m = 1 where none can be tried or
Σ(y − ȳ)² ≤ N (10⁻⁹ max|y|)². With m = 1 no season is found: snaive is the value of the row before F, linear_season is
linear, winters is holt (from the same y1, y2) and winters_mul holt with those relative errors; a backtest finds m again on the
rows before F'. The column `M__season` (after `M__alpha` ...): m, empty for 1; the note `FORECAST_SEASON`. With yT the last value fitted, at place
uT, h = u − uT the periods from it to the row: `naive`: yT, bounds ∓ z σ √h, σ² = Σ dt² / their number, dt = yt −
y(t−1) over the neighbouring rows that both have a value; `drift`: yT + h c, c = (yT − y1) / (uT − u1), bounds ∓ z σ
√(h(1 + h / (uT − u1))), σ² = Σ (dt − c)² over their number less one (two values needed). `snaive` along a key with
season m (as winters; refused unless P is preceded by at least m periods of `period`): at the h-th period of P the
value of the row (h − 1) mod m + 1 places into the last m rows before F (empty where that value is), bounds ∓ z σ
√(⌊(h − 1)/m⌋ + 1), σ² = Σ (yt − y(t−m))² over the pairs of rows m apart that both have a value, over their number.
`linear_season` (season m, at least 2m periods): with p(u) = (u − 1) mod m, the least squares of the values over b u
+ a_p(u), a_p for each place in the season that has values: b = Σ (u − ū_p)(y − ȳ_p) / Σ (u − ū_p)² (ū_p, ȳ_p the mean
place and value of the row's place in the season), the estimate ȳ_p + b (u − ū_p) (empty where its place has no value),
bounds ∓ t s √(1 + 1/N_p + (u − ū_p)² / Σ (u − ū_p)²), N_p the values at the row's place, s² = Σ (y − ȳ_p − b (u −
ū_p))² / (N − q − 1), N the values fitted, q the places with values, t Student's with N − q − 1 degrees of freedom. `log_linear`: exp of the `linear` line (and its bounds) of ln y,
empty when a value fitted is ≤ 0 or the line passes 700. `theta, α`: the last ℓ of `smooth` plus b/2 (h − 1 + (1 − (1
− α)^m) / α), b the slope of the `linear` line, m the values fitted (two needed), h the h-th period of P; bounds those
of smooth around it. `croston, α` and `croston_sba, α`: over the values fitted y1..ym, those other than 0 (rounded to 9
places) z1..zk at their places q1..qk (q0 = 0): simple smoothing (ℓ1 = the first) of z and of g_i = q_i − q(i−1), the
ratio of the two last levels, times 1 − α/2 for croston_sba; no bounds (refused). `croston, auto` and `croston_sba, auto`:
a factor for each smoothing, α of z and β of g, each the one of 0.10, 0.11, ..., 0.30 whose Σ et² over its own values is
the smallest (compared as `auto`'s above, ties to the smaller; with one value every sum is 0: 0.10), the correction 1 −
β/2 (it is of the smoothing of g), the columns `M__alpha`, `M__beta`. `damped, α, β, φ` (0 < φ < 1): as
holt with ℓt = α yt + (1 − α)(ℓ(t−1) + φ b(t−1)), bt = β(ℓt − ℓ(t−1)) + (1 − β) φ b(t−1), at the h-th period ℓ + (φ +
... + φ^h) b; bounds ∓ z √(σ² v_h), v_h = 1 + Σ_(j=1)^(h−1) (α + β'(φ + ... + φ^j))², β' = αβ; with `auto` φ among 0.8,
0.85, 0.9, 0.95, 0.98 (the column `M__phi`), α and β as holt's, ties to the smaller α, β, φ; `theta, auto` chooses α as
smooth does. `backtest_mae(x, h, M, ...)`, `backtest_mase`, `backtest_mape` (refused as forecast is): with F
moved back h periods of A to F' (the first period held out), the forecast of M fitted on the rows before F' (its season
counted before F') gives ŷ in the h rows from F'; with y the whole non-empty x of those rows before F, e = y − ŷ where
both have values: MAE = mean |e|; MASE = MAE / the mean |yt − y(t−1)| over the neighbouring rows before F' that both have
a value; MAPE = the mean |e / y|, empty when one of those y is 0 (to 9 places); each the same in every row of the series
(empty with no pair), and no row added or flagged. `backtest_*(x, h, M, ..., folds, k)` (2 ≤ k ≤ 20): the mean of k such
errors, the i-th with F moved back (i − 1)h periods of A (so its rows held out end where those of the (i − 1)-th begin, and M is
fitted, its factors chosen and MASE's steps taken, on every row before them); empty when one of the k is; refused when
no more than kh whole periods of `period` precede as_of's first period forecast. `forecast(x, n, auto)` (`forecast_low(x, n, auto[, c])`,
`forecast_high`): with W the whole periods of `period` before as_of's first period forecast, h = min(n, ⌊W/2⌋) (refused
when 0), the candidates naive, snaive, drift, linear, log_linear, linear_season in that order, those with a season
leaving every series when A has none or fewer than m (snaive), 2m (linear_season) periods of `period` precede F'; for
each series and candidate c, ŷc the estimates of the h rows from F' (as backtest_mae's) and of the n rows of P (as
forecast's); c runs on the series when some y of the rows held out exists, ŷc exists wherever such a y does, and its
estimate of every row of P exists; r_c = round(MAE_c / S, 9), S = the largest |x| of the whole non-empty rows before F
(1 when 0), r_c = 10¹² when MAE_c ≥ 10¹² S; the value (a bound) is that of the c that runs with the smallest r_c, the
first of the order among equals; none: empty in P (x itself before F). `forecast(x, n, auto, smoothing)` (and the bounds):
smooth, holt, damped and winters after those six in the order, each with `auto` factors, chosen on the rows before F' for
ŷ held out and on those before F for the forecast; the columns `M__method`, then `M__alpha`, `M__beta`, `M__gamma`,
`M__phi` of c (empty where c has no such factor). A request with such a measure M gets the column
`M__method` (c's name; empty where none runs and in the total rows) and `engine.run` the note `FORECAST_METHOD`;
`backtest_*(x, h, auto)` is refused. The answer gets the column `is_forecast` after the measures: true in the rows
of P of one of the request's forecasts, false in the others and in the total rows. `zscore(x, n)` (2 ≤ n ≤ 1000):
x of a row that is not whole for x (above) counts as empty here: a part of a period is not scored, and makes the
scores that would read it empty (whole is asked of the periods of A alone, here and for a forecast: July is whole in a year that is not). Let W be the x of the n rows before this one among the rows with the same other keys in the order of A (refused
without A); when there are n such rows, x and every value of W are non-empty and W's largest value is above its
smallest, (x − mean(W)) / s(W), s the sample standard deviation (n − 1); else empty. `zscore(x, n, mad)`: when there
are n such rows and x and W are non-empty, (x − median(W)) / (1.4826 · median(|w − median(W)|)), empty where that
deviation is 0; the medians interpolated (PERCENTILE_CONT). `anomaly(x, n, k[, mad])` (k > 0): |zscore|, rounded to 9 places, > k where the
score is non-empty, else empty; a flag (a score equal to k is not beyond it); `anomaly(x, n, k[, mad], above)`: zscore > k, `below`: zscore < −k, rounded and
empty the same. Let c be mean(W) (with `mad`: median(W)) and d be s(W) (with `mad`: 1.4826 · median(|w − median(W)|));
where the zscore of the same n (and `mad`) is non-empty, `expected(x, n[, mad])` is c, `expected_low(x, n, k[, mad])`
c − k · d and `expected_high` c + k · d, else empty: the band of the flag, which is true exactly where x
is outside it (to those 9 places). `survival(x)`, `survival(x, n)` and `projected(x)`: let L be the finest step of
life of `by` (as A above; refused where two cut each other) and C its finest `cohort_` key (of two that cut each other the first; refused without either), the other keys but the labels of C and of L O; a row is **known** for x when
its cell is lived (below), `complete(x)` is true and x is non-empty. Along the rows of one value of C and O ordered by L,
the value before a row is x of the row before, or, in the first row, n (survival with n), x itself (survival without
n), none (projected). The share of a step s (for one value of O) is the sum of x over the known rows at s whose value
before is non-empty, over the sum of those values before (empty with none, or a sum of 0). `survival` in a row at step
t is the product of the shares of the steps up to t that rows of the same O have: 0 when one is 0, else empty when one
is empty. With `projected(x)` in a request (refused with a merge of small groups and `"fill": false`),
filling adds, for every value of C whose period has lived the first step, the rows of every step up to the largest
found (with `projected(x, tail, n)`, n steps more: the request's one n, 1 to 100; refused for a step of brackets), also those it has not lived (the cell's period end, as for the lived cells, plus the step's last day of life,
after `as_of`), and the column `is_estimate` after the measures is true in them, with a note (`PROJECTED`); a
request never has both `is_estimate` and `is_forecast`: a forecast goes along a date, and a step of life in `by` comes
before any date. In those rows every
instance is empty, and so is every calculation but `survival` and `projected`. `projected(x)` is x in a row whose cell
is lived; in another, let a be the last step of the same C and O with a known row: x there times the product of the
shares of the steps after a up to the row's, 0 when x there or a share is 0, else empty when a share is empty or there
is no a. In a subtotal level that adds L up `survival` is empty, with a note, another key of time in it or not. Without a step of life in `by`, L is its key of an
axis, refused unless its `since` is the anchor in use, with `period`, `"fill": false`, a merge of small groups, a second key of an axis, and an x (or
n) with a shift, `@same_entities`, `@before`, `@after`, a window over dates or counted by an inner statement: the cell of
step k is lived when the last day of C + n k + n − 1 is not after as_of (n the days of the unit), by hours when k + 1 ≤ 24 (as_of −
the last day of C), k + 2 in a model with `zoned` columns; filling adds, for every C, each lived step from the smallest found, or 0, to the largest. `survival_low(x[, n][, c])` and `survival_high`: where survival is 0, 0; else empty
unless every share up to t is non-empty, above 0 and at most 1; with S the curve and V the sum over those steps of
d / (n (n − d)), n the sum of the values before and n − d the sum of x (Greenwood), S where V = 0 or S = 1, else
S^exp(±z √V / −ln S) (the log(−log) band: + for low), z the normal quantile (1 + c) / 2, c = 0.95 by default (0.8,
0.9, 0.99). `projected_low(x[, c])` and `projected_high`: empty in a row whose cell is lived; in another, with a and
the estimate E as for projected, empty unless x at a is above 0 and every share after a up to the row's is non-empty,
above 0 and has σ²: the sum over the known rows of a step whose value before p is non-empty of (x − f p)² / p, over
their number less one (f the step's share; empty when a p is not above 0), and for a step with one such row Mack's
min(σ1⁴ / σ2², σ1², σ2²) of the two steps before it (min(σ1², σ2²) when σ2² is 0; empty without both); then E ∓ z √(E²
Σ σ²_s / f_s² (1 / Ĉ_(s−1) + 1 / P_s)) over those steps s, Ĉ_(s−1) the estimate at the step before s (x at a for the
first), P_s the sum of the values before at s (Mack, 1993). The tail: with `projected(x, tail, n)`, for one
value of O let T be the last step with a share, m the last whose share rounded to 12 places is above 1, and
(α, β) the least-squares line of ln(f − 1) over the step through the steps whose share is above 1; the share of a step
t > T is 1 when the shares at T − 1 and T multiply, rounded to 9 places, to at most 1.0001; else empty with fewer than
two such steps, when α + β (m + k) is above 0 for some k in 1 .. 100, or when Σ_(k=1..100) ln(1 + e^(α + β (m + k)))
rounded to 9 places is above 0.693147181 (ChainLadder's tail factor above 2); else 1 + e^(α + β (m + t − T)), empty
when that exponent is above 0; projected(x) multiplies by those shares as by the others. `projected_low(x, tail, n[, c])` and
`projected_high` take them too, with σ_t = e^(α' + β' (m + t − T)) and e_t = e^(α'' + β'' (m + t − T)) in place of σ_t and σ_t / √P_t
(so σ²_t / (f_t² P_t) is e_t² / f_t²), the least-squares lines of ln σ and of ln(σ / √P) over the steps whose σ / (f √P) rounded to 12
places is above 0; both 0 where the share is 1 by the rule above, empty with fewer than two such steps. A bound without
`tail` has no share past T and is empty there. In a row of total rows (`totals`, `subtotals`) whose level keeps the
keys K, a formula that holds projected calls and otherwise only numbers and functions of them (refused when it reads a
measure or another calculation outside them, next to `rank(..., all_levels)`, or with `having` on a measure not in
`measures`) is that formula over, for each call, the sum of its values over the rows of the breakdown with the row's
values of K (before `having` and `limit`), empty when one of those rows has `is_estimate` true and the call's value
empty; `is_estimate` there is true when one of those rows' is; a level with values of K that no row of its own has gets
a row of them (its other measures empty). A bound there, over those rows R, with v the
estimate (x where lived), e its squared error as above (0 where lived), a the last step of its C known for x, t its step,
D_s = σ²_s / (f_s² P_s), is the sum of v ∓ z √(Σ_R e + Σ over pairs of rows of R with the same O of 2 v_i v_j w_ij),
w_ij = Σ_(s = max(a_i, a_j)+1 .. min(t_i, t_j)) D_s for two values of C, and e / v² of the one with the smaller t for two rows
of one value of C (0 where that is lived); empty when a row of R has `is_estimate` and an empty e or v. With K holding L
every t is one and this is Mack's error of a total; across steps it is his model's, to the same first
order, which no paper or tool we know writes out (docs/design/survival.md). `shrunk(x, n, K1, ...)`, `shrunk(x, n, all)`: the groups are the rows with the same values of K1... (named: refused unless in `by`; not named: of the date or step a rank goes within, and every row when it tells every other key of `by`; with `all`, not beside a key, every row of the answer, of a subtotal level the rows of that level; in a subtotal level, without the key it adds up) where n > 0, x empty there counting as 0; over them X = Σx, N = Σn, m = X / N, G their number, S = Σ n (x / n − m)², ρ = (S / (m (1 − m)) − (G − 1)) / (N − Σn² / N − (G − 1)) kept within [0, 1]; the value is (ρ x + (1 − ρ) m) / (ρ n + 1 − ρ) (the mean of the beta-binomial posterior with the prior Beta(m (1/ρ − 1), (1 − m)(1/ρ − 1)): m at ρ = 0, x / n at ρ = 1), x / n where m (1 − m) = 0, empty where n is not above 0, G < 2, the denominator of ρ is not above 0 or m is outside [0, 1]. With `intervals` at level L (either method, not `sample`), a measure whose formula is shrunk(x, n) has a credible interval with the prior's own error counted (docs/design/noise.md, steps 9, 14 and 22: averaged over ρ, not to first order around its estimate): with T = S / (m (1 − m)) (0 at least), n0 = (N − Σn² / N) / (G − 1) and u = ln(1 + (n0 − 1) ρ) between 0 and ln n0, the density f(u) ∝ exp(−u (G − 2) / 2 − T e^(−u) / 2) (T over the spread is chi-squared with G − 1 degrees; the prior c^(−1/2) dc of c = e^u), summed on 60 points; given ρ, D = ρ n + 1 − ρ, μ(ρ) = (ρ x + (1 − ρ) m) / D and V(ρ) = μ (1 − μ) ρ / (ρ n + 1) + ((1 − ρ) / D)² · m (1 − m)(N (1 − ρ) + ρ Σn²) / N² (the posterior Beta's variance plus the pooled rate's error); over f, μ = E μ(ρ) and V = E[V(ρ) + μ(ρ)²] − μ²; the quantiles at (1 − L) / 2 and (1 + L) / 2 of Beta(μ t, (1 − μ) t), t = μ (1 − μ) / V − 1, computed on a grid of 1000 points in the logit, both grids together within 2e-4 of the exact quantiles; 0 and 1 where t ≤ 0; an end the shrunk value is beyond is moved to that value. Where m (1 − m) = 0, μ = (X + 1/2) / (N + 1) and V = μ (1 − μ) / (N + 2) (Jeffreys' posterior of one rate). A formula of one shrunk(x, n) and numbers under +, −, *, / has the formula at the interval's two ends, the smaller low (empty in a row where a denominator holding the rate is not of one sign at both ends). A formula y = a p1 + b p2 + k of two shrunk rates and numbers (a rate's `@delta` against its own shifted value too) has y ∓ √(d1² + d2² + 2 r d1 d2), d_i the distance from the term's value to its own interval's end on that side (Zou and Donner 2008), r = 0 for rates of different n and, for two rates of the same n (their SQL the same), the furthest correlation of two outcomes of one trial that widens it: √(min(o, 1 / o)), o = p1 p2 / ((1 − p1)(1 − p2)) where a b < 0, with 1 − p2 for p2 where a b > 0. A formula with a shrunk beside a measure, a product or a ratio of two, three of them or a function has none. In the row `is_other` they are
empty; in the totals row a rank is 1 (it is the one row of its level) and the others are empty, with a note.
`rank(x, K1, ..., all_levels)`, the whole formula, ranks the rows of every level at once (the rows of the breakdown, the
subtotal rows and the totals row) among those with the same values of K1... A row of a level that adds K1 up ranks
among the rows that add it up, not with the rows of the breakdown whose K1 is empty (an item without a category is
not a total): SQL's `rank()` over a `GROUP BY ROLLUP` partitioned by the key and by its `GROUPING()`. A level that keeps K1 ranks with K1's other rows (a category's subtotal with its items); without
keys every row of every level is ranked together. The row `is_other` has no rank and counts for none, as with any calculation. `having` on it keeps or drops rows of every level (and it must be
requested), and it is computed before `limit` cuts the rows: a row's rank does not depend on `limit`. Without
subtotals and totals it is `rank(x, K1, ...)` (`rank(x, all, all_levels)`: `rank(x, all)`). In the subtotal rows of a level they are computed over the
rows of that level alone, its keys standing as in `by`; a rank leaves out of its keys the level's last dimension (and
those the level adds up), so a subtotal row ranks among the other values of that dimension with the same keys before
it; the others are empty, with a note, in a level whose keys have no A.
`running` and `payback` add up the values of the rows, so they mean "so far" only for a measure that adds up along the key: a sum or a
count, and sums and differences of them (a product with a number too). For a distinct count, a state (a stock read on a day), a ratio or
a formula that is not a sum or a difference of sums, a median or a quantile, the sum of the rows' values is not the measure over the rows
so far (twelve monthly buyers add up to more than the customers there are: Lenz and Shoshani 1997, a stock is not summed over time; Simon and
Amann 2021, the aggregation function of an attribute along a dimension). The answer is computed as written, with the note
`RUNNING_NOT_ADDITIVE`, which names the measure that is: `x@to_date` (a window over dates up to each row's last day), for a ratio the
formula over each measure's `@to_date` (`revenue@to_date / orders@to_date`). Which measures add up is read from the model, not from names:
a base measure with `agg: sum` or `count`, not a state, not a nested measure, in a formula of `+`, `-` and numbers.
Adding a stock up along a date or a step of life is refused (`kind`), so for a state the note is left for `running` along a cohort.

`elapsed(K)` and `elapsed(x, K)`, K a calendar key of `by`: the share of the row's period of K gone by
`as_of`, a number in [0, 1], 0 where the period starts after `as_of`, 1 where it ends on or before it; in the period of
`as_of`, from its first day F to its last L: (`as_of` − F + 1) / (L − F + 1) evenly by day (Power BI's "% of the month
elapsed"), or by the profile of x a year back, `x@shift(-n, K)` / `x@parallel(-n, K)` with n the periods of K in a year
(12 months, 4 quarters, 52 weeks, 1 year, the fiscal and retail ones as theirs): x over the days F..`as_of` moved a year
back over x of that whole period a year back (DAX Patterns' budget allocated by the previous year's sales), empty where
that whole is 0 or empty; a modifier on x goes down to its measures. The plan to date is `plan * elapsed(...)`, the share
of the plan done `actual / plan`, the pace `actual / (plan * elapsed(...))` (1: on plan), the period's end at the current
pace `actual / elapsed(...)` (empty where nothing of the period is gone). Spread over the row's period as one amount: by
quarter a quarter's plan is spread over the quarter, so break down by the plan's own period to spread each one by itself
(docs/design/plan-and-pace.md). Refused: K not a calendar key of `by`; a profile by `day` (a day is gone or not) or by a
retail month or quarter (no `parallel` there); x holding a calculation over the rows; a `period` that starts inside a
period of K, or ends inside one before `as_of`, or ends inside one while the request reads a fact dated ahead (its rows
after the end of `period` would be left out of the row: "this month" with a monthly plan is refused, with whole months
it is not). Empty in a row of total rows without K, with a note.

`streak(c)` and `current_streak(c)` (docs/design/streaks.md), c a condition over measures (refused when it is not true or false; it may
hold `running`, `first`, `previous`, `next`, `rank`, `average`, `complete`, `elapsed`). They go along P, the finest step of life or key of an axis of `by` (A above), else the
calendar key of the rows' dates, else the `cohort_` key; of several calendar keys the one whose period tells the others (by year and month the month;
refused when none does, as week and month). A series is the rows with the same values of the other keys, but those P tells: a run goes on over New Year. Of
a row, c is **unknown** when it is empty or when the row's period of P is not whole for a measure c reads (as above, asked of P alone); the row without a value of P is
unknown. `streak(c)` in a row where c is true is n, the largest number such that c is true in the rows of this period and the n − 1 periods of P
before it, one after another in the calendar (steps of life: n − 1 steps; of brackets, each ending the day before the next one starts); 0 where c is false; empty where it is unknown. So a period that has no row, and one where c is unknown, end a run,
and only the rows of the answer are read: a run that began before `period` is counted from its start (the note `STREAK_FROM_PERIOD`).
`current_streak(c)` (P a calendar key of the rows' dates) is the same number in every row of the series: `streak(c)` in the row of the last
period of P that is whole for every measure c reads (the one before F of `forecast`, above); 0 when the series has no row there (empty when it has
rows of whole periods and c is unknown in all of them: a measure without a link to the breakdown), empty in every row when that period starts
before `period` does (no period of the answer is over). In the inner answer of a nested measure both follow the
same rule, so `{agg: max, of: <streak(c)>, per: month}` is the longest run, by quarter the longest reached in the quarter, with the months before it.
Both are empty in the totals row and in subtotal rows without P. Refused: a key of the clock instead of P; a step of life in `by` where `per` names a
calendar key; a window over dates on the nested measure; a shift that cuts or merges the periods of `per` (over groups of days
counted without the shift, only `current_streak`); `current_streak` of a measure shifted forward.

In each answer row, an instance's value aggregates its rows with that key:

| agg | value | with no rows |
|---|---|---|
| `sum` | sum of `expr` over rows where it is not empty; empty when every row's `expr` is empty | 0 |
| `count` | number of rows; with `expr`, rows where it is not empty | 0 |
| `count_distinct` | number of different non-empty values of `expr` | 0 |
| `min`, `max`, `avg` | over non-empty values of `expr`; a floating NaN is above every number, as DuckDB and PostgreSQL order it: `max` of 1 and NaN is NaN, `min` is 1 (NaN when every value is NaN) | empty |
| `median` | the interpolated quantile 0.5 of the non-empty values of `expr` (PERCENTILE_CONT), a DOUBLE: a DECIMAL column is cast first, so every database gives the same last places | empty |
| `quantile(q)` | the interpolated quantile q (0 < q < 1) of the non-empty values, as `median` | empty |
| `stddev` | the sample standard deviation of the non-empty values; empty with fewer than two | empty |

A sum tells "nothing happened" from "not known": a key with no rows of the instance has 0 (no orders, no tips), a key
whose rows all have an empty `expr` is empty (orders whose tip was not recorded), as SQL's `sum` gives and DAX and
Looker show.

`expr` is computed on each row of the instance with every `{dimension}` in it replaced by the row's value of that
dimension (section 1; none when the row has none), as `where` reads it. A dimension of a state is read at the row's
time, or, for a state read on one day (`closing`, `opening`), on the day read, as in a breakdown; a dimension from a measure
has its value per entity (or per value of `per`). The value belongs to the row: a value of a coarser table (an order's
review score read on its items) counts once per row of the fact that reaches it. A nested measure per a dimension of
that table counts it once per row of the answer: `avg` per order of the `max` of the score over the order's items.
When the value reads only dimensions of other tables (no column of the fact, no dimension of a state), one of them on
a table some fact of the model is on or from a measure (a lookup table no fact is on holds attributes: a campaign's
channel, a currency), and the aggregate counts repetitions (`sum`, `count`, `avg`, `median`, `quantile`, `stddev`), a
note (`VALUE_REPEATED`) says so, unless one row of the fact at most reads each value by the keys the model declares (a value per entity on the
table of the entities); when it reads a
dimension of a state, a note says that a row with none in force has no value. A count is never empty. A derived measure is its formula computed on these values (SQL arithmetic: an
empty operand gives an empty result, so `revenue@de - revenue` is empty for a customer outside Germany, where `revenue@de` is; MetricFlow and Cube compute
the SQL as written and do the same, while DAX reads a BLANK as 0 in arithmetic; `coalesce` says otherwise in the formula).

A **nested measure** (`agg`, `of`, `per`) is resolved like a base measure: the measure in `of`, in the current context
with the modifiers written in `of` applied on top, is one instance, counted with every rule above; then its rows are
grouped by the key and by `per` (the row's entity, or its value of the `per` dimension), leaving out the rows without
one. Each group's value is the base measure's aggregate over the group (a sum of only empty values is empty here, not 0).
The answer's value for a key is `agg` over the non-empty values of its groups: `sum`, `count` (of groups with a value),
`min`, `max`, `avg`, `median`, `quantile(q)`, `stddev`; with no groups `sum` and `count` give 0, the others an empty value. A key has a row when
it has a group.

When `of` is a derived measure, another nested measure, a funnel's step or a measure with a guard, `per` is a calendar grain (`day` … `year`, or a period of the
model's fiscal year or retail calendar, `fiscal_quarter`), a cohort key (`cohort_day` … `cohort_year`, `cohort_fiscal_quarter`), a step of life or a list of several keys (`per: [class, moy]`), the groups come from an inner answer
(section 1): `of` resolved in the nested measure's context, its own modifiers on top, broken down by the keys of `by`
the nested measure keeps (not those in its `total`) and by every key of `per` (the entity, a dimension, the calendar
key, the cohort key or the step of life; not added when `by` has it; one in its `total` still is: the groups are broken down by it, the value is not), with
the request's `period`, `cohort`, `as_of`, `filters` (not those in its `ignore`, nor the parts of `or` and `and` on those). A group is a row of that answer
whose keys of `per` are none empty: a combination of values of `per` that some base measure of the formula has rows for. The
rows of that answer are those of any answer (above). So **what a nested measure under `@ignore(period)` reads, its groups are made of as well**: `avg_shots@ignore(period)`, the average per patient, goes over the patients of the whole history, 1.5 over Ann's two shots and Cid's one, though
only Ann had one in the period (before, over the patients of the period, each with a whole history: 2), and per a calendar grain over every month; as
DAX's `CALCULATE([average per patient], REMOVEFILTERS('Date'))`, which finds the patients in the changed context. The same where it is every base measure of
the formula that lifts `period` (`revenue@ignore(period) + 0` per customer: every customer with a row up to `as_of`; the values of DAX's `VALUES` of a
customer are not cut by a date either), but not per a key told from a date: `period` chooses the months such a formula goes over. Where one of the base measures of the
formula keeps the period and none has a window over dates, it makes the groups and the others give values to them: `CASE WHEN orders > 0 THEN
revenue@ignore(period) END` per customer is the revenue of a whole life of the customers of the period. In the answer such a nested measure is one more measure that lifts
`period`: beside one that keeps it, it has its value (over the groups of the whole history) in the rows of the other and makes none; alone or beside others that lift it, it makes the rows
of the request without `period`. Its value in a row is the same either way, and with `min_group` too. Its value is `of`'s value in that row (a calculation over the rows in `of`, a rank, sees every
row of that answer, those without a value of `per` too; the formula over the base measures counted there, its guards applied; a sum or a
count with no rows of the group is what it is in any answer row: 0 up to `as_of`, empty in a row whose calendar or
cohort key starts after `as_of`, so the group has no value there and is not aggregated); `agg` goes over the non-empty values of the key's groups as above. A trim of the context
ranks the entities in the rows of the answer (by the kept keys), not within a group. Shifted by months, quarters or
years by `day`, a day with no day before it is empty (section 4), as for any shifted measure.

**The parts of a ratio's change** (`agg: mix`, `agg: rate`, docs/design/change.md, "The split in a request"). `{agg: rate, of: pay@delta(-1, year), per: grade}`
adds up over the groups of `per` each group's part of the change of the ratio `pay` = a / b that `of` names: the mix and the rate of section 12, inside an answer. "Now" is the row's
context, "then" the same context shifted by the `n, unit` of `@delta`; the whole of a row is the row with every key of `per` taken out (`@total` of them), A_t and B_t its a and b in
the period t. A group's share is s_t = b_t / B_t (0 without rows), its ratio r_t = a_t / b_t. **Rate** is (r_now - r_then) * (s_then + s_now) / 2, 0 when the group has a ratio in one
of the periods only. **Mix** is (s_now - s_then) * ((r_then + r_now) / 2 - (A_then / B_then + A_now / B_now) / 2), a ratio missing in one period taken as the other's, plus what a group with a
and no b holds of the whole (a_now / B_now - a_then / B_then, each only where b is 0 or empty). So the two add up to the change of the ratio in every row whose keys hold no key of `per`; by a key of
`per` a row is its groups' part of the whole's change, and the rows add up to the total row (Kitagawa 1955; no interaction term). `per: grade` by department splits each department's own change;
`per: [department, grade]` by department gives each department's part of the change of them all. The rows without a value of a key of `per` are a group here, unlike in other nested measures:
without them the parts would not add up. **Parts that cancel add up to 0**: where the sum of a row's parts is at most 1e-10 of the sum of their sizes it is 0, a part's size being the terms
above added up without their signs ((|r_now| + |r_then|) * (|s_then| + |s_now|) / 2; (|s_then| + |s_now|) * ((|r_then| + |r_now|) / 2 + (|A_then / B_then| + |A_now / B_now|) / 2) and what a group
without b holds): what is left of doubles that cancel is not 0 but another tiny number each time, and a share of it would be any number, where a share of 0 is empty. Empty when B is 0 or empty in a period, and where the ratio's guard hides the ratio now or then. Refused unless the model says that the groups divide a and b:
each a sum, a count or a sum or difference of them (times a number), untrimmed, without a guard; a distinct count only of the entity, or of values with `one_entity_per_value`, per a dimension of the
entity; keys of `per` that are dimensions, not reached through a bridge. `engine.mix_rate` takes the others and tells from the numbers of the answer.

**Shifted, the groups of a calendar grain are the periods of the rows' own dates** (docs/design/nested-contexts.md, decision 8): the shift says in which
row of the answer a day is shown (section 4), not which days are one. So `daily_revenue@shift(-1, month)` in February's row is January's average day: 28 to 31
January, which all move to 28 February, are four groups, and in the row of 28 February by day the measure is taken over those four. It is so for every
shift that cuts or merges periods of the grain: a day by months, quarters or years, a week by anything but whole weeks, a month, a quarter or a year (fiscal too) by
days or weeks, or by a number of months it is not made of, a retail month, quarter or year by anything (by any other shift the moved periods are the same groups); for `delta`, `relative_change` and `parallel`; beside other
keys of `per`; for a window on the measure; over a life window the period of the row's own cohort date. In such a group a base measure without rows is 0, or empty where it is empty on that day
(its fact's last day of data, `gaps: empty`), told by the own day (by the day it moves to when the shift is back, as `as_of` cuts the rows). DAX: `CALCULATE([Average day],
DATEADD('Date'[Date], -1, MONTH))` goes over the dates of January. A shift written inside, in `of`, is another question: each day of the row reads the day a month before it. A state per day, and a
window that ends at each day, are counted on their own days without the shift, and each day is shown in the row it moves to: the average level of January's 31 days. Per week and longer
periods cut so, under a trim, a cut (`@after`) or a life window, by a part of the date, and where small groups are merged, those two are refused (not built).

Every kind of measure under `of` is what it is in a row of an answer broken down by `per` as well, with no rule of its
own (`docs/design/nested-contexts.md`; DAX's `AVERAGEX` over the customers of a closing balance, Cube's stages over any
measure). A **state** (section 10) is read per group on the row's last day, or over its days with `read: each_day`: the
median over customers of the MRR each holds at the end of the month; a group with no interval in force has no value.
A **funnel's step** is the funnel of each group: an entity counted once, in the group of the start that got furthest,
`per` read on the start's row (per entity: each entity's own funnel, a step 0 or 1). A **step of life** in `per`
(`per: life_week`) breaks the inner answer down as one in `by` does (section 4): the step is counted from the anchor,
`period` and `cohort` pick cohort days, and a group is a cell lived through, so the best week of a cohort still
arriving is empty, not the best of the weeks its oldest entities have; without a cohort key, `cohort` or `period` no
step is lived (the note `LIFE_UNBOUNDED`). What such a breakdown refuses in a request (section 8: a state by a step of
life and a calendar key, a window over dates) the nested measure refuses in that request. A measure under `of` read
with the step taken out of its breakdown (`cac@total(life_month)`, `@total`, `@by` without the step) is the row's value
in each group, as in an answer by the step; it needs no day of life. Calculations over the rows in `of` (`running`,
`payback`, ...) go along the inner answer's rows, so along the step of `per`: `{of: payback_curve, per: life_month, agg:
max}` over `payback_curve = payback(arpu, cac@total(life_month))` is, in each row, the payback of the request broken down
by the row's keys and `life_month` (by cohort month: each cohort's month of life; by channel: the channel's cohorts
pooled; in the totals row: all of them), the payback measure of section 5 read in any breakdown, as DAX's iterator
over the steps. A longer step in `by` that the step of `per` tells is a label there: by `life_quarter` the largest running sum of its months, with the months before it. With any other
step of life or axis in `by` the calculations would go along that one, or have no one key to go along: refused.

A **cohort key** in `per` (`{agg: avg, of: arpu@D30, per: cohort_month}`: the average cohort, each cohort weighing the
same) breaks the inner answer down as one in `by` does: the period of the entity's anchor date (the request's anchor,
or the instance's `@anchor`), `period` and `cohort` picking cohort days as for any breakdown by a cohort key; a row
without a cohort date is in no group. A group is a cohort with rows, the one still arriving too, with two conditions
that make it a whole cohort:
- broken down by a step of life as well (the answer's `by`, or `per` too), a group is a cell lived through (section 4):
  a step counts the cohorts the whole of which have lived it by `as_of`, so a later step counts fewer cohorts;
- under a life window (first..last days of life, b the day of life it needs reached, section 4), **a cohort is a group once the whole of it
  has lived the window**: the last cohort day of the group's row (the earliest of the ends of its cohort keys and of
  its calendar keys read from the cohort date, of the end of `period`, of `cohort`, and of `as_of` or the fact's last
  day of data) is on or before the last day known − b. The rows of a cohort only a part of which has are not
  counted: it has no value and is no group, where a row of an answer by the cohort key counts that part (section 4,
  `PARTLY_LIVED`). So the measure broken down by its own cohort key is empty in the row of such a cohort.
The note `YOUNG_COHORTS` names the life window and the last cohort day old enough (or the fact whose last day of data
decides), or says that a later step counts fewer cohorts; an answer by a step of life with only such measures has no
note `LIFE_UNBOUNDED` (the cohorts are those of `per`). A total row is the measure without the keys it adds up: the
average over the cohorts, not over the rows (Amplitude's and Mixpanel's overall row leaves incomplete cells out too,
and weighs the cohorts by size, which is the measure without `per`; DAX's `AVERAGEX` over `VALUES` of a cohort column
is this one). `docs/design/nested-contexts.md`, decision 5.

A **window over dates** on such a nested measure (`median_aov@last(28, day)`), or on a measure of its formula
(`of` a formula over `revenue@last(28, day)`) when its `per` holds no calendar grain, goes down to the base measures as any modifier, and the groups follow
it: they are found again for each answer row, in the row's window (DAX's `MEDIANX` over the customers under
`DATESINPERIOD`: the customers with sales in the period). The windows end as a windowed instance's do (section 4), on
the last day of the row's calendar keys that the nested measure keeps, and the inner answer is counted once per such
end. In it a base measure with the window has rows for a group where a row of its is on the days of the window, once its
trim's outliers of that window are out, and its value there is over those rows; one without a window (a formula
may read both) has the rows and the value it has in the answer row itself. A group is, as above, a combination of
values of `per` that some base measure of the formula has rows for. The groups follow the windows here, not `period`, so
a base measure (or a nested measure) of the formula that lifts nothing but `period` makes groups too, with the rows it has: who holds a subscription and has no event in the last 30
days, `CASE WHEN live@ignore(period) > 0 AND coalesce(events@last(30, day), 0) = 0 THEN 1 ELSE 0 END` per entity, is a
group by the subscription, with a `period` as without one. So a formula whose base measures all lift the period has
the answer of the request without `period`. One that lifts a filter of the request or a part of its `or` and `and`, or leaves
out a key of the inner answer (`@total`, `@by`), makes no group, as it makes no row: its rows may be outside the request's
filter. A nested measure without a window under it finds its own groups by the rule without a window. A calendar grain in `per` is the period of each
row's own date, also when `by` has the same grain: `daily_revenue@last(7, day)` by `day` averages the revenues of the
days with orders among the seven up to the row's day, a moving average (without a window a key of `per` that `by` has
adds no group). A nested measure under it is counted the same way, level by level, with the same ends.
`@ignore(period)` on it moves the ends as it moves a window's (to `as_of`, not the end of `period`), and the groups are
those of the windows so moved, not the period's (`daily_revenue@ignore(period)@to_date(quarter)` is the average day of
the quarter to date whatever `period`).
Such a measure makes rows of the answer as a windowed instance does: the keys it has a group for, in the windows that end in
the periods above, and in the row without a date (without `period`), which has no window, the groups of a base measure of the formula without one. It has its value in any row: with no
group `sum` and `count` give 0 and the others an empty value; in a row that starts after the last day its windows read
(the end of `period`, `as_of`, its facts' last day of data; over a life window the last cohort day old enough) it is
empty, with the note `AFTER_AS_OF`. In the row `is_other` it is empty, as a window is.

**A window written in `of` or in the formula under a `per` with a calendar grain ends at each group's period** (docs/design/nested-contexts.md,
decision 7): `{agg: avg, of: revenue@last(7, day), per: day}` by month is the average, over the days of the month, of the revenue of the 7 days up to each,
those of the month before included. The groups and their values are the rows of an ordinary answer by the row's keys and `per`: the days of
`period` up to `as_of` (without it, and under `@ignore(period)` on the nested measure, from the first of its rows) whose window holds rows, each window ending on the last day of the group's
period and reaching back past the row and past `period`; a trim ranks in the window of the group (section 6). It is DAX's `AVERAGEX(VALUES('Date'[Date]), [Revenue 7d])`, where the
context transition gives `MAX('Date'[Date])` the day of the iteration. The nearest such `per` around the window decides: a nested measure per entity
between them is counted in each day's window. By `day` it is the window of the day itself. A window written ON the nested measure is the row's, as above
(`daily_revenue@last(7, day)`: the days are chosen by one window that ends with the row), so where the window is written makes a difference under a
calendar grain in `per`, and only there. (Before, it made none: the groups were cut from the row's window, a group saw its own days
only, and five late months in a row were never found.) It makes rows, and is empty after `as_of`, as a nested measure without a window; so with `@ignore(period)` the days are
still those of `period`. Not where the small groups are merged: there
it makes none and is empty in the row `is_other`. Refused: a window on it too, the same one or another, which would choose the days (not built); a shift of it that cuts or merges the periods of
`per` unless they are days (above).

What a window refuses (section 8: a step of life in
`by` or in `per`, a funnel's step, a state not read on days, a second window) the nested measure refuses.

## 6. Trimming

For a trimmed instance with ranking instance R (a `sum` or `count` measure of a fact with an entity, or with `per`,
of a fact that reaches that dimension once per row). What a trim ranks, its **unit**, is the row's entity, or with `per:
D` the row's value of the dimension D (an order, a seller): read "unit" for "entity" below.

1. Take the rows of R (section 4, without a trim). For each key (computed for R's rows) and each entity, add up R's
   values, rounded to 6 decimal places: the entity's score in that group (so two databases that add in another order
   rank alike). Rows without an entity are not scored; an entity whose values in the group
   are all empty has no score and is never an outlier. Nor has one that R's **guard** hides (section 3): the guard is asked per entity in
   each group, in R's context, as in a row of the answer broken down by the entity too, and where it does not hold the value is empty, so the entity is in no quantile and no
   `drop_largest`, and its rows are kept (a cap leaves them whole). With `"guards": false` everybody is ranked by the bare value.
2. In every group, the outliers are:
   - `drop_largest: k` — the k entities with the highest score (ties: the smaller entity first);
   - `drop_above: q` — entities with a score above the q-quantile of the scores in the group;
   - `drop_below: q` — entities with a score below the q-quantile; with both, either condition.
   Quantiles are interpolated: for n scores sorted ascending, position q·(n−1), linear between neighbours, then rounded
   to 6 decimal places as the scores are: an entity whose score is the threshold is neither above nor below it (an interpolation between two equal scores may give their value less a last bit).
3. A row of the trimmed instance is left out when its entity is an outlier in the group with the same key as the row.
   A row without an entity is ranked by no trim: it is kept, as a filter's `not` keeps a row without a value (Looker,
   Tableau, Power BI), or left out with the trim's `unranked: drop`; either way the note `NOT_RANKED` says so for every
   trimmed instance of a fact that is not the entity's own table (with `per`, of any fact), where the
   answer reads such rows (a statement compiled and not run cannot know whether it does, and says it as a rule, unless the model says there are none:
   `not_null: user_id` on the fact, as dbt's test; `check` counts them). A fact whose rows have no entity at all (with `per`, no link to D, or several values of D
   per row through a bridge) is not trimmed: its instance is the measure without the trim, with the note `NOT_TRIMMED`.

R is broken down as its instance is, except by the steps of life: those are added to R's `total`, so entities are ranked
per cohort over their whole life, and a row is compared with the group of its key without the steps. In a feature
table by the entity's key (section 13) that key is added to R's `total` the same way, for a trim or a cap of the entity:
the entities are ranked among every entity of the day, as in the answer without the key, not each alone in its row
(where each would be its own top: `no_top1` would leave everybody out and a cap cap nobody). A trim with
`per` still ranks within the row: in a customer's row, the customer's own orders.

With a window, R has the same window: for each answer row, the groups of step 1 are the rows of R in that row's window
(section 4), and a row of the trimmed instance in the window is left out when its entity is an outlier there. So
`revenue@no_top1@last(2, month)` by month leaves out, in each month's row, the top customer of that month and the one
before, as DAX computes the outliers inside the filter of `DATESINPERIOD`. Among the groups of a nested measure whose windows end at each group's
period (section 5) the outliers are those of the group's window, within the row's other keys and not within the other keys of `per`.

When R is a state (section 10, `trim.measure: mrr`), the window does not add it up over time. Read `closing`, R is the state
on the window's last day (the day the window ends on; shifted, the day the shift reads, section 4): each entity's
closing balance of the window, so `revenue@no_top_mrr@to_date(year)` leaves out the customers with the largest MRR at
the end of the row's last day, not those whose MRR of every day of the year adds up to most. DAX reads a semi-additive
measure over `DATESYTD` on the last date of the set (`LASTDATE`, `CLOSINGBALANCEYEAR`: a `TOPN` by it inside `DATEADD`
of `DATESYTD` ranks by the closing balance of the shifted dates), MetricFlow with `non_additive_dimension` and
`window_choice: max` at the end of the period, Snowflake's `NON ADDITIVE BY` the same. Read over days (`each_day`,
`average`), R is added up over the window's days, as it is over the days of a row (an average ranks as its days do).
Not built, refused: R read `opening` or `touching` in a window, and R read over days in a window shifted by months, quarters
or years (each day read a month away would count a month's last day several times).

**In a comparison** (`@delta`, `@relative_change`): the two sides are two draws, and each cut
at its own quantile would move their difference by the chance between the two cuts (an A/A comparison of two months
of one population then shows a change more often than its level says). So in `m@A…@delta(n, unit)` (`@relative_change`) a trim with
`drop_above` or `drop_below`, or a cap, is cut at one threshold on both sides: in each group, the q-quantile of step 2 is taken over
the scores of both sides together (this period's, and the shifted side's moved into the same row: an entity of both
counted once on each side), and each side's outliers are its own entities whose score is above (below) it; a cap
scales each side's rows to that threshold. Wang and Burke (2019) winsorize the two arms of an experiment at a quantile
of the pooled data the same way. `drop_largest` (a number of entities on each side) and a trim `per` a dimension keep each
side's own. A nested measure is no exception: its sides are counted by inner answers of their own, and in each group of
them the other side's entities are ranked too, for a trim of the reference and for one written in the measure's own
formula (`of: aov@no_whales`) alike; the same for an instance of another anchor (`@anchor`, `@each`). The trim of a dimension from a measure in
`by` or `filters` is not in A: it says which value an entity has, the same on both sides. The change that `change_by` shows
(section 12) is such a comparison; `mix_rate` and `drivers` take no trimmed measure; an experiment pools its variants
(section 16); a difference and a revision explain the difference between two answers as given, each cut as in its own. A
plain breakdown is not a comparison: each row keeps its own threshold, and a measure asked beside the comparison
(`x@no_whales` next to `x@no_whales@delta(-1, month)`) is cut at it, so it can differ from the comparison's own
side (note `TRIM_POOLED`).

An entity with no rows in R is never an outlier. A dimension from a measure per entity reads a trim per a dimension
as leaving no entity out (`LEFT_OUT` names only trims of entities).

A **cap** (`cap: {measure: revenue, quantile: q}`) scores the entities as in step 1 and leaves nobody out. It changes only the
instances of R's own measure: in a group with threshold h (the q-quantile of the scores), every row of an entity whose
score s is above h has its value multiplied by h / s (a row without an entity is not capped), so the entity counts as h in that group (for a `count`, the
instance is the sum of these factors). Every other measure under the modifier is counted as without it, with a note.

## 7. Empty measures

An instance is **empty** (no value in any row, with a note) when it is broken down by a step of life or a stage and its role is
event (a fact without an entity, a measure with `life: false`), or when its fact cannot reach the table of a dimension it needs:
a model dimension in `by` (not in its `total`), a dimension in `filters`, under `or` and `and` too (not in its `ignore`), in the measure's `where`, or
in a filter modifier of its context —
or when its ranking instance is empty (the note then names the ranking measure's fact). An empty instance adds no answer rows.
A total or a subtotal row is the same request with a shorter `by`: an instance empty only because of keys of `by`
(a dimension, a step of life, a stage) has its value in a total row that adds those keys up, so the note (`NO_LINK`) says
it is empty "in the rows broken down by" them; empty because of a filter, a modifier or its own `where`, it is empty in
every row, and the note says just "empty".
An empty instance is not refused for a breakdown that is not built (section 8: a fact of intervals by a lifecycle, a
state by a step of life with another): it has no value to count wrong, so it is empty with its note. The measures of a
nested measure are empty or not in its inner answer, broken down by its `per` too (`median_aov_status@no_top_mrr@last(1, quarter)` by `lifecycle_month`, its trim ranked by `mrr` per `status`, which
subscriptions cannot reach, is empty, not refused).

A fact with `unlinked: whole` is the exception: an instance of its measures is counted with every model dimension of
`by` its fact cannot reach in its `total`, and every dimension of `filters` it cannot reach in
its `ignore`, so it holds its value over all of them in each row (DAX's date table, which a filter on products does not
reach). Over a calendar table (one row per day), `{fact: days, agg: count}` is the days of the row's period (its
calendar keys within `period`) by product and by store alike, and `units / days` the average daily units (a retailer's days of supply). Such an instance makes no rows by the keys it cannot reach (the other measures make them), and without
`period` and without a calendar key its days are all the days of the table up to `as_of`, as DAX counts the rows of an
unfiltered date table, which the note `WHOLE_TABLE` says. A dimension it
cannot reach in the measure's own `where` or in a filter modifier still makes it empty.

## 8. Refused

A request is refused, with nothing run and with a code (`docs/reference.md`, errors), when:

- a measure of a fact without a date (section 1) has a life window, a shift, a window over dates, `before` or `after`;
  a model is refused when such a fact has `time`, `dates`, `previous`, `next`, `watermark`, `loaded_at`,
  `freshness` or `needs_period`, or is the fact of a funnel, of a first or last value, of a rollup or of a dimension
  from a measure with a `period`;

- it has an unknown key, no measures, a measure listed twice, a dimension listed twice in `by`, or an unknown measure,
  modifier or dimension (calendar dimensions are not accepted under `or` and `and` of `filters`), or a condition of
  `or` or `and` is an empty mapping or list;
- `by` has a step of life and the model has no entity, or a windowed instance (not empty) is broken down by one;
- a reference has two different life windows, two different trims, two different time shifts or two different windows, a window on a nested
  measure whose own windows end at each of its groups' periods, or a shift that cuts or merges the weeks or longer periods of one, or of a nested measure over a state (section 5),
  a cut that keeps no day (or a cut on a funnel's step or a state), or `@share`, `@delta` or `@relative_change` without brackets, twice or
  together, or a share of `total(…)`, of `by(…)` or of a name that is neither a modifier nor a dimension, or a life window falls on a measure with `life: false`;
- `total(…)` or `by(…)` names something other than a model or calendar dimension, `ignore(…)` something other than a
  model dimension or `period`, or any of them has no names in its parentheses; `ignore` or `by` has no parentheses;
- `ignore(period)` falls on a fact the model reads only for a period;
- `@same_entities` is bare outside `@delta` / `@relative_change`, falls on a fact without an entity or a date, a fact of intervals,
  a state, a life window, a window over dates, `@anchor`, a funnel's step, a nested measure or `parallel(n, unit)`, is given two different
  periods, or the answer has two date keys (section 3);
- a stock is added up over days or a rate added up (section 10, the kind of a measure);
- a measure of a fact with a `grain` is read with a modifier that names days inside a period of it (section 1); at load, such a fact is that of a funnel or a rollup, is
  read by a nested measure per a shorter period, or has `from`, `time`, `dates`, no `date`, or the entity's table;
- a key of `by`, a unit of a relative period, a shift or a window is a period of a fiscal year or a retail calendar the
  model has not; a shift or `last(n, unit)` is by `retail_month` or `retail_quarter` (their lengths differ: not built);
- `parallel(n, unit)` is by `day` (`shift` reads the same days), by a calendar key of the request shorter than its unit
  or not made of whole units of it, with a life window, a window over dates, a step of life in `by` (of the instance, or
  of the rows it alone would make: section 4), on a funnel's step, or before `delta` / `relative_change` (section 4);
- a parameter's value is not one of its `values`, or (without `of` and `values`) not of the default's kind; a model
  reads `{parameter}` elsewhere than section 10 says, or one without `values` in a formula, a nested measure's `of`, a
  funnel's `within` or a number of a trim or a cap, or cannot be read with one of its `values` (a window of 0 days);
- a parameter in `by` has no `values`, more than 50 of them (or of their combinations), or stands beside `totals`,
  `subtotals`, `candidates`, `chart` or `experiment`, or in a change, a difference, drivers, a feature table or the rows behind a cell;
- a first or last value names no `take` of first and last, a fact without the entity, a table the fact does not reach
  or reaches through a bridge, `{dimension}` in `expr`, or `ties` on another table than the fact's; it is a funnel's
  `per`, `hold` or step condition, a trim's or a cap's `per`, a fact's `latest_end`, or read by a rollup's measure (refused at
  load);
- a dimension over dimensions reads a column, a name that is no dimension, a dimension of a state, or itself through
  others (a circle, written out); it is a `per` (of a dimension from a measure or of a state, a trim, a cap, a funnel), a
  funnel's `hold` or step condition, a fact's `latest_end`, a dimension of a rollup, or read by a rollup's measure while it
  changes with as_of (refused at load); a role path through it and its `values` are refused;
- a filter on a calendar key has a value that is not a period of its unit (a day inside one, another unit's relative
  period, a relative period as a bound), a part of a text or `every`; a state (not empty) is under one (section 5);
- a filter on a part of a date has a value outside its range, a part of a text or `every`; a state (not empty) is
  broken down by a part of a date or under a filter on one; `hour_of_day` falls on a life window or on `read: ended`
  (section 5); a model's dimension is named like a part of a date (refused at load);
- broken down by a key of the clock (`hour`, `minute`; section 5), an instance that is not empty is a state, reads the rows
  that end, or has a life window, a window over dates or `@same_entities`; one with `parallel` in a request with such a
  key, kept or not; a filter names the key; `by` has such a key and the answer reads a forecast, a backtest or
  `average(...)`; running, first, previous, next, zscore, anomaly or payback go along a key of a date (no step of life and no axis in
  `by`) and `by` has a key of the clock and another key of a date or of the clock beside it (along the days each hour would be a series of one row); payback
  along a key of the clock;
- a state (section 10) is in a life window with a shift or a window over dates, or on a fact without an entity; is
  trimmed or capped in a window over dates, or ranks a trim or a cap by a dimension reached through a bridge; ranks
  a trim in a window over dates read `opening` or `touching`, or read over days when the window is shifted by months,
  quarters or years (section 6); or is
  broken down by two steps of life, by a step of life and a calendar key, or by a step of life with a life window or a
  shift (not built);
- an instance of a fact of intervals, or trimmed by a ranking measure of one, is broken down by a lifecycle (not built); a formula's `average` has no cohort or
  calendar key of `by` to go over;
- `period` or `cohort` is not two dates or ends before it starts; `as_of` is not a date; `anchor` is not a name of the
  entity's `anchors`;
- a filter on a lifecycle key (`lifecycle_month`, section 5) has a value other than new, returning, resurrecting or
  dormant, or another part than in, not and empty; the rows of the answer have such a filter that lets `dormant`
  through without the period key of its grain and its lifecycle key in `by`, or with another period or lifecycle key,
  a step of life, an axis key or a part of a date beside them, or a fact of an entity whose date is SQL or an instant
  (dormant, section 5);
- a filter has no values, or a value that is empty or not a string, number, boolean or date; a filter mapping is empty or
  has another key than those of the table of section 2; `between` is not two values,
  has both sides open or its low end above its high end (values of one type; `gte` above `lte` too), or stands beside `gte` or `lte`; `gt`, `gte`, `lt` or
  `lte` is null, a list, a mapping or a boolean; `starts_with`, `ends_with` or `contains` is not a non-empty text or a list of them, or is in `having`;
  `case_sensitive` is not true or false, stands beside no part that names texts, is in `having`, or is false beside a listed value that is no text or on a dimension of `type: date`; `empty` is not true or false, or
  is true next to a part that a row without a value fails; `every` is not true or false, is alone, or is in `having`;
- a text value of a filter or a cell of `rows` holds the character NUL or a lone surrogate, or is longer than
  4 000 bytes in UTF-8; a number is not finite (NaN, infinity) or is a whole number of more than 38 digits; or a value
  of a dimension of `type: date` is a text that is not a date written YYYY-MM-DD;
- a date of the request, or one the engine counts from it (a life window, a shift, a relative period), falls outside
  the years 1 to 9999;
- a modifier's argument is quoted text (`@before('2026-01-01')`): its arguments are names, dates and numbers written
  bare;
- it passes a limit of `docs/reference.md` (limits): more than 500 measures, formulas and `having` names, more than
  10 000 values in filters, `or` and `and` or a formula nested more than 32 deep, a formula of more than 1 000
  tokens or one that reads more than 1 000 measures written out;
- a measure has `@version(first)` or `@version(previous)` (of a fact that reads the last) and the breakdown has a key that tells versions
  apart; `min_group` would merge rows by such a key; or a dimension that tells versions apart is read through a bridge, a measure or a state;
- the conditions of a measure list a stored total beside values it holds, without a key that is the column; or a measure of a fact with `needs_one` reads
  several values of the column, in a total row too (section 1);
- `role__dimension` names a table and a dimension of the model, but the dimension is a measure's value or a state, or
  the table is not its table in another role;
- `sort` is malformed or names something not requested; `limit` is not an integer between 1 and 100 000;
- `having` names an unknown measure, compares a flag with anything but true and false (or with `between`, `gt`, `gte`, `lt`, `lte`) or another
  measure with anything but numbers, compares a formula that is a `payback` along a date or a cohort (its value is a
  date) with numbers, or one along a step of life or an axis (a step) with dates, or gives a date that is not a day
  (`2026-02-30`);
- `totals` is not true, false or `shown`, is asked without `by`, is `shown` where `having` or `limit` may cut the rows with `subtotals` or `intervals`, by a cohort, a step of
  life or an axis, with a state or a stock by a key of time, where the model's `min_group` merges the small groups, or with a rank over `all_levels`, or a requested measure or dimension is called `is_total`;
- `snapshot` is not a whole number from 0, the database cannot read a table at a snapshot (PostgreSQL, ClickHouse, SQL Server), or
  a table the statement reads is given as something other than a table's name (a file, a query);
- `known_as_of` is not a moment or a date, comes with `snapshot`, is in a feature table, or two facts of one table read
  its load time two ways (section 2);
- `sample` is not a fraction above 0 and at most 1, a mapping of `fraction` or `error`, or the name of a stored sample; the model has
  no entity; with `whole`, f is 1, `measure` is no measure of the model, a requested measure has a trim or a cap, or `intervals` asks for
  replicates; with `error`, a requested measure has no interval, has only the one of `intervals` beside `whole`, or the statement is
  not an answer (the rows behind a cell, a difference);
- `approximate` lists something other than `counts` and `quantiles`, or `quantiles` with `sample` or `intervals`, or on a database without
  a quantile sketch;
- `chart` is not `{"width": w}` with a whole number from 1 to 10 000, `by` has no key of a date or of the clock or several, or it comes with
  `limit`, `candidates`, `sort_groups` or `experiment`, or in a request an operator reads (changes, a difference, a feature table, a series);
- `others` is not true or false, or is true without `limit` or without a dimension or a stage in `by`, with `having`, `subtotals`, `candidates`, a list in `fill` or a parameter in `by`, where the
  model's `min_group` merges the small groups, by a key that tells versions apart, or, with a key of time, a step of life or an axis in `by`, with a
  `sort` by a calculation over the rows of the answer;
- `candidates` comes without one model dimension in `by`, a descending `sort` by a measure and `limit`, with `keep` below `limit`, an
  error target, `sample`, total rows, `having` or merged small groups, or with a measure that reads other groups than its
  row's or, to sort by, one the sample cannot estimate;
- `subtotals` is not true, false, a list of distinct dimensions of `by`, "cube" or a list of subsets of `by`, names the
  last dimension of `by` (the refusal names the subset `[["<it>"]]` for a row per its value over the other keys), is
  true or "cube" with fewer than two, is "cube" over more than five keys or a list of more than 30 subsets, lists a
  subset twice, an empty one (the totals row) or one with every key (the rows), or a requested name is one of its
  `is_total_<dimension>` columns; `sort_groups` is not true or false, or is true without `subtotals`, with subsets of
  `by`, or without `sort` on a requested measure; `projected(...)` with subsets of `by`;
- a calculation over the answer names a key that is not in `by`, or (`running`, `first`, `previous`, `next`) the key it
  goes along; `previous(x, n)` has n that is not a whole number from 1 to 1000; `rank(..., all_levels)` with subtotals
  or totals is part of a larger formula, or is in `having` without being in `measures`;

A model is refused when it is loaded if a fact with `versions` has no `version` or no `per`, names `version` in `per` or as its date, is a fact of intervals,
has `previous` or `next`, is the entity's table, or a funnel, a first or last value or a rollup reads it. So is one with `stored_totals` or `needs_one`, or with `row_number`,
`counters`, `sessions` or groups beside them; where such a column is the fact's date or its entity, or in both keys; and with `default: total` for several totals. It is refused if a formula or condition
is not valid SQL, names an unknown measure, modifier or dimension, or a measure refers to itself; when a measure's name is an SQL keyword; when an
expression qualifies a column by a table other than its own (a dimension's table, a measure's fact table; none in a modifier's `where`); for the
table rules of section 1; when a dimension of facts names an unknown fact or none, or reads another table than its
fact's; and when a dimension through a bridge is read where a row needs one value: a funnel's steps,
`per` and `hold`, a dimension of a state, a dimension from a measure (its measure's conditions and `per`), a fact's
`latest_end`, a base measure's `expr` (but a distinct count of the dimension alone, section 1), the `per` of a dimension of a
state, a rollup's dimensions and its measures' conditions. A guard is refused when it is not valid SQL, names something
other than measures, or names none. A nested measure is refused when `of` is not a measure reference (with modifiers, no
`@share`; `@delta` under `agg: mix` and `agg: rate` alone, which need it),
or names itself (a nested measure over itself, through others, is a measure that refers to itself); when a key
of `per` (one, or a list without repetition) is neither `entity` (every fact of `of` with an entity), a dimension every fact of
`of` reaches, a calendar grain, a cohort key (`cohort_day` … `cohort_year`, every fact of `of` with an entity; either of a
fiscal year or a retail calendar the model has) nor a step of life (every base measure under `of` broken down by it having a day of life: a fact with the
entity, no funnel's step, no `life: false`; one read with the step taken out by `@total` or `@by` needs none, but not every one); when `agg` is not one of the ten, or it has keys other than `agg`, `of`, `per`,
`description`, `guard`, `synonyms` and `questions`. A request is refused when a nested measure per a step of life has a window over dates
(as a window with a step of life in `by`), or a calculation over the rows in `of` and another step of life or axis in `by`, or a measure counted from another anchor is the only one making rows of an answer whose small groups are merged. A base measure's `expr` is refused when it reads a
`{dimension}` the model does not have or its fact cannot reach; a dimension from a measure, when the measure's `expr`
reads another dimension from a measure.

## 9. Decisions on behaviour that may surprise

Behaviour that follows from the rules above but may not be what an analyst expects, and what was decided about it. Where the answer stays as the rules give it, a note says so.

- **Trim across facts with different keys.** `arpu@no_whales` by `month`: revenue rows are keyed by the order month,
  customers (the anchor fact) by the month of their first order. A customer is left out of the cohort size only if they
  were a revenue outlier in the month of their first order. Decided: computed as the rules say, with a note on the
  instance whose rows fall in the breakdown by another date than its ranking ("its rows fall in the breakdown by the
  cohort date, while no_whales ranks entities by the date of orders"). With a `cohort_` breakdown or a life window on
  both sides, both use the cohort date and there is no note.
- **The same mismatch through a life window.** A derived `x: "revenue@D7"` requested as `x@no_whales` by `month`: the
  ranking instance has no life window and is keyed by the order month. Decided: the same note.
- **`life: false` with a life window.** Decided: refused ("counted by the date of the event; a life window does not
  apply to it"), for the measure and for a ranking measure.
- **`@share` inside a context that already has its modifier.** `paid_share@paid` is `revenue@paid / revenue@paid` = 1.
  Decided: computed, with a note ("always 1, because the context already has paid").
- **A trim inherited by a formula that adds a filter.** `x@no_whales` where `x` contains `revenue@paid`: entities are ranked
  by revenue without `paid`, then left out of the paid revenue. Decided: as is. An outlier is a VIP of the whole store,
  not of a channel; the threshold (the top 1 %, the top 10 %) is the model's choice.

Numbers that are right and are easily read for something else have a note when the data makes them so, never because it
might (docs/design/warnings.md); no number changes. `run` adds them.

- **A retention that counts the start.** `START_COUNTED`: a `count_distinct` of the entity in the first n days of life (`players@D7`) divided by a count, one with days of life too (`retention@D7`), is 1 in every row
  of the answer. Day 0 is the day the life starts, so where the anchor is itself such a row everybody is counted.
- **A share or a rate above 1.** `SHARE_ABOVE_ONE`: `x@…@share(…)` (or a measure whose formula is one), and a count divided by a
  count of the same dates that its name or description calls a rate (`claim_rate`: a share, rate, conversion, retention, percent; not one
  "per" something), is above 1 in some of the rows shown, the total rows included. How many rows, and the largest value.
- **The rows of a distinct count beside its total.** `ROWS_ABOVE_TOTAL`: with `totals`, the rows shown of a `count_distinct` measure add up
  to more than the total row (a customer of two months is in both rows, once in the total). The two numbers. Not said of a state, nor under a trim, a
  window over dates, `@total`, `@by` or another anchor, where the total reads other rows; a bridge has `MANY_VALUES`.
- **A sum of distinct counts.** `DISTINCT_SUMMED`: a nested `sum` of a `count_distinct` measure M per some groups (players per day, added up)
  is more, over the rows of the breakdown (before `having` and `limit`), than M itself counted in the same context by the same keys: one met in
  several groups is added once for each. Both numbers, counted by the statement `run` sends (one more count of M, only for such a measure).
- **Readings below the one before.** `COUNTER_FELL`: of the readings of a counter (section 1) that a measure compares with one before them, how many are below it, and
  what the fact's `reset` makes of those. Not said of a trim, a window over dates, a state, nor where the statement counts nothing.
- **Growth over a gap in the readings.** `COUNTER_GAP`: a counter's growth counts on the day of the reading that shows it (section 1), so where a whole day or more between the reading before
  and the period's first day has no reading, a part of it was before the period: how many such readings a measure reads the growth of, and how much grew there. The period is the request's, or that
  of the row where a calendar key is in `by`. And how many counters were last read before the last day of the request's `period`, one that is over: what they grew by after it is not in the answer.
  Said where `COUNTER_FELL` is counted, not of a measure with a shift or dated by another date than the fact's own.
- **A share multiplied, in the totals row.** `SHARE_IN_TOTAL`: with `totals`, a formula that multiplies a share of the whole (`x / x@total(k) * y`, k a key of
  `by`) by another measure, and whose rows add up to another number than the total. The total is the formula at its own level, as every total is (section 7), and
  the share of k is 1 there: a rate effect per grade is added up over the grades by its reader, not read off the total. Read from the rows of the answer.
- **A rounded total beside its rounded rows.** `TOTAL_ROUNDED`: with total rows (subtotals too), the rows of a sum with `round`, or of a formula `round(x, n)` over
  sums, add up to another number than a total over them, by no more than half a unit of the last place for each row and the total (section 5: a total is counted, then rounded). Both
  numbers, of the grand total first. A sum: a `sum` or `count` of rows, added, subtracted, times or over a number. Not said of a trim, a state, a window over dates, `@total`, `@by`, a nested
  measure, nor where `having`, `limit` (without `others` and `totals: shown`) or `TOTALS_WIDER` leave out rows the total counts. Read from the rows of the answer.
- **Empty values an average skips.** `EMPTY_SKIPPED`: an `avg`, a `median` or a `quantile` goes over the rows that have a value (section 5), and 5 % or more
  of the rows it reads in the answer (its filters, trim and dates applied, all rows of the breakdown together) have none. How many of how many, a row counted
  once beside total rows too. In a breakdown also the group with the smallest share of rows with a value, above 0, when that is 5 points below the share of all rows,
  and how many groups have a value in less than half of their rows.
  Not said where the measure's own `CASE` without `ELSE` makes them empty (a condition, as `where`), of a state, a nested measure or rows read from a rollup.
- **Ties at a cut.** `TIED_AT_CUT`, of a trim (section 6): the units of a group are ordered by score, and the last one a quantile or `drop_largest` puts on one
  side has the same score as the first one on the other. A quantile keeps them all (step 2: neither above nor below the threshold), more than it
  asks; `drop_largest` leaves out some by their key. The note says how many are tied, how many went the other way and in how many of the groups. A tie on one side of
  the cut changes nothing and is not said; nor is one of a cap, or of a threshold pooled over a comparison's two sides.
  Of `limit` with a `sort` by a measure: rows after the last one shown are equal to it in every column of `sort`, so the keys of `by` chose which is shown.
  How many are equal, shown and not (looked for among the 1000 rows after the limit; past them "at least"); rows without a value are not told of. On every database; beside
  a totals row, where the other counts of `run` are made; not with subtotals.

The numbers of the statement `run` sends are counted on DuckDB, PostgreSQL, pg_duckdb and Oracle, as `ORPHAN_ROWS` is, and not for a request with
`sample`, `approximate`, an experiment or a merge of small groups, nor for a measure inside another statement (a nested measure's groups).

## 10. Facts of intervals

A fact with `from` instead of `date` is a **fact of intervals**: each row holds for a span of time (a job, a
subscription, a hospital stay, a balance). Its row holds from F, the value of `from` (a column or SQL over the fact's
table), until T, not included:

- `to`: its value; `last_day`: the day after its value; `until_next: K`: the `from` of the next row with the same value of K
  (ordered by `from`, then `time`, a row without one before the others of its day, section 1), among all the table's rows; none of them: never ends. A row
  without a value of K is of no key, as it has no previous row (section 1): no row ends it, and it ends none, so several of them hold side by side;
- an empty end, or one equal to `open`, means still open (T is none);
- with `latest_end`, a row holds no later than the end of that day: T is the earlier of T and the day after it.

A date is its midnight, so `[3 Jan, 5 Jan)` holds through 3 and 4 January. A row **touches** day d when F < d + 1 day and
(T is none or (T > d and T > F)): a row that ends when it starts, or before, touches no day. Where F or T is an instant, T > F is asked of the instants
(section 15): from 02:30 to 02:30 of the night the clocks go back is an hour. It holds **at the end** of
d when F < d + 1 day ≤ T (or T is none). The row's date (section 1) is F's day; its last day is the last day it
touches; it **ends** on the first day at whose end it no longer holds, T's day (the day after its `latest_end` when that is
earlier), not before F's day; a row still open, or without F, never ends. The **data start** of the fact is its
`observed_from` (the first day its data is complete), else the earliest F's day over all its rows, before any filter.

A **fact of changes** (`changes: {of: S, key: K, value: V, where: W, pick: max}`) is a fact of intervals whose rows
the engine derives from the rows of the ordinary fact S (dbt's snapshot with the `check` strategy). Take the rows of S
for which W is true (all of them without W) that have a value of K and a time (S's `time`, else its `date`). Per value
of K and per moment, one of them: the one whose values V (in the order written) are the greatest (`pick: max`) or the
smallest (`min`), an empty value below every other; with `pick: avg` (one value, a number) the mean of the moment's
values that are not empty, rounded to 9 decimal places (empty when none is), as if one row carried it; without `pick`, which
only a fact S that has `ties` allows, the last of them in S's order (of rows equal there the one with the greatest values). Then per value of K, in the order of the moments, the first one and
each whose values differ from those of the one before it (two empty values are equal; an empty value after a value is a
change) are the fact's rows: K, F = that moment (`valid_from`) and the values, each holding until the next row of the
same K (`until_next: K`), the last one open. So a price seen on many events at many moments holds from the first moment it is
seen, a different price starts a row, and the same price seen again changes nothing; a price that comes back after
another starts a row again. The fact's entity is K when K is S's entity, none otherwise. Its watermark (section 2) is
S's, unless it says its own: a value seen on the rows of S is known no further than they are, so after S's last day of
data the fact is empty as S is, and up to it a value holds until the key's next change. Its own is read over the table
of S, all its rows, `where` or not: `true` is S's, else the day of S's latest row; SQL an aggregate; `false` none, each
value holding on up to `as_of` (a plan stays a plan whether the log is late or not).
Everything below applies to it as to any fact of intervals.

A base measure of such a fact reads its rows as `read` says. An answer row's **days** are the ones a window of section
4 ends on, stretched back: from the first day of the period of each calendar key of the row (the latest when several),
not before the start of `period` or the data start, to the row's last day (section 4: the earliest end of a key's
period, the end of `period`, `as_of`); with no calendar key, from the start of `period` (else the data start) to the end
of `period` (else `as_of`), and a note names the day read (`STATE_DAY`), or, without `period`, the days a state read
over days is read on (`STATE_DAYS`: from the data start to `as_of`). Then, over the rows that pass the instance's conditions:

| `read` | the value |
|---|---|
| `closing` | the aggregate over the rows that hold at the end of the last day |
| `opening` | … that hold at the end of the day before the first day: the opening is the close before it, as DAX's `OPENINGBALANCEMONTH` |
| `touching` | … that touch some day of the row's days; a row whose dimension of a state changes on them is in each group it was in on one of them, once in each |
| `each_day` | the sum over (row, day) pairs, a day of the row's days that the row touches: `expr` (`count`: 1) for each; `count_distinct`: the number of distinct (day, `expr`) pairs, each value once a day (two overlapping orders of one drug are one agent-day) |
| `average` | the value of `each_day` divided by the number of the row's days |
| `duration` | the time the rows hold inside the row's days (below), in the measure's `unit` |
| `started` | the aggregate over the rows whose date (F's day) is among the row's days |
| `ended` | … the rows that end on one of the row's days |

A state read on one day is made of the rows held on that day alone: a row that has ended leaves nothing in it, however large it was and whatever type its
column has. Where every row with a value has ended, a `sum` is 0 exactly, so a ratio over `nullif(mrr, 0)` is empty there, not a number of any size.

**A level read now and then** (`closing_kwh: {fact: readings, agg: sum, expr: total_kwh, read: closing}` on a fact with rows on a date;
docs/design/counters.md). `read: closing` and `opening` on such a fact read the last value **known** of each key (the fact's `previous_per`, else its
entity): the measure is one of the fact of changes over the fact's rows where `expr` has a value and the measure's `where` holds, of rows at one
moment the last by the fact's `ties`, without them the greatest. So a level holds until the next reading that has a value: in a month without a
reading it is the last one before it, not empty and not the value of a row without one, and `closing` adds up over the keys the level each had at the end of the last day. For a
counter that never fell, `closing` − `opening` is what it grew by (section 1), but for a key first read inside the days: it has no opening (0 in a sum), and its
first reading is no growth. The measure has the dimensions of the key (the entity's, those of a table the fact joins by it); one of a row is no
link of it (`NO_LINK`). Its average over days is a nested measure
(`{agg: avg, of: closing_kwh, per: day}`): `read: average` would add up both levels of a day on which one changes (a row counts on every day it touches). Refused: another `read`, `date` or `via` beside it, a {dimension} in its `expr` or `where`, a fact without a key or a date.

On a fact with a `latest_end`, `ended_by` on a measure read `ended` tells which ends it counts: `itself`, the rows whose own end T
comes no later than the midnight after the day of its `latest_end` (a tie is the row's own: the data says when it ended; a row with no
value of `latest_end` too), or `latest_end`, the rest of the rows that end, those it stops first (still open then, or ending
later). OULAD's withdrawals are the registrations that ended on their own before their run was over, its completions
those the end of the run ended: one student unregistered after the run was over is a completion, which a condition on
the unregistration column alone counted as a withdrawal. Lifelines and R's `survfit` call the same flag the event
indicator (an end `latest_end` made is censored there).

`{day}` in the `expr` of a measure read `closing`, `opening`, `each_day` or `average` is the day read, a date: the last day for
`closing`, the day before the first for `opening` (both moved by a shift), and for `each_day` and `average` each (row, day) pair's
day, so the value is summed day by day (`date_diff('day', hired_on, {day})`: tenure on the day read; the sum over the
days of a stay of its day number). Such a value changes with the day: it is never a running total. Not in `touching`, `started`
or `ended` (their rows have no one day read), nor in a `where`.

**Time held** (`read: duration`). A row that touches some of the row's days holds, inside them, from the later
of F and the midnight that starts the first of them to the earlier of T and the midnight that ends the last: a stop from
22:00 on Sunday to 02:00 on Monday gives the week that starts on Monday 2 hours, and Sunday 2. An open row holds to the end
of the last day read, so to the end of `as_of` at the latest. `agg: sum` adds these times up over the rows; over days, months
and years they add up to the whole. `agg: max` is the longest stretch one of the rows holds there (a row longer than a month is a
month long in a month). The time is in whole seconds (each moment read to its second), given in the measure's `unit` (`seconds`, `minutes`,
`hours`, `days`, a day being 24 hours; the singular too), and rounded to 9 decimal places. It is elapsed time when F (`from`) or T (`to`) is an
instant and the zone's clocks change (section 15): a stop over the whole day the clocks go forward is one of 23 hours. Else it
is the difference of the clocks on the wall.

With `merge_overlaps: K` (`entity`, or a dimension with one value on each row, of a column) the time that several rows of one value of
K hold at once counts a single time. In a row of the answer, take the rows it counts and, for each value of K, the union of
the times they hold there; two of them that overlap or touch (one ends as the next starts) make one stretch. `agg: sum` is the length of
the unions, added up over the values of K; `agg: max` the longest stretch of any of them. So 10:00-12:00 and 11:30-11:45 of one turbine are 2 hours, not 2.25; the same hours of two turbines
are 4 turbine-hours. The union is taken again in every row of the answer: over days and months it adds up as the time does,
over another dimension (the cause of a stop) and in the total rows it does not, as a distinct count does not. A row without a value of K is in no
union (`PER_EMPTY_LEFT_OUT`). A longest stretch is cut at the row's days: by day none is longer than a day.

Such a measure takes no `expr` and no `at`. A dimension of a state and a stage split its days as those of `each_day`, each day's time in the row of
the value read at its end; the days in a row that a row of the answer has of one row (of one K) are one stretch. A window over dates takes a `sum` without `merge_overlaps`
only (the others are refused); a trim or a cap may rank by that one. A sample scales a sum, and a union per the entity;
a union per another key it cannot estimate, nor does `intervals` give it an interval.

So the rows held at the end of a day are those held at the end of the day before, plus those that start that day, minus
those that end that day: `opening` + `started` − `ended` = `closing` for every answer row of a `count` (a ticket closed at 00:00
ends that day, one closed when it opened ends the day it opened).

With `at: "HH:MM"` a state is read at that time of each day, not at its end or on any part of it: a row holds **at**
time h of day d when F ≤ d + h < T (or T is none). `closing` reads the last day at h, `opening` the day before the first at
h, `touching`, `each_day` and `average` the days of the row at whose time h the row holds (`at: "00:00"`: a stay from 23:00 to
01:00 is one day, at midnight). A dimension of a state read with it is read at the same moment, and the note on the day
read names the time (`STATE_DAY`: "at 07:00 on 2026-03-20").

`at` together with `opening` reads the same moment on the eve: the opening of 1 March at 07:00 is the census at 07:00 on
28 February, not at the end of that day. `started` and `ended` stay the rows dated on the row's days, whatever their time,
so the flows add up (`opening` + `started` − `ended` = `closing`) only for the readings at the end of a day. At 07:00 a ticket
opened at 09:00 on 28 February is in neither the opening of March nor its starts (it started in February), yet in
March's census if it is still open; one opened at 09:00 on 31 March is a start of March but not in its census.

The first five and `duration` are **states**: summed over entities and dimensions, never over time (by `quarter`, the subscribers of a
quarter are those at the end of its last day, not the sum of three months). A state is **empty**, not 0, in an answer
row whose day read (the day before the first day for `opening`, else the last) is before the data start, or whose
calendar key starts after `as_of` or the end of `period`. 0 means that nothing held inside the data. So the opening of
the data's first day is empty: it is the close of the day before, which the data does not see (a music service's plan log
starts at 00:00 on 1 October 2018: the paid users at the start of October are empty, not 0, though 48 paid rows start
at that very moment; `observed_from` a day earlier would make it 0).

A calendar key has a row for every period in which a state is read, with or without a row that starts or ends in it (a
department with no hire or leave in a month still has its headcount). A model dimension, `cohort_` keys and `cohort`
label the rows as for any fact. A row of a fact dated before its entity's anchor has no cohort (section 4), and so has
a day of a state before the anchor: with `cohort` or a cohort key, a state of
the entity read on several days (`touching`, `each_day`, `average`, `duration`) reads, of the row's days, only those from the anchor on, so
the days by day add up to the days of the month, and the halves of a period to the whole (a ticket open from 25 March,
its customer's first order on 1 April: 3 ticket-days of the April cohort in 25 March - 3 April, not 10). `average`
still divides by the number of the row's days. A state read on one day has a cohort when the day it reads is not
before the anchor: the last day for `closing`, the day before the first for `opening`. The opening is the previous period's
close, the accounting convention: the opening of
April of a ticket whose customer's first order is on 1 April is in no cohort, as the close of March is not.

**Arrivals.** By a cohort (`cohort`, a cohort key), `started` counts a row of an entity's own once more than its starts
from the anchor on: a row that started before the entity's anchor day and holds at the end of the day before it (as
`opening` reads an eve) is a start on the anchor day, as population accounting counts an arrival. The arrival is the row with its own values and labels (a dimension of a state, an hour, a step of an axis: as
at its own start), dated by the anchor day: `period`, the calendar keys, the cohort, a stage and `as_of` read that
day (an arrival on a day after `as_of` is not counted yet). So by a cohort the flows add up, `opening` + `started` − `ended`
= `closing`, in every answer row of a count, the period of the anchor too: the shop's March, cohort March, opens with 0,
9 tickets are opened from the first order on and 15 opened before it are still open on its day, 11 are closed and 13
stay, 0 + (9 + 15) − 11 = 13 (without the arrivals the 15 were in the close and among the ends, in no start); and
`started` by day adds up to `started` by month. The note `ARRIVALS` says so. Not in a life window or by a step of life:
day 0 is the anchor day, and the opening of the days of life counts the rows held on its eve (below), so those flows
add up as they are. A stage key alone makes no cohort: without `cohort` or a cohort key nothing arrives. Shifted, an
arrival moves with its anchor day as any start does: April's row of the March cohort a month back holds March's.

Context on a state:

- filters, `total`, `ignore` and `@share` as on any measure;
- `@shift(n, unit)` moves the days read, not the rows: the last day as the end of a shifted window (section 4: 31
  March a month back is 28 February), the first day by n units or to the day after the day before it moved, the later
  (30 and 31 March, a month back, both fall on 28 February: a row starting on 30 March starts on 1 March, after its
  last day, and reads no day: its opening and its close are both the close of 28 February, no flows); then the data
  start and `as_of` apply to the moved days. The flows of the row read the same moved days, so they add up with its
  states. A row cut by `as_of` moves as cut, as DAX's `DATEADD` moves 1-3 December to 1-3 November: December read on 3
  December is, a month back, the state on 3 November, not the close of November (that is `@parallel(-1, month)`,
  below). Forward (n > 0, `@parallel` too) the moved days end on `as_of` at the latest (section 2): as of 20 March,
  February a month ahead is the state at the end of 20 March and the ends of 1-20 March, not the close of 31 March,
  which the ends of 21-31 March would make, and an `average` divides by those 20 days; a row (without a calendar key, a
  `period`) whose moved first day (as above: 30 January's is 1 March) is after `as_of` is empty (`AFTER_AS_OF`; a state
  read on one day still has a row for each key with a row in force on `as_of`, the last day read: what ended after
  `as_of` and before the moved day counts there too), and the row n units before the
  data's first period reads that period (November a month ahead is the close of December). An end (`ended`) or an arrival
  moved back is counted only when its own day is up to `as_of`. The cohort stays (section 4), as DAX's `DATEADD` moves
  only dates: a `cohort_` key stays the answer row's (the January cohort a month earlier), and an entity is in the row's
  cohort on the day read once its anchor is on or before that day (a customer of the February cohort is in none at the
  end of January);
- `@parallel(n, unit)` reads the whole periods the row's days move to: the state at the start of the first one and at
  the end of the last one (`read: started`, `ended`, `touching`, `each_day`, `average` over those days). December read on 3 December,
  `@parallel(-1, month)`, is the close of November (114);
- a window (`@last`, `@to_date`) replaces the row's days by the window's, only on `each_day`, on a `sum` of `duration` without `merge_overlaps`, and on `touching` with
  `count_distinct`, `min` or `max` (values that do not change when a row is read on more days); not with a shift;
- a life window (`@D7`, `@DAY30`, `@DAY30+`, `@life(a, b)`) reads the state on days of each entity's own life instead
  of the row's days: day n of an entity is its anchor + n, so `@DAY30` reads the rows held at the end of the day 30 days after each
  customer's anchor, `opening` at the end of day a − 1, `touching`, `each_day` and `average` over days a..b; an open window
  (`DAY30+`) ends on `as_of`. As for events (section 4), only cohorts that have lived the window are there, and
  `period`, `cohort` and a calendar key read the cohort date. The data start does not apply to days of life;
- a step of life in `by` (`life_week`, brackets; by the calendar the first from the anchor's day, each to the last day
  of its month) reads each entity's days of each step the same way (an open bracket up
  to `as_of`; a step the entity has not reached by `as_of` has no day, so no row): the survival curve, subscribers at the end of each customer's week, by cohort; a cell is there once its
  cohort has lived it. A stage in `by` is the entity's stage on the day read (the first day for `opening`, not
  the day before, which it reads: the opening of February of a customer whose first order was in January is
  `returning`, as its close is; else the last day): a customer whose first order is later has none. (The stage of an
  opening is the row's first day's, while its cohort is decided on the eve, above: with both, the opening of a
  customer whose first order is on the row's first day is in no cohort, and its rows held then arrive that day, `new`.) Read on several days (`touching`, `each_day`, `average`), each day
  is labelled by the entity's own stage on it, as by a dimension of a state: the days before the anchor have none,
  those of the anchor's period are `new`, the later ones `returning`, each counted in its own row (`each_day` and
  `average` over their own days, still divided by the row's days; `touching` in each stage whose days the row touches), so
  by day and by month the days fall in the same stages (docs/design/states-in-context.md). Not in a life
  window, by a step of life or a key of an axis (days of the entity's own), nor shifted or in a window over dates:
  there the stage of the answer row's day read;
- a key of an axis in `by` (`account_week`) reads each entity's own days of each step the same way: step
  k is the days S + n·k .. S + n·k + n − 1 from the day S of the entity's `since` (n is 1 for `_day`, 7 for `_week`),
  also below 0; `period` cuts them (a week over the end of `period` is read on its last day there, as a month is), and
  they are read from the data start on: a step that straddles it is read on its days from the data start (`closing` at the
  end of its last day, as any step; `touching`, `each_day` and `average` over those days only, `average` divided by their
  number), a step wholly before it on none; `opening` reads the close of the day before the step's first day read, so it
  counts a step for an entity only when that day is not before the data start (a straddling step, its first day read
  the data start: not counted, no row of the entity, as for a step not lived); a step is counted for an entity
  once it has lived the whole of it by `as_of` (the fact's last day of data, when before). An entity without `since`
  is in the empty row, read on the days the request reads without the key. A filter on an axis key is answered with a
  key of the same axis in `by` whose step lies in one value of the filtered key (the key itself; days under a filter on
  weeks); refused without one (a state is never added up over days), on a finer key or another axis. Not built: by
  hours, by two axis keys, with a step of life, a life window, a calendar key, a shift or a window over dates. The note
  `STATE_AXIS` says how the steps are read;
- a trim or a cap (`@no_top1`) ranks the entities as for any measure, by its `measure` in the answer row; a trim or a cap
  by a state (`trim.measure: mrr`) ranks them by their state read on the row's days (MRR at the end of each month), as
  DAX's `RANKX` over a closing balance; in a window over dates, on the window's last day for `closing`, over its days for
  `each_day` and `average` (section 6);
- `@ignore(period)`: `period` does not cut the days read; a calendar key still sets them (the whole month, up to
  `as_of`); without one, the data start to `as_of`, read on `as_of`, with the note;
- refused: a shift or a window with a life window, a trim or a cap in a window, two steps of life, a step of life with a
  calendar key, a life window or a shift (section 8).

A dimension from a measure of a state is the entity's state with no `period`: on `as_of` (`closing`, `opening`), over the
data start to `as_of` (the others); the notes say so. A funnel on a fact of intervals reads its rows at their start
(F, and `time`), as events dated by `from`; `@ignore(period)` on a funnel's step counts each entity's furthest start of
all time up to `as_of`. A fact's `latest_end` may read `{dimension}`s, also when the fact has a dimension of a state (it
is read on each row with the tables its dimensions reach), unless one of them is itself a dimension of a state.

`started` and `ended` take every modifier an ordinary fact takes. They are counted up to `as_of` as every measure is
(section 2: `started` on the row's first day, `ended` on the day after its last); before `observed_from` they still count
their rows (a state is empty there, a flow is known). A ticket opened or closed
after `as_of`, in a row's period, is in neither, as it is in none of the states of that row, so the flows add up as of a
past day too (as of 10 April, April's opening plus the tickets opened less those closed on 1-10 April is the census of
10 April; the 4 closed on 11-14 April are not counted). The rows without F are not after `as_of`: `started` still counts
them where an ordinary fact counts its rows without a date (section 1). Shifted, they read the moved
days as a state does (`@shift` up to `as_of`, `@parallel` the whole moved periods: April as of 10 April reads all of
March); a row after `as_of` is empty (section 4).

A **dimension of a state** (`plan_then: {fact: subscriptions, expr: plan}`) labels a row of any fact with an entity: the
value of `expr` on the row of the interval fact with the same entity that holds at the row's time (`time`, else
`date`: F ≤ the time < T), the one with the latest F when several hold (then a value before none, then the greater
value); none when none holds, and none for a row without an entity (without a value of `per`): a subscription of nobody
does not label the orders of guests. With `table`, the value is `expr` on the row of that table the interval's row reaches
through its joins (section 1; not through a bridge). A legacy plan open since December that a basic plan overlaps from 10 to 20 January labels
orders of 15 January basic and orders of 25 January legacy again. An event at the moment a row starts is labelled by
that row (MetricFlow's SCD2 join: `valid_from` ≤ the time). Where F or T is an instant the comparison is of instants (section 15), and the row's time, when it is a clock without a
zone, is that of the zone the request reads: in the hour that comes twice the plan of 02:10 in winter time follows that of 02:50 in summer time. Where neither is, the clocks are compared as they are. With `before: true` the dimension is read **just before** the
row's time: the row with F < the time ≤ T (the same pick when several): an order on the day a basic plan replaces a pro
one is on pro, a cancellation is labelled by the plan it left, an upgrade by the plan it came from. Where `from` is SQL
of a day (`CAST(started_at AS DATE)`, `date_trunc('day', started_at)`), a row starts at no known time of its
day, and `before` reads just before the **day** of the row's time D: F < D ≤ T. A prescription written at 08:00 whose
supply is in force from its date is not in force before itself, nor before another of the same day. (The end of a row of the
same fact is read at its own time.) A column alone
(`from: started_on`) is compared as it is, for the model does not say what it holds; an engine that read its type notes it
(`COLUMN_TYPE`) when it is a DATE read beside times. On a fact of
intervals, `started` reads it at F and `ended` at the moment the row stops holding (T, or the end of the day of its `latest_end` when that
is earlier), as MetricFlow joins an SCD2 table at a measure's own time (an end counted on its end date): a paid stretch
ended by a downgrade is labelled by the plan that followed, and, with `before`, by its own; a filter on the dimension
reads the same moment, in `filters`, under `or` and `and` alike. A state read on one day (`closing`, `opening`) reads it at the end of the day it reads, as itself, in a breakdown and in a
filter alike: salaries in force on 31 December by the title in force on 31 December. A state read on several days
(`touching`, `each_day`, `average`) reads it at the end of each day: the (row, day) pairs of the table above are labelled one
by one, so a row's days are split where the value changes (payroll by the department in force on each day: the days
before a transfer go to the old department, the rest to the new one), and with `touching` a row is in every group it was in
on one of its days. A day at whose end none of the entity's rows holds has no value. A condition (`where`, a modifier's,
a measure's) reads it on the same days, also with a dimension through a bridge (section 1), on each of the rows met
there: `{"or": [{"segment": "b2b"}, {"wallet_then": "high"}]}` keeps a subscription held on a day read when one of the
customer's segments is b2b or the wallet is high at the end of that day, once in each segment that passes.

With `agg: count` (`runs_at_once: {fact: runs, agg: count, per: student}`) the dimension is not a value of
one of the rows in force but their **number**: how many rows of the interval fact with the same entity (the same value
of `per`) hold at that moment, by the same rules of moments (F ≤ the time < T; `before`; the end of the day a state is
read on). It is 0 where none holds, as any count, and has no value for a row without an entity (without a value of
`per`), which has no such rows. A row of the interval fact itself is among those it counts, from its own start; so a
state filtered to 2 or more is what overlaps another row of the same key (DAX's events in progress, a COUNTROWS over a
FILTER of the table on the row's own key and dates, as a calculated column).

With `per: D` (a dimension of the fact of intervals' table or of a table it joins) the rows are looked up by their value of D
instead of the entity: a row of any fact that reaches D is labelled by the interval rows whose value of D is the row's,
with the same rule; a row without a value of D has none. So a rate that holds from its day until the next rate of its
currency (`until_next: currency`) gives every order the rate of its currency on its day (`amount * {usd_rate}`, section 5),
and an order before its currency's first rate, or in a currency without rates, has none.

With `per: P`, a parameter of the model whose dimension is D (`of`), the rows are looked up by the request's value of P
instead of the row's value of D: every row of any fact is labelled by the interval rows whose value of D is the value
the request chose (section 2), in force at the row's time, with the same rule. So `report_rate: {fact: rates, expr:
usd_per_unit, per: report_currency}` is the rate of the report currency on each row's day, and `amount * {usd_rate} /
{report_rate}` the order in the report currency; a value with no rows in force (a currency without rates) leaves
every row without one.

A parameter P read in the model's SQL (`{P}` in a base measure's `expr` or `where`, a filter modifier's `where`, a
dimension's `expr`) is, for the whole request, the literal of its value: the request's (one value in `filters`) or the
default. The rows are those of the model written with that literal in place of `{P}`; a dimension that reads one
(Looker's dynamic dimension) labels and filters every row by the expression the literal selects. A parameter with `values` is
read the same way in a derived measure's formula (`revenue@D{P}`: a life window of its value), a nested measure's `of`,
a funnel's `within` (`"{P} days"`) and as the whole `drop_above`, `drop_below` or `drop_largest` of a trim or `quantile` of a cap. With `values` a
request's value outside the list is refused; without `of` and `values`, a value of another kind than the default (a
text for a number) is refused.

**The kind of a measure** (Lenz and Shoshani 1997, section 5, figures 7 and 8). A base measure is a **flow** (what happened
over a period: orders, revenue; `kind: flow`, the default), a **stock** (a level on one day: a balance, an inventory,
the subscriptions in force; `kind: stock`) or a **rate** (a value per unit: a price, an exchange rate; `kind: rate`). A
stock adds up over entities and other dimensions, never over days; a rate adds up over nothing; both are averaged,
minimised and maximised freely (figure 7: over time `sum` is not ok for a stock, `avg` is; figure 8: `sum` is not ok for a
value per unit). A measure of a fact of intervals read `closing`, `opening` or `average` is a stock by its reading, one read
`each_day`, `duration`, `started`, `ended` or `touching` a flow (stock-days, the time held, the rows that start or end, those held on any day); its `kind` may
say so, or `rate`, and is refused otherwise. The states of this section are the stocks the engine reads right by
itself: a row of the answer reads them on one day (`closing`, `opening`) or averages them over its days, never sums them.

The kind of a reference: a share (`@share`) or a relative change (`@relative_change`) has none (a ratio); a funnel's step is a
flow; a nested measure's `avg`, `min`, `max`, `median` or quantile has the kind of its values, its `sum` too, except per a
calendar key, a step of life or an axis key (then a stock gives a flow: the levels of the groups' days added up), its
`count` is a flow; a formula has the kind of its measures when they all have the same one and it only adds, subtracts,
negates or scales them by numbers; else none. Refused, each with the reason and what to write instead:

- at load: `kind: rate` with `agg: sum`; a nested `sum` of a rate; a nested `sum` of a stock per a calendar key longer
  than a day, a step of life of more than one day or a week of an axis (the closing tickets of three months added up for a
  quarter). Per day it is stock-days, the sum over the days of the levels (as `read: each_day`); per the entity or a dimension
  it is the stock of the entities or the values, summed;
- in a request: a `sum` or `count` of a stock of a fact of events (`kind: stock` without `read`, a periodic snapshot
  declared as a plain fact) in an instance whose row holds more than one day: no `day` key, no step of life or axis key
  of one day (`life_day`, `<axis>_day`, `<axis>_hour`), no life window of one day, and a `period` (as it cuts the
  instance) longer than one day or none, the total rows of a request by day too; under a window over dates (as a state:
  `a window adds up a stock's days`), except under a nested measure per the stock's own period (the day, or the `grain` of its fact), whose window
  only chooses the periods that are its groups, each level read apart: `avg_headcount@last(5, quarter)` over `{agg: avg, of: headcount,
  per: quarter}` is the mean of five quarter ends, for a year the opening one and its own four (DAX's `AVERAGEX` over the quarters of
  `DATESINPERIOD`); and `running` or `payback` along a date, a step of life or an axis of a formula that
  reads a stock (along a cohort key it adds up cohorts, not days). A nested measure per day (`daily_balance: {agg: avg,
  of: balance, per: day}`) reads the stock in groups of one day, so by month it is the average of the days' totals.

MetricFlow answers a sum of a stock over a period by reading it on the period's last (or first) date that has rows
(`non_additive_dimension` with `window_choice`), DAX by `LASTNONBLANK` or `LASTDATE`. A snapshot declared as a plain fact
is refused here instead (a deliberate difference): the last date with rows in the row may lack an entity whose snapshot is
missing that day, and its value then disappears from the sum without a word. Made a fact of intervals (`from: day, next:
account`), the same rows are read `closing`: each entity's latest value held on the row's last day, the semi-additive
reading that survives a missing day.

## 11. Rollups

A rollup (`rollups:` in the model) changes no answer, only where it is read from. A rollup R of fact F holds, for every
group of F's rows with the same date truncated to R's grain (any calendar period of the model), the same anchor day (with `cohort`) and the same value of
each of R's dimensions: each of R's measures over the group (the measure's `where` applied, a `{dimension}` of its value
read on each row; for an `avg`, the sum of its values and their count; for a `stddev`, the count of its non-null values
`__n_<measure>`, their mean under the measure's name and their sum of squared deviations `__m2_<measure>`), the number
of rows, and for a measure with `where` the number of rows it counts; and the day it was built as of, B. F's rows meet the tables of
its dimensions by their keys, one row per key, as in an answer over a key that repeats (section 1), whatever is known of the keys when it is built; the comment of its table says so (`__one_row_per`). Over data in which a key it was built
by repeats, or was not counted, a rollup that does not say so is not read: the rows are, and `Compiled.rollups` says why. A dimension
from a measure holds its value as of B (section 1). A rollup also holds hidden columns `__orphan_<dimension>_<hop>`
(one per measure with `where` too) counting the rows whose key is not empty and finds no row of the table a join on the
way from F to a stored plain dimension (a key dimension's table, or a plain dimension of F's rows the rollup answers)
points to; the joins the rollup's measures read at its build (a value or `where` dimension and a `per`) have them too.
A merged `stddev` group is `sqrt(M2 / (n - 1))` while n > 1,
empty for no value and one value, as the rows' `stddev`; its groups are merged by Chan, Golub and LeVeque's formula:
M2 = Σ M2_i + Σ n_i (mean_i − μ)², μ = Σ n_i mean_i / Σ n_i (section 5, the table of aggregates).

A rollup of a fact of intervals is a **daily snapshot**: for every day d up to B and value of R's dimensions on which
any row holds, each measure's sum or count over the rows in force at the moment of d the measure reads (section 10).
It answers `read: closing` (the value of the piece's last day read), `opening`, `average` (the sum of its days divided by
the days of the piece) and `each_day` of sums and counts, under the same conditions as below, with the grain of days; a
window, a life window, a step of life, a stage, a second time axis and cohorts read the rows. The days after B are
taken from the rows that reach past B, grouped by R's own SELECT.

With `partition: month`, B is a day per calendar month: a month is held up to its own day (a rollup of months: only a
month whose day is its last one or later), a month without one up to the oldest day, and "the periods before C" below
are then every held range; the gaps between them and everything after are read from F. Rows without a date are those of
the last whole build.

An instance (section 3) is read from R, instead of from F's rows, when all of these hold:

- its measure is one of R's (a `sum`, `count`, `min`, `max`, `avg` or `stddev` of F); it has no trim (and is no trim's
  ranking instance) and no nesting;
- every model dimension it is broken down by, every dimension of the request's `filters` it is cut by, and every
  dimension of its filter modifiers is one of R's, or is a plain dimension of the table of one of R's key dimensions or
  of a table that joins to it, and R's key column is checked unique by the engine's data profile (a key not checked as
  unique, or checked and repeating, does not fit: `RollupUse.why` says so); a dimension reached through a bridge on
  the way from that table is not answered by its key; a distinct count is read from the rows as before;
- when it reads the anchor (a life window or a cohort key of a fact with an entity, `cohort`, a step of life, a stage),
  or is broken down or cut by a dimension from a measure, R has (`cohort` and) its anchor day counted from the anchor
  in use (the entity's default `anchor`; not another one a request chooses with `anchor`);
- the request reads no `snapshot` and no `known_as_of` (R holds the rows as they were when it was built);
- every calendar key it is broken down by is R's grain or made of whole periods of it (a month of days or of months, a
  quarter or a year of months or quarters, a week of days only); with a grain coarser than a day, it has no life window
  and no window over dates, and `period` and `cohort` start and end on R's periods; a shift moves dates by whole
  periods of R's grain (by days or weeks only with a grain of days);
- it is fresh or it is completed (below).

It is **fresh** when the last day it reads (the end of the dates section 4 keeps for it, else `as_of`) is on or before
B, and, when it is broken down or cut by a dimension from a measure, B is `as_of`. Else it is **completed** when it
is not broken down or cut by a dimension from a measure and the first day it reads (none: no bound) is before C, the
first day of the period of R's grain that holds B + 1 (B + 1 for days; the first of B's month for months, unless B
is its last day): then the instance reads R's rows of the
periods before C and its rows without a date, and F's rows dated on or after C grouped as R groups them (Cube's lambda
pre-aggregations, Looker's union of fresh data). The rows of a day after B that R holds (there when it was built) are
then read from F, not from R.

Its value in an answer row is then the sum (`sum`, `count`), the minimum or the maximum of those rows' values (for an
`avg`, the sum of their sums over the sum of their counts, empty when that is 0; for a `stddev`, the merge by Chan's
formula above, empty when the merged n is below 2) over the rows that pass the
instance's conditions of section 4, read from R's columns (dates moved by its shift, as F's rows are); a row makes an
answer row where the measure has rows; a window over dates adds up the days of each row's window from them. When a
dimension is answered through a key dimension of R, its rows are `LEFT JOIN`ed to T on the key and on to the tables T
joins to, and the rows whose key finds no row of T are in the empty group of its dimensions and counted in the
answer's `ORPHAN_ROWS` note as F's rows are (the hidden orphan columns for the joins up to T, a flag over the rows
count for the joins after it): every rolled part counts every join the answer reads a dimension through, not only those
its own dimensions need (a part of F's rows counts them all too, so the largest count is the same), and the rows after a
stale rollup's day keep the key dimensions such a join needs. A join the rollup cannot tell (a dimension read through a
key no key of the rollup holds) is named in `ORPHANS_NOT_COUNTED` (a rollup answers it): its count is not known and no
`ORPHAN_ROWS` is given for it. So it equals the value over F's rows: a sum of only empty values stays empty, a key
without rows is 0, and a rollup that does not fit says why ("it has no <dimension>", or names the key that was not
checked or repeats).

Of several rollups that answer an instance, the one read is a fresh one, the first in this order: without `cohort`,
the coarser grain, fewer dimensions, the order of the model; without a fresh one, the completed one with the latest C
(the fewest of F's rows to add), the first in that order among those. A rollup that answers it neither fresh nor
completed (or that is not built) is not read, with no note: the rows give the same numbers (the compiled query's
`rollups` and `check` say which rollup was not read and why). Rows of F added or changed after R was built and dated
before C, and dimension tables changed since, are not in R: a rollup is built again after every load.

## 12. The rows behind a cell, changes, differences, mix and rate, approximate counts, samples

**The rows behind a cell.** For a request Q, a cell C (a value of some of Q's keys; a key of Q left out of C, or a
subtotal or total flag, means every value of it) and a base measure M of the measure asked (section 3), the rows behind
C are the rows of M's fact that the instance of M in Q puts into C's answer row: the rows of section 4 (its conditions,
dates, life window, shift, trim) whose keys of section 5 are C's. A row reached through a bridge once per value of
the bridged key (section 5) is there once per such value in C. Each is shown with its entity, its own date (not moved by
a shift), its anchor when M counts from it, the dimensions asked for (each with one value per row; a dimension with
several values per row is refused; when a request asks for none, the measure's `drill` list in the model, checked at
load: known dimensions, one value per row of the fact, not through a bridge) and M's value on it; for a cap, the value
scaled by the entity's factor (section 6). A column the model keeps `private` is not shown: a distinct count of one has 1 on a row that has a value, and an
entity whose key is private is left out of the rows (docs/design/private-columns.md).
So the values of the rows behind C add up, by M's aggregate, to M's value in C. An empty cell has no rows: when its
period starts after as_of (nothing is known yet) there are none, and when its measure is empty because its fact has no
link to a dimension the instance reads, the rows are refused with that reason.

For a **window over dates** (`@last(n, unit)`, `@to_date(unit)`), the rows are the fact's rows on the days of the
cell's window (section 4), each once, whichever other answer rows' windows also hold them: a row is not repeated for
each day of the window. The date shown is the row's own date (not moved by a shift), and the cells by a key a filter
does not cut the row by still add up to the cell.

For a **state**, the rows are the intervals in force in the cell (read on its day, on days or on any day, section 10),
with a column `days`: the number of days of the cell the interval holds (or its part, with a dimension of a state or a
stage; 0 for an interval held at the opening before the cell's days). They read the instance's own conditions (the
request's filters left to it, the measure's own `where`, its filter and `where` modifiers), its life window and its
period, not only the request's filters: no day outside the life window or the period is shown, and a state broken down by
a dimension of another state reads that dimension as the answer does. Each row's value is its part of the state's
value in the cell (for `each_day` and `average`, its value times its days or its share of the piece's days; for a cap or a
trim, scaled or left out). Summed, the rows' values are the cell; by a `count_distinct` the distinct values of the rows
are its value.

For a **funnel's step**, the rows are the funnel's keys whose best start (section 4) lies in the cell and reached the
step, each once (a key through a bridge once per value of the bridged key). Each row: the entity (and the key of a
funnel per a dimension, when it is not among the dimensions asked for), the start's date, the dimensions asked for on
the start row, a column named after each step with the time of the first row of that step on the key's best path
(empty after the furthest step reached) and the value 1; the sum of the values is the cell. A funnel's time to convert
and a formula over a funnel's step are refused by name.

For a **nested measure over a formula** (or over a calendar grain or several keys of `per`, counted by an inner
statement), the rows are the inner groups the outer aggregate reads: one row per group of the keys of `per` (the
entity's key named as the entity table names it; a dimension, calendar grain, cohort key or step of life by its name;
a combination of keys one column each), with the inner measure's value on the group, named as `of` writes it, empty where a guard of it or under it does
not hold in the group; groups without a value of a key of `per` are left out, as by the outer aggregate. Applying the measure's outer aggregate
(`median`, `avg`, `sum`, `count`, `min`, `max`, a quantile, `stddev`) to the rows' values gives the cell. A measure
over one base measure without a guard, per the entity or per one dimension, keeps the rows of that base measure. A nested measure with a
window over dates, of another anchor, or a formula over a nested measure is refused by name.

Refused, with the reason: a window over dates of a state, a state read on `each_day` by `count_distinct` or reading `{day}`
on each of its days, a formula over several facts or over instances with different conditions, keys or trims, and a
measure whose fact has no link to a dimension its instance reads (the answer is empty there, with a note; the refusal
names the missing link). A nested measure with a window over dates or of another anchor, a funnel's time to convert, a
formula over a funnel's step or a nested measure, and columns of a nested measure's inner groups are refused as said
above.

**Changes.** The changes of a measure M by a dimension D for a request with `period` P are the answer to the request with
M, M@shift(n, u), their difference (under a trim or a cap by a quantile M@delta(n, u), both periods cut at one
threshold, section 6, so it can differ from the two values beside it: note `TRIM_POOLED`) and D as its only key, with the totals row, ordered by the difference's absolute value,
the largest first; n, u is the shift asked, or by default the length of P in months when P is whole months, else in days,
backwards. The share of a member is its difference over the whole's (the totals row) when M is additive over D: every
instance a `sum` or `count`, untrimmed, its fact not reaching D through a bridge, M a sum or difference of them; else
there is no share.

**Differences.** For two requests A (the start) and B (the end) of one model, each with one measure and the same `by`,
`totals`, `subtotals`, `fill` and `min_group`, the differences D1 ... Dk are: the measure's name, when it differs; each
modifier of one reference and not of the other, two that cannot stand together in one reference (two life windows,
trims or caps, shifts, windows over dates, anchors, two `before`, two `after`) being one difference; each condition of
one request and not of the other, where the conditions of a request are its `filters` (each one dimension's values) and
the parts of its `or` and `and` joined by their top AND, compared as written after parsing, and a condition on one dimension
replacing the only other one on it being one difference; and each other key of a request whose parsed values differ
(`period`, `cohort`, `as_of`, `having`, `anchor`, `snapshot`, `known_as_of`, `sample`, `approximate`, `guards`, a parameter's value; a `period`
or `cohort` counted back from as_of is its dates in its own request). A filter modifier without `where`, of one
reference and not of the other, whose filters (each a dimension and what it allows) are exactly the conditions of the
other request and not of its own, is one difference with them (both taken from B together); it is no difference (the
steps keep A's form) when every modifier of both references is a filter modifier, every measure of both, down to the
base measures, is neither nested nor a funnel's step nor guarded, neither reference has a share or a comparison,
and no dimension of those filters is in `by`, a state or not a dimension: a filter and a filter modifier then cut the
same rows (section 4). A share or a
comparison of a reference (`@share(x)`, `@delta(n, unit)`, `@relative_change(n, unit)`) is part of it: when the two
differ, the measure is one difference. For a set S of differences, the step R(S) is A with each difference in S taken from B; R(none) is A, R(all)
is B; each step is a request, with every rule of this file. In a row r of the breakdown (its keys and total flags), v(S)
is R(S)'s value in r; a step without the row r has its measure's value over no rows there: 0 when every instance of the
measure is a `sum`, `count` or `count_distinct` (or a nested `sum` or `count`), not of a funnel or a fact of intervals,
and the measure a sum or difference of them; else empty. The part of Di in r is
sum over S not holding Di of |S|! (k - |S| - 1)! / k! (v(S + Di) - v(S)), the Shapley value; the parts add up to
v(all) - v(none). Where some v(S) is empty, every part of r is empty. When some step of the measure's differences
cannot be computed (refused), the measure's differences are one difference; if a step still cannot be, the difference is
refused. The values are read as doubles; the parts are computed from them exactly and each rounded once.

**Rows on one side only.** For a difference from A to B whose every step's measure in a cell C is the sum of the values
of its rows behind C (one base measure, a `sum` or `count`, or a nested `sum` of one, of one fact F the same on every
step), let R(S) be the multiset of the rows behind C of the step R(S) (the rows behind a cell, above: each the row's
entity, its own date, the dimensions asked for, its value). The rows of A only are R(none) less R(all) as multisets (a
tuple t with more copies in R(none) than in R(all), that many times); the rows of B only are R(all) less R(none). A
row t of A only is left out by Di when R({Di}) has fewer copies of t than R(none); a row of B only by Di when R(all
less Di) has fewer copies of t than R(all); a row left out by no single difference is said to be left out by two or
more together. So the values of B's rows less A's add up to v(all) - v(none) in C. Anything else is refused. With
the key K of F's table (the `key` of its entry of `tables`; the entity's key on the entity's table), a row is a value
k of K: n_S(k) its copies in R(S) and x_S(k) the sum of their values. k is of A only where n_none(k) > 0 = n_all(k),
of B only where n_all(k) > 0 = n_none(k), changed where both are > 0 and n_none(k) differs from n_all(k) or x_none(k)
from x_all(k); a changed k names Di where x_{Di}(k) differs from x_none(k) or x_{all less Di}(k) from x_all(k) (a
relative 1e-9). The values of B's rows less A's, and of the changed rows x_all less x_none, add up to v(all) - v(none).

**A part split inside the measure.** With `split` "formula", the measure M is the same derived measure on both sides
(not a difference), a formula f over the measure references of its own formula, using `+`, `-`, `*`, `/`, a minus
sign, numbers, `nullif` and `coalesce`; a reference that is itself a derived measure with such a formula (no guard,
share or comparison) is replaced by its formula, down to at most 3 levels and 8 leaves t1 ... tn (else refused), and
the leaves form a tree H (each node's children: the references of its formula). Each step R(S) also computes each tj
with R(S)'s modifiers of M, x(S) the vector of their values in a row (0 over no rows for a sum or count, else empty).
For the change from x = x(S) to x' = x(S + Di), phi_j is the Winter value of leaf j in the game T -> f(x' on T, x
elsewhere) with the hierarchy H: the average of j's marginal value over the orders of the leaves in which the leaves
of every node of H are contiguous (one level: the Shapley value). The piece of Di through tj is sum over S not holding
Di of |S|! (k - |S| - 1)! / k! phi_j(S, Di) (the differences as the outer unions); the pieces of Di add up to its
part, and the pieces under a node to that node's piece one level up. Where f(x(S)) differs from v(S) by more than a relative
1e-9 in some step, or a value f needs is empty, or f divides by 0 in some game, the row is not split. With `split`
"mix", the requests have one dimension (or stage) D in `by` and the totals row, M is a ratio a / b of sums as in mix
and rate below (on each side), and in the totals row the change from S to S + Di is split into the sums over the
groups of D of the mix and the rate parts of mix and rate (below; each group's mix counted against the whole's rate),
the pieces weighted as above; the groups' rows are not split. Where the groups' a or b do not add up to the totals
row's in a step, M there is not a / b, b is 0 over the groups, or a group has a without b, the totals row is not split.

**A model before and after a change.** For two models A and B (YAML mappings, their bases merged in), the
differences D1 ... Dk are the keys where they differ: each key of an entry of `measures`, `dimensions`, `modifiers`,
`facts`, `tables`, `funnels`, `parameters` (an entry added or removed is one key), each key of another top mapping,
any other top key; `name`, `controls`, `saved`, `rollups` are not differences. The model M(S) for a set S of them is A
with the keys of S taken from B (removed where B has none). For a request Q (a saved request of A and B, or a request
given): Q is unchanged when its SQL on A and B is the same; else its differences are the Di whose model M({Di}) moves
its SQL from A's, or M(all less Di) from B's (all of them when those do not give B's SQL); a saved request whose body
changed has one more difference, its body. With the data, the answers on A and B are compared by their keys and total
flags; two values are the same when both are empty, or both NaN, or within a relative 1e-9. Each measure whose values
differ in a row of both, or that has a row in one only, gets the difference above with Q on M(S) as the step of S; where a
M(S) does not load or refuses Q, a difference that reads an entry another adds (in its value in B) or removes (in its
value in A) is joined with it, then the differences of one entry, then all of them, and that is said. The difference is
not given, with the reason, where the difference above refuses Q.

**A number from outside.** A query X (one SELECT the drafts' reader reads, its views and semi-joins written into it;
else refused) is read as a request R with `"fill": false` (only the rows with data, as SQL groups keep them):
X's table is a fact's table; each aggregate is the base measure of that fact (no `date` of its own, not nested, not
a funnel step) with the same aggregation and the same expression and condition as sqlglot writes them, else the one
with the same aggregation and expression and the fewest conditions, with a gap; a select item of several aggregates
a formula of R; a formula of R takes only the operators and functions `with_formulas` takes (arithmetic, comparisons,
`BETWEEN`, `CASE`, `nullif`, `coalesce`, `greatest`, `least`, `abs`, `round`, `%`, and the calculations over rows), any
other operator or function (`//`, `||`, `CAST`, a string function, ...) refusing the query by name; a condition keeping
whole days of the fact's date bounds `period` (an open end: the first or last day of the column); a condition on a
column that a dimension is (its table, its expression the column) a filter (`<>` and NOT IN with `empty: false`, as SQL
drops empty values there), else a gap; a key a dimension or a calendar grain of the fact's date, else refused; an inner
join that leaves out rows of its many side, with no condition on its table, a gap; HAVING each condition one measure
against numbers (also a measure the query does not select, not added to `measures`; two bounds of one measure one
`between`; `OR`, a second condition on one measure, a condition on a grouping column and HAVING next to a window
function are refused by the reader), the request's `having`; a UNION ALL of selects over the same fact whose keys and
measures are the same and whose conditions are the same but one, a disjoint list of values on one column of every
branch, is one select over that fact with the union of those values as one filter on its dimension (`status =
'completed'` and `status = 'refunded'` is `status: [completed, refunded]`), provided no key gets a row from two branches
(counted in the data; a key with two rows refuses the query); the other UNION, INTERSECT, EXCEPT, UNION ALL BY NAME,
LIMIT in a branch, branches of different tables, keys, measures or HAVING, conditions that are not disjoint lists on one
column and a branch with a window function or a WITH of its own are refused by the reader; an aggregate over a view
that aggregates (its measure one aggregate of the fact, per a key) is a nested measure: the model's with that inner
measure, aggregation and `per` (the entity, a calendar grain of the fact's date or a dimension), else a definition of
the request's `define`; the view's keys the query keeps are the request's `by`, the keys it does not keep are `per`; a
window function over the groups is a formula of R when its kind is read: a running total (`sum(x) OVER (ORDER BY d)`
with `d` the query's date key and `PARTITION BY` every other grouping column) is `running(x)`, a total over every row a
share of a total (`sum(x) OVER ()`, `min(min(x))`, ...) is `x@total` and one over a partition (`PARTITION BY k, ...`)
`x@by(k, ...)`, with arithmetic around the windows the formula's own; a running total ordered by another key or
restarting on fewer columns, a window with no date key, a rank, `lag`, `lead`, `first_value`, a moving frame, a window
in a branch of a UNION ALL and a number in its ORDER BY or PARTITION BY are refused, named. The difference
from X to a request Q is: step 0 X's value in a row (0 for a sum where X has no row, else
empty), step 1 R's value less X's (the gaps), then the difference from R (as Q's `as_of`, `by` in Q's order) to Q with
its steps shifted by one; when Q's `fill` is true and X has no row for a period the model keeps (counted in the
data), that missing row starts at 0 and step 1 is the named gap `the model keeps a row for a period without rows`.
Refused: Q with `totals` or `subtotals`, R's `by` not Q's, X of more than one value.

**Mix and rate.** For a request Q with one measure M, `period` P and a dimension D (or two dimensions, D being then
their pairs of values: a group is a pair, every rule below the same): the end period E is P cut to as_of
(its first day to the earlier of its last day and as_of), the start period S is E moved by the shift asked, or by
default by one unit when P is written `this week`, `this month`, `this quarter` or `this year`, else by the length of
P in months when P is whole months, else in days, backwards (each end of E moved, the last day as the day before the
moved day after it). M is either a ratio a / b, a derived measure whose formula is a
division (its divisor maybe in `nullif(., 0)`) of a and b, each a sum or difference of instances that are `sum`,
`count`, `count_distinct`, funnel steps or nested `sum` or `count` (times a number), untrimmed, with M's modifiers on
each as on M; or, with `per` V, a sum a = M of such instances and b = V; or, without `per`, a sum a = M whose measure
has `volume` W in the model, and b = W with M's modifiers on it (appended to W's own). Anything else is refused. A
`volume` of the model is checked at load time: its measure a `sum`, `count` or `count_distinct`, a nested `sum` or
`count`, a funnel's step, or a formula that is a sum or difference of such measures (with numbers multiplying or
dividing them), and W a reference to such a measure, not the measure itself, without a trim, a cap, a share or a
comparison. The two requests
are Q with `period` S and E, `as_of` Q's, by D with the totals row, `min_group` false; for a group g and a period p,
a_gp and b_gp are its values (0 where the group has no row), A_p and B_p the sums over the groups; a group with a_gp
and b_gp 0 in both periods (a row of another fact of M, a guard's) is not a group of the split. When A_p or B_p is
not the totals row's value within a relative 1e-9, or M in the totals row is not A_p / B_p (a ratio) or A_p (a sum)
within it, or D has no link to M's facts, there is no split: every share and part is empty. When B_S or B_E is 0 the
same. Else s_gp = b_gp / B_p, r_gp = a_gp / b_gp where b_gp is not 0; a group with b_gp = 0 and a_gp = 0 in one
period takes there the rate of the other (0 in neither). The factors of a group in p are (s_gp, r_gp) for a ratio,
(B_p, s_gp, r_gp) with `per`; v(on) is the product of the factors, each taken from E where its bit of `on` is set,
else from S; the parts are the Shapley values of v over the factors (section 12, Differences) — volume, mix, rate —
except that the mix less the mix of the same game with r_gp replaced by A_p / B_p (the group counted against the
whole's rate; the sum of these over the groups is 0). A group with a_gp not 0 and b_gp = 0 in a period has no parts;
its `part` is (a_gE / B_E - a_gS / B_S) for a ratio, (a_gE - a_gS) with `per`, less that same centring term. A
group's `part` is its parts added; the totals row's parts are the sums over the groups, its `part` A_E / B_E - A_S /
B_S (a ratio) or A_E - A_S. Computed in rationals from the doubles read, each rounded once.

**Drivers.** For a request as in mix and rate and a list of dimensions (the model's, in its order, by default), each
of the first `max_dimensions` is split; a dimension with more than `max_groups` groups in a period, refused, without a
link, or without a split is left out with its reason. For one that is split, with change C (the totals row's `part`)
and sign σ of C: mix and rate are the sums of its groups' parts; for each group with a rate in both periods, u_g is
its rate part's weight (the rate part with r_gS = 0 and r_gE = 1) over the sum of those weights, and its lift
(rate_g - u_g * R) / (1 - u_g), R the sum of those groups' rate parts (u_g < 1); the top group is the one with the
largest σ * lift. explained = min(1, (max(0, σ * mix) + max(0, σ * lift_top)) / |C|), empty when C = 0. A dimension
with explained below `min_share`, or with one group, explains nothing. The rows: the others, by explained, then by
max(0, σ * mix) + max(0, σ * lift_top), largest first, then by name. A ranked dimension whose value is a measure
sharing a base measure with the measure searched (through derived measures, modifiers ignored) is named in `DRIVERS_OWN`.
A candidate may be a pair of dimensions (a group is a pair of values, as in mix and rate); it is named in `DRIVERS_OWN`
when either of its dimensions would be.

**The tree.** For a request Q as in mix and rate, a list of candidates, depth L (1 to 3), branches K (1 to 5) and a
budget B of statements (a candidate's split counts as one, whatever it is read with): the root node is Q at level 0, with weight W = 1. A node is searched as drivers searches Q
(its candidates the list less the dimensions on its path and less those the root left out for no link or a refusal,
while the tree has run fewer than B statements; the ones past it are named in `DRIVERS_CUT`); its dimension is the
first ranked not named in `DRIVERS_OWN`, else the first ranked, else none. Its row holds its measure in both periods
(the whole's of its request), W, its split's volume (the root's), mix and rate times W, the top group and its lift times
W, explained, and its part: at the root the change C, below the part its group was given. Below a node at a level under
L - 1 with dimension D and change C of the root: the groups g of D with a rate in both periods whose part
W * rate_g has the sign of C and |W * rate_g| >= min_share * |C|, the largest first, at most K; each is a node one
level down, its request the node's with the filter D = g (`empty: true` for the empty value; both values for a pair),
its measure the node's measure, at the root of a sum a with volume b the formula (a) / nullif((b), 0); its weight W *
w_g, w_g the group's rate weight (the rate part of the same game with r_gS = 0 and r_gE = 1); its part W * rate_g. A
node whose split's a or b over its groups is not its group's a or b in the node above within a relative 1e-9, in either
period, has no dimension, with the note `DRIVERS_TREE_SKIPPED`. So a node's mix and rate add up to its part, and its
children's parts with the rate parts (times W) of its groups not below add up to its rate.

**Revisions** (why a number sent at a moment changed). For a request Q with one measure M and a moment T (`sent`), the
reading then is Q with `known_as_of` T and the reading now is Q without it, both as of the day the reading then is as of
(Q's `as_of`, else T's day less `as_of_lag`) and over the same dates (a relative `period` resolved there), so the only
difference between them is the rows loaded after T: for a sum or a count of dated rows the change is exactly their sum
(count), unless the late rows also decide which other rows count (a trim, a watermark, a filter on a dimension from a
measure). By a
dimension or a calendar key D (`day`: which days the late rows were for), each group's `then`, `now` and change (a
group without rows in a reading is 0 there for a sum or a count, else empty), the largest absolute change first, at most
`limit`, with a `share` of the whole's change when M is a sum or a count whose groups add up (as `change_by`); the whole's
row last. The note `REVISION` counts the rows of each fact with `loaded_at` loaded after T in Q's period and filters, a
count of the fact's rows read over its rows loaded after T. A fact without `loaded_at` is read whole in both readings, so
its late rows change neither (the note says so). The reading then is today's data less the late rows: a row changed or
deleted in place since T, or a dimension's value rewritten, is in neither reading and makes no change here; to see it,
compare with the number as it was sent (the contracts' reported days keep it).
`revision_drivers` ranks dimensions as drivers does, each split into mix and rate as above with the reading then in
place of the period compared with and the reading now in place of `period` (same dates); a sum without a volume is
refused there, its groups' own changes being `revision` by the dimension. No noise: the change is the rows loaded late,
not a draw of entities (`intervals` is refused).

**The noise of a split.** With `intervals` at level L in Q (true: 0.95; refused with `bootstrap`), z = Φ⁻¹((1 + L) / 2).
`drivers` and `drivers_tree` take `intervals: true` when Q does not name it and the model has an entity; `false`
turns it off (a note `NOISE` says so). x_egc is entity e's component c of group g: its a and b by D and the entity's
key in S and in E, the same request as the split's otherwise (rows without an entity: one entity together). There is
no interval (a note `NOISE` with the reason) when an instance of a or b is not a total of the entity's own rows
(section 12, Noise: a fact without an entity, a window, a state, a nested measure, ...), when the request by the
entity's key is refused or has no link, when Q has `sample`, or when for a group and a component the sum over the
entities differs from the split's value by more than a relative 1e-6, or when the groups of both periods together are
more than 500 (more than 2 (max_groups + 1) in a search, where such a split is refused). Else M_(gc)(hd) = Σ_e x_egc x_ehd; each number y
of the split is a function of the 4G values X_gc = Σ_e x_egc, its gradient ∇y taken at the values read, V(y) = ∇yᵀ M ∇y
and its half-width z √max(0, V). The numbers: each group's parts and `part`, its lift (as in drivers, for a group with
a rate in both periods, u_g < 1), the totals row's parts and `part` (the change); `mix_rate` gives each part's interval
as `<part>__low` and `<part>__high` after the parts, empty where the part is. A number is within the noise when
|y| <= z √V. `WITHIN_NOISE` of `mix_rate`: the change, when within it, and the groups whose rate part is. In drivers
with the noise: the top group is the one with the largest σ * lift among the groups whose lift is beyond the noise
(among all when none is); explained counts max(0, σ * mix) only when the dimension's mix is beyond the noise, and
max(0, σ * lift_top) only when the top lift is; a dimension whose explained so counted is below `min_share` but
whose explained by the values alone is not is named in `WITHIN_NOISE`, not ranked; the change within the noise is
named there too. The rows add `<volume,> mix, rate, top_lift` each as `__low` and `__high`. In the tree a group goes
down only when |W * rate_g| > W * z √V(rate_g) (the weight W taken as known); a group that would go down but for the
noise is named in `WITHIN_NOISE`; a node's row adds `<volume,> mix, rate, part, top_lift` as `__low`, `__high`, each
its own split's half-width times W, its part's the half-width its group's rate part had in the node above (the root's:
the change's).

*Many comparisons in a search.* A search tries every group of every dimension; at 5 % two of forty look real by chance.
With the noise checked, the tests of `drivers` are the lift of every group with a rate in both periods and each
dimension's mix, each with the p-value 2(1 - Phi(|x| z / h)) from its interval's half-width h at level z; over all of
them the Benjamini-Hochberg step-up (1995) keeps the false discovery rate at 1 - level: with the p-values sorted, the
largest k with p_(k) <= k (1 - level) / m admits every p-value up to p_(k) (valid for independent or positively
dependent tests; Holm and Bonferroni control the chance of any false finding, too strict for a ranking of many groups,
as GrowthBook offers BH next to Holm over metrics, variations and the values of a dimension; Eppo takes a Bonferroni
that favours the primary metric, for the few metrics of a planned test). A lift or a mix that does not pass is not beyond the
noise: not the top group among those named, not counted in `explained`; the top group stays in the row, with its
q-value (the BH adjusted p-value) in `top_q`. The note `FDR` says how many tests were tried, how many would pass by
chance (m (1 - level)), how many pass unadjusted and after the correction. With `intervals: false` there is no
correction. `drivers_tree` takes the groups of each split as one family: a group goes down only when its rate part
passes. *Regression to the mean* (Galton; Barnett, van der Pols and Dobson 2005): when the top group moved the way of
the change and had been, of three or more groups, the furthest against it at the start (the lowest when the change is
a rise), the note `REGRESSION_TO_MEAN` says part of its move is expected; its size depends on how much of the spread
between groups at the start was noise and is not estimated (a flag, not a correction).

**Approximate counts.** With `approximate: true` a `count_distinct` instance of a requested measure, in its cells and its
totals, is the database's approximate count of the same values (section 4), where the database has one; a dimension
from a measure keeps its exact value. `approximate: [counts, quantiles]` reads a median or a quantile(q) from the database's
quantile sketch too (refused where it has none). A trim's or a cap's threshold is always exact. The answer then has for each
measure m the columns m__low <= m <= m__high: for a count v with the sketch's relative error e (1.96 standard errors),
v / (1 + e) and v / (1 - e) (v itself up to the size a database counts exactly); for a quantile the sketch's values at the
ranks q - r and q + r, r its rank error, empty in a cell of fewer than 500 values; for a formula of k sketches
m - sum d_i and m + sum u_i, d_i and u_i how far sketch i alone, moved to either end of its error, takes the value down and up; for a measure
without a sketch, m twice. Empty, with the reason in the note `APPROXIMATE`: a nested measure over approximate values, an
instance of another anchor, a calculation over the rows, a value true or false, a sketch without a stated error. With `sample`, the sketch reads only the distinct counts
the sample cannot estimate, on every entity (not those trimmed, nested or of another anchor: empty as before), and every
other instance is the sample's, exact on it. An operator over the values (a difference, a change, a feature table) has no such columns.

**Candidates.** `candidates: {sample: s, keep: n}` with `by: [d]`, `sort: [m, desc]`, `limit: l`: C is the set of the n first
values of d (the empty value a value too) in the answer of the same request for m alone with `sample: s`; the answer is that of the
request without `candidates` and with the filter "d in C", cut by l. Since no instance allowed reads another group than its
row's (`@total`, `@by`, `@ignore`, a calculation over the rows, a difference are refused), each row shown is equal to the row of the request without
`candidates`; the rows may be others, a value of d outside C being left out: one the sample's estimate of m puts below the
n-th (however large m is over every row), or one that has rows of no entity of the sample. The note `CANDIDATES` says so.

**Samples.** With `sample: f` (0 < f <= 1) the sample S is the set of keys k of the entity table whose hash h(k), the
first 8 hex digits of the md5 of k as text read as a number, is below round(f * 16^8) (S is every key of the entity
table when that is 16^8, at f = 1). Every fact of the entity is read only on its rows whose entity is in S (a row
without an entity, or with one the entity table does not have, is out, at f = 1 too: `sample: 1` is the answer of every
entity, which a guest's order is not); a fact without an entity is read whole. Every instance (section 3), the nested
ones included, is computed as in sections 4-5 on those rows. A dimension from a measure is computed on every row, as
without a sample: per entity that is its value on the sample's rows too (a sampled entity has all of its rows); per a
value of another dimension it is the whole data's value, so that a key or a condition (`{country_buyers} > 100`)
reads what it reads without the sample, not an unscaled count of a part. Then in the answer's
cells and totals:

- a `sum` or `count` instance of a fact of the entity, a `count_distinct` of the entity itself or of values marked
  `one_entity_per_value` (each value of one entity, so the count is the sum of the entities' own counts), a funnel's step per
  entity: its value divided by f;
- a nested measure per entity (over a base measure or a formula, per groups within an entity too) takes each entity's
  value on its rows as it is: a `sum` or a `count` of them is divided by f, a `count_distinct` of them is empty, any
  other aggregate is as it is; with `intervals`, its `sum`, `count` or `avg` over the entities has the interval of
  those values (each sampled entity's value is its draw, exact, as without a sample);
- a nested measure per another dimension aggregates the values its groups have in a sampled answer, then takes the
  aggregate as it is: a group's value of a base measure is divided by f when the measure is (so a sum, an average, a
  minimum or a quantile of them is the aggregate on S divided by f), as it is otherwise; a group's value of a formula
  is the formula over its measures' values by these rules (a sum of them is divided by f, a ratio is not, whatever the
  formula is). A count or a distinct count of the groups is empty, and so is one over a formula that reads a measure
  the sample cannot estimate (below);
- a `count_distinct` of other values (not marked `one_entity_per_value`), a funnel's step per another key, and any measure
  that reads one: empty (note `NOT_ESTIMATED`);
- any other instance (an average, a quantile, a minimum, a maximum): its value on S as it is.

An instance empty by these rules still makes its rows (section 5), those it has on S: the rows are the same whether
it is estimated or not (a condition of `having` reads it as empty, and the note names it, shown or not), and a breakdown not built for it is refused as without the sample. Formulas are computed on these values. A guard (section 3) and the model's minimum group
(section 5) read their measures on S as they are, neither divided by f nor emptied: they ask whether enough entities
or rows stand behind a value, and the ones behind an estimate are the sample's (`arppu` with the guard `buyers >= 20`
is empty in a cell of 11 sampled buyers, whose estimate is 22), so a guard hides at least what it would hide on every
entity, in expectation. Amplitude flags a sampled chart whose sample is small, and its significance checks count the
users observed; no tool reads a minimum count from the scaled estimate.

For a requested measure that is one such divided instance (alone, or under its guard: then empty where the guard
hides it), the columns `<measure>__low` and `<measure>__high` hold Y ∓ 1.959964 * sqrt(V), where Y is its value and
V = (1 - f) / f^2 * sum over the entities e of S of y_e^2, y_e being the instance's value in the cell on e's rows only
(the variance of the Horvitz-Thompson estimator under Bernoulli sampling of the entities); for a measure of a fact
without an entity, its value in both; else empty. A divided instance has no interval when its cell's value is not a sum
over entities of their own rows in that cell: a window over dates (each row reads its own days), a state read on a day
or on days (an entity's value on a day is not a row), a funnel's step (a path of rows), a nested measure (an aggregate of
groups' values), and one of another anchor (counted by an inner statement); `intervals` with `sample` gives these one. A measure of a fact of intervals read on its starts or ends (`read: started`, `ended`) is its rows' sum and has one.

The normal interval holds when the cell has many entities and their totals are not too skewed. The column
`is_few_sampled` is true in a row where one of the requested measures with such an interval has, in its
cell, fewer than 30 entities of S with y_e other than 0, or fewer than 25 g1^2 of them (Cochran, Sampling Techniques,
1977, 2.15), g1 = (M3 / N) / (M2 / N)^(3/2) pooled over the answer's rows (a total row's statement over its own row):
N the sum of the cells' counts, M_k the sum over the rows of the k-th moments of each cell's y_e about the cell's mean
times its count (g1 = 0 when M2 is below 10^-9 of the sum of the y_e^2); false where each has enough, and where f reads every entity (threshold 16^8: the answer is
exact); empty where no requested measure has the sample's interval. With `intervals` (by the delta method) it judges
instead each requested measure with an interval whose parts keep the answer's keys: y_e replaced by the unit's
linearised value z_e = Σ_c g_c y_ec / |g| (its components y_ec, the measure's gradient g at the cell's values, made of
length 1 in each cell), counted where any component is other than 0, its power sums from the components' first, second
and third cross moments; with the bootstrap's intervals it is empty. A row where a judged
measure has no entity of S is true, its cell being empty: a period `fill` adds, a total row over nothing, and the row `is_other` or the total of the rows
shown (section 5) where the measure is empty because it is broken down by some of the keys only or lifts `period` or a filter with `@ignore`, however many
entities stand behind it in the rows above. Measured (`bench/sample_cells.py`, 200 samples of the
shop by week): a count's cells it leaves false hold the whole value in 94-95 % of samples; a skewed sum is flagged in
all but 0.7-1.4 % of its cells, which hold it in 15-35 % (the samples that drew none of its largest entities).

The interval columns come after the measures, in their order, then `is_few_sampled`, before `is_forecast`, `is_other`,
`is_estimate` and the total flags. A calculation over the answer's rows (section 5: `running`, `forecast`, `zscore`, `survival`,
`projected`, ...) reads these values, scaled or not, as any formula does; its interval columns are empty, and
`forecast_low` and `forecast_high` are the line's own interval, which does not hold the sample's error. In a row where an
instance is empty (after `as_of`, a cell of `is_estimate`), its interval columns are empty too. A feature request
(section 13) refuses `sample`: its rows are each entity's own values, which a sample would divide by f.

**Entities kept whole**. With `sample: {fraction: f, whole: {measure: m, above_quantile: q}}` let v_e be the value of the
measure m for each entity e over the request's `period` (up to `as_of`; its days, `anchor`, `snapshot` and `timezone`,
none of its filters, cohort or keys), t the q quantile of the non-empty v_e (`above_value: x`: t = x), W = {e : v_e > t} and
S' the entities of S not in W. Every fact of the entity is read on the rows of W and S'; w_e = 1 in W, 1 / f in S'. Then:

- a divided instance (above) is Σ_{e in W} y_e + (1 / f) Σ_{e in S'} y_e, an empty y_e adding nothing; it is empty or 0 as the
  instance over the rows of W and S' together is (section 5: a sum over rows that hold no value is empty, over no rows 0),
  so empty where only W, or only S', has rows and none of them a value. Its interval has V = (1 - f) / f^2 Σ_{e in S'} y_e^2
  (0, the value twice, where S' has no value), and `is_few_sampled` counts and judges the entities of S' only;
- an `avg`, over rows or over the entities' values, is the so weighed sum of its values over the so weighed number of
  them; a `min` or a `max` is that of the rows read; a nested measure over a formula, per a period or per several keys
  aggregates its groups' values as such an answer has them; over a base measure per one other dimension a `sum` is read,
  any other aggregate is empty (`NOT_ESTIMATED`);
- a quantile, a `stddev`, a count of groups, the average time of a funnel per another key (its rows may be of W and of S') and
  what reads one of these inside a nested measure per another dimension are empty (`NOT_ESTIMATED`); a trim, a cap and the
  bootstrap are refused;
- with `intervals` the units' linearised values are weighed by w_e before they are squared.

A stored sample asked for by its name takes v_e over every day up to the one it was built as of. A guard still reads the
rows of W and S' as they are. BlinkDB and VerdictDB weigh a row by one over its probability in a stratified sample; no
semantic layer or product analytics tool has such a sample.

**An error target**. With `sample: {error: e, pilot: p}` the answer is that of `sample: f`, f the smallest of
{p} and the numbers of (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1) above p that is at least every u(r, m) over the rows r of the
breakdown in the answer of `sample: p` (`limit` and `having` applied, no total rows, no filled ones) and the requested
measures m; Y and h being the value of m in r and the half width of its interval there:

- u = 1 where r is `is_few_sampled` or Y = 0; u = 0 where m has no interval in r (empty) or h = 0;
- u = 1 / (1 + (e Y)^2 (1 - p) / (h^2 p)) when every requested measure has the sample's own interval;
- u = 1 / (1 + (e Y)^2 / (h^2 p)) otherwise, h of `intervals` at 95 %; f = 1 when that answer has no rows.

So the error is asked of every row, never of an average of them, and a pilot too small to judge a row reads every entity.
f is found from an estimate: the interval shown, not e, is what the answer reached. `sample_fraction` holds f. The facts are
read, not a stored sample's tables.

**Stored samples and other hashes**. A sample kept in tables (`samples`) changes no value: a fact's rows are
read from the table of the smallest one with a fraction of f or more, cut again by h when it is more, where the table was
built as of `as_of` or later; else from the fact, all of it: no part of an older table is read. A sample asked for by its name is
read from its own tables alone, one with `whole` only where the table of W is of the same day too. With `snapshot`, with
`whole` in the request's own words, and with an error target the facts are read. `hash` of the entity is read as h. With `sample_by` on a fact, on
ClickHouse only, h is that function of the key and the threshold f of its range, for every fact: another S than
the other databases', which the note says.

**Noise.** With `intervals` at level L (true: 0.95), z = Φ⁻¹((1 + L) / 2), and the columns `<measure>__low` and
`<measure>__high` hold Y ∓ z * sqrt(|V|) (with `sample` too: one interval, not the sample's above). The units of a
cell are its entities (the keys of the entity) and each row of a fact of the entity that has no entity; x_uj is unit
u's value of instance j in the cell computed on u's rows only (for an average, two values: the sum of its values and
their count, s_u and n_u). An instance has components when it is a `sum`, a `count`, a `count_distinct` of the entity
itself or an `avg` of a fact of the entity, read from its rows, not of another anchor. So does a `count_distinct` of other
values (the campaigns used, step 27): x_u = the number of the values that no other unit's rows in the cell hold (a value is
gone only with the last unit that holds it; under a trim, among the rows kept, the threshold taken as given, which `NOISE`
says), also over a window over dates; not under `sample`. So does an
instance over a window over dates (u's rows of the row's window, after its trim; of a
state, what u holds on the days of the window), a state on a day or on days (what u holds on the days read; the shortcuts that sum several entities' rows first are not taken), a funnel's
step (u's keys that reached it, a key counted as its start's entity's), and a nested measure per entity of a `sum`, a
`count` or an `avg` (u's own value v_u: the component v_u, 1, or the pair (v_u, 1)), and a nested measure per
another dimension that is a `sum` or an `avg` of the groups' values, each group's a sum, a count or a distinct count of
the entity (or of its own values) of a fact of the entity with filters only: the component sum_g h_g x_ug, x_ug u's
total in group g, h_g 1 for a sum and 1 / G for an average (G the groups with a value in the row, taken as given; the
rows without an entity of a group one unit when an inner statement counts the groups). A capped instance's x_uj sums
its rows as they are scaled (min(n_u, T) for a capped count). An instance under a trim or a cap whose threshold is
read from the data adds to each scored entity e of its group
the threshold's pull on it: with Q the group's q-quantile of the scores, p the share of the scores at or below Q and
1{e} = 1 if e's score is at or below Q, x_ej += c (p - 1{e}) under a top trim, c the instance's mean per entity at Q
(a local linear fit of x on the score over the own side's kept entities whose rank is within Hall and Sheather's
bandwidth of Q's: Q itself for the ranking measure, so Yuen's winsorized variance of a trimmed mean; 1 for a count of
the entity), and x_ej += G S (p - 1{e}) under a cap, G the sum of x_e / s_e over the capped entities and S the
spacing of the scores at Q (Siddiqui: their range over the ranks within the bandwidth on both sides of Q's, over the
ranks spanned); a bottom quantile the same with the signs turned
(docs/design/noise.md, step 15). Under `drop_largest` an entity left out has x_ej = c, c read at the highest score kept, and a kept one x_ej as it is (step 31; before, p was the
share kept): of a number of entities that varies with the draw a fixed number is cut, so one more above the cut lets the next one in, and one more below it moves nothing. The number N of an average
is that of the values kept, without these c. (step 28) A quantile that cannot move is pulled by nobody, x_ej as it is: one where the
scores of every rank r with (r - 1 - q (n - 1))^2 <= 4 q (1 - q) n, and of the ranks with |r - 1 - q (n - 1)| <= 1, are one value (the orders a customer,
2 for everybody near the median): the next draw has the same one. Never `drop_largest`'s, whose next entity is let in whatever its score. A cap moves only what it scales (step 26): of an average, N gets no pull, nor
does a count of the entities with a value; of a formula per entity, x_e / s_e in G is its slope along Q,
(x_e - u_e) / (Q - s_e), u_e the entity's value without the cap. In a comparison Q, p and the bands are those of both sides'
scores, each entity's pull summed over its scores. A nested measure per entity whose whole formula is under one trim by the
entity (`of: aov@no_whales`) is read as the same measure under that trim; under a cap, or a trim of a part of the formula,
the threshold is taken as given, which `NOISE` says. A trim or a cap `per` a dimension has no interval by this method (its threshold ranks
that dimension's values, not the entities).
An instance an inner statement counts (step 19): a nested measure per another dimension, per the entity and
another key or of a window, whose `of` is a formula or whose aggregate is another, and a measure of another anchor.
With IF_ug unit u's pull on group g's value (its components times the slopes, in the inner statement), a `sum` or an
`avg` of the groups has the component x_u = sum_g h_g IF_ug, h_g as above, IF_ug first raised where the groups' values are not
totals (step 24: a group's only unit with rows has X_g in a sum, X_g - A in an average A; one of m units IF_ug sqrt((m - d) /
(m - 1)), d = min(1, |sum_u IF_ug| / |X_g|)); a `count` of the groups x_u = the number of the
groups whose only unit with rows is u, 0 for the others, which stand behind the row all the same (a trim's threshold taken as given; the variance of a group's being there, p (1 - p), is at most P(one unit) under the Poisson
model); a measure of another anchor x_u = IF_u, its inner statement's; a minimum,
a maximum, a median or another quantile and a standard deviation of the groups none by either method (the note `NOISE` says why). A count of the groups of a measure that reads other rows
than the group's (`x / x@total`) has none by either. An instance broken down by fewer keys than the answer
(`@total`, `@by`, `@ignore`) has x_uj of u's rows in its own cell, the one of the row's keys it keeps: M_jl sums over the
entities x_uj x_ul each from its own cell (a customer of the row is also in the whole of `@total`: its two totals go
together). A row without an entity is known by the key of its fact's table (`tables: {ads: {key: ad}}`): it is one unit in every instance that reads the fact's rows, so
`ads@summer / ads` is 1 to 1 where every ad is a guest's of the summer. It meets no instance of another part, and is a unit in each, where the table has no
key or one whose values repeat (`NOISE` says so where the data profile found such rows), in a request with a trim or a cap (`NOISE` says so then too), in the median or another quantile of the bootstrap, in an inner
statement and in the interval of a difference. An
instance of a fact without an entity is exact. For a requested measure g over instances X_1 ... X_k (its value
expression; a guard's or a CASE's condition is not read for this), V = sum over components j, l of g_j g_l M_jl, where
M_jl = sum over the units of x_uj x_ul (divided by f^2 under `sample`, whose estimates are the values), g_j = ∂g/∂X_j
at the row's values (for an average a = S / N: ∂g/∂a / N for S, -∂g/∂a * a / N for N), the derivative taken by the
rules of `+`, `-`, `*`, `/`, `nullif` (along its first argument, empty where the value is), `coalesce` (along the
first argument that is not empty), `CASE` (along the branch taken) and `CAST`. A measure every instance of which is
exact has its value in both columns. Any other measure has them empty: an instance without components that is not
exact, a merged row of `min_group` (every measure there), or another node in the formula (`greatest`, `round`, a
calculation over the rows). A row of the answer no unit has values in (a row `fill` adds) has M = 0. The note `NOISE`
lists the measures by these cases and names what the interval is clustered by (the entity table: `clusters: customers`);
when a measure is an average over rows that repeat the entity (a base `avg` of a fact with the entity, other than the
entity's own row), it says that the dependence within another dimension (a product) is not counted: the units are the
entities only (Liu and McCoy 2023, docs/design/noise.md). (step 25) A measure that reads a nested `sum` or `avg` keeps its
interval in a row where few units stand behind it, and is said to be too narrow there. Each such instance of the measure
is counted by itself: u_j the units of whose rows a value goes into one of the instance's groups in the row, all of its
groups together (a unit of several groups once), whether or not they pull it (150 people who all paid 4.00 are 150, though each
x_uj is 0; one who only moves a trim's threshold is not counted). A row is named when 0 < u_j < 100 for one of them, so
the smallest decides (`@relative_change` of 5 people against 150: 5); an instance counts in the rows whose value reads it, by the branch
that a `CASE` or a `coalesce` takes there, and one that stands in a condition alone never does, for the interval does not read it either; an instance with u_j = 0 is left out, for nobody's values
are in it: a row `fill` adds and one that another measure's rows make alike. `engine.run` adds
`INTERVAL_FEW_ENTITIES` with the number of such rows among the answer's rows with an interval, by the delta method. Under `bootstrap` and in
an answer with total rows they are not counted and `NOISE` says the rule; under `sample` neither (`is_few_sampled`). Not
said of a nested `count`, which is judged by another number (step 29): of a `count_distinct` of other values, and of a nested `count` of
the groups, let f = sum_u x_u be how many of the values (groups) stand on one unit alone, m how many units have one, Y their number. Where f = 0 and
m < 30 Y for an instance the value reads (by the branch, as above) and V = 0 (by the bootstrap: both ends equal), the measure has no interval in the row, both ends empty: some values
may not have been found, and nothing in the draw says so. With m >= 30 Y every value has been found, or there is none, and the interval is Y twice. By the bootstrap,
a calculation over the answer's rows has none in a row whose ends are equal when an instance is so in any row. `engine.run` adds `INTERVAL_FEW_ALONE` with the number of the rows without an interval for this,
and with that of the rows with one where 0 < f < 5, or f = 0 and m < 30 Y, for an instance the value reads; where they are not counted `NOISE` says the rule. Not under `sample`. A nested `sum` or `avg` of such counts is judged by its units only. (step 26) A trim's or a cap's threshold among tied scores: at the quantile q
of the n scores of a group, take the scores of the ranks r with (r - 1 - q (n - 1))^2 <= 4 q (1 - q) n (two standard errors of the
rank). Where they are two or three different values, and at least twice as many scores as values, another draw of the entities
moves the threshold from one value to the next, which the pull above does not hold. Also where it may jump a gap (step 28): with g the
widest step from one score to the next among those ranks and S the spacing a cap's pull reads (of a trim's threshold the same, on both sides of its rank), g > 3 S sqrt(q (1 - q) n), half as far
again as the threshold moves in two standard errors, and n min(q, 1 - q) >= 5. `engine.run` adds `INTERVAL_TIED_THRESHOLD` with the number of
rows where a threshold of an instance the value reads is such a one, among the rows with an interval. Not for `drop_largest`, nor for a
threshold of two sides compared. Under `bootstrap` (but for a trim inside the groups of another dimension, ranked again in each), in an answer
with total rows and, by the delta method, for a trim inside such groups `NOISE` says it of a measure cut at a quantile of a count, whatever the scores. `engine.run` adds `WITHIN_NOISE` for a requested measure with `@delta` or
`@relative_change` whose interval holds 0 in some rows (low ≤ 0 ≤ high). The low bound is kept within the
measure's range: max(low, 0) for a measure that cannot be negative, max(low, -1) for `@relative_change` of one (its value
(N - T) / nullif(T, 0) with N and T such measures). A measure cannot be negative when each instance is a `count`, a
`count_distinct`, or an aggregate (`sum`, `avg`, a quantile, `min`, `max`) of a base measure marked `never_negative` (by
the model, or by the engine's data profile: the least value of a `sum` whose `expr` is a plain expression of its
fact's columns is not below 0), or a nested aggregate of those; and a formula of such by `+`, `*`, `/`, `nullif`,
`coalesce`, `CASE` and `CAST` (a `-` is never). `NOISE` names the measures kept so, and `engine.run` adds
`INTERVAL_CLIPPED` for each whose low bound sits at its bound in some rows where its value does not (the interval
clipped there, approximate). With `intervals: {"scale": "log"}` (not the default, refused with `bootstrap`,
in a bridge, in `mix_rate` and with an experiment) a measure with such a lowest value b (0, or -1 for `@relative_change`) has,
with W = Y - b and h = z * sqrt(|V|), the ends b + W exp(-h / W) and b + W exp(h / W), the delta method's interval of ln W
(Y at both ends where W is not above 0; h / W kept at 300 at most), not clipped; any other measure keeps Y ∓ h, and
`NOISE` names both. The bootstrap's and shrunk's intervals are not clipped (they stay in range by themselves). A rollup is not read (it has no entity's totals); a
feature request and `change_by` refuse `intervals`. The values of the measures are the same with and without
it (up to the last bits of a sum added in another order). The model of the noise (each entity one draw of a Poisson process of entities, so a total's variance is the sum of
its units' squared totals) and the prior art are in docs/design/noise.md.

**The Poisson bootstrap.** With `intervals: {"level": L, "bootstrap": R}` (R from 20 to 1000) the same units are
weighted instead, in replicate r = 1 ... R, by w_ur, a Poisson(1) count: with h the md5 of the unit's key as text (an
entity's key; a row without an entity where two instances may read it apart: `~`, its table, `:` and its key; else `~` and its number among those rows of the cell, numbered by its values; for an instance read
from its rows, below, its number among all the rows of the cell with a value there, by value, before the entities' rows of the same
value: with ties too the number follows from the rows, not from the order they are stored in), a_u
and b_u the numbers its hex digits 1-8 and 9-16 stand for, modulo P = 2^31 - 1, u_ur = (a_u + r * b_u) mod P, w_ur is
the count of k = 0 ... 9 with u_ur ≥ floor(P * F(k)), F Poisson(1)'s distribution function. An instance with components
has, in replicate r, its components' totals sum_u w_ur x_uj (under `drop_largest` less the sum of the pulls c, which do not sum to 0 as a quantile's do, so that the replicates lie around the value; an average, their sum over their count; under `sample`, a
total divided by f); an instance that is a `count_distinct` of other values has its value plus sum_u (w_ur - 1) x_u (not the number of values in the replicate's rows, never above its own value: an interval to one side of it, which held the expected number in as few as 0 % of draws); one that is a quantile, a median or a standard deviation (the
frequency-weighted sample one), of a fact of the entity read from its rows, or such an aggregate of a nested measure per entity over the entities' values (each entity's value one row), is
that aggregate over the rows of its cell (of the keys it keeps), each repeated w times (its unit's weight; a quantile
the linear interpolation of the repeated values at q (n - 1), as `quantile_cont`), empty where the instance is empty in the row (one order has no standard deviation, though its customer drawn twice has 0); an exact instance, and an instance
inside a condition of the formula, keeps the row's value. The measure's value in replicate r is its formula over those;
a trimmed or capped instance's components hold the threshold's pull above (each replicate moves the threshold by its
entities' pull, to first order, rather than ranking them again). An instance that is a minimum or a maximum of rows (or of entities' values) has no interval
by either method, in any context or formula: a bootstrap's, stated at 95 %, held the expected
maximum in 30 to 44 % of draws and the minimum in 55 to 63 %, for no replicate has a value beyond the last one found. An
instance that is a quantile q of rows, or of entities' values, has one in the cells where E min(q, 1 - q) >= 8, E =
(sum_u m_u)^2 / sum_u m_u^2 the effective number of units, m_u the unit's rows with a value there (after a trim): a median
needs 16, a 0.9 quantile 80 (step 23). In the others it has no value in any replicate, nor has a measure that
reads it, so both ends are empty; a calculation over the answer's rows has none in any row unless every row of the answer has
enough (a row where the instance has no value counts as enough), and an aggregate of groups' values that are such quantiles none
unless every group has. An instance an inner statement counts is
in replicate r its aggregate over the groups' values in r, a group none of whose units is drawn left out (an `avg` of the
groups' totals: their sum over the answer's G; a `sum` or an `avg` of other values: a group with a value in c of the R
replicates counts R / c times in them, its values less their mean plus X_g, step 24; not a minimum, a maximum, a quantile or a standard
deviation of the groups' values, which have no interval by either method: the bootstrap is not consistent for them where
the groups' values are close, and the data do not tell where they are; nor their median, held in 0 to 99 % of draws by the
number, the sizes and the tails of the groups, step 23); a count of the groups, its value plus
sum_u (w_ur - 1) x_u; one of another anchor, its inner statement's value in r. A quantile or a standard deviation under a
trim or a cap, any instance under one `per` a dimension, and a trimmed instance inside a group (but a distinct count of other
values) rank again in each replicate (step 20): a ranked entity is there w_er times, a value v of the `per` dimension w_er times
where every value belongs to one entity e (read from the data), else once with the score sum_e w_er s_ev; the threshold is
the quantile of those scores (`drop_largest`: the n highest left out); a row counts w_ur times where its unit stays, under a cap
with its value times the unit's factor. The columns hold the replicates' order statistics of ranks lo = max(1, ceil(n (1 - L) / 2)) and n + 1 - lo (in exact
arithmetic: 5 for n = 200 and L = 0.95), n the number of replicates where the value is not empty, the values ordered by value alone. Any formula has one (`greatest`,
`round`, a calculation inside a measure's own row), and a calculation over the answer's rows (`running`,
`first`, `rank`, `previous`, `next`, `average`), computed again over each replicate's rows: the replicate's number is
added to its window's partition; and `payback` and `survival`, whose sums over the rows are computed a
step before: payback's running sums and targets, and survival's chain of shares and products, computed again over each
replicate's rows; and (step 21) `forecast`, `projected`, `survival` of a running value and `expected`,
whose windows, factors and fits run again over each replicate's rows (the interval of the fit, not of the value to come,
which `NOISE` says; a total row of `projected`, the sum of its rows' estimates, has none, which `NOISE` says too); a replicate in which a payback is not reached ranks
after every key, n counting every replicate, so a bound that falls there is empty. shrunk has its posterior's interval by
either method. Not, by either method: a score, its flag and band, and a backtest's error (a replicate's values hold the
draw's noise twice, so its distances from what was expected are larger than the answer's); by the delta method not
payback, survival, a forecast nor projected either. Without an interval: an instance without components and not read
from its rows (a quantile of a window over dates or of a state, trimmed or not), a merged row of `min_group`, and a `count_distinct` of other values
under `sample`.
The same request gives the same interval on every database.

**A sample design**. A fact's `survey` names a weight W, a column that says how many people (households) a row stands for, and the
publisher's replicate weights W_1 ... W_R, with the method they were made by. A base measure is *weighted* by W when it is a `sum` or an `avg` whose `expr`
reads W. With `intervals`, by either method, a measure g whose value reads weighted sums X_1 ... X_k of one design (and else only instances of
facts without an entity and without a design) has Y ∓ z sqrt(V), V = c Σ_r (Y_r - Y)²: Y_r is g over the sums with W_r in place of W in their `expr`
(the rows, the `where`, the conditions of the formula as in the answer), c = 1 / R (`brr`), 1 / (R (1 - `factor`)²) (`fay`), (R - 1) / R (`jk1`) or 1 (`jk2`).
With `samples`, a column whose values are samples drawn apart (waves), V = c Σ_s Σ_r (Y_sr - Y)², Y_sr with W_r in the rows of sample s only and W in the
others. Without it all rows are one sample. Both ends are empty where a row of the cell with a value has no W_r, or some Y_r no value. The low bound is kept in the measure's
range and `scale: log` is taken as above; the note `SURVEY_INTERVALS` says all this in place of `NOISE`, which keeps the other measures. No interval (the
reason in `NOISE`), never the entities' in its place: an `avg` of weighted values, a weighted sum under a trim or a cap, over a window over dates, of another
anchor, nested, with `sample` or in the merged row; a measure that also reads an unweighted instance or weights of two designs; a calculation over the
answer's rows; true or false; a difference's and a split's parts; and an unweighted measure of a fact with a `survey` and no entity. A model without an entity takes
`intervals` when a fact has replicate weights. A weight without replicates changes nothing but the note `SURVEY_NO_REPLICATES`: the rows are taken
as independent draws. Refused at load: a design with `from`, `changes` or `versions`, an `expr` that reads two weights of its fact. Sources: docs/design/survey-weights.md.

**A difference's intervals.** With `intervals` at level L in either request of a difference (the same level when both give it,
and the same `bootstrap`), by the delta method a unit's influence on a step's measure in a row is IF_u = sum_j g_j x_uj, the slopes and components
of the paragraph "Noise" (times 1 / f under `sample`), so the step's V is sum_u IF_u^2. Each number of the difference is a
combination sum_s a_s v_s of the steps' values v_s: the start a_0 = 1; the end a_K = 1 (K the step with every
difference); the whole difference a_K = 1, a_0 = -1; part i, a_s = w_|s|-1 for a step s holding i and -w_|s| for one
without it (w the Shapley weights of the paragraph "Differences"). Its variance in a row is sum_u (sum_s a_s IF_u,s)^2, a
unit being an entity (the same entity in every step) or a row without one (a unit of its own in each step), each total
row from its own level; its columns `value__low`, `value__high` hold the number ∓ z sqrt(V). A row of the breakdown
`difference: end - start` (step k + 2) holds the end less the start. Empty: a number one of whose steps (a_s not 0) has
no interval as a request (the reasons of "Noise"; the note `DIFFERENCE_NOISE` names the step), a number without a value, a
row where an influence it reads is empty; a step whose measure is exact adds nothing. With `split`, a piece y of a part
(a term's, mix's or rate's) is a function of every distinct statement's terms (each group's, for mix and rate), X_st =
sum_u e_ust, e_ust the unit's influence on term t of statement s as a request's; M_(st)(s't') = sum_u e_ust e_us't', per
row (per group); V(y) = ∇yᵀ M ∇y, ∇y at the terms read, through the split's arithmetic (the Owen value, Kitagawa's
split). For mix and rate the totals row's V is the sum of the groups' ∇y_gᵀ M_g ∇y_g; empty when the totals row's M
differs from the groups' summed M by more than a relative 1e-6 (an entity in several groups), with the reason in
`DIFFERENCE_NOISE`; empty too when the statements times the terms are more than 16. With `bootstrap` R, by the Poisson
bootstrap: in replicate r each unit u weighs w_ur in every step (the paragraph "The Poisson bootstrap": the same md5 of its key and r),
each step's measure and terms are their values over the weighted units (v_s,r), and each number of the difference, and with
`split` each piece, is computed from the v_s,r as from the v_s (a value exact in a step: its v_s; a step without the row:
as read); its interval is that number's order statistics over the R replicates, ranked as a request's. Empty: a number
one of whose steps has no interval by the bootstrap as a request, and in a replicate a number without a value is left
out of the ranks. `WITHIN_NOISE` counts, per part and for the whole difference, the rows whose interval holds 0. `difference_rows`,
`difference_sql` and `model_diff` refuse `intervals`.

## 13. Point-in-time features and series

**Features.** A feature request R with dates d1 < … < dn is answered, for each date d, as the request R with `as_of` d
(section 2: no fact is read past d, which is what makes a feature point-in-time). The answers are stacked:
each row of the answer for d with d in front of it, in the column `as_of`; the rows by `as_of`, then the keys. A
relative `period` or `cohort` counts back from each d. A calculation over the rows (`rank`, `shrunk`) goes over the rows of the answer for d alone:
the rate `shrunk(x, n)` pulls towards is the one known by d (over the rows of every date it would tell March what June brought). `by` absent: the entity's key. An instance shifted forward
(n > 0) and a value of the entity's next row (`next`) read nothing dated after d either, as in any request (section
2: the later days known by d; the next row empty until it is there). Not cut by d,
and not detectable: a column a row is
given after its date (an order's status, an end date read in an expression), and the tables without a date (a
customer's country), read as they are; with `snapshots`, every table of the answer for d is read at the DuckLake
snapshot given for d. A rollup is read for the answer for d as for any request (section 11: the numbers of
the rows), its rows cut at d; one coarser than a day only when d is the last day of one of its periods.

**Spine.** A feature request R over a spine S of (key, day) pairs (a pair given twice once; a timestamp read as its
day) reads its keys as values of one key K: the entity's key when R has no `by`, else the one dimension `by` names, a
plain dimension of a table T (not a calendar key, a step of life, a stage, an axis key, a dimension from a measure, of a
state, of facts or of dates, and one key only: refused, each with its reason). For each pair (k, s) whose key k the
table of K holds (the entity table for the entity's key), it has one row: s (`spine_date`), a = s - 1 day (`as_of`),
k, and the measures of the row of k in the answer of R as of a (above, with `by` K). Nothing of the day s is read.
The keys of S on the day s that the table of K holds are rows of that answer, whatever rows the measures have (the
answer adds them, as `fill` adds the periods of `period`, section 5), so every measure has its own value for each, as
DAX evaluates each measure for each row of the axis. A measure that gives values to the rows
without making any (`ignore` of a filter: section 5) has for k what it reads for k, as in any row: by channel as of 1 March, next to
`orders@paid`, `tips@ignore(status)` of the organic channel is its tips, not 0. Where no measure that makes rows has a row of k (an added row), each such instance is its value
over no rows, as a dimension from a measure has it for an entity or a value of `per` without rows (section 1): 0 for a
sum, a count or a distinct count (a nested sum or count of them), empty otherwise, empty too where its fact does not
reach K (empty in every row, section 7) and where section 2 makes the row empty (a `period` after a); the measure's
formula and guard over those (a ratio of two zeros empty). A measure with an instance not broken down by K (`total`,
`by` without it) has its value there as in any row. Empty in an added row: a calculation over the answer's rows (which
runs over the added rows too), named in the note `SPINE`. With `fill` false no row is added: every measure is empty
where the answer has no row of k. A pair whose key the table of K does not hold has no row (counted in
`SPINE_LEFT_OUT`). The rows by `spine_date`, then the key.

**The entity's rows.** By the entity's key (a spine, or features whose `by` is that key alone), a measure's value in a
row is the entity's own whatever the request's other measures (not 0 in a row another measure makes, where the measure asked alone has no row or an empty one). In every row, not only in the rows a spine adds, a
measure has a value only for an entity that is one as of a, as section 1 says it: empty while its anchor is after a (by
its facts' last days of data; an entity that declares no anchor is one on any day), always when its anchor is empty (an answer without the key counts its rows all the same),
while it is younger than the measure's longest life window, for an instance whose
conditions on the entity's own dimensions (the request's filters too) leave it out, and for an instance
trimmed of outlier entities when the entity is an outlier, the entities ranked among every entity of the day (section
6: as in the answer without the key; a cap caps among them too). Without the rule `orders@D7` of a customer whose first
order was 5 days before a was the count of its orders when `orders` stood next to it, and empty alone. The row of the
empty key (the rows without an entity, or with one the entity table does not hold) is no entity's, so none of this
empties it: it is the row of the empty key in the answer of R as of a, whatever values the entities have (but for a trim
or a cap of entities, which ranks every entity of the day together here too). A count or a sum whose condition on the
entity's country none of its rows meets is 0 there (empty when no entity met the condition, 0 when one did).

**Series.** A series request R is answered as R (every fact read up to `as_of`, section 2), broken down by exactly
one calendar key T. A row of that answer whose T is empty, whose period ends after `as_of`, or that is not whole
(section 5) for one of R's measures (a period that the start of `period` or a fact's last day of data cuts through,
cohorts that have not lived a life window) is left out (with `SERIES_CUT` when one of them is on or before `as_of`,
or without a date); a period after `as_of` has no row. The rest
is grouped into items by the other keys of R (their values joined by `/`, `—` for an empty one, `all` with none);
an item's rows before its first row with a measure other than 0 and not empty are left out; each item's rows by T.

## 14. A SELECT through the PostgreSQL endpoint

A SELECT over the model's table (the endpoint, README) means the one request it becomes, and its rows are that
request's answer, ordered and cut as the SELECT says; nothing is computed outside the engine but ORDER BY, OFFSET, LIMIT
and DISTINCT over the answer's rows.

- Keys: the columns of GROUP BY; without GROUP BY and without a measure in an aggregate, the keys the SELECT shows.
  `fill` is false: as in SQL, a group without rows has no row.
- Measures: a column inside `MEASURE()` (`AGG()`, `AGGREGATE()`) is the measure reference it names; inside `SUM`,
  `COUNT`, `COUNT(DISTINCT)`, `MIN`, `MAX` or `AVG` it is the measure itself, computed per row of the breakdown, when the
  function gives that measure back from its values over finer groups (a sum: SUM; a count: SUM or COUNT; a distinct
  count: COUNT(DISTINCT); a minimum, maximum, average: its own; any other measure: SUM, AVG, MIN, MAX); else refused.
  Arithmetic over such columns is a formula of the request.
- WHERE on dimensions is `filters`, read with SQL's three-valued logic: a comparison with a row without a value is
  unknown, and neither it nor its negation keeps the row (`<>`, `NOT IN` and the negated comparisons carry `empty: false`).
- WHERE on the dates of a calendar key K of unit u (`day`, `month`, `cohort_month`, ...), joined to the rest by AND, is
  `period` (`cohort` for a cohort key): the days d whose period start(u, d) passes every such condition, one range;
  an open side is 1900-01-01 or 2299-12-31; an empty range has no rows. A timestamp with a time compares as its day,
  `>=` as `>` and `<` as `<=`.
- HAVING on measures is `having`; a SELECT of one dimension and no measure is the dimension's values in its own table
  (`engine.values`), without the empty one.

## 15. Time zones

A column that a table lists in `zoned` holds instants (TIMESTAMP WITH TIME ZONE; ClickHouse's DateTime64 with a zone).
Every reading of it is its wall-clock time in the model's `timezone` (UTC when absent), a time without a zone, as if the
column had been stored so: the day of a row (section 1), the period cut, the days and hours of life, the axes, weeks
and months, a state's day, a funnel's times, the watermark, and the model's own SQL over the column (`hour(event_time)`,
a measure's `where`, the values and `where` of a fact of changes, `hour(event_time)` in the `ties` of a first or last value) all read it. One row has one day, whatever the database, the session's zone or the zone written in
the value; the period holds the rows whose local day is in it, so the months of a year add up to the year.

- `as_of`, `period` and the keys of an answer are local days of that zone; a request without `as_of` is answered as of
  today there minus `as_of_lag` (with no `timezone`, the machine's date, as for a model of plain dates).
- A request can name its own zone, `"timezone": "America/New_York"` (as Cube's `timezone` of a query,
  Looker's query time zone and Malloy's `timezone` of a query): everything above reads the wall clock of that zone,
  its days and today included; the columns not in `zoned` are read as they are, as they are in the model's zone. A
  rollup holds the days of the model's zone: in another zone it does not answer (`not_fit`, with the reason). A zone
  SQL Server cannot convert is refused there, as the model's is.
- The period is cut on the column itself, by the instants at which the zone's days start (`event_time >=
  TIMESTAMPTZ '2026-01-31 23:00:00+00'` for 1 February in Berlin), which an index, a partition or a zone map can use;
  the rows kept are those whose local day is in the period. Where the clocks of the zone go back across midnight
  near a day of the cut (a day would come again), the instants are a day wider and the wall clock is compared too.
- Days are those of the wall clock (a day has 23 or 25 hours of elapsed time and is one day); durations are elapsed
  time (as PostgreSQL subtracts `timestamptz` values and Amplitude and Mixpanel count their conversion
  windows; before, hours of the clock). A duration with an instant at one end (a column of `zoned` named alone)
  counts the time that passed: the hours of an axis (of a row's time, of the moment a row ends by `read: ended`), those
  of a life window in hours (`life(-24, -1, hour)`), a
  funnel's `within` and its times to convert, the time an interval holds (`read: duration`) and whether it holds any. The order of rows is that of the instants too, not of the
  clock, which shows an hour twice: the previous and the next row, the row that ends an interval, first and last values, the row of a state in force at a moment. So is that of a key that orders rows and
  is a moment (below, `Between two moments`): of `ties`, of the `order` of a table of groups, of the `version` of a record; another key (`hour(event_time)`) reads the clock. In the night the clocks go forward, a buy 50 minutes after a view is
  within an hour; in the hour that comes twice, an event an hour after another is an hour later. Its other end, a
  wall-clock time (a column without a zone, SQL over columns, a midnight), is the time of the zone the request reads,
  as PostgreSQL reads a `timestamp` in the session's zone; a repeated time is the later, a skipped one is read with
  the offset before the change (PostgreSQL's "as if it were standard time", DuckDB's; Oracle and Trino are written to
  it from the zone's offsets, SQL Server and ClickHouse convert by their own rule). Two wall-clock times keep the difference of their clocks (PostgreSQL's `timestamp - timestamp`). The hours of
  an axis on a fact's rows are on one clock: elapsed when one of the moments they are counted between (the row's
  time, its end, the axis's `since`) is an instant; each axis on its own, so that another axis in the request changes
  nothing.
  `within: 1 day` is 24 hours, as Amplitude's day; a funnel's window is over when its end, in local time, is before
  the midnight after `as_of`.
- Columns not listed in `zoned` (DATE, TIMESTAMP, numbers) are read as they are; their SQL does not change. A `where`
  of a modifier and the SQL of a control are not rewritten: they read the column as the database gives it.
- The zone is an IANA name (`Europe/Berlin`); a bare offset (`+03:00`) is refused when the model is loaded, as it has
  no daylight saving time. SQL Server converts by the zones of Windows: a name is read there by the Windows zone that
  was found to convert it as the IANA zone does at every change from 2000 to 2037, and a zone with none (e.g.
  `Australia/Sydney`, `America/Sao_Paulo`) is refused there with a message, not converted otherwise.

- A column of time can be **on a clock of its own** (a table's `zone`; docs/design/row-zones.md): the zone of a row's value is read off the row, or
  off the row of a table it joins (a flight leaves by the clock of its origin and lands by that of its destination). A column of `zoned` holds an instant, and
  every reading of it is its wall clock in the row's zone; another holds the wall clock already, and is read as it is. Then:
  - **One rule for days.** `period`, `as_of`, the calendar keys and `hour_of_day` are read on the row's own clock: a day D of the answer is, for each row, the day D of
    its place, from its midnight to its midnight (23, 24 or 25 hours; at two places not the same hours). A row counts when that day is in `period` and not after `as_of`. The model's
    `timezone` and a request's do not move it; they say only which day is today where the request gives no `as_of`. `ROW_CLOCKS` says when `timezone` was named, and when the last day
    read is not over everywhere.
  - The order of a fact's rows (`previous`, `next`, `row_number`, first and last values), sessions, funnels and hours of life go by the instants. The midnight of a row without its `time`, and
    the one that ends `as_of` for a start of a funnel, are those of the row's zone.
  - A zone that is empty, or whose key finds no row: an instant is on no day (a row without a date, in no session and at no hour of life), though the time to another
    instant is known; a wall clock keeps its day and is no moment (the time to it is empty). A name the database does not know fails the statement.
  - `hour` and `minute` with `fill` keep every hour: no hour is skipped on every row's clock.
- **Between two moments whose zone the engine knows, time is the time that passed** (as PostgreSQL and DuckDB subtract `timestamptz`), in the model's SQL as in the
  durations above. A moment is a column of `zoned` or on a clock of its own, and a value of `previous`, `next` or `pairs` (`first`, `last`, `min`, `max`) that is one: alone, some time before or after (`began + INTERVAL 30 MINUTE`; a day or
  longer is one of the calendar, the same time by the clock), or `coalesce`, `least`, `greatest` and `CASE` of moments. Two of them are subtracted (`a - b`, `date_diff` and `date_sub` in hours or
  finer, `epoch(a) - epoch(b)`) and compared as instants: 01:30 to 03:20 in Berlin on 29 March 2026 is 50 minutes, 02:30 to 02:30 on 25 October 60. Everything else reads the clock on the
  wall: `hour(a)`, `CAST(a AS DATE)`, `date_diff` in days (the days of the two clocks), a comparison with a date, a column without a zone. A form that takes the time between two moments another way
  (`a - date_trunc('hour', b)`, `age(a, b)`, a `{dimension}` whose value is a moment's clock, a formula over two measures that are times: `last_seen - first_seen`) is read by the clocks, and named by `BY_CLOCKS` in the answer and by `check`.
- **The tables the engine makes keep the instants**: `valid_from` of a fact of changes whose source is dated by a column of `zoned`, and the first, last, least or greatest of such a column, or the `end` of
  a group whose `to` is one, in a table of groups, are columns of instants of that table, as those of a union are. Of a column on a clock of its own a table of groups holds what the clock showed: a time
  between two of them is one by the clocks (`BY_CLOCKS`).
- `timezone(zone, x)` and `x AT TIME ZONE zone` in the model's SQL, of a column x that holds instants, are its wall clock in the zone named, on every database.

- The keys `hour` and `minute` (section 5) are hours of the wall clock too, so the day the clocks change has an hour less or
  an hour more than its rows: the hour that is skipped is no row that `fill` adds, for an answer with a measure that counts
  rows at instants (their `time`, else their date, in `zoned`; section 5); the hour that comes twice is one row with the rows of both, and the
  answer says so (`HOUR_TWICE`). Snowflake's, PostgreSQL's and DuckDB's `date_trunc('hour', ...)` of a local time give the same.

Cube, Looker and Malloy read times in one zone the same way (UTC unless set), and let a request choose it, as this
engine does; none takes a zone from a column, but by SQL written in the field. MetricFlow converts nothing: its days are those of the values as stored.

## 16. Experiments

An experiment of the model (`experiments`) names a table of exposures (rows of entity, variant and exposure time,
several per entity allowed, those of `where` only), the control and the planned shares of the variants. A request with
`experiment` reads it as of `as_of` (at most the experiment's `ends`):

- A **unit** is an entity key with an exposure on or before `as_of`. Its variant is the one variant its exposures up
  to `as_of` name; a unit whose exposures name two or more has none and is counted in no row (`VARIANTS_MIXED`). Its
  anchor (section 2) is the day of its first exposure. A unit that is no row of the entity table is counted in no
  row (`UNITS_UNKNOWN`); every other entity row has no variant and no anchor, so it is no unit.
- A fact with `time` and the entity is read without the rows dated on a unit's exposure day or later whose `time` is
  before the unit's first exposure: a row's day is its `date` (section 1), so a sale of the evening before, booked on the
  exposure day or after it, is not the variant's effect. Rows dated before the exposure day stay, whatever their `time`, and
  so do those without a `time` and those of facts with dates only (`EXPOSURE_DAY`). Of several facts on one table (an order by the time it was made, and by the
  time of its refund; a measure's other `date` too) each is cut by its own; measures of two that differ are refused in one request.
- The answer has a row per variant (in `split`'s order), times the keys of the other dimensions of `by`. The
  experiment's name is the dimension of the variant: the entity row's variant.
- With `known_as_of` in the request, the exposures are read as the rows loaded by that moment by the experiment's
  `loaded_at` (when it has one; read whole and named in `KNOWN_AS_OF` when it has none), and the model's facts as their
  own `loaded_at` (section 2); without `as_of`, the request is as of the moment's day less the model's `as_of_lag`.
- `@same_entities` is refused in a measure of an experiment: each unit is read from its own exposure on, with no answer
  periods or date-key cells to compare entities across.
- `<experiment>.units` is the count of the units of the row. A measure `m` with no life window is read as `m@DAY0+`
  (from the exposure day to `as_of`). If `m` adds up over units (degree 1: a sum, a count, a count of distinct
  entities, a sum per entity, and their sums, differences and multiples by numbers), its value is `m` divided by the
  units of the row that have lived its life window (`D<n>` when its window does not start on day 0 of life), kept by
  its trims and by its filters on dimensions of the entity table; otherwise (degree 0: a ratio of two of them, an
  average, a quantile) it is `m` as it is. Other formulas are refused.
- `<m>__lift` is `v / c - 1`, `v` the row's value and `c` the value of the control in the same keys of the other
  dimensions of `by`; empty where `c` is 0. Its interval and `m`'s are those of section 12 (the entities' own totals,
  the delta method; the bootstrap with `bootstrap`).
- A trim or a cap in `m` ranks the units of every variant together, in each group of the other keys of `by`.
- The sample ratio: `n_v` the units of variant `v` (all of `by`'s other keys together), `N` their sum, `e_v = N s_v`
  with `s_v` the variant's planned share; `X = Σ (n_v - e_v)^2 / e_v`, `p` the upper tail of the chi-square
  distribution with (variants - 1) degrees of freedom at `X`. `p < 0.001`: `SAMPLE_RATIO_MISMATCH`.
- CUPED (the experiment's `cuped: d`): for a measure `m` read per unit without a trim or a cap, over the units it is
  divided by in a row's group of the other keys of `by`: `y` the unit's value of `m`, `x` its value of
  `m@life(-d, -1)` with `m`'s other modifiers (empty: 0), `s` 1 when the entity's own anchor (the model's) is before
  its exposure day, else 0. Within each variant `v` the sums of squares and products centered on its means; `S` their
  sums over the variants; `theta` solves `S_zz theta = S_zy` for `z = (x, s)`, or for `x` alone when `s` does not vary
  (`S_ss` below 1e-9 of the sum of `s^2`) or the two equations are singular (the determinant below 1e-9 of
  `S_xx S_ss`), for `s` alone when `x` does not vary, 0 when neither does. `<m>__cuped` in variant `v`:
  `mean_v(y) - theta . (mean_v(z) - mean(z))`, `mean(z)` over the units of every variant; its variance
  `sum_v((r - mean_v(r))^2) / n_v^2` with `r = y - theta . z`; its interval the normal one. `<m>__cuped_lift`:
  `a_v / a_c - 1`, its variance `V_v / a_c^2 + a_v^2 V_c / a_c^4` (0 in the control's row). Empty where `m` is.
- `sequential: N`: each lift's interval (`<m>__lift`, `<m>__cuped_lift`) is `L +- se sqrt((1 + r) / r (ln(1 + r) - 2 ln a))`,
  `L` the lift, `se` its standard error above, `a = 1 - level`, `r = n rho^2` with `n` the units the measure counts in
  the row and in the control's row of its group and `rho^2 = (-2 ln a + ln(1 - 2 ln a)) / N`; the control's row as
  without it. Without `sequential`, the note `PEEKING` says whether `as_of` is before `ends`.

## 17. Fits over an answer's aggregates

`engine.lifetime(measure, days, by, where, as_of, money, unit)` is not part of a request: it makes one request and fits a
model to its answer (docs/design/fits.md).

- A **purchase** of an entity is a day on which its fact has a row that `measure` (a base measure of a fact of events)
  counts: the measure's `where` holds, the row's date is at most `as_of`, the row has an entity. Several rows of a day are one.
  The entity is the value of the fact's own entity column: one the entity table does not hold is an entity of the fit too,
  in the empty group of every dimension of `by` (and passes no filter).
- An entity's history is x, the purchases after its first; t_x, from the first to the last (0 when x = 0); T, from the
  first to `as_of` (not to the fact's last day of data: a note of the request says when that is earlier). Both in `unit`
  (weeks: days / 7; or days). An entity without a purchase is not in the fit.
- `by` and `filters` take dimensions of the entity only (its table, a table it reaches, a measure per entity); they never
  choose which of an entity's purchases count.
- One set of parameters for all the entities read, by maximum likelihood of BG/NBD (Fader, Hardie and Lee 2005). Per
  entity: P(alive) = 1 / (1 + [x > 0] a / (b + x - 1) ((alpha + T) / (alpha + t_x))^(r + x)), 1 when x = 0; the expected
  purchases in the next `days` (equation 10 of the paper).
- With `money` (a sum over the same fact): an entity's m is the sum over its purchases after the first, divided by x, of
  the rows that both `measure` and `money` count (a `where` of `money` wider than the measure's adds no rows); the
  Gamma-Gamma model (Fader and Hardie 2013) is fitted to those with m > 0, and the value of one of an entity's purchases is
  p (gamma + x m) / (p x + q - 1). The unit of the money changes nothing: p and q are the same, gamma and the values
  are in it; the log-likelihood in the note is of the values in it (it shifts by -N ln s when they are s times as large). With x = 0 or without m above 0, p gamma / (q - 1), none when q <= 1.
- A row per group of `by`: `entities`, `repeating` (x > 0), `expected_purchases` (their sum), `probability_alive` (their
  mean), `expected_value` (the sum of expected purchases times the value of one). The model's `min_group` is not applied:
  with `by`, the note `GUARD_OFF` says so. The parameters and the log-likelihood are in the note `LIFETIME_FIT`; `LIFETIME_UNSURE` says when to trust them less.
- A first purchase on `as_of` is an entity with x = 0 and T = 0.
- Refused, in words: a `unit` other than day or week, `days` not a whole number from 1; no purchase up to `as_of`; no entity with a repeat purchase; histories all alike; a parameter at a bound; no convergence;
  a horizon so long that the series of the expectation does not converge.


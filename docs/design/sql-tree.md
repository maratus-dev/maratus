# Design: SQL built as a tree, not as text

Pilot 16 Dec 2026. The builders write DuckDB's SQL as f-strings (about 900 on the way from a request to SQL). For the
six other databases `DuckDB.finish` parses the whole string with sqlglot again, rewrites the tree (the dialect's rules)
and writes the database's SQL. Two costs come from that: time (a request compiled in 4-8 ms for DuckDB and 50-160 ms
for PostgreSQL or ClickHouse), and what a string hides from a checker (the independent review of 16 Dec 2026: "typed
pieces were promised"; a request's value spliced into text relies on `_lit`'s escaping, review R4).

## The rule

SQL is built as a tree through `src/maratus/sqltree.py`. What a model writes in SQL (an expression, a
condition, a table) is text: it stands in the tree as a `Text` leaf. A value of a request is a literal node (`lit`;
checked as `_lit` checks it: `allowed._lit_t`), never text.

What is not plain standard SQL goes through the dialect's method, `<name>_t` (`d.trunc_t(grain, x)`, `d.same_t(a, b)`,
`d.null_of_t("DATE")`, ..., dialect_trees.py), never DuckDB's text in a builder; another topic's piece through its
method (declared in builder/declared.py). A relation given as text (a model's table, `rel_t`) is a `relation` leaf, read
as FROM reads it; a piece written in two places is copied (`fresh`). Two pieces are compared as trees (`==`, a dict's
key), not as printed text.

## The layer (`sqltree.py`)

Functions with typed signatures, in the project's words, each returning the node sqlglot's parser makes of the same
DuckDB text (so a tree and its text are written alike for every database):

- `select(columns, from_, where, group_by, order_by, limit)`, `subquery(body, alias)`, `cte(name, body)`, `union_all(parts)`;
- `col(name, table, quoted)`, `star(table)`, `alias(x, name)`, `lit(value)` (text, number, boolean, date, NULL),
  `cast(x, type)`, `null_of_t` of the dialect for a typed NULL;
- `case(when_then, else_)`, `window(fn, partition, order, frame)`, `ordered(x, desc, nulls_last)`, `func(name, *args)`;
- `and_`, `or_`, `not_`, `paren`, `compare(a, op, b)` (`op` a `Literal` of the six comparisons), `plus`, `is_null`;
- arithmetic (group 0): `minus`, `times`, `div` (DuckDB's `/`: a division of floats; a caller guards a zero with
  `nullif`), `neg`, `power`, `exp_`, `ln`, `sqrt`, `concat` (`||`), `interval(n, unit)`, `one_of(x, values)` (IN),
  `not_distinct(a, b)` (the dialect's `same_t` chooses it);
- `agg(fn, x, where, distinct)`: an aggregate, `count(*)` without x, `fn(DISTINCT x)`, `fn(x) FILTER (WHERE ...)`
  (sqlglot writes the FILTER as each database allows: a CASE or IIF inside the aggregate where it has none);
- `table(name, alias)`, `relation(text)` (a relation given as text, read as FROM reads it), `join(rel, on, how)`,
  `select(..., joins, distinct)`, `cte(name, body, materialized)` (the dialect's `once_t`, `held_once_t`, ...);
- `fresh(x)`: a node of its own for a piece written twice (a tree copied, text a new leaf);
- `sql_type(name, dialect)`: a type parsed once per name and dialect, copied after; `cast` reads type names as
  DuckDB does (its TIMESTAMP is one without a zone, VARCHAR its TEXT).

DuckDB's printer (`duckdb_text`) keeps the name of a function sqlglot does not know as it was given (`materialize`,
`toDateTime64`, the engine's marks `__steady`, `__moment`): a database whose function names have a case, and the
passes that find a mark by name, read them back from text.

`Piece = str | exp.Expr`: every argument takes text or a tree. The mixed statement is written two ways:

- for DuckDB, `duckdb_text` prints the tree with its `Text` leaves as they are (a small sqlglot DuckDB dialect whose
  generator writes a `Text` verbatim): the text pieces are never parsed;
- for the others, `tree_of` puts each `Text` leaf's tree in its place (a text is parsed once per process, then copied),
  and `finish` runs its passes on the tree. The statement is never printed and parsed again.

`finish` takes the tree over (its passes change it in place): what reads the statement (repeated.joined, SQL Server's
check for `WITH RECURSIVE`) reads it before.

What parses alike is checked by the compile-diff tool below and by `tests/test_sqltree.py` (each function against the
parse of the same text, in six sqlglot dialects; a hostile value stays a literal).

Rules for a builder written on the layer:

- one node stands in one place: a piece used twice is built twice (a function, not a variable: `order()` in totals.py);
- the parentheses the text had are written (`paren`): the generator adds none, and DuckDB prints a `Text` leaf as it is;
- an ORDER BY key mirrors the text: `ASC` written is `desc=False`, nothing written is `desc=None` (the parser tells them
  apart, and a dialect may print them differently).

## Prior art: Ibis

Ibis (Apache 2.0) has built sqlglot trees directly, with no SQL text, for about twenty databases since its version 9
(`ibis/backends/sql/compilers/`). What we take from it:

- a database's difference is a method of its compiler that builds that database's node (a `visit_*` override, class
  attributes such as `supports_qualify`), not a DuckDB tree rewritten afterwards: the end state for our dialects'
  methods (group 0 below), so that `finish`'s passes shrink as the builders move;
- trees are built and changed in place (`copy=False` in its builders, no `transform` at all); a node is copied only
  where it is used twice, as here;
- a literal is `sqlglot.exp.convert` or a cast from a string, escaped by the generator; names go through one quoting
  switch;
- function names through one helper (`FuncGen`: `F.max(x)` builds `sg.func("max", x, dialect=...)`), aggregates
  through another that writes `FILTER` or an `IF` as the database allows;
- parentheses added by precedence (`binop`) rather than copied from text: ours copy the text's (`paren`) while the
  migration must keep every statement byte for byte; once a module is a tree, precedence-aware parentheses are the
  simpler rule.

## The proof: `tests/compile_diff.py`

It compiles a corpus with a reference checkout (a commit, extracted with `git archive` into a cache outside the
repository, or a checkout's path) and with the working tree, for all seven dialects, and compares the six other
dialects' text byte for byte, DuckDB's as sqlglot prints it again, and the notes, columns and refusals as they are. The
corpus: every control and saved request of every model (examples, bench, packs) and N requests drawn from the
differential test's strategies with a fixed seed (requests, windows, triangles, nested, sampled, approximate, define,
min_group, watermarks). No database. One process at a time at BELOW_NORMAL priority; the reference's answers are cached per commit and corpus. It lives in `tests/` because it reads the tests'
strategies and models; it is not a test (a full run takes many minutes). `tests/test_compile_diff.py` plants a
difference (a space after every statement of the other databases) and checks the tool reports exactly those.

    python tests/compile_diff.py --ref main               # 5,000 drawn requests and the controls
    python tests/compile_diff.py --ref HEAD --n 300       # while working

## The pilot's numbers

Compile time on the shop model (`tp.py`: a readme-like request and a heavy one with totals; ms per compile):

| request, dialect | before | cheap wins in finish | totals.py as a tree |
|---|---:|---:|---:|
| readme-like, DuckDB | 3.1 | 2.8 | 2.9 |
| readme-like, PostgreSQL | 48.7 | 24.7 | 24.5 |
| readme-like, ClickHouse | 53.5 | 25.2 | 26.2 |
| heavy, DuckDB | 8.8 | 7.2 | 7.4 |
| heavy, PostgreSQL | 135.4 | 66.5 | 63.1 |
| heavy, ClickHouse | 160.5 | 76.8 | 76.9 |

The cheap wins (one commit, the SQL unchanged): `finish` copied the whole tree for each pass (`transform` copies by
default); four passes ran where one walk does; `is_type("date")` and `exp.cast(x, "DOUBLE")` parsed a type name from
text each time (some 600 parses a statement). Now every pass changes the statement in place, `_interval`, `_utc`,
`_local` and `_instant` are one walk (`_times`), types are enums or parsed once (`sql_type`).

totals.py as a tree: 62 lines added and 45 removed in totals.py, 26 lines elsewhere (`finish` and the statement
taking a tree, the two readers of the statement's text, the ORDER BY keys `_order` now builds); the layer is 230
lines. totals.py only wraps the statement, so its own gain is within the noise (heavy, PostgreSQL 64.6 -> 63.1 ms):
the gain comes when the pieces below it are trees and no statement is parsed at all for the other databases.

The full run of `tests/compile_diff.py` against `main`: 386 controls
and saved requests and 5,000 drawn requests (3,892 distinct), 4,278 requests x 7 dialects = 29,946 statements
(12,999 of them refusals, the same on both sides), 0 differ; 962 requests have total rows, 3,500 statements of them
went through the new tree. Run time on this machine: the reference side (old code)
47 min, cached after; the working side 25 min; the comparison 2.5 min. With the reference cached, 28 min in all.

The remaining cost of a compile for another database (profile of the heavy request on PostgreSQL after the cheap wins):
parsing the statement about 35 %, the dialect's passes about 30 %, writing it about 20 %. Building the statement as a
tree removes the parse; the passes and the writing stay.

## sqlglot[c]

sqlglot's mypyc-compiled build (`pip install "sqlglot[c]"`, the package `sqlglotc`) parses and writes 2.8-3x faster on
our heavy statement (parse 26.7 -> 9.5 ms, PostgreSQL's SQL written 13.5 -> 4.4 ms, a copy of the tree 8.1 -> 2.8 ms;
sqlglot 30.37.0, Python 3.14, Windows). It does not run the engine as it is: a compiled class cannot be subclassed at
run time ("TypeError: interpreted classes cannot inherit from compiled"), and the engine subclasses sqlglot's dialects
in seven places: the formula parser (`formula.py`, so no model even loads), the generators of ClickHouse, T-SQL, Oracle
and Trino, OSI's dialect, and the layer's own `_DuckDBPieces`. To use it, each would become a rule on the tree before
the stock generator writes it (sqlglot's `transform`, which the dialects already use for most of their rules), and the
formula parser a check on the stock parser's tree.

### Group 0 done

What a builder calls (each the node the parser makes of the same DuckDB text, for every dialect):

- the dialect (dialect_trees.py, mixed into `DuckDB`, overridden by the others): expressions `date_t`, `as_date_t`,
  `instant_t`, `wall_clock_t`, `trunc_t` (every grain: weeks from the calendar's day, fiscal, retail), `period_last_t`,
  `plus_t`, `days_t`, `seconds_t`, `utc_clock_t`, `minutes_before_t`, `moment_t`, `day_before_t`, `at_minutes_t`,
  `shift_t`, `same_t`, `one_of_t`, `empty_t`, `null_of_t`, `quantile_t`, `hash8_t`, `maximum_t`, `count_distinct_t`,
  `item_t`, `steady_t`, `product_over_t(x, over)` (`over` puts the aggregate over the caller's window),
  `funnel_level_t`; how a CTE is kept: `once_t`, `held_once_t`, `computed_once_t`, `rows_once_t` (`materialized` of
  `cte`); shapes, each database's own subquery or join, whose DuckDB text a method without the `_t` writes with holes,
  parsed once per text (`shaped`): `numbers_to_t` (a `Join`), `sequence_t`, `numbers_t`, `at_version_t` (the query, for
  `subquery`), `values_upto_t`, `array_of_t`, `fold_t` (a lambda over an array).
- builder/sql.py: `dim_col_t`, `most_t`, `agg_t`, `count_to_t`, `spine_days_t`, `spine_together_t` (the last three the
  query, without the parentheses: a caller puts it in `subquery` or `cte`).
- builder/core.py: `rel_t(table, alias)`, `joined_t(hops)` (a list of `Join`), `coh_t`, `key_t`, `keys_t`, `value_t`,
  `same_keys_t` (None for no key), `state_by_t`, `per_t`.

### Groups 1 and 2 done

The operators (difference, change, drill, features, the calculations of a series, survival) and the builder's mixins but
`facts.py` build trees. What the merge settled:

- A statement written around finished ones (the steps of a difference, the dates of a feature table, the two readings of a
  revision) has one way: its parts compiled by `d.inside()`, the whole printed by `d.around(tree)`. The finished
  statements stand in the tree as `Text` leaves; `sqltree.text_around` prints the rest in the database's dialect, so a
  cast written there has the database's type (PostgreSQL's DOUBLE PRECISION, ClickHouse's Nullable(Float64)).
- A name written without quotes is printed without them, a reserved word too (`_DuckDBPieces`): quoted in DuckDB's text,
  PostgreSQL and Oracle would read it in its case.
- `compile_diff.py` compiles requests (`compile_query`) only: a change of an operator with a statement of its own is
  compared by its tests' statements on the seven dialects.

### Group 3 done

`statement*.py`, `compiler.py`, `calcs.py`, `allowed.py`, `where.py`, `builder/facts.py`, `experiments_sql.py`, `orphans.py`
and `probe.py` build trees, and the statement reaches `finish` as one tree. With the last text caller gone:

- the text methods next to a `_t` are gone from the dialects, builder/sql.py and the mixins (44 wrappers of the builder,
  34 methods of the dialect and their overrides), and the bridges of declared.py: it holds declarations only.
  The `_t` stays in the names for now: a rename across every file would conflict with the work beside it.
- a statement not finished yet is `statement_types.Drafted` (the tree, its probe's tree, the rest of the answer): an
  experiment's answer is written around it without printing and parsing it.
- statement.py is the order of the steps; the steps are statement_facts.py (the CTEs of the facts' rows and the outliers),
  statement_parts.py (the parts), statement_rows.py (the answer's rows, keys and lookups), statement_tail.py.
  ClickHouse's dialect is a module of its own (dialect_clickhouse.py).
- what is still text in a statement: the model's expressions and tables, and the tables the engine derives (derived.py: a
  fact of changes, an experiment's units; known.py: the rows known at a moment; a table as of a snapshot), which stand
  where a table's name does and are given to `check`, controls and contracts as text too. Counted on 338 statements for
  PostgreSQL (half of a corpus of controls and 200 drawn requests): before the group 312 of them reached `finish` as one
  text, parsed whole; after it none: their 298,626 nodes hold 5,839 text leaves of the model's expressions (17 a
  statement) and 1,534 tables, 17 of those a table the engine derives.
- the rules of a dialect run on the kinds of nodes they may change (walks.py): `on(exp.Select)` marks a rule, `rewritten` and
  `bottom_up` call it on those nodes only, in sqlglot's order, and `find` is its `find_all`. tests/test_walks.py calls
  every rule on every node and compares the statements.

The proof: `tests/test_builder_trees.py` walks statements of the corpus (each node in one place under its parent; a text
leaf holds the model's words only), `tests/test_dialect_trees.py` holds each piece to its text written by hand and each period
to dates.py, and `compile_diff.py --n 1000`: 8,183 statements of 1,169 requests (2,730 of them refusals), 0
differ. The operators' own statements, which compile_diff does not compile, were compared on seven dialects over the calls
their tests make: 4,683 calls, and 609 more with a fixed seed for the tests that draw their requests, 0 differ.

Compile time, mean ms of 85 requests of the corpus (best of 3 compiles each; two runs of both sides, one
after the other, the faster run shown, on a machine with other work beside it):

| | DuckDB | PostgreSQL | pg_duckdb | ClickHouse | SQL Server | Trino | Oracle | all |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| before | 15.1 | 73.3 | 79.3 | 68.3 | 138.8 | 78.3 | 161.4 | 87.8 |
| after | 15.9 | 26.4 | 27.2 | 25.4 | 65.1 | 34.7 | 66.2 | 37.3 |

DuckDB is no faster (its median 9.4 -> 11.3 ms): it never parsed its text, and now prints a tree where it joined strings, a third
of its compile. A profile found one cheap cause, taken since: the probe copied the answer's CTEs as trees and compared the copies
before they were printed once (a tenth of a compile; `sqltree.print_ctes` prints them first). Measured again, before and after: DuckDB's mean 15.7 -> 15.6 ms, its median 9.6 -> 11.5 (each request compiled 3 times, between the other
dialects) or 7.6 -> 7.8 (6 times, DuckDB alone); all seven dialects 88.9 -> 40.2 ms. For the others the parse of the statement is gone, and most of the time of the walks of the rules
(walks.py) and copies nobody read.


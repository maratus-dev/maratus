# Design: a state from a column of events, and `previous` per a key

The rules are in SEMANTICS.md, sections 1 and 10; the keys in docs/reference.md (`changes` on a
fact, `previous_per`).

## The gap

REES46 store's prices and categories, a music service's plan: the value in force is the last one seen on the events. The
models built the change table upstream (`bench/store/prepare.py`'s `prices`, and a table of plan changes): one row per key and moment where the value changes, ties at one moment broken by a rule, then read as a
fact of intervals with `until_next: key`. The store also wrote the previous price on each row (`previous_price`) for its
price cuts, because `previous` went along the entity's rows only, and a price has no entity.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| dbt snapshots, strategy `check` (`check_cols`, `unique_key`) | a new version row where a checked column changes, `dbt_valid_from` / `dbt_valid_to` the next version's start; a duplicate `unique_key` in one run is an error | the row where the values change, valid until the key's next row; a tie is not an error here, the model states its rule |
| MetricFlow SCD type 2 (`validity_params`) | reads a table of versions, built upstream | the result is a fact of intervals as before, so every state reading works on it |
| SQL (`LAG` ... `OVER (PARTITION BY k ORDER BY t)`), DAX `OFFSET(-1, ..., PARTITIONBY(...))`, Tableau's `LOOKUP` with "compute using" | the previous row within a partition the query names | `previous_per`: the column whose rows `previous` and `next` go along |
| Cube, Looker, Malloy | no derived state tables; `LAG` in a derived table written by hand | — |

## Decisions

1. **A fact of changes** is a fact with `changes: {of, key, value, where, pick}` instead of `table` and `date`/`from`.
   The engine derives its table from the rows of `of` (an ordinary fact written before it): the rows that pass `where`,
   with a key and a time (the source's `time`, else its date); per key and moment one row, by `pick`; of those, in time
   order, the key's first and each whose values differ from the row before it. The derived table has the columns `key`,
   `valid_from` (dbt's name) and the values; the fact is a fact of intervals `from: valid_from, until_next: key` on it, so
   every reading of a state (`closing`, `opening`, `touching`, `each_day`, `average`, `started`, `ended`), a dimension of a state (`per`
   too), `previous`, `latest_end` and `observed_from` work on it unchanged.
2. **Which of several counts** must be stated (`pick: max | min`): of a key's rows at one moment, the one with the greatest (smallest)
   values, compared in the order written, an empty value below every other (so `max` prefers a value to none, `min`
   prefers none). The data says nothing of the order inside a moment; dbt refuses such duplicates, and a default would
   decide silently. REES46's rule (the highest price above 0 at a moment) is `where: "price > 0", pick: max`.
   `pick: avg` is the mean of one number at a moment (a hospital's outpatient weights: several readings of one day, which the
   analyst averaged), rounded to 9 places so that two equal means compare equal on every database (rule 5 of floats).
   Since 23 Dec 2026 a source fact may state the order of its rows at one moment (`ties: [version, state]` on the fact); then
   `pick` may be left out here, and the last row of the moment counts (docs/design/order-of-events.md).
3. **An empty value is a value**: without `where`, a row whose value is empty starts a row where the value before was
   not (a cancellation with no plan), as dbt's `check` compares NULLs as equal and a change to NULL as a change. Rows
   that carry no value at all are left out by `where` (a tag with no price).
4. **The entity** of a fact of changes is its key when the key is the source's entity (a music service's plan per user), none
   otherwise (a product's price): it is not written.
5. **The watermark is the source's** (before, the fact had none): a value holds until the key's next
   change, but nothing is known of it after the source's last day of data, so where the source is empty (its own
   `watermark`, or the model's `watermark: true`) the values seen on it are too. The fact may say its own, read over the
   source's table: `true` (the source's, else the day of its latest row, one that `where` leaves out too: the page was
   read that day), SQL, or `false` for a value that holds whatever the log says. MetricFlow has no such day; Rill's
   watermark is per metrics view, and a view over the change table built upstream would read its own latest change,
   which is too early: no change since says that the value holds, not that nothing is known.
6. **Where the SQL goes**: the derived table stands in FROM wherever the model's table is read (`derived.py`): the
   builder, `check`, `{table}` in a control's SQL, the contracts. It is a subquery over the source's table as that table is
   read (a file, a snapshot of a lake). Standard SQL on every database: ROW_NUMBER with ORDER BY, the value before as
   the maximum over a one-row frame (ClickHouse's `lag` gives a default, not NULL), the dialect's `same`, a CASE that
   sorts empty values last (SQL Server has no `NULLS LAST`).
7. **`previous_per: column`** names the column whose rows `previous` and `next` go along instead of the entity:
   a product's previous price on a fact of changes per product, without an entity. The entity stays the default; a
   fact without an entity needs it (until now `previous` was refused there).
8. **A level above the entity** (a hospital: the patient of an admission) needs nothing more: the next admission of the
   patient is `next` with `previous_per: subject_id` (SQL's LEAD over PARTITION BY the patient), and a value of
   the patient as of an admission is a fact of changes keyed by the patient read by a dimension of a state `per:
   patient` (SEMANTICS section 10: rows looked up by another key than the entity, as MetricFlow joins an SCD2 table by
   its own key). OULAD's overlapping runs of one person ask how many of the person's rows hold on a day, a
   count and not a value in force: `agg: count` on a dimension of a state (22 Dec 2026).

## Not built

- Values read through `{dimension}`s or other tables in `value` and `where` (SQL over the source's own columns only):
  no model asked; the category of a product from the products table is a dimension of a state through `table`.
- A fact of changes over a fact of intervals, or over another fact of changes: refused, no case.

## Written once

A request whose fact of changes is read as a state wrote the derivation twice: in the CTE of the fact's rows and in the
CTE of the first day of the fact's data (`min(valid_from)` over the derived table). The second one now reads the source:
the first row of each key is always kept, so the earliest `valid_from` is the earliest moment of the source rows that
pass `where` and have a key and a time. Such a statement derives once.

Measured on DuckDB 2.0.1, the store model on a fifth of REES46's products in November 2019 (14.3 million events):

| request | derived twice | once |
|---|---:|---:|
| a state and a flow, the month | 2.9 to 3.8 s | 3.0 to 3.2 s |
| the same, one product filtered | 4.1 s | 0.34 s |
| three states by day | 3.3 to 3.6 s | 2.0 to 4.4 s (noisy machine) |
| three states by day, `common_subplan` off | 7.0 s | 3.3 s |

DuckDB 2.0 already computes two identical subqueries once (its `common_subplan` optimizer), so on a whole fact it gains
nothing that can be measured; the filtered request gains because the key filter now reaches the only derivation left (with
two, the database shared the unfiltered one). A CTE of the derivation read by both was tried and not built: no gain on
DuckDB (3.05 s written in, 3.35 s shared; narrow 3.96 and 3.71 s), and a materialized CTE keeps the filters of a reader
out of it. PostgreSQL, ClickHouse, SQL Server and Trino do not merge identical subqueries: there the derivation is now
done once instead of twice, to be measured later. Still written more than once: a statement with total rows
or an inner statement, which reads the fact's rows in CTEs of its own.

*Where this page names a music service and a hospital without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*

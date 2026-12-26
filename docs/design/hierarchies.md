# Design: hierarchies of any depth

The rules are in SEMANTICS.md, section 1 (a hierarchy); the keys in docs/reference.md (`table
hierarchy`). A manager's revenue with everyone under them, a chart of accounts, categories in categories.

## How others do it

| tool | the tree | a node with all under it | the node's own value | a circle, two parents, a missing parent |
|---|---|---|---|---|
| DAX / Power BI | `PATH(id, parent)` in a calculated column, a text of keys from the root down, then a column per level with `PATHITEM` | a matrix over the level columns, or a filter `PATHCONTAINS(path, id)` | the pattern with `ISINSCOPE`/`PATHLENGTH` decides which rows to show | `PATH` is an error |
| Kimball | a hierarchy bridge table made by ETL: ancestor, descendant, levels between them, flags top and bottom | join the fact to the bridge by the descendant, group by the ancestor | a filter: levels removed = 0 | ETL's work |
| MetricFlow, Cube, LookML, Malloy | none; a closure table made upstream, joined many to many (Cube and Looker count it with symmetric aggregates, MetricFlow refuses the fan-out) | the same | a filter on the closure | not checked |
| Hyde and Fremlin (2024), section 5.2 | not in Measures in SQL: "hierarchies are not supported explicitly" | | | |

## Decisions

1. **A role that is a bridge**, not a new kind of dimension. `managers: {table: employees, key: employee_id, hierarchy:
   {parent: manager_id}}` is Kimball's hierarchy bridge without the ETL: one row per node and ancestor, with the
   ancestor's columns and three more (`__depth`, `__distance`, `__is_leaf`). A bridge already has its answers everywhere (by, filters,
   `where`, `@total`, `@by`, `@share`, totals, subtotals, distinct counts, medians, states, funnels, a refusal where a row needs one
   value), and a hierarchy gets them with no code in those places. The brief's form, `hierarchy: {table, key, parent}` as a
   section of its own, would have needed a second vocabulary for `table`, `key` and `joins`, which a role has.
2. **The table keeps its own role.** By `name` a person's own sales, by `managers__name` with everyone under them. An entry
   that is both the table and its hierarchy is refused: it would change what `name` means in every report.
3. **In the statement, not a table to build.** One request is one statement. The relation stands in FROM where the role is
   read (`derived.relation`, as a fact of changes does), once per fact that reads it.
4. **The walk goes up**, from each node, a step at a time: the pairs of one node are at most its depth, whatever the width
   of the tree. It carries the distance and stops at `max_levels`; the pairs are grouped with the least distance, so a circle
   and a second parent give each pair once. The steps alone do not keep it small: a circle that holds a node with two
   parents doubles the rows at every turn, 2^50 in 100 steps. So a step keeps distinct rows (`SELECT DISTINCT`: two ways to
   one node at one distance go on as one; 0.38 s instead of 0.26 s for 300 000 nodes, 2.5 million pairs, in DuckDB), and
   where a step takes no `DISTINCT` a row carries the path of keys it met and meets none twice. A set operation (`UNION`
   in the recursion) would do the first, but ClickHouse, SQL Server and Oracle take `UNION ALL` only. The path leaves one
   costly case on those two databases: second parents level after level, a tree that the profile calls broken.
5. **A circle is a note, not an error** (DAX: an error). Said by the profile, as a repeated key is. Its nodes have no level.

## The seven databases

| database | the walk |
|---|---|
| DuckDB, PostgreSQL, pg_duckdb | `WITH RECURSIVE` inside the relation's subquery, `SELECT DISTINCT` in a step |
| ClickHouse | the same (24.3 and later, its analyzer); it stops a recursion at 1000 steps (`max_recursive_cte_evaluation_depth`), hence `max_levels` up to 1000 |
| SQL Server | `WITH` only at the head of a statement: the CTE is moved there (`dialect_names`); only `UNION ALL`, no outer join, `DISTINCT` or `GROUP BY` in the recursive member, so the test for a root is made after the walk and the row carries its path; `OPTION (MAXRECURSION 0)`, or it stops at 100 |
| Oracle | without the word `RECURSIVE`, the CTE's columns named; the path in a `VARCHAR2(4000)` (longer: the database's error, not a wrong number) |
| Trino | unrolls a recursive CTE into the plan, 10 steps unless the session says more: a map of each node's parents (`map_agg`) crossed to every node, `reduce` over 1 .. levels - 1 adding the next level to an array of levels, `UNNEST ... WITH ORDINALITY` back to rows. The map is one value in memory: a tree of millions of nodes is too large for it, a closure table is the way there |

## What the profile counts

One statement per hierarchy. From a parent column: nodes whose way up reaches no root, in a circle (it met fewer than `max_levels`
nodes) or too deep; keys in several rows; parents in no row. From a closure: pairs that go both ways; nodes whose
ancestors are not one per level, from 1 up to the node's own (two parents, or a pair missing: not strict, or not
transitive); nodes without the pair with themselves; ends of a pair that no row of the table has.

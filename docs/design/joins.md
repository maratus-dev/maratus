# Design: joins through several tables, bridges, a cost shared by a driver

The rules are in SEMANTICS.md, section 1 (what a row reaches) and section 2 (filters through a
bridge); the keys in docs/reference.md (`joins` and `bridge` of a table, `table` of a dimension of a state). The analysts asked for it: a retailer (product -> subcategory -> category, store ->
geography, every question needed a view), HR (the department's name, not its key, for a dimension of a state).

## How others do it

| tool | joins through several tables | several rows per key (many-to-many) | which path |
|---|---|---|---|
| LookML | an explore's `joins`, each with `sql_on` that may name another joined view; `relationship: many_to_one / one_to_many / many_to_many` | symmetric aggregates: a measure of the fanned-out side is summed over distinct primary keys, so a row joined twice counts once | the explore says; the same view twice only under another name (`from:`) |
| MetricFlow (dbt) | entities: a foreign entity joins the semantic model whose primary entity it is; multi-hop up to two hops, the entity path in the dimension's name (`listing__user__country`) | refused: fan-out joins (foreign to foreign, primary to foreign) are not allowed | ambiguous paths are a validation error before the query runs |
| Cube | a cube's `joins` with `relationship`; the join graph is searched for a path to every cube a query names | "multiplied measures": a measure of a cube on the many side is counted over its primary keys, deduplicated | the shortest path; views with `join_path` say which |
| DAX / Power BI | relationships between tables, followed transitively | a bridge table with a both-directions filter (or `CROSSFILTER`, `TREATAS`): a sale of a product in two categories is in both, once, and once in the total ("many-to-many is not additive") | one active path; an ambiguous model is refused, the other relationships are inactive (`USERELATIONSHIP`) |
| Malloy | `join_one`, `join_many`, nested joins | symmetric aggregates (locality: `orders.amount.sum()`) | named joins |

## Decisions

1. **Joins on a table** (`tables: {campaigns: {key: campaign_id, joins: {agencies: agency_id}}}`), as LookML and Cube
   give each view or cube its joins. A fact reaches its own table, its `joins` (and those of its table's entry), the
   entity's row, and on from each table by that table's `joins`, any number of times. `entity.joins` stays: it is the
   entity table's joins. The path is not searched: a table reached in two ways, or again on the way (a circle), is
   refused when the model is loaded, with both paths in the message and a role as the fix (DAX refuses an ambiguous
   model; MetricFlow fails validation; Looker needs `from:`). A role has its own joins: `acq_campaigns` does not reach
   `agencies` unless its entry says so (`acq_agencies`), otherwise an order would reach the agencies in two ways.
2. **A dimension of a state through joins**: `tier_then: {fact: subscriptions, table: plans, expr: tier}`, the value on
   the row the interval's row reaches (HR: the department's name). Not through a bridge: a row in force has one value.
3. **A bridge** is a table entry with `bridge: column` instead of `key` (DAX's word; LookML's `many_to_many`). A
   dimension behind it has several values per row of a fact. Decided from DAX, Looker, Cube and Malloy, against
   MetricFlow's refusal: the answer is computed, and a row is never counted twice in one row of the answer:
   - by such a dimension a fact row is counted in the row of each of its values, once (a pair written twice in the
     bridge counts once), so the rows add up to more than the total; a note says so (`MANY_VALUES`), the totals row and
     `@total` count the row once (DAX's non-additive many-to-many, Looker's symmetric aggregates);
   - a filter keeps a row when one of its values passes, once: `not: [vip]` keeps a customer who is vip and in the
     newsletter, as DAX's filter on the segment table, propagated through the bridge, does;
   - a filter and a breakdown on dimensions behind the same bridge read the same row of it (DAX: the filter cuts the
     bridged table's rows): carts of gifts by department count a product in gifts and books in the department of
     gifts only;
   - a row whose key has no row in the bridge has an empty value, as any join.
   Refused, with a message: a dimension of a state, a funnel's `per`, `hold` or steps, a dimension from a measure and a
   `latest_end` that read one (a row there needs one value). A fact of intervals and a funnel by such a dimension: built, below. A trim ranks entities in each
   value's row as in any row; a nested measure may be `per` such a dimension.
4. **A cost shared by a driver**: no new key. SQLBI's budget allocation (`Budget * DIVIDE([Sales], CALCULATE([Sales],
   ALL(Product)))`) is a formula with what is there:
   `spend@total(country)@ignore(country) * new_customers / nullif(new_customers@total(country)@ignore(country), 0)` shares
   each row's spend over the countries of the customers in that row, so the countries of a month add up to its spend.
   It shares at the grain of the breakdown, as SQLBI's pattern does. Sharing per a key the cost has and the answer does
   not (each campaign's spend over the countries of the customers that campaign brought, then summed): a nested measure
   over that formula, per the campaign (built 7 Dec 2026, below).

A tree of any depth (people and their managers) is a bridge the engine makes: [hierarchies.md](hierarchies.md).

## Built: a bridge with weights

Song, Rowen, Medsker and Ewen (2001), the weighting factor, added to decision 3: `bridge: {column: product_id,
weight: share}`. The weights of each value of `column` add up to 1 (within 1e-6; the data profile and `check` say when
not). In the bridge's CTE (`builder/facts.py`, `bridged()`) every joined row carries its share (`__bw`: the weight, or 1
where the key finds no row in the bridge), the rows are grouped by the fact's row and the kept values and the shares
are summed, so a value written twice adds up its shares and a row in no bridge member is the empty group with weight
1. A part whose instance reads a weighted bridge is weighted (`weights.allocation()`): an additive base measure (`sum`,
`count`) is multiplied by `__bw`, and a count is summed as shares; a total row or `@total` does not read the weighted
dimension and counts the row once. A filter on the bridged dimension (also with no breakdown on it) applies
before the sum, so only the share of the rows that pass counts; the check, the notes and the parts read the same
dimensions once the request's filters each fact applies itself are settled (`_statement` sets `applied` first).
When the weighted dimension is only filtered (the request's `filters`, a filter modifier or the measure's
`where`) and is not among the keys of the measure's rows (`by`, `per`), the same rule reads `count_distinct`, `median`,
`quantile`, `min` and `max` whole: they are answered over the rows that have at least one passing member, each row
once, with no weight, through the bridge's CTE as over an unweighted bridge (no `__bw`), while `sum` and `count` stay
weighted in the same answer and inside one formula. `avg` and `stddev` stay refused there with the reason and the
advice to write a formula of a sum and a count (both weighted); with the weighted dimension among the keys (`by`,
`per`), all except `sum` and `count` are refused (a weight has no meaning for them). Paths not built yet for a weighted
measure (a state, a funnel, a window over dates, a trim or a cap, a nested measure over a formula, another anchor, a
sample, intervals, another bridge with a weighted one) are refused with the reason. Every answer that used weights for
a sum or count carries the note `ALLOCATED`; an answer that read a whole measure carries `WHOLE_ROWS`, naming the
measures, the filter and the bridge, and saying that sums over a whole count divide into a share over whole rows.

## How the SQL reads a bridge

A fact's CTE keeps one row per row of the fact: dimensions behind a bridge are not joined there. It carries a number
per row (`row_number() OVER ()`) and the column the bridge is joined on. An instance that reads such a dimension reads a
second CTE: the fact's rows LEFT JOINed to the bridge and the tables behind it, its conditions on those dimensions
applied to each joined row, then `SELECT DISTINCT` over the row's number, its columns and the values it is grouped by.
Instances without such a dimension read the fact's CTE as before, so `@total(category)` and the totals row count each
row once. Facts of different grain are still projected separately and grouped once.

## Corrected: a value over the empty columns of a join

`coalesce(channel, 'unknown')` on `campaigns` gave 'unknown' to an order of a campaign that is not there: a LEFT JOIN fills the columns with NULL before
the expression is read. A dimension is a value of a row of its table (DAX: a calculated column, and the blank row of a relationship has none), so such an
order is in the empty group. The expression is read behind `CASE WHEN <the joined key> IS NOT NULL`, only when it may have a value over empty columns
(`model/reached.py`); a plain column, arithmetic, a `CASE` without `ELSE` are written as before. A rollup by such a dimension built earlier holds the old groups:
build it again.

## Built: states and funnels through a bridge, `every`, a path in a request, sharing per a key

### How others do it

| tool | a list (a bridge) on a funnel or a snapshot | "none of its values" | the same table in two roles, chosen by the query |
|---|---|---|---|
| Mixpanel | a list property breaks down every report the same way, funnels included: an event (a user's step) is in the row of each item ("the principles ... remain the same across reports") | a list filter is "any in list" or "all in list"; "include matching items" keeps only the items that passed in the breakdown | lookup tables, one property each |
| DAX / Power BI | a semi-additive measure (`LASTNONBLANK`, a snapshot) is filtered through a bridge as any measure: a row in each segment it has | a filter on the bridged table keeps a customer with one passing row; "not vip at all" is written by hand (`EXCEPT`, `NOT CONTAINS` over the bridge) | inactive relationships, `USERELATIONSHIP` in a measure |
| MetricFlow (dbt) | fan-out joins refused | none | the entity path in the group-by name: `entity__dimension`, `listing__user__country` |
| Looker | symmetric aggregates on any measure | a filter is on the joined rows (any) | the same view joined twice under other names (`from:`), each field `view.field` |
| Cube | multiplied measures deduplicated | as Looker | `join_path` in views |

### Decisions

1. **A state by a dimension through a bridge** is read as section 1 reads any row with several values: a row held on
   the day read is counted once in the row of each value, once in the total. In SQL the bridge is met before the
   reading (`state_rows()`: the fact's rows joined through it, made distinct per row and value), so the running totals,
   the summed days, `started` and `ended` all read the rows they read before, one per row and value.
2. **A funnel by such a dimension**: the key (a customer) is counted under each value of the start that is its row, as
   Mixpanel breaks a funnel down by a list property. Two starts at the same time (a customer viewed two products in
   the same minute) are not told apart by their sets of values: the smallest keys of section 5 compare only the other
   keys, and the key is counted under each value of every start that ties. Choosing one of them would hang on the
   order of rows, which databases do not share.
3. **`every: true`** next to the parts of a filter: each value of a row passes, Mixpanel's "all in list" (our default is
   its "any", DAX's propagation). A row with no value has one empty value, so `{not: [vip], every: true}` keeps a
   customer in no segment, as "not vip" reads. In SQL, a window over the row's number on all the rows met through the
   bridge, before the other conditions cut them; in a modifier's filter too, and where a measure keeps or leaves an
   entity out (the entity's rows, `GROUP BY ... HAVING min(...) = 1`). A name of our own, not `all` (then a modifier's, `@total` now) nor
   `none` (a filter `none: [vip]` would read as the plain `not`).
4. **A path in a request**: `role__dimension`, MetricFlow's dunder. A role stays a line of the model (`tables`), as a
   Looker explore names its joins and a Power BI model its relationships: what the model need not write is every
   dimension again for every role (a schema may have four roles of an address, each wanting the state, the county, the zip).
   The role names the path: a fact reaches a table in one way only (decision 1 above), so a longer path
   (`listing__user__country`) would only restate it. A model's own dimension of that name wins. Not taken: DAX's
   `USERELATIONSHIP` (an inactive join chosen per measure), which would bring back the ambiguous model decision 1
   refuses.
5. **Sharing per a key** the answer does not have is a nested measure (`of` a derived measure, built 6 Dec 2026) over
   the sharing formula, per the key: `{agg: sum, of: spend_by_country, per: acq_campaign}`. No new key.

*Where this page names a retailer without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*

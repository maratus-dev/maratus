# Design: why two numbers differ (a difference between two requests)

Stage 1 of "Why two numbers differ", built: two requests on one model. The
call is in docs/reference.md (`difference`), the rule in SEMANTICS.md (section 12), the use in docs/explain.md ("Why two numbers
differ").

The dashboard says 1.20 M, finance says 1.15 M, and a team spends a week finding out why. Both numbers are requests of
one model, so the engine has both definitions as structures (a measure, its modifiers, the conditions, the dates), not
as two SQL strings. It lists their differences, computes the requests in between, and splits the whole difference into
one part per difference of the definitions, parts that add up to it by construction.

## How others do it

| practice | what it splits | how the parts are made | order of the steps |
|---|---|---|---|
| finance variance bridge (price, volume, mix; plan against actual) | a change of revenue or margin into its drivers | one driver changed at a time, from the first number to the second | fixed by convention (volume first, then price, then mix); another order gives other parts, and what is left is shown as "mix" or "other" |
| index numbers (Laspeyres, Paasche, Fisher) | a change of a value into price and quantity | one factor at the other's old or new level | Laspeyres and Paasche differ by the order; Fisher's ideal index averages the two |
| Oaxaca-Blinder decomposition (economics) | a gap between two groups into "explained" and "unexplained" | the coefficients of one group applied to the other's characteristics | depends on which group is the reference |
| Shapley decomposition (Shorrocks, 1999 and 2013, after Shapley's value of a cooperative game, 1953) | any value computed from k factors | each factor's change averaged over all k! orders in which the factors can be switched | none: every order counts once; the parts add up to the whole exactly |
| Shapley attribution (marketing, Google's first data-driven attribution) | conversions into the channels on the path | the same average over orders of the channels | none |
| Power BI waterfall chart, Tableau waterfall | a change between two periods into the members of a dimension (top N and "other") | a sum by member | not a question: members of a sum add up |
| Tableau Pulse, Snowflake Cortex "top contributors", Power BI "explain the increase" | a change between two periods into members of dimensions | the same | the same |
| dbt `audit_helper`, Datafold data-diff | two tables or queries, row by row | the rows on one side only, the rows that differ | not a split of a number |
| MetricFlow, Cube, LookML, Malloy, Snowflake semantic views | — | — | nothing: a metric is a SQL string; two definitions compare as text |

What we take: the waterfall's shape (a start, one row per part, an end), the difference's steps (each a definition with one
more difference of the second request), and Shapley's average over orders, the one rule under which the parts do not
depend on an order nobody chose. A finance difference with a fixed order is the special case of an agreed order; the engine
has no agreed order to read, so it takes the one that favours none. A member breakdown (waterfall by member, top
contributors) is what `change_by` already gives, and docs/design/change.md goes on from there.

## Decisions

1. **The input.** `engine.difference(start, end)`: two requests on one model, each naming one measure; or one request with
   two measures and no `end` (the difference from the first to the second, in the same context).
2. **What may differ**, each difference one part:
   - the measure's name (a base, derived, nested measure or a formula of the request, compared as a whole);
   - each of its modifiers added or removed; two modifiers of one kind that cannot stand together (a life window for
     another, a trim or a cap for another, a shift, a window over dates, an anchor, `before` for `before`, `after` for
     `after`) are one difference, `@D7 -> @D30`. A modifier on a derived measure goes down to its base measures as in
     any request (the rule of the design), so `arpu@D7 -> arpu@D30` is one difference that changes both of arpu's base
     measures. A share or a comparison at the end of the reference (`@share`, `@delta(...)`) must end both
     references the same way, else the measure is one difference;
   - the conditions: `filters` are one list of conditions that must all hold (a filter is a condition on
     one dimension, `or` and `and` split at their top AND), each condition on one side only is a difference; a condition on one
     dimension that changes (`country in (DE)` to `country in (DE, FR)`) is one difference, not a removal and an
     addition; a filter modifier on one side and the same condition as a filter on the other are one difference, or
     none (below, "A modifier and a filter of the same condition");
   - every other key of a request that changes what is counted: `period`, `cohort`, `as_of`, `anchor`, `snapshot`,
     `sample`, `approximate`, `guards`, `having`, and a parameter's value in `filters`; one difference each, compared after
     parsing (`"last 1 month"` and its two dates are the same period; a relative period is taken as the dates it
     stands for in its own request, so a step with the other request's `as_of` keeps them). A key added to requests later (a time zone) is
     a difference the same way, without a change here.
3. **What must be equal**: `by`, `totals`, `subtotals`, `fill`, `min_group` (the rows). The difference is computed per row
   of that breakdown, each row a difference of its own, the totals row too.
4. **Refused**, with the reason:
   - `sort`, `limit`, `sort_groups`: they choose or order rows by values that change from step to step;
   - a breakdown whose small groups the model merges (`min_group`): which groups merge changes from step to step; the
     request gives `min_group: false`;
   - two measures of two kinds: a count (`count`, `count_distinct`, a funnel's step, a nested `count`) against a value
     (a `sum`, an average, a quantile of an expression): `revenue` against `orders` is not a difference of
     definitions but of quantities. Derived measures have no kind here (`revenue - refunds` is money, `aov` money per
     order: the model does not say), so they are not refused;
   - more than 6 differences (64 steps): refused with the list of the differences. No order-dependent fallback: a
     difference whose parts change with an order nobody chose is the thing this item avoids. Two differences through a request
     in between (a -> c, c -> b) each have their own parts;
   - a formula of the request named in both with two texts.
5. **The steps.** For k differences, the 2^k requests that take each difference from the start or from the end: the
   start request is the step with none, the end request the step with all. Each is an ordinary request of the
   engine: every rule, note and refusal holds in it, and the reference evaluator checks each as any request. Two steps
   whose statements are the same (a difference that changes nothing in that context) are computed once.
6. **The parts (Shapley).** The part of difference i in a row is the sum over the sets S of the other differences of
   |S|! (k - |S| - 1)! / k! (v(S + i) - v(S)): its change averaged over every order of the k differences. The parts
   add up to v(all) - v(none), the end's value less the start's, exactly in rational arithmetic; they are computed so
   from the statement's values (read as doubles) and each part is rounded once to a double, so their sum matches the
   difference up to that rounding (a few units in the last place). With one difference the part is the difference; with
   two, each part is the average of its change taken first and taken second.
7. **A value that is not there.** A row of the breakdown that some step has no row for is that step's measure over no
   rows: 0 for a sum, a count or a distinct count (and sums and differences of them, nested sums and counts), as in
   any answer (SEMANTICS section 5); empty for any other measure. Where a step's value is empty, the row's parts are
   empty (no part can be split from an unknown value) with a note `DIFFERENCE_EMPTY` naming the step; the start and the
   end show their values.
8. **When the measure's differences do not compose.** A step that cannot be computed (a modifier of the start's
   measure that the end's measure refuses: `orders@D7` against `purchase.bought`, a funnel's step, which takes no
   life window) makes the measure's differences one part, named with both references, with a note `DIFFERENCE_JOINED`;
   if a step still cannot be computed, the difference is refused with that step and the error. Nothing is left as an
   unexplained remainder: every part is a difference.
9. **One statement.** The steps' statements are stacked with UNION ALL in one statement, a column naming the step,
   each value cast to a double so that the steps stack on every database (a DECIMAL sum and a DOUBLE ratio do not
   unite on ClickHouse); the Shapley sums are computed in Python over its rows, as `series` and `change_by` shape their
   rows. Shapley in SQL would be a sum over 2^k columns with weights: the same arithmetic in a longer statement, and
   in floating point instead of exact. On SQL Server and Oracle the steps are stacked in DuckDB's SQL and translated
   as one statement, as a feature table's dates are (`stacks_finished`).
10. **The answer**, the same shape as every answer (`schema --answer`): the keys of `by`, `step` (0 the start, 1 to k
    the parts, k + 1 the end), `part` (in words: `start: revenue`, `measure: revenue -> order_revenue (sum of price of
    purchases -> sum per order of revenue: rows with no order are left out)`, `measure: @paid added`, `where: country
    in (DE) -> country in (DE, FR)`, `as_of: 2026-03-01 -> 2026-04-01`, `end: order_revenue`), `value`, then the total
    flags; `step` and `part` are keys. A request whose `by` has a dimension named `step`, `part` or `value` is
    refused. The notes of every step, each once, and `DIFFERENCE_PARTS` (how the parts are computed) when there are two
    differences or more.
11. **Where it lives**: `engine.difference(start, end=None)` (and `engine.compile_difference`, the statement only), the MCP
    tool `difference` (an assistant asked "why do these two numbers differ" sends the two requests it answered them with),
    and `python -m maratus difference MODEL DB --request JSON [--to JSON]`. A request key (`"bridge": {...}`)
    was the other way; a call keeps both requests whole, as a person and an agent already have them.

## Choices left open

- **The cap of 6 differences and a refusal above it** (decision 4), or an order-dependent difference above the cap (the
  differences in the order the requests list them). Recommended: the refusal, built.
- **A difference inside a formula.** Stage 1 kept a modifier on a derived measure as one difference (the engine
  pushes it down to the base measures), and two different measures as one difference. Built since (below, "A
  difference inside a formula"): `split` splits each part by the formula's terms, or the totals row's parts into mix
  and rate.
- **Units.** Only a count against a value is refused (decision 4). A `unit` of a measure in the model (EUR, USD, items)
  would refuse revenue in euros against revenue in dollars; added when a model needs it.

## A modifier and a filter of the same condition

Finance's electronics revenue (a query with `category = 'electronics'`) against `order_revenue@electronics`: the
reading has the filter, the model's measure the modifier, and stage 1 counted two parts that cancel, `@electronics
added` -108,373,926.51 and `filters: category in (electronics) removed` +108,374,084.86 in April (bench/store/README.md).
Both are one condition written two ways; they are seen as one difference, or none.

1. **The same condition.** A modifier added (or removed) on one side is paired with conditions that moved the other
   way when it is a filter modifier without `where`, and its filters, each read as a request's condition on one
   dimension (the dimension and what it allows, as `filters` takes it: `category: electronics` and `category:
   [electronics]` are one), are exactly the conditions on one side only, removed where it is added (or added where it
   is removed). A filter and a part of `and` on one dimension are the same condition. The comparison is of those
   structures, never of SQL: a modifier with `where` (`completed: {where: "{status} <> 'refunded'"}`), a condition
   that changes (`country in (DE) -> country in (DE, FR)`), a filter of other values, or a modifier with one more
   filter than the conditions moved stay as before, each its own part.
2. **One difference**, labelled `filters: category in (electronics) -> @electronics` (or the other way): its two sides
   are the filter and the modifier, the steps take both together. The note `DIFFERENCE_PAIRED` says so and why the two
   were not shown to count the same rows.
3. **None**, when they count the same rows. A request's filter and a filter modifier cut the rows of an instance's
   fact alike (SEMANTICS section 4), unless something reads one and not the other. The pair is then no difference:
   every step takes the start's form, and the note says that the two count the same rows. It is so when none of
   these holds (else 2, the note naming the first found): a modifier of the measure, on either side, that is not a
   filter modifier (`@ignore(channel)` drops the request's filter on the channel and keeps the modifier's, so the
   two count other rows; `@total`, a trim, a life window, a shift or a window over dates are not shown to read both
   alike, so they are kept out); a measure, or a measure in its
   formula, down to the base measures, that is nested (its inner answer reads the request's filters), a funnel's step,
   or has a guard; a share or a comparison ending the measure; the dimension in `by`, a state, or not a dimension of
   the model (an axis key, which `fill` reads). The tests hold the start's and the end's values to the reference
   evaluator's answers to the two requests as written.
4. **The store case** (bench/store/README.md): `order_revenue` is nested (a sum per order), so the pair is one part
   in place of the two of ±108 M; every part is 0 in every month (the four purchases without a session are not
   electronics), where the measure's part was -158.34 before: a sixth of -950.06, its change in the step with neither the filter nor the
   modifier (every purchase counted).

## Rows on one side only

The parts say how much each difference moves the number; for a sum, the rows say which purchases. dbt's
`audit_helper` (`compare_queries`, `compare_relations`) and Datafold's data-diff list the rows of two tables or queries
on one side only, matched by a key; they compare two outputs, not two definitions, so they cannot say which condition
left a row out. Here both sides are requests of one model, and the steps of the difference are requests too: a row the
start counts and the end does not is left out by the differences that, taken alone into the start, drop it.

1. **The input.** `engine.difference_rows(start, end=None, cell=None, columns=(), limit=100)`: the two requests as
   `difference` takes them; `cell` a row of the difference's breakdown as `rows` takes it (the keys of `by`, a total flag; a
   row of the difference's answer will do: `step`, `part` and `value` are ignored), the whole when absent; `columns`
   dimensions shown on each row (one value per row, as `rows`); `limit` the most rows shown, 1 to 10 000.
2. **For sums.** Each request's measure in the cell is the sum of the values of its rows: a `sum` or a `count` (or a
   nested `sum` of them per a key, `order_revenue`), one base measure, the same fact on both sides. Refused, with the
   reason: a distinct count (a row on one side may change nothing), an average, a ratio or any formula over several
   base measures (the difference of a ratio is not a sum of rows: its numerator's and denominator's are, ask for each,
   or the split of part 2 below), two facts (every row would be on one side: ask `rows` of each), and whatever `rows`
   refuses (a window over dates, a state, a funnel's step).
3. **What a row is.** The rows of each request are its rows behind the cell (`rows`, SEMANTICS section 12): the entity,
   the row's own date, the `columns`, and the value the measure adds up. A fact has no key of its rows in the model, so
   these are compared as multisets: a row on one side only is one copy more of such a tuple on that side than on the
   other (two equal purchases of one user on one day are two rows, and one of them may be on one side). A value that
   changes (a cap scales it, the measure reads another expression) puts the row on both sides, with its old value on the
   start's and its new on the end's. So the values add up exactly: the end-only rows less the start-only rows are the
   cell's end less its start, the difference the parts of the difference split.
4. **The condition that left it out.** For a row of the start only, each difference that, taken alone from the end into
   the start, drops it (the step with that difference alone has fewer copies of it); for a row of the end only, each
   difference that, taken alone back from the start into the end, drops it. A row no single difference drops (two
   differences that only together leave it out) says so: `two or more differences together`. The differences are
   named as the difference's parts are (`filters: country in (DE) added`, `measure: revenue -> order_revenue (...)`).
5. **One statement.** The rows behind the cell of the start, of the end, and of the 2k steps that move one difference
   alone (at most 2 + 2k, the same statement once) are stacked with UNION ALL, counted per tuple and step by one GROUP
   BY; the tuples whose counts at the start and at the end differ are kept, with the totals of each side (rows, values)
   by a window over all of them, before the limit.
6. **The answer.** The columns `side` (`start` or `end`: the request that counts the row, the other does not), the
   entity, the date, the `columns` (the fact's own names, as `rows`), `value`, `left_out_by` (the differences, `; `
   between them); ordered by side (the start's first), date, entity, the columns, the value; one row per row of the
   fact (a tuple with two copies on one side is two rows). Notes: `DIFFERENCE_ROWS` (how many rows on each side, the sum
   of their values, and that the end's less the start's is the cell's difference), `ROWS_CUT` past `limit`,
   `DIFFERENCE_JOINED` as in the difference, and the steps' notes, each once.
7. **Where it lives**: `engine.difference_rows(...)`, `engine.compile_difference_rows(...)` (the statement only), the MCP tool
   `rows` with `end`, the command `difference-rows MODEL DB --request JSON [--to JSON] [--cell JSON] [--columns a,b] [--limit
   N]`.

**A row's identity.** Without a key of a fact's rows in the model, a row is its entity, date,
columns and value; a row whose value changes shows on both sides. So a key was added, below.

### A fact's key of its rows

| tool | the key of a table's rows | what it is used for |
|---|---|---|
| Looker | `primary_key: yes` on one dimension of a view | symmetric aggregates (sums not repeated by a join), the rows of a drill |
| Cube | `primary_key: true` on a dimension | counts without repeats, the rows of a drill, joins |
| MetricFlow | an entity of `type: primary` on a semantic model | one row per value: joins and the grain of the model |
| ours, before | `tables: {orders: {key: order_id}}`: the key a table is joined by, and on a fact's table the key of its rows, which `check` and the contracts hold unique | joins, the contracts |

One name for one thing: the key of a fact's rows is the `key` of its table that `tables:` already gives (the entity's
key on the entity's table), not a new key of the fact. It is a column of the table, a name the model's author writes:
it needs no load-time check beyond those of `tables` (the contracts check that it is unique in the data).

1. **With a key**, a row of `difference_rows` is its key: the rows behind the cell of each step are grouped by the key
   (with the entity, the date and the columns, which a row keeps on every step), each step's copies counted and values
   added. A key the start has and the end has not is `start`; the other way `end`; both with other values (a cap, an
   expression that changed) `changed`, one row with both values. The answer's columns: `side`, the key, the entity, the
   date, the columns, `value_start`, `value_end` (empty on the side that has not the row), `left_out_by`: for `changed`,
   the differences whose step alone changes the value (from the start's, or back from the end's). The end's values less
   the start's still add up to the cell's difference. Ordered by side (`start`, `end`, `changed`), date, entity, the
   columns, the key.
2. **Without a key** nothing changes (the multiset of values), and the note `DIFFERENCE_ROWS` says so, with how to give one.
3. **A key on several rows** of a side (the data breaks the contract): the copies are counted and the values added,
   and a note says the key is not unique.

## A difference inside a formula

`aov@D7 -> aov@D30` is one difference, and its part says how much the average order moved; it does not say whether
the revenue grew or the orders did. Stage 1 left the split to "Why a number changed" (change.md), whose mix and rate
are the same Shapley arithmetic over the factors of a product. Here the difference goes inside the formula.

| practice | what it splits a part of | how |
|---|---|---|
| finance price-volume variance of a margin | a change of margin into its revenue's and its cost's | in an agreed order, or with an interaction term |
| Kitagawa, Das Gupta (change.md) | a change of a rate into the factors of a product (share, rate) | each factor at the average of the other: their Shapley value |
| Owen value (Owen 1977, cooperative games with a priori unions) | a game whose players come in groups | the groups in every order (Shapley among the groups), and within each group's marginal contribution its players in every order |
| Power BI, Tableau, MetricFlow, Cube, Looker, Malloy | — | a measure is one number; nothing splits it by the terms of its formula |

What we take: the Owen value, with the difference's differences as the groups and the formula's terms as the players
within each group. Each part of a difference keeps its stage 1 value (the Shapley value among the differences), and
each change it averages, f(x') - f(x) between two steps, is split among the terms by their own Shapley value over the
formula (for a ratio a / b, Kitagawa's split of a × (1/b)). Nothing is left as an interaction: the terms' parts add up
to the difference's part, and those to end - start.

1. **The input.** `engine.difference(start, end=None, split=None)`: `split` is `"formula"` (each part by the terms of the
   measure's formula) or `"mix"` (the totals row's parts by the groups of the breakdown, into mix and rate). The MCP
   tool `difference` takes `split`; the command `difference --split formula|mix`.
2. **`formula`: the terms.** The measure is the same on both sides (its name is not a difference), a derived measure of
   the model or a formula of the request, without a share or a comparison at its end. Its terms are the measure
   references of its formula (`aov`: `revenue`, `orders`); a term that is itself a derived measure with a formula is
   split again by its own references, down to the base measures (`margin_rate`, `margin / revenue` with `margin` =
   `revenue - cost`: `margin > revenue`, `margin > cost`, `revenue`), decision 8. Each step computes the
   measure and each term with the step's modifiers, as the measure's modifiers go down to its base measures (`aov@paid`:
   `revenue@paid`, `orders@paid`), in the same statement. A term's value over no rows is 0 for a sum or a count, else
   empty, as a step's value (decision 7).
3. **The arithmetic.** The formula is evaluated in Python on the values read, in rationals: `+`, `-`, `*`, `/`, a minus
   sign, numbers, `nullif(x, 0)` and `coalesce(x, y)`; any other function (CASE, `greatest`, a window) is refused with
   its name: its value cannot be split by terms. Where the formula's value from the terms differs from the measure's
   own value in a step (a guard hides the measure, the formula reads something else) by more than a relative 1e-9,
   the row's split is empty, with the note `DIFFERENCE_SPLIT`: a split that does not add up to the number shown is not given.
4. **The parts.** For difference i and term j: p_ij = sum over the sets S of the other differences of the Shapley weight
   of S times phi_j(S, i), where phi_j is term j's Shapley value in the game "the terms in T take their values of step S +
   i, the others of step S" (2^n evaluations of the formula for n terms). So sum over j of p_ij = p_i, the part of stage
   1. For a ratio a / b the two terms' shares of a change are (a' - a) (1/b + 1/b') / 2 and (a + a') / 2 (1/b' - 1/b).
   Where a value the formula needs is empty, or it divides by 0 in some mixed game (b' = 0), the row's split is
   empty with `DIFFERENCE_EMPTY` naming the step.
5. **`mix`: the groups.** The request's `by` is one dimension (or a stage) and `totals` is true; the measure is a ratio
   of sums as `mix_rate` takes it (change.md, decision 2: `a / b`, each a sum or difference of sums, counts and
   distinct counts, untrimmed). Each step computes the measure, a and b by the dimension with the totals row. The
   groups' rows are their own differences, unsplit. In the totals row, each change a part averages, between steps S and S +
   i, is split as `mix_rate` splits two periods (Kitagawa, each group's mix counted against the whole's rate), and the
   parts are weighted as the stage 1 parts: each difference's part is its `mix` (the groups' shares of b moved) plus its
   `rate` (each group's own ratio moved). Where the groups do not add up to the whole in some step (a distinct count
   over a dimension of the rows, a dimension through a bridge), a group has a without b, or b is 0 over all the groups,
   the totals row's parts are not split, with the note `SPLIT_NOT_ADDITIVE`, `SPLIT_NO_BASE` or `SPLIT_EMPTY`
   (the codes of `mix_rate`).
6. **The answer.** A column `through` after `part`, a key: empty in the start's and the end's rows (and in the groups'
   rows of `mix`); a difference's part is one row per term (`revenue`, `orders`) or two (`mix`, `rate`) in the totals
   row. The values of a row still add up: the start, every part, the end. Notes: `DIFFERENCE_SPLIT` (what the split is, and
   the rows where it is not given and why).
7. **Refused**, with the reason: `formula` with two measures (their formulas share no terms: the measure's difference
   is one part, split nothing), a base measure, a nested measure or a funnel's step (nothing to split), a share or a
   comparison at the end, a function outside the arithmetic; `mix` without one dimension in `by` and `totals`, or with
   a measure that is not a ratio of sums (the refusals of `mix_rate`).

8. **Deeper (built 15 Dec 2026).** A term goes down while it is a derived measure whose formula is
   the arithmetic of decision 3, without a guard (a guard may leave it empty where its references are not), a share or
   a comparison: those stay one piece, and the note says which and why ("not split further: arppu (its guard buyers >=
   20 may leave it empty)"). The pieces are the leaves of the tree, labelled by their path from the measure (`aov >
   revenue`); a measure referenced twice in the tree is two pieces, one per place, as the formula keeps them apart
   (`revenue` alone and `revenue` inside `margin`). The parts are the nested Owen value (the Winter value of a game
   with a hierarchy of unions): the differences are the outer unions, the measure's terms the next level, each term's
   own terms the level below. Within a difference, piece p gets the average of its marginal value over the orders of
   the pieces that keep every term's pieces together at every level; so the pieces of a term add up to what the term
   would get one level up, and every difference's pieces add up to its part. For a formula of one level this is decision
   4. Bound: at most 3 levels below the measure and 8 pieces (2^8 = 256 evaluations of the formula per pair of steps);
   beyond either the request is refused, naming the path ("y > x > aov is a formula of measures 3 levels down") or the
   count, so that a difference of the term itself goes further. `mix` is unchanged at depth: it splits a ratio of sums
   into the groups' mix and rate, which has no tree of terms.

How deep, decided 15 Dec 2026: **down to the base measures**, bounded (decision 8). Before, a term that was
itself a formula stayed one term (a second difference of the term went further).

## Stage 2: a model before and after a change

A pull request changes the model: revenue now leaves out purchases without a session, a fact is dated by another
column. Which saved requests change, by how much, and why? `tests/sqldump.py` answers the first question for the
engine's own code (the SQL of every control before and after); here the same for a model, with the numbers and the
reasons. CI for metrics.

| tool | what it compares | what it says |
|---|---|---|
| dbt `state:modified` (slim CI), `dbt build --select state:modified+` | the manifest of two commits | which nodes changed and what depends on them; their tests run again |
| dbt `audit_helper`, Datafold data-diff in CI | a model's table before and after, row by row | rows added, removed, changed, by key; not why |
| MetricFlow (`mf validate-configs`), Cube, LookML (content validator) | the definitions | errors and broken references, not numbers |
| Looker, Power BI | — | a dashboard's numbers change silently on the next refresh |

What we take: dbt's slim CI (only what the change touches is run, here by comparing each request's SQL) and
audit_helper's comparison of the two answers row by row; what we add is the why: the model's own differences are
differences of a difference whose steps are models in between.

1. **The input.** `model_diff(before, after, con=None, requests=None, tables=None, dialect=None)` in
   `maratus`: two model files (or parsed YAML mappings; `extends` resolved), a connection to the data
   (none: SQL only), and requests by name besides the models' saved ones (a dashboard's: `{"q14": {...}}`). The
   command `model-diff BEFORE AFTER [--data DB] [--requests FILE] [--json]`, exit 1 when a number changed (with
   `--data`) or a statement did (without). No MCP tool: a model's expressions are trusted SQL, and a model sent by an
   MCP client is not (README, the rules of the design).
2. **The model's differences.** The two models as YAML mappings, `extends` merged in, compared key by key: an entry of
   `measures`, `dimensions`, `modifiers`, `facts`, `tables`, `funnels`, `parameters` by each of its keys
   (`measures.revenue.where`, `facts.purchases.date`), an entry added or removed as one; any other top key (`entity`,
   `calendar`) by its keys; anything else as a whole. `name`, `controls` and `saved` are not differences of a number
   (a saved request whose body changed is compared as two requests, below).
3. **A model in between** is the before mapping with some differences taken from the after one, built as a model
   file is. A mapping that does not load or cannot answer the request joins differences, with the note `DIFFERENCE_JOINED`:
   first each difference with the entry it reads that another adds (in its value after) or removes (in its value
   before), as `aov.expr` now reading the new `net_revenue`; then the differences of one entry; then all of them.
4. **Which requests change.** A request is compiled on both models: the same SQL, unchanged (not run). Else its
   differences are those whose step alone moves its SQL (from the before model, or back from the after one); with the
   data, both answers are run and compared row by row (by the keys of `by` and the total flags; a value within a
   relative 1e-9 is the same: sums of doubles in another order): `same numbers`, or `changed`, with the rows changed,
   the rows only in one answer, and the largest change. A request one model refuses is `refused` with the error; a
   saved request in one model only is `added` or `removed`.
5. **Why.** For each measure of a changed request whose values changed, the difference between the two models: its steps
   are the request on the models in between (2^k for its k differences, one statement), its parts the Shapley values
   of the model's differences, as in stage 1 (decision 6), per row of its breakdown. The difference is not given (with the
   reason) where stage 1 would refuse it: `sort`, `limit`, `having`, `sort_groups`, `intervals`, a model that merges
   small groups, more than 6 differences. A saved request whose body changed is compared only when its rows (`by`,
   `totals`, `subtotals`, `fill`, `min_group`) did not change, its body one more difference (`saved.NAME`), for the
   measures both bodies name.
6. **The answer** (`ModelDiff`): the model's differences in words (`measures.revenue.where added: user_session IS
   NOT NULL`), and per request its status, its differences, the cells changed and the largest change, and each difference
   (a `Result` as `engine.difference` gives). `text()` is the report a CI job prints (markdown, a difference of more than 40
   rows folded), `to_dict()` the same as JSON.

## Stage 3: a number from outside

Finance's query says 1.15 M, the dashboard built on the model 1.20 M. The query is SQL written by hand or by another
tool. Read it into a request of the model where it can be, then difference: the parts say how the query's number becomes
the model's, and what the reading could not take over is a part of its own, named, never a remainder.

| tool | reads SQL into its model | explains a difference |
|---|---|---|
| dbt / MetricFlow, Cube, LookML | no (SQL is written from the model, never read back) | no |
| Power BI, Tableau | no (a native query is a black box to the model) | no |
| Snowflake semantic views, Databricks metric views | no | no |
| sqlglot | parses and qualifies SQL of many dialects | no |
| our drafts (docs/design/drafts.md) | a log of queries into a draft model: the fact, joins, aggregates, conditions, keys | no |

Nothing to follow on the reading itself; we reuse our own drafts parser (sqlglot, the same allow-list of what a query
may hold as a model read untrusted), and the difference of stage 1.

1. **The input.** `engine.read_sql(sql, con=None, dialect="duckdb")`: the query (its text in the SQL of `dialect`, a
   sqlglot dialect) and a DuckDB connection to the tables it reads (the reader asks their columns and whether a join's
   column is unique, as the drafts do). `engine.difference_sql(sql, request=None, con=None, dialect="duckdb")`: the query
   against a request of the model (the model's number), or against its own reading when none is given. The command
   `difference-sql MODEL DB --sql FILE [--to JSON] [--read DIALECT]`. No MCP tool: the query is run (regenerated by
   sqlglot from its tree, never its text), and a request from a client never carries SQL (the rules of the design).
2. **What is read.** What drafts/parse.py reads: one SELECT over tables by name, inner and left joins on equal
   columns, WHERE split at its top AND, GROUP BY of columns and calendar grains, select items that are keys or
   arithmetic of aggregates, and with `extended` HAVING, a UNION ALL of selects over the same fact with disjoint
   conditions, a view that aggregates as a nested measure and a window for a running total or a share of a total (all
   since 22 Dec 2026). Anything else (a subquery, another window, LIMIT, another UNION, a function a model read
   untrusted may not call) refuses the query, the error naming it. Now the engine's reader is the drafts' extended one ("The wider reader" below); the MCP tool keeps this
   narrow one.
3. **The reading.** The fact: the model's facts on the query's table (the engine's `tables` mapping applied). Each
   aggregate: the base measure of that fact with the same aggregation and expression (compared as sqlglot writes
   them) and the same `where` (the query's `FILTER (WHERE ...)`), else the one with the same aggregation and
   expression and the fewest conditions, its difference a gap (`revenue counts only the rows where user_session IS
   NOT NULL; the query counts every row`). `count(column)` is read as the model's count of the rows, and `count(*)` as its
   count of a column, where it has only the other: a gap where the column has empty values. An aggregate no measure has (another expression, another aggregation)
   refuses the query. A select item of several aggregates becomes a formula of the request over those measures. A
   formula of a request takes only the operators and functions `with_formulas` takes; any other one (`//`, `||`,
   `CAST`, a string function, ...) refuses the query by name when it is read, never when it is later run (22 Dec
   2026). The reading has `"fill": false`: only the rows with data, as SQL groups keep them; a formula's definitions
   are checked when the query is read, as `with_defined` checks them. A condition of WHERE: whole days of the fact's
   date, `period`; a column that is a dimension (on its table, its expression the column), `filters` (`=`, `IN`, `<>`,
   `NOT IN`, `IS NULL`, `IS NOT NULL`, `BETWEEN`, `>`, `<`, `LIKE 'x%'`); else a gap (`the condition x > 3: no
   dimension of the model is that column`). A key of GROUP BY: a dimension, or a calendar grain of the fact's date
   (`date_trunc('month', event_time)` is `month`); else the query is refused (its rows cannot be matched). An inner
   join that leaves out rows of the fact (found in the data) when no condition reads the joined table: a gap (the
   model's dimensions keep a row without a match). `as_of` is the model request's (or the model's default); the rows
   dated after it that the query's own dates let through (found in the data) are a gap now, when `as_of`
   began to cut every dated row (`the query counts the rows of orders dated after as_of, 2026-04-01 (up to
   2026-05-09); the model reads none`).
4. **The difference.** The query regenerated by sqlglot from its tree (DuckDB), its keys as the reading's keys, is one
   more part of the difference's statement; the difference of stage 1 goes from the reading to the request. The rows: step 0
   the query's number (`start: the query`), step 1 the query to its reading (its parts: the gaps, in words; 0 when
   the reading is exact, and a note when it is not and no gap explains it), then the parts of stage 1, then the end.
   A row of the query that the reading does not have starts its parts from 0 (a sum) or empty. A row the query lacks
   that the request's `fill` keeps (the difference's start takes the end's `fill`) starts at 0 and step 1 is the gap `the
   model keeps a row for a period without rows`, counted in the data, so the difference is named by that gap and not
   by another difference. Refused: `totals`, `subtotals`, `split`, a reading whose `by` is not the
   request's, and what stage 1 refuses.
5. **The answer.** `Reading` (`request`, `gaps`, `sql`: the query regenerated); the difference as a `Result` as
   `engine.difference` gives it, with the note `DIFFERENCE_OUTSIDE` (the reading as a request, the gaps; and what the query does that is
   easily missed, `Reading.missed`, docs/design/drafts.md).

### SQL over MCP

The most common question of an analyst's assistant is "why does my query not give the dashboard's number?". An MCP tool answers it, behind a flag: `python -m maratus mcp MODEL DB --allow-sql` registers `difference_sql`
(`sql`, `request`, `dialect`); without the flag it is not listed and a call to it is an error. `model_diff` stays off
MCP: a model's expressions are trusted SQL, a model sent by a client is not.

1. **What reaches the database.** The query is read by drafts/parse.py's allow-list reader: one SELECT (a second
   statement, DDL, INSERT, UPDATE, COPY, ATTACH, PRAGMA are refused by name), over tables by name (a table function is
   refused), inner and left joins on equal columns, functions of the list a model read untrusted may hold (`getenv`,
   `read_csv` are refused). A table must be one of the connection's catalog (`duckdb_tables()`, `duckdb_views()`
   without DuckDB's own) or of the engine's `tables`: DuckDB reads a file for a name it does not know (`JOIN
   'C:/secret.csv'`, a replacement scan), and that is refused before anything runs. The query that runs is sqlglot's
   from the tree, never the text, stacked in the difference's one statement; besides it the reader asks the tables'
   columns (`DESCRIBE`) and counts (a key unique, the rows an inner join leaves out), statements it writes itself with
   quoted names. A query over 20,000 characters (`MAX_SQL`) or nested past the parser's stack is refused.
2. **Read-only.** A database file given by its path is opened read-only (as for every tool of the server); the tool's
   annotations say it only reads.
3. **The limits.** The request goes through every limit of a request (docs/reference.md, "limits"); the answer holds
   at most the server's `max_rows`, with `ROWS_CUT`. The engine sets no statement timeout (docs/design/security.md:
   the connection's own limits are the last wall; DuckDB has none).
4. **The risk** (also in docs/explain.md): with the flag, the assistant, or a text injected into what it reads
   (a document, a cell of the data), may make the server read any table the connection can read; the answer is
   aggregates, but a condition on a joined table changes the number it returns, so one value at a time can be learnt.
   Give the server a connection (a database file, a role) that can read only what its users may see.

### The wider reader

A dashboard's query is rarely one SELECT: a CTE that picks the paid orders, a subquery of `FROM`, `customer_id IN
(SELECT ...)`. The drafts read those since 15-16 Dec 2026 (docs/design/drafts.md: views, semi-joins, nested measures,
moving frames). The question was whether `difference_sql` takes that reader.

1. **The engine and the command: yes.** `engine.read_sql(..., extended=True)`, `engine.difference_sql(..., extended=True)`
   and the command `difference-sql` read a `WITH` or a subquery of `FROM` that picks rows and columns (written into the
   query, its `WHERE` the query's), and a semi-join (`IN (SELECT ...)`, `EXISTS`: a join and its conditions; `NOT IN`,
   `NOT EXISTS` none of the rows). The query's number is still the query regenerated by sqlglot from its tree. The
   person who runs them owns the connection and the query: nothing changes in what may reach the database.
2. **What the difference still refuses, named.** What the drafts read into something other than one aggregate per row: a
   window function other than a running total or a share of a total, `LIMIT` (it keeps some rows: a difference compares
   every row of both sides), a moving frame, a life window, and a `UNION` other than a UNION ALL of selects with
   disjoint conditions. "a difference compares one aggregate in every row of both sides" says why. `HAVING`, a UNION ALL
   of disjoint conditions, a view that aggregates (a nested measure) and a window for a running total or a share of a
   total are read since 22 Dec 2026 (below, "HAVING", "A UNION ALL of disjoint conditions", "A view that aggregates"
   and "A window"); a difference over another window or UNION stays refused.
3. **A table named anywhere must be in the catalog.** The drafts read a CTE only when the query uses it; an unused
   CTE is not read and would still run inside the regenerated statement. So every table the statement names
   (sqlglot's `exp.Table`, the CTEs' own names aside) is checked against the connection's catalog and the engine's
   `tables` before anything runs, as for the narrow reader (`WITH x AS (SELECT * FROM secret_table) ...`: refused;
   a file name, a table function: refused).
4. **MCP keeps the narrow reader.** The risk of "SQL over MCP" above is what a query can learn one number at a time;
   a subquery adds ways to do so (`EXISTS` against any table the connection reads, nested views) and a larger parser
   surface (the allow-list then covers more node types, each a new way past it). Nothing the wider reader adds is
   needed for the tool's question ("why does my query not give the dashboard's number"), which the narrow reader
   answers for one SELECT; a client who needs a CTE read runs the command. So `difference_sql` over MCP calls
   `extended=False` and says "a WITH (not read in this stage)" for the rest. Not widened.

## Golden numbers: a number from outside without SQL

A number someone outside the model gave (a Stripe payouts export, the revenue of an investor update, a figure finance
signed off) has no query to read: only the number, its period and how exact it is.

| tool | a number from outside | when it misses |
|---|---|---|
| dbt unit tests | `expect: rows` for given input rows (fixtures, not the data) | the diff of the rows |
| dbt data tests, Great Expectations | a condition over the data (`expression_is_true`, a range) | the failing rows |
| Snowflake verified queries, Looker golden queries | a question and its SQL, `verified_by`, `verified_at`; Cortex Analyst's evaluations compare results | accuracy, per question |
| Cube eval questions | the ground truth a certified query's result; compared to 4 significant figures, rows in any order | the reason (`Row count mismatch`) |
| ours before | a control's `expect`: rows known from elsewhere, compared as a query's | the rows that differ |

1. **The control.** `expect` as before, or one number when the request answers one (one measure, no `by`, no totals):
   `expect: 1234567.89` is `[[1234567.89]]`. `source` says where the number comes from (`Stripe payouts export, March
   2026`), as Snowflake's `verified_by` says who: it is shown with the outcome. `description` is the question it answers
   (Snowflake's `question`, Cube's `user_request`), for the worked examples below. The period is the request's
   (`period`, `as_of`); the tolerance the control's, relative: a number from outside is rounded (to cents, to 0.1 M),
   so it is given, not guessed (Cube's 4 significant figures would pass a revenue 0.005 % off).
2. **A miss explained where it can be.** When the engine's rows miss the expected ones (not when a query fails),
   `reconcile` asks the variants of the request's one measure, each differing in one definition, as one step of a
   difference does (`golden.py`): each of its modifiers left out (`revenue` for `revenue@paid`), each filter modifier of
   the model added (`revenue@paid`), each other base measure of the same fact and aggregation in its place (another
   expression, condition or date: `refunds` against `revenue`, a measure dated by `paid_at` against one by
   `created_at`), at most 24. The variants whose rows meet the expected ones are named under the outcome (`met by
   revenue@paid: with @paid`): the difference from the request to such a variant has one part, that difference, so its
   words are the explanation. When none meets, the nearest for one number (`nearest: revenue@paid, 2.1 % off`), or
   that none of the n tried meets. Nothing is chosen for the reader: the control still differs.
3. **Not built.** A variant of two differences at once (24 single ones already), a variant of a derived measure's
   parts (its formula is the difference's `split: formula`), a tolerance in absolute units.

Choices: the variants of one difference only (recommended, built: a two-step variant that meets a
number by chance explains nothing), and a miss explained on every database the controls run on (built: each
database's variants run there).

## Intervals

`intervals` in a request of the difference (either, or the same level in both) gives every number of the difference its
interval: the start's and the end's values, each part, and the whole difference, end - start, in a row of its own
(step k + 2, `difference: end - start`). Each number is a linear combination of the steps' values, so its variance
comes from every step's entities' own totals side by side, unit by unit: docs/design/noise.md, step 5, has the
arithmetic, the choices (the parts get intervals; the row of the whole difference rather than columns on every row) and
what has none (a step without an interval); step 11 there gives the rows of a split theirs (the delta method over each
step's terms, the gradient through the split's own arithmetic), step 12 every number by the Poisson bootstrap
(`intervals: {bootstrap: R}`: each number computed again per replicate, the same units' weights in every step). Before, a difference
refused `intervals`; it is the difference's own key now, never a difference of the two requests, taken apart from the
steps, whose values are computed as without it. `difference_rows`, `difference_sql` and `model_diff` refuse it.

## HAVING

`read_sql` reads `HAVING` (the drafts' reader: each condition one measure against numbers, also a measure the query
does not select) as the request's `having`. A hidden aggregate is the model's base measure of that fact, aggregation
and expression; it is not added to the request's `measures`, as a request's `having` may name a measure it does not
show. Two conditions on one measure that bound it from both sides are one `between`; `OR`, a second condition on one
measure, a condition on a grouping column and `HAVING` next to a window function stay refused by the reader, named.

`having` is one of the keys in which two requests differ (not a refused key any more): a step without the condition has rows the step
with it lacks, and a row a step has none of is that step's measure over no rows there (0 for a sum or a count, else
empty, decision 7). So the parts still add up to the end less the start: a month the query's `HAVING` dropped starts
at 0 (its query's value in the difference) and the part `having: revenue > 100000 removed` is that month's revenue. In
`difference_sql`, the query's own rows keep the condition, so the same request with the same `having` has no part for it.

## A UNION ALL of disjoint conditions

A `UNION ALL` of SELECTs over the same fact whose rows and measures are the same and whose conditions differ by one
condition on one dimension (a list of values each, pairwise disjoint: `status = 'completed'` and `status = 'refunded'`)
is one request: their unioned condition is one `filters` entry of the request (`status: [completed, refunded]`). The
common conditions (the period, the filters every branch has) are kept once. The reader refuses, named: `UNION` (which
removes duplicate rows), `INTERSECT`, `EXCEPT`, `UNION ALL BY NAME`, `LIMIT` on the union or a branch, branches with
different tables, keys or measures, different `HAVING`s, a condition that is not a list of values on one column, lists
that share a value, conditions on different columns, a branch with a window function or a `WITH` of its own, a union
without a grouping key, and branches whose disjoint conditions still give the same key more than once (checked in the
data: two rows for one key are not one request's row). A `WITH` of the union itself is written into each branch for
the reader and kept once in the regenerated query and the check.

## A view that aggregates: a nested measure (built 22 Dec 2026)

An aggregate over a view's measure per its keys (`SELECT avg(s) FROM (SELECT customer_id, sum(amount) AS s FROM orders
GROUP BY customer_id) t`) is the model's nested measure (`{agg: avg, of: revenue, per: entity}`): the reader finds the
model's measure with that inner measure and `per` (`entity`, a calendar grain of the fact's date or a dimension; the
keys the query keeps are its `by`, the view's own conditions the request's). When the model has no such measure, the
reading defines it in the request's `define` (named after the query's alias, else `avg_<view column>`), so the reading
is still one request and asks what the SQL asks. The inner view's measure must be one aggregate of the fact (an average
of sums per a key); an average of an expression (`avg(s * 2)`), of another nested measure, a key that is not the
entity, a calendar grain or a dimension, a key with empty values, `HAVING` or a window over the view, a condition on
the view's measure and `count(DISTINCT s)` stay refused by the drafts' reader, named. A defined nested measure is a
measure of the request only: the difference names it as defined (`DEFINED`) and compares it with a model measure as one
measure difference (`avg per entity of revenue -> median per entity of revenue`).

## A window: a running total or a share of a total

A window function over the groups of a query is read as a formula of the request where one of the request's
calculations computes the same rows:

- `sum(x) OVER (ORDER BY d)` (frame to the current row, or none) where `d` is the query's date key (the first
  calendar grain of `by`) and `PARTITION BY` every other grouping column, is `running(<x>)`. A running total with no
  date key, ordered by another key or not restarting on every other grouping column is refused, named: the request's
  `running` goes along the date key and restarts on every other key.
- `sum(x) OVER ()`, `min(min(x)) OVER ()`, `max(max(x)) OVER ()` (and `sum(count(*))`) is `<x>@total`;
  `PARTITION BY k, ...` is `<x>@by(k, ...)`: the measure over every row or over the partition, as a share of a total
  (`sum(amount) / sum(sum(amount)) OVER ()` is `revenue / revenue@total`). Arithmetic around the windows is the formula's
  own, a cast to a floating type dropped (the request computes in floating point), and a share within a month
  (`PARTITION BY date_trunc('month', d)`) is `revenue / revenue@by(month)`.
- `x` is any aggregate expression of the query: a selected measure item, or one the query does not show, named as
  `HAVING`'s is (a model measure, or a formula of the request when the item is arithmetic over aggregates). The
  measure list and the difference's value column are the selected items in select order; a hidden item is no column.
- Other windows the drafts' reader reads (`rank`, `lag`, `lead`, `first_value`, a moving frame) and the ones it
  refuses (`row_number`, `dense_rank`, `ntile`, `percent_rank`, `last_value`, `nth_value`, a rank of the smallest
  first, `lag` with a default, a window next to `HAVING`, `count(DISTINCT ...)` over groups) stay refused, named.
  A window in a branch of a `UNION ALL` is refused too: SQL computes it within each branch, a request's calculation
  over all the rows of the answer. The formula around the windows is checked against `with_formulas` when the query
  is read: an operator or function a request's formula does not take (`//`, `||`, `CAST`, ...) refuses the query by
  name, never leaves a formula the engine refuses when run.
- A number in a window's `ORDER BY` or `PARTITION BY` (`OVER (ORDER BY 1)`) is a constant in SQL (DuckDB and
  PostgreSQL read it so), not a select position; the drafts' reader refuses it (`ORDER BY 1, which is not a grouping
  column of the query`) rather than taking the first key.
- The reading has `"fill": false`, so a day or a month without rows is absent from its rows too. Compared with a request
  whose `fill` is true (the default), a row the query lacks starts at 0 and the part `the query -> its reading` is
  the gap `the model keeps a row for a period without rows` (counted in the data), not another difference.

## Not built

- `LIMIT`, a window other than a running total or a share of a total, a nested view of another shape and a UNION other
  than the UNION ALL above stay refused, named; a CTE or a subquery is read since 16 Dec 2026 ("The wider reader"),
  `HAVING`, a UNION ALL of disjoint conditions, a nested measure and a running total or a share of a total since
  22 Dec 2026 (above).

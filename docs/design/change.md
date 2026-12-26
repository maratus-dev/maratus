# Design: why a number changed (mix and rate, and the dimensions that explain a change)

"Why a number changed", built on the difference of "Why two numbers differ"
(docs/design/difference.md). The calls are in docs/reference.md (`mix_rate`, `drivers`), the rule in SEMANTICS.md (section
12), the use in docs/explain.md ("Why a number changed").

ARPU fell from 12.4 to 11.9 this month. Every channel's ARPU rose, yet the whole fell: more of the new customers came
from the channel that always pays less. A breakdown of the change by channel (`change_by`) shows each channel's own
change, all positive, and leaves the reader with a paradox. The measure is a ratio of two sums, so its change splits
exactly into the part that comes from the groups' shares moving (the **mix**) and the part that comes from each group's
own value moving (the **rate**): the paradox is shown, not fallen into.

## How others do it

| practice | what it splits | parts | order or interaction |
|---|---|---|---|
| finance price-volume-mix variance (plan against actual, a year against the one before) | revenue or margin by product | volume (all units), mix (the products' shares of the units), price (each product's own price) | an agreed order (volume, then mix, then price at the new mix) or an interaction term; per product, the mix is counted against the average price (a product gaining share raises the average only if its price is above it) |
| Kitagawa (1955), demography | a difference of two crude rates (deaths per person) by age group | composition (the groups' shares), rate (each group's own rate) | none: each part at the average of the other factor in both populations; the two add up exactly |
| Das Gupta (1993), demography | a product of k factors | one part per factor | symmetric; for products the same as the Shapley value of the factors (Shorrocks, 2013) |
| Oaxaca-Blinder (1973), economics | a gap between two groups | explained (characteristics), unexplained (coefficients) | depends on which group is the reference; the "pooled" variants average them |
| index numbers (Laspeyres, Paasche, Fisher) | a change of a value into price and quantity | two | Laspeyres and Paasche by order; Fisher's ideal index their geometric mean |
| Power BI waterfall, Tableau Pulse top contributors, `change_by` here | a change by members of a dimension | each member's change | not a split of a ratio: a member's ratio and its weight are not separated |
| Power BI decomposition tree ("AI split") | a measure by dimensions, level by level | none: it picks the dimension whose member has the highest or lowest value | no change between periods |
| Power BI key influencers | a measure against the other fields | none: a regression of the measure on each field | no change between periods |
| Mixpanel and Amplitude root cause analysis | a change of a metric against a baseline | each segment's share of the change (Mixpanel: "contribution") | dimensions ranked; high-cardinality identifiers left out; properties scanned 30 at a time (Amplitude) |
| Adtributor (Bhagwan et al., NSDI 2014) | a change of a metric, possibly a ratio, against its forecast | each element's explanatory power (its share of the change) and surprise (how far its share of the metric moved) | the dimensions ranked by surprise; the fewest elements that explain most |
| Sisu (bought by Snowflake in 2023) | a change of a metric | segments against the rest of the population | its product is closed |

What we take: the split of demography (Kitagawa for a ratio, Das Gupta for three factors), which is the Shapley value
of the factors, so the same rule as the difference: no order nobody chose, no interaction term left over, the parts add up
to the change exactly. Per group, the mix is counted against the whole's average, as the finance mix per product is.
The search takes the shape of root cause analysis (rank the dimensions, bound them, leave out the ones with too many
groups, name what explains nothing) with the score made of our own parts.

## Decisions: mix and rate

1. **The input.** `engine.mix_rate(request, dimension, shift=None, volume=None)`, as `change_by` takes it: a request with
   one measure and `period`, a dimension whose groups split it, and the period compared with: `period` moved by `shift`
   (`[n, unit]`), by default the span just before (as many whole months when `period` is whole months, else days). When
   as_of cuts `period`, both periods are cut to the same days (the first 18 days of March against the first 18 of
   February). The two numbers are the request over each period: two ordinary requests, the start (the period compared
   with) and the end (`period`), so every rule of a request holds in each and the reference evaluator checks each.
2. **Which measures split.**
   - A ratio: a derived measure (of the model or of the request) whose formula is `a / b` (`b` may be wrapped in
     `nullif(b, 0)`), `a` and `b` each a sum or a difference of `sum`, `count` and `count_distinct` measures (a number
     may multiply them: `100.0 * buyers`), and nested `sum` or `count` measures. The request's modifiers go down to `a`
     and `b` as they go down to the ratio's base measures (`arpu@D7@paid` splits as `revenue@D7@paid` over
     `new_customers@D7@paid`). Within a group, the **rate** is the ratio of the group's `a` and `b`; its **share** is its
     `b` over the whole's `b`; the whole's ratio is the sum over the groups of share times rate.
   - A sum or a count with `volume`: a measure that is a sum (a `sum`, `count` or `count_distinct`, or a sum or a
     difference of them) and `volume`, a measure reference of the same kind, the volume it is a rate of (`revenue` per
     `visitors`). The sum is the volume times the sum over the groups of share times rate, three factors: **volume**
     (the whole's), mix and rate. `volume` is taken as written: the request's modifiers are not added to it.
   - Refused, with the reason: a sum or a count without a `volume` in the call or the model (below; its change
     by group is `change_by`; there is no rate without a volume); `volume` with a ratio (its denominator is its volume); an average (`avg`: write it as a ratio of a
     sum and a count), a median, a quantile, a minimum, a maximum, a standard deviation; a formula that is not a ratio of
     sums; a trim or a cap (outliers are ranked within each group, so the groups do not add up to the whole); a share or
     a comparison at the end of the reference (`@share`, `@delta`).
3. **The groups add up, or there is no split.** The split is exact only when the groups' `a` add up to the whole's
   and the groups' `b` too. A distinct count over a dimension of the events (buyers by product category: a buyer of two
   categories is in both), a dimension through a bridge (a row in several groups), a guard on `a` or `b`: the groups
   overlap. This is checked on the numbers of each answer (the groups' sum against the totals row, within a relative
   1e-9), not guessed from the model: where it fails the groups and their values are shown and every part is empty,
   with a note `SPLIT_NOT_ADDITIVE` naming the quantity and both numbers. The same check holds the totals row's measure
   to `a / b`.
4. **The parts (Shapley over the factors).** In group g, the contribution to the whole is the product of its factors,
   share times rate (times volume for a sum). Each factor's part is its change averaged over every order of
   the factors (Kitagawa's split for two, Das Gupta's for three), computed in rationals from the values read and rounded
   once: for a ratio, mix = (share_end - share_start) * (rate_start + rate_end) / 2 and rate = (rate_end - rate_start) *
   (share_start + share_end) / 2. The parts of the groups add up to the whole's parts, and those to the whole's change.
   No interaction term: the finance difference's interaction is the remainder of an order, which Shapley splits evenly.
5. **The mix per group against the average.** The sum of the groups' mix does not depend on what each group's rate is
   counted against (the shares add up to 1 in both periods), so per group the rate in the mix is counted against the
   whole's: a group gaining share pulls the whole up only when its rate is above the whole's. Mix_g = (share_end -
   share_start) * ((rate_start + rate_end) / 2 - (whole_start + whole_end) / 2) for a ratio (the same with the volume's
   weights for three factors). Without it, a group gaining share always shows a positive mix, however low its rate.
6. **A group in one period only.** A group with no `b` in one period (a new channel, one that vanished) has no rate
   there; its rate is taken as the one it has, so its rate part is 0 and its whole contribution is mix (finance does the
   same with a new product: no price variance, all volume and mix), with a note `SPLIT_ONE_PERIOD` naming such groups.
   A group with `a` but no `b` in a period (revenue with no visitors) has no share times rate: its contribution's change
   is shown, its parts are empty, and a note `SPLIT_NO_BASE` names it and how much of the whole's change it holds.
   A group with neither `a` nor `b` in either period is not a group of the split: the statement asks for the measure
   too (its guard decides where its value is shown), and a guard reading another fact (`buyers@acq_paid`) brings rows
   of its own, with nothing to split; every part of such a group would be 0 (found by the differential test).
7. **Simpson's paradox.** When every group in both periods moved its rate one way (two groups or more) and the whole
   moved the other way, a note `SPLIT_SIMPSON` says so, with the mix and the rate: the answer explains the paradox in
   its own words.
8. **The answer.** One row per group, in the order of the keys, then the totals row: the dimension, `start` and `end`
   (the measure in the group, as an answer shows it, its guard included), `share_start` and `share_end`, `volume` (a sum
   of a sum only), `mix`, `rate`, `part` (the group's parts added: its part of the whole's change; in the totals row
   the whole's change), `is_total`. The notes of both requests, each once, and `SPLIT_COMPARED` (the two periods, what
   the parts are).
9. **One statement.** The two requests (the measure, `a`, `b`, by the dimension, with the totals row) are stacked with
   UNION ALL in one statement, as the difference stacks its steps (each value cast to a double; on SQL Server and Oracle
   stacked in DuckDB's SQL and translated once); the split is computed in Python over its rows, as the difference's parts.
10. **Where it lives**: `engine.mix_rate(...)` and `engine.compile_mix_rate(...)`, the MCP tool `why` (`ask: mix`), the
    command `mix-rate`.

## Decisions: the dimensions that explain a change

1. **The input.** `engine.drivers(request, shift=None, volume=None, dimensions=None, max_dimensions=20, max_groups=50,
   min_share=0.1)`: the request, the periods and the measure as in `mix_rate`; the candidates are `dimensions`, or
   every dimension of the model in its order. Each candidate is one statement (its mix and rate split; two with the noise
   checked: point 8 of the noise's decisions); a search is
   at most `max_dimensions` statements.
2. **The score.** For a dimension X: its mix (the sum of its groups' mix), and for each group in both periods its
   **lift**: how much smaller the change would be had the group's own value moved as the rest of the groups' did on
   average, `(rate_g - u_g * rate) / (1 - u_g)`, with `u_g` the group's weight in the rate part (its average share for a
   ratio) and `rate` the sum of the groups' rate parts; it is `u_g` times the group's rate change less the rest's (Sisu
   compared a segment with the rest of the population the same way). A uniform change of every group's rate gives every
   lift 0; a change in one group alone gives that group the whole rate part. The **top** group is the one whose lift
   goes furthest the way the change went. **explained** = (the mix and the top lift, each taken the way the change went,
   0 when against it) / |change|, at most 1: Simpson's case (a mix of -2 against a rate part of +1 for a change of -1)
   is 1, explained by the mix. The rows are ranked by explained, then by the same sum before the cap (several
   dimensions may each explain all of a change, by different routes).
3. **The bounds, each with a note when it cuts.** At most `max_dimensions` candidates (`DRIVERS_CUT` names the ones
   left out; Amplitude scans properties 30 at a time); a dimension with more than `max_groups` groups in a period is
   left out (`DRIVERS_SKIPPED`: high-cardinality identifiers, as Mixpanel leaves them out; ask `mix_rate` for it
   alone), and so is one whose groups do not add up (`SPLIT_NOT_ADDITIVE` above), one with no link to the measure's
   facts, and one the engine refuses, each with its reason. A dimension below `min_share` (0.1 by default) explains
   nothing: not a row, named in `DRIVERS_NOTHING` with its score; a dimension with one group explains nothing too.
   A dimension whose value is a measure made of the same base measures as the measure searched (purchases per visit
   against purchases over views) splits the measure by its own value and explains the change by construction: it
   stays ranked, and `DRIVERS_OWN` names it with the base measures they share (found on the REES46 store, where it
   came first). Leaving it out would hide a row; an agent reading the note knows not to report it as a cause.
4. **The answer.** One row per dimension that explains something, the largest `explained` first: `dimension`,
   `groups`, `volume` (of a sum), `mix`, `rate`, `top` (as text), `top_lift`, `explained`; a note `DRIVERS_CHANGE` with
   the whole's start, end and change, and each dimension's `SPLIT_SIMPSON`. The MCP tool `why` (`ask: dimensions`), the command `drivers`.

## Decisions: a sum's volume named in the model

Revenue is items times revenue per item, and the analyst who keeps the model knows it; the agent asking "why did
revenue fall" should not have to. The model says it once: `revenue: {fact: purchases, agg: sum, expr: price, volume:
items}`, and `mix_rate({"measures": ["revenue"], ...}, "category")` splits into volume, mix and rate, the call naming none.

1. **The key's name: `volume`, not `per`.** `per` already has a meaning in a measure's entry: the groups a nested
   measure aggregates over (`order_revenue: {agg: sum, of: revenue, per: order}`), and a nested sum is one of the
   measures that may carry a volume. One key cannot mean both in one entry, so the model names it after what it is,
   the finance word (price-volume-mix): the quantity the sum is a rate of. The call's argument was `per` before (revenue per
   item); it is `volume` too: one thing has one name, and `per` is "for each" everywhere.
2. **What carries it.** A measure that is a sum: a base `sum`, `count` or `count_distinct`, a nested `sum` or
   `count`, or a derived measure that is a sum or a difference of such measures, a number multiplying or dividing them
   (`revenue - refunded_amount`). Refused at load time, with the fix: a volume on a ratio (its denominator is its
   volume), on an average, a median, a quantile, a minimum, a maximum or a standard deviation (no volume makes it a
   product of the groups' shares and rates).
3. **What it names.** A reference to a measure of the model, with modifiers if any (`orders@paid`), that is a sum by
   the same rule, untrimmed (a trim ranks within each group: its groups do not add up), with no share or comparison at
   its end, not the measure itself (every rate would be 1) and not a reference that leads back to it. The modifiers are
   checked as any reference's are. Refused at load time: a `ModelError` naming the measure and saying what to write.
4. **The request's modifiers go down to it.** A ratio's modifiers go down to its numerator and its denominator,
   because the model defines the two as one measure; a sum and its volume are defined together the same way, so
   `revenue@electronics` splits against `items@electronics` (and `revenue@D7` against `items@D7`). Without that, the
   electronics revenue of every other category would be 0 over a volume that is not: its mix and rate would read as a
   collapse of those categories. Where a modifier cannot apply to the volume, the request is refused with the reason
   and the hint to give `volume`.
5. **A call's `volume` beside the model's.** The call's replaces the model's volume and is taken as written, as
   before (the request names exactly what it wants: revenue per visitor rather than per item). The note
   `SPLIT_COMPARED` says which volume the split used and where it came from (the model's, with the request's
   modifiers; the call's). A sum without either is refused as before, its message now saying that the model may name
   one (`volume:`).
6. **Where else it shows.** `drivers` takes the measure as `mix_rate` does, so the volume too. The catalog and
   `describe` show the volume next to the measure (an assistant reads it there), the JSON Schema of a model has the key.
   Nothing else reads it: a request's answer is the same with and without it.

Prior art: none of the semantic layers names a measure's volume (MetricFlow's ratio metric names a numerator and a
denominator, the same pair seen as a ratio; Cube, LookML, Malloy, DAX and Snowflake's semantic views have plain
measures). Finance planning tools drive a revenue line by a volume times a price, the pair the key states.

## Decisions: two dimensions at once

"Conversion fell in construction" is half an answer; "in construction, among visitors who came on Mondays" is the
other half. Two ways answer it, and both are built: a group made of two dimensions, and a tree that splits a group
again by the dimension that explains most of its own change.

### A group of two dimensions

1. **The input.** `mix_rate(request, ["channel", "country"])`: the groups are the pairs of values with rows in either
   period (a pair is a group: paid and DE); the split is the one above, the answer two key columns, then the same
   columns. `drivers(..., dimensions=[..., ["channel", "country"]])` takes a pair as one candidate, its row named
   `channel, country` and its top group `paid, DE`. Pairs are searched only when named: every pair of a model's
   dimensions is D (D - 1) / 2 statements (105 for the store's 15), and their groups the product of the two.
2. **The bounds.** At most two dimensions in a group (three multiply the groups again; the tree goes a level deeper
   instead), not the same one twice, each a dimension or a stage (a calendar key or a step of life is refused, as for
   one). A pair with more than `max_groups` groups in a period is left out of a search as a dimension is.
3. **What adds up.** The pairs must add up to the whole as groups must (the check on the numbers of section 3 above):
   a dimension of a row and an attribute of the entity (the category of an event and the user's first category) give
   pairs that add up whenever each does.

### The tree

4. **The input.** `engine.drivers_tree(request, shift=None, volume=None, dimensions=None, depth=2, branches=2,
   max_dimensions=20, max_groups=50, min_share=0.1, max_statements=60)`. The root is the whole: searched as `drivers`
   searches it, and split by the dimension that explains most of its change (the first ranked, past the ones
   `DRIVERS_OWN` names: a dimension made of the measure's own parts would explain its own split by construction and
   end the tree there; when every ranked dimension is one, the first). Its groups that carry the change are each a
   node one level down: the request with the filter `dimension = group` (`{empty: true}` for the empty group), its
   measure the group's own rate (the ratio itself; for a sum with a volume, the sum over the volume as a formula of the
   request), searched over the candidates not yet on its path, and split by its best dimension in turn, to `depth`.
5. **Which groups go down.** Those with a rate in both periods whose rate part goes the way of the root's change and
   holds at least `min_share` of it, the largest first, at most `branches` per node. A group whose part is mostly mix
   has nothing to split below: its own rate did not move. Power BI's decomposition tree expands the bar a user clicks,
   or with an "AI split" the value furthest from the level's (highest or lowest); here the group is the one that holds
   most of the change through its own rate, because that is what the level below can explain.
6. **What the parts of a level below mean, and why they add up.** In a split, a group g's rate part is w_g (r_gE -
   r_gS): its rate's change times its weight (its average share for a ratio, Das Gupta's weight (V_S s_S + V_E
   s_E) / 3 + (V_S s_E + V_E s_S) / 6 for a sum against its volume). A node is the request filtered to g, whose
   measure is r_g, so its own split adds up to r_gE - r_gS exactly; scaled by w_g, its mix and rate add up to g's rate
   part in the level above. So every node's parts are shown in the root's units: `weight` the product of the w on its
   path, `mix` and `rate` its own split's parts times that weight, `part` their sum (= its group's rate part above).
   So the root's change is its volume, its mix and its rate, and a node's rate is the parts of its children plus the
   rate parts of its groups not shown: Kitagawa's split nested level by level (the decomposition of
   a rate into the rates of subgroups, demography's standardisation within strata). The arithmetic holds on the
   numbers only when the node's whole is its group's numbers: a filter that cuts otherwise than the group (a guard, a
   dimension through a bridge) shows in that the node's a and b differ from the group's, and then the node is not split
   (a note says by how much).
7. **The pair against the tree.** The pair split of channel and country and the tree channel, then country, answer
   two questions: the pair's mix moves share between the pairs (paid DE gained on organic FR), the tree's second mix
   moves share within a channel (within paid, DE gained on FR). Both add up to the change; their parts differ, as a
   pair's share is the product of two shares and the products' average is not the average's product (the difference
   Shapley splits between levels when they are counted together). The tree is the one to read top-down; the pair the
   one to compare cells.
8. **The bounds.** `depth` 1 to 3 (1: the root's search alone, as `drivers`), `branches` 1 to 5, `max_statements` 1 to
   500: each node's search is one statement per candidate, as `drivers`, and the tree stops searching when the next
   node would pass `max_statements` (`DRIVERS_CUT` names the nodes not searched). The default (depth 2, 2 branches) is
   at most 20 + 2 * 19 = 58 statements with every candidate. A candidate the root left out for no link or a refusal is
   not tried again below (the filter does not give it a link); one left out for too many groups is (within a group it
   may have fewer).
9. **The answer.** One row per node, depth first (a node, then its children): `level` (0 the root), `node` (the path:
   `category = construction`, two joined by ` & `; `(all)` for the root), `dimension` (the one it splits by; empty
   where nothing explains its change), `groups`, `start` and `end` (the node's measure: the root's, then the group's
   rate), `weight`, `volume` (the root's, with a volume), `mix`, `rate`, `part`, `top`, `top_lift` (the node's own split's
   top group and lift, scaled by its weight), `explained` (of the node's own change). Notes: the root's search's notes
   (`DRIVERS_CHANGE`, `DRIVERS_OWN`, `DRIVERS_NOTHING`, `DRIVERS_SKIPPED`), `DRIVERS_TREE` (what the columns are and
   that the parts add up), and `DRIVERS_CUT` when a bound stopped it.

Prior art: Power BI's decomposition tree (the user picks the next dimension per node, or the "AI split" picks the one
with the highest or lowest value; it shows a measure, not a change, and its levels are not parts of anything);
Amplitude's root cause analysis (one level: the properties ranked); Adtributor (one dimension) and its successors in
operations research (iDice, Squeeze, HotSpot: combinations of values of several dimensions found by a bounded search).
The arithmetic of the levels is demography's: a crude rate standardised by age within each region is Kitagawa's split
applied within strata.

## Decisions: the noise of a group's lift

A split always finds a top group and a lift: with a few hundred customers per group, some group's conversion moves
more than the rest's by chance alone. The search ranked it as an explanation all the same. The "Honest noise" item
(docs/design/noise.md) gives every number an interval from the entities' own totals; here the numbers are the parts of
a split and the lift of a group, functions of every group's numerator and denominator in both periods.

1. **The input.** `intervals` in the request, as for any request: `true` (95 %) or the level (0.5 to 0.999); the
   bootstrap's `{bootstrap: R}` is refused (the parts are smooth functions of totals: the delta method takes them).
   `mix_rate` gives intervals only when asked, as a request does. `drivers` and `drivers_tree` check the noise by
   default (95 %), because they judge which dimension explains a change, and a judgement made on noise is what the
   item is against; `"intervals": false` turns it off, and a note says the ranking then ignores the noise.
2. **The unit and the components.** Each entity is one draw (noise.md): its totals in a group, the numerator a and the
   denominator b in each period, are its components there, four per group (a sum against its volume: the sum and the
   volume). The whole's are the groups' sums. M, the cross moments, holds for every two groups g and h and two
   components the sum over the entities of x_eg * x_eh: an entity with rows in two groups (a customer who bought in two
   countries' shops, a user who saw two categories) ties their noise, and the rest's noise is part of a group's lift.
3. **The statement.** The split's statement gets two more requests, one per period: the measure's a and b by the
   dimension (or the pair) and the entity's key, each entity's totals per group. Summed per (group, entity) across the
   periods, the rows are joined to themselves on the entity, null-safe, and summed per pair of groups: the moments, one
   row per pair of groups that share an entity. Beside them, each group's sums of its entities' totals, compared with
   the split's own numbers: a measure whose groups' totals are not the sums of its entities' (a distinct count of
   other values counted once in a group and again per entity, a filter that reads otherwise per entity) gets no
   interval, and a note says by how much they differ. `mix_rate` writes one statement, its rows the split's and the
   moments'; a search reads the two parts one after the other (point 8). Rows without an entity (a guest's order) are one unit together: wider, never narrower, than one unit each
   (noise.md takes each such row as its own unit; a request by the entity's key has no row to tell them apart).
4. **The delta method.** Every number of the split is a function of the 4G components (G groups): a group's volume,
   mix, rate and part through its own four and the whole's sums; a lift also through the sums of the rate parts and
   weights of every group (the lift compares the group with the rest's weighted rate change). The gradient is taken
   by differentiating the split's own arithmetic (decompose()'s step per group, run on numbers that carry their
   derivatives: forward-mode automatic differentiation), not a second formula that could drift from it; V = g' M g,
   the half-width z sqrt(V). A group's gradient is its own four components plus a few directions shared by every group
   (the whole's sums, the weights' and rate parts' sums), so the quadratic forms cost the moments' size once, not once
   per group.
5. **What gets an interval.** `mix_rate`: each group's volume, mix, rate and part, and the totals row's (the change's
   among them), as `mix__low`, `mix__high` and so on after the parts. `drivers`: each dimension's volume, mix and rate
   (its totals row's), and its top group's lift. `drivers_tree`: each node's mix, rate, part and top lift, in the
   root's units as the parts are (the weight on the path taken as known: the node's own noise, not the path's).
6. **Beyond the noise.** A number is beyond the noise when its interval does not hold 0 (noise.md). In `drivers` the
   top group is the one whose lift goes furthest the way of the change among the lifts beyond the noise (the top by
   value when none is), and `explained` counts the mix and the top lift only where they are beyond the noise: what
   explains the change is what would not have happened by chance. A dimension that explained at least `min_share` by
   its values but not beyond the noise is not ranked: `WITHIN_NOISE` names it (with its values). The change itself
   within the noise is said in `WITHIN_NOISE` too: then no dimension is likely to explain it. `drivers_tree` goes down
   only into groups whose rate part is beyond the noise; a group within it is named in `WITHIN_NOISE`. `mix_rate`
   says in `WITHIN_NOISE` whether the change is within the noise and which groups' rate parts are.
7. **No interval** (a `NOISE` note with the reason; `drivers` then ranks by the values, as without `intervals`): the
   model has no entity; a's or b's instances are not totals of the entity (a fact without an entity, a window over
   dates, a nested measure, a state: noise.md's list); the entities' totals do not add up to the groups'; `sample` in
   the request (the sample's error is not added to the split's yet). The dimension may be the entity's key itself:
   each group is then one entity.
8. **The cost.** Each candidate reads its facts twice more (per entity in each period), and the self-join is the sum
   over entities of their groups squared: a user who saw a thousand brands gives a million rows. So the entities' rows
   are joined only when the groups of both periods together are at most twice `max_groups` (500 without a bound, in
   `mix_rate`; past it a note says the moments were not read). The database computes the per-entity rows before it
   looks at any condition on them, so a search (`drivers`, `drivers_tree`; 22 Dec 2026) reads a candidate's answers
   first, in a statement of their own, and the entities' totals in a second one, only for a candidate that can be
   split: a dimension left out for its number of groups, or whose groups do not add up, costs its answers alone (on
   REES46 the brand took 23 s with the noise before, 1.7 s without). The two statements read the same rows as the one
   `mix_rate` writes; data that changes between them shows as totals that do not add up to the groups, and then no
   interval. The Python side is the moments' size times a few.
   Why the groups are not summed from the per-entity rows instead: it would save the answers' reading alone (1.8 s of
   16.4 s on REES46), and the check that the entities' totals add up to the groups' numbers would compare a number
   with itself (a row counted in several entities would pass).

How it was checked. The intervals against a computation written out in the tests (each entity's totals from the
reference evaluator, the gradient of Kitagawa's and Das Gupta's formulas by central differences, V the sum over the
entities of the gradient times their totals, squared), on the shop's pairs of country and channel, where a customer is
in several groups; the change's interval against the engine's own `@delta` of a shift (the same to 1e-9). A
simulation (not in the suite): 800 users with their own buying chance, Poisson visits in two months alike, the device
of each visit drawn (a user in both groups); over 400 draws the 95 % intervals held the true 0 for 95.9 % of the
groups' rate parts, 95.8 % of the mixes, 95.0 % of the lifts and 95.5 % of the changes.

Prior art. Experimentation platforms (Statsig, Eppo, GrowthBook; Deng et al. 2018) give a ratio's change its delta
method interval from per-unit totals, as noise.md. Decompositions get the same treatment in econometrics: the
Oaxaca-Blinder decomposition's parts (endowments and coefficients, the mix and rate of a regression) are reported with
delta-method standard errors (Jann, "The Blinder-Oaxaca decomposition for linear regression models", 2008), Das
Gupta's with the bootstrap. Power BI's key influencers shows only influencers its regression finds significant;
Tableau's Explain Data says a mark is "within the range of natural variation" rather than calling it high or low; the
decomposition tree and root cause analysis tools (Adtributor, Amplitude) rank by size or surprise with no test.

## Decisions: many comparisons in a search

1. **The family.** Every test the noise-checked `drivers` makes: the lift of each group with a rate in both periods of
   each candidate searched, and each candidate's mix (one test each). `drivers_tree`: the groups of one split.
2. **The p-value** comes from the interval the engine has: se = half-width / z, p = 2(1 - Phi(|x| / se)).
3. **The correction** is Benjamini-Hochberg (1995) at false discovery rate 1 - level (5 % at the default 95 %), not Holm
   or Bonferroni: a ranking of up to 1000 groups wants the share of false names kept small, not a guarantee that none
   is false (which would name almost nothing); GrowthBook offers BH (next to Holm) over the goal metrics, the variations
   and the values of a dimension (docs.growthbook.io/statistics/multiple-corrections); Eppo a Bonferroni that favours the primary
   metric, over the metrics and variants of a planned test, not a search (docs.geteppo.com/statistics/multiple-testing; read 21 Dec 2026). It holds for independent or positively dependent tests; groups of different dimensions overlap (the
   same entities), which is the positive kind. A lift or mix that fails is not beyond the noise: not the top group
   among those named, not in `explained`. It stays in the row with `top_q`, its BH adjusted p-value. `intervals:
   false` (or no interval) leaves the search without correction, as without noise.
4. **The note `FDR`** gives the tests tried, m * alpha that would pass by chance if all were noise, the count passing
   unadjusted and after the correction.
5. **Regression to the mean.** The only history the search has is the period compared with: a top group that moved
   the way of the change and was, of three or more groups, the furthest against it at the start (rate against the
   whole's) is named in `REGRESSION_TO_MEAN`: a group chosen as extreme moves back by chance (Galton; Barnett, van der
   Pols, Dobson 2005, Int J Epidemiol 34). A flag only: the expected size is (1 - reliability) times the distance, and
   the reliability (how much of the spread between groups at the start is signal) needs the groups' own noise at the
   start, which the split does not hold. Not built: the size, and a third (earlier) period.

## The split in a request

"The average salary fell by 2 %: how much is hiring in other grades, how much pay itself, per department" (`bench/staff` q20). `mix_rate` answers it for
one number: one measure, no breakdown, no other measure beside it, no saved request. Written as formulas with `@total(grade)`, the rows by grade were right and the
totals row was not (rate 1677, mix 0: the formula at a level where every share is 1), and a grade with people in one year only had no part at all.

A department by hand: 2 people of grade 1 at 10 and 2 of grade 2 at 30, a year later 6 at 12 and 2 at 34. The average falls from 20 to 17.5 though both grades got a rise: rate
+2.75, mix -5.25. The formula read in the department's row says rate -2.5, mix 0.

1. **A nested measure**, `{agg: rate, of: pay@delta(-1, year), per: grade}`, in the model or in a request's `define`. It is what the split is: a value per group, added up
   (DAX writes `SUMX(VALUES(Grade), share * change)`, Cube a multi-stage sum with `add_group_by`), and `per`, `of` and `@delta` mean what they mean elsewhere. So a breakdown,
   filters, totals, `others`, charts, saved requests and the MCP server's `query` have it with no rule of their own. Considered and not taken: modifiers
   `pay@mix(grade, -1, year)` (one more word that takes a shift, beside `@delta`), a key of the request.
2. **The same parts as `mix_rate`**: Kitagawa's two terms, the mix against the whole's average, a group of one period all mix (decisions 4 to 6). Tested equal. One corner differs:
   a group with a numerator and no denominator has empty parts and a note there; an answer of a request has no such note, so its part is in the mix and the two still add up.
3. **The whole is the row without the keys of `per`** (`@total(grade)`): by department each department's own change; `per: [department, grade]` makes the groups pairs and the
   whole everybody, and the departments' rows add up to the total.
4. **Rows without a grade are a group**, where other nested measures leave them out: `mix_rate` has them, and without them the parts miss the change by theirs.
5. **What does not divide is refused when the model is read.** `mix_rate` compares the groups' sums with the whole's and gives no part where they differ; a statement cannot take
   its columns back, so here the model must say it: sums and counts, dimensions with one value a row, a distinct count only of entities by their own dimension. The error names
   `mix_rate` for the rest.
6. **Its interval** (`intervals`) is that of any nested measure over a formula, the delta method over the entities' own totals in the groups: the numbers of `mix_rate` with `intervals` (tested equal).
7. **Parts that cancel add up to 0**. A drawn request asked for the share of a mix where no share had moved: the mix was 1e-14, another number each run, and its share
   1.0 on DuckDB and anything from -4 to 6 on pg_duckdb. The rest is measured against the terms the parts are made of, not against the parts: there each group's part was such a rest
   itself, as large as their sum. 1e-10 of that size is 0: DuckDB's sums of doubles were off by up to 5e-13 over 50 M rows (one price, prices with cents, amounts with a long
   tail; grows with the rows), several of them are in a part, and an effect of 1e-10 of the ratio is below anything shown. `mix_rate` and the parts of a `difference` add up fractions of the
   answers' numbers: a share of counts that did not move gives exactly 0 there. A sum and a `@delta` of sums keep what they have: a small number may be a real one.
8. **Not built**: the parts of a sum against its volume (`volume` in the model: price, volume and mix; `mix_rate` has them) and like-for-like.

## Choices left open

- **No interaction term** (decision 4): the symmetric split (Kitagawa, Das Gupta, Shapley), built; or the finance
  split taken in an agreed order (volume, then mix at the old rates, then rate at the new shares), or with an
  interaction term, whose parts depend on that order. Recommended: the symmetric one, as the difference.
- **The mix per group against the average** (decision 5), built; or the plain Kitagawa term per group, whose groups'
  mix are hard to read one by one (the totals are the same).
- **A new group is mix** (decision 6), built; or a third part "new and gone" per group. Finance and demography put it in
  the mix.
- **The score of the search** (decision 2 of the search). There is no common standard: root cause analysis tools rank
  segments by their share of the change (which follows size: the largest country carries most of any uniform change)
  or by surprise (Adtributor). Ours, the mix and the lift of the most different group, is 0 for a uniform change and 1
  for a change in one group alone or a change made by the mix. Built; the bound `min_share` = 0.1 is a guess to tune on
  real models. A lift of a group that is most of its dimension compares it with a small rest, whose own value moves
  more by chance: the noise check (decision 6 of the noise) tells such a lift from noise.
- **The noise checked by default in a search** (decision 1 of the noise), built: `drivers` and `drivers_tree` check
  it at 95 % unless `intervals: false`; or only when asked, as `mix_rate` and every request. Recommended: by default,
  as Power BI's key influencers, since a search's ranking is a judgement.
- **`explained` counts only what is beyond the noise** (decision 6 of the noise), built; or the values as before,
  with the noise in a note only. Recommended: beyond the noise, so that the ranking never rests on chance.
- **Rows without an entity are one unit together** (decision 3 of the noise), built (wider); or left out of the
  noise (narrower, wrong when they are many).
- **The cost of the default.** On REES46 the noise makes a search about ten times slower (the five attributes: 9.3 s
  without, 120 s with). Built: on by default, its speed left open; or off by default
  until it is faster, with a note that the ranking ignores the noise.

## Not built

- The noise of a sampled request's split (`sample` with the noise: the sample's error added to the process's).
- The noise of a tree's path (each node's interval takes the weights on its path as known).
- The cost of the noise (speed, the last phase): a candidate left out for its groups still reads its entities' totals;
  the per-entity reading could come from the split's own scan (one pass by dimension and entity, the split's groups
  summed from it).

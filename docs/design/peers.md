# Design: an entity beside those most like it by a number

"Which schools beat the odds: far above schools with similar need" (bench/schools q17): each school's result beside that of the 40 schools of its kind
nearest in need. The same question is asked of hospitals (case mix), shops (size), funds, farms. No request could say it: a comparison was with a group everybody shares (a
quarter, a kind), and a school at the edge of a quarter is compared with those of one side only.

```json
{"measures": ["need", "pct", "peers_pct", "gap"], "by": ["dbn"], "period": ["2019-01-01", "2019-12-31"], "sort": ["gap", "desc"], "limit": 15,
 "define": {"took": {"measure": "tested", "period": "request"},
            "peers_tested": {"measure": "tested", "period": "request", "agg": "sum", "peers": {"alike_in": "need_index", "nearest": 40, "same": ["kind"], "among": {"took": {"gt": 49}}}},
            "peers_passed": {"measure": "passed", "period": "request", "agg": "sum", "peers": {"alike_in": "need_index", "nearest": 40, "same": ["kind"], "among": {"took": {"gt": 49}}}},
            "n": {"of": "peers_tested", "fact": "tests", "agg": "max"}, "p": {"of": "peers_passed", "fact": "tests", "agg": "max"},
            "need": {"of": "need_index", "fact": "tests", "agg": "max"}},
 "formulas": {"pct": "100.0 * passed / tested", "peers_pct": "100.0 * p / n", "gap": "pct - peers_pct"}}
```

## How others do it

Tableau, DAX, MetricFlow, Cube and LookML have no word for it. In DAX it is a `TOPN` over `FILTER(ALL(School), ...)` by the absolute difference, ascending, inside a measure; TOPN keeps
every row tied at the last place. In SQL a join of the table with itself and a rank by the distance. Published school comparisons choose a fixed number of schools by nearness in one
index or a few characteristics, and the school itself is not among them. In statistics it is nearest-neighbour matching, `within` its caliper.

## Decisions

1. **A dimension from a measure whose value is not the entity's own but its peers'**: `peers` and `agg` beside `measure`, in the model and in `define`. So it has a `period`, stands in `by`
   and `filters`, and is a value of a measure through `{of, fact, agg}`, as every value per entity.
2. **Nearest by distance, the last place with all its ties**: every entity as near as the 40th is a peer, so there may be more than 40. Cut by the key, the answer would hang on
   how schools are numbered: 95 % is the top of the published index, and the schools at it are all 0 apart. As groups by quantiles keep equal values together, and DAX's TOPN.
3. **Never the entity itself**: compared with a group it is in, it is compared with itself in part.
4. **`among` says who may be a peer, not who is compared**: a school that fails it has peers all the same (a new school beside the established ones). The request's filters
   choose no peers: asked of one school, the answer is the one of the list.
5. **Peers are chosen before their values are looked at**: one without rows of the measure keeps its place and adds nothing. So two measures over the same `peers` are over the same
   schools, and the sum of one over the sum of the other is a rate of them together. `among` leaves out those without rows, when that is meant.
6. **Pooled or averaged**: `agg: avg` of a rate counts each peer once, small or large; the rate of all their pupils together is two sums and a formula. Both are said by what exists, and
   the choice is written out (the hand example: 0.4 against 0.467). `agg` has no default for that reason.
7. **`within: d`** is the second form, alone or with `nearest`: an entity far from all others has then nobody, not the least far.
8. **One number.** Nearness in several needs weights and scales nobody can check in an answer; `same` holds the kinds. A number made of several is a dimension of the model.

## The SQL

Not all pairs: the entities with one value of the number stand together, the values of a group are numbered in their order, and a value's nearest N entities are among the N values
below it and the N above. These 2 N places are met by equality; written as a range, DuckDB met every pair of the group. 2 cores, N = 10, five groups: 12 000 entities 5.4 s before, 0.24 s now;
100 000 in 1.7 s, a million in 17 s. `within` alone meets every pair of a group.

## Left

- The names of the peers (a list per entity), and the peers of one entity as rows.
- Peers of a value of another dimension (`per`): refused.
- The noise of the choice of the peers is in no interval.

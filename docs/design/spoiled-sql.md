# Design: what the tests' data cannot tell

The tool is `tests/spoil.py`, the reasons why a place cannot change `tests/spoil_explained.py`, the rows made for it `tests/edge_shop.py`.

The question: the drawn tests compare the engine with a reference on one shop of thousands of rows at hashed times. If no row stands exactly on an edge, `<` for `<=`
gives the same answer, and when the engine and the reference share the slip every test is green. Mutation testing (mutations.md) breaks the engine's code and asks the
tests, minutes a mutation. Here one node of the SQL of one request is spoiled and only the DATA are asked: does the answer change? A few hundred a minute, no reference.

## How it works

1. Every node of a statement remembers the line of the engine that made it (the nearest frame above the helpers that build trees). A **place** is that line and what is
   done to the node there, so a place is one whatever the names, the dates and the thresholds of a request. Lines are kept as text, not as numbers. The tables the engine
   writes as text (groups of rows, changes, sessions) are parsed; a place there is the piece of SQL with its values left out.
2. What is done: `<` and `<=`, `>` and `>=`, a BETWEEN without its first or last value, a term of AND or OR dropped, a condition or a FILTER of one term dropped, LEFT to
   INNER, FULL to LEFT, `count(DISTINCT x)` to `count(x)`, IS NOT DISTINCT FROM to `=`, COALESCE dropped, UNION ALL to UNION, a frame's start or end moved by one.
   `CASE WHEN a < b THEN b ELSE a END` is left alone: the greater of two values is the same with `<=`.
3. The requests are those written in the drawn tests and new ones of their strategies. Pieces are numbered; each reads what the pieces before it left and tries only places
   nobody has caught yet. An answer is the same when its rows are, in any order, to the last bits. A spoiled statement that fails is caught.
4. A place never caught is one of two things. **Nothing can change**: `spoil_explained.py` names the line and the kind of reason, checked against the code. **The data or the
   requests cannot tell**: `spoil.py search` asks the requests of that place again on the edge shops, simpler ones, and as of the first and last days of a period; what tells it is
   made small and is a candidate for `tests/edge_cases.py`.

## The kinds of places where nothing can change

- coarse: a coarse cut of the rows read (so that an index or a partition serves) before the exact condition;
- null: a guard for an empty value that a comparison, a join by equality or the aggregate beside it drops as well;
- distinct: UNION ALL of rows different by construction (numbers written out, a mark of the branch);
- covered: rows of `fill` that another branch adds in any case;
- tie: both branches give one value on the edge;
- never equal: a hash of 64 bits, a period's first day against a day inside the period;
- float: a threshold of a computed float;
- elsewhere: a count for a note, not the answer's rows;
- duckdb: written for another database (its LEAST of an empty value).

## The edge shops

Three small shops (12, 40 and 60 customers, a fixed seed each), their dates, times and amounts taken from the edges themselves: first and last days of months, fiscal and retail
periods, days 0, 6, 7, 29 and 30 of a life, midnight and 07:00, steps exactly 1, 2, 6 and 24 hours apart, amounts on the edges of the model's bins, a balance at the
threshold, rows without a key on both sides of a join. The amounts are whole halves, whose sums are exact, so a threshold may equal a sum: in the big shop that would test a float's
last bit. They are shops of their own because the hand-written tests pin numbers of the dirty one. `tests/test_edge_shop_differential.py` compares the engine with the reference on
them, as of the edge days. A shop of a dozen customers tells what a big one hides: one row there is a group, a median, a rank.

## The first count

DuckDB; the requests of the drawn tests and new ones of their strategies, 30 pieces on the dirty shop, then 9 on the edge shops and a search of about 200 of the places left.

| | places | caught | told by a search, now a case | nothing can change | open | not tried |
|---|---|---|---|---|---|---|
| the dirty shop alone | 824 | 459 | 0 | 103 | 257 | 5 |
| with the edge shops | 853 | 481 | 33 | 105 | 224 | 10 |

A place is open until somebody has read its code or a request tells it; most of them are places of a rare request (a forecast that chooses its season, a state by the key of an axis),
tried once to five times. So the share of caught places is no score of the tests: it is the list of what to read next.

What it found, each repaired in a commit of its own:

- the reference labelled the orders of guests with a subscription that has no customer: two empty keys taken for one (9 orders on legacy, 5 are right; the engine was right);
- a row without a date stands last, and its previous row was read past `as_of`: by the reference always, by the engine where the fact names no `next` and is read by another
  date, has a zoned date or a watermark (visit 9 as of 2 March after visit 5 of 8 March; right: visit 1).

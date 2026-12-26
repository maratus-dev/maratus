# Design: mutation testing of the meaning

The tool is `tests/mutate.py`, the list of
mutations `tests/mutations/`; `tests/test_mutations.py` holds the list to the code.

The question: the code and its tests are written by the same hands, which may share a misreading. A mutation is one
plausible misreading put into the code where a number is made (`<` for `<=` at a window's edge, a lost `IS NOT NULL`,
`count(x)` for `count(DISTINCT x)`, ...). If no test fails, the suite would not have caught that bug either: a missing
test, or a mutation no request can tell from the code (an equivalent one).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| PIT (Java) | mutators by operator (conditionals boundary, negated conditionals, math, return values); results KILLED, SURVIVED, NO_COVERAGE, TIMED_OUT (counted as killed); runs only the tests that cover the mutated line | the statuses, a timeout counted as killed, the tests of the mutated place only |
| Stryker (JS, C#, Scala) | mutation score = detected / (detected + undetected), detected = killed + timeout, compile and runtime errors of a mutant left out as invalid | the score's form; a mutant that does not compile is refused by `check` before any run |
| mutmut (Python) | every operator at every line, a cache of results, `mutmut results` | not taken: an operator applied everywhere makes thousands of mutants, most of them in messages and names (Google's "arid" lines), and a run of our DuckDB suite takes 12-19 minutes |
| Jia and Harman, "An Analysis and Survey of the Development of Mutation Testing" (IEEE TSE 2011) | the competent programmer hypothesis (real bugs are small slips), the coupling effect (tests that kill simple mutants kill most complex ones), the equivalent mutant problem; score = killed / (mutants - equivalent) | the score; each survivor decided by hand: a test that kills it, or why it is equivalent |
| Petrović and Ivanković, mutation testing at Google (ICSE-SEIP 2018, 2021) | few mutants, only on lines where a bug is plausible ("productive" mutants), shown in code review | a list written by hand at the places a number is made, each with the reason it is plausible |

## Decisions

1. **A list by hand, not mutmut.** The places are named (builder/, statement*.py, calcs*.py, survival.py,
   the dialect's dates, counts and NULLs) and the kinds of slip. Each mutation in `tests/mutations/` is a text of a
   module and its replacement, the misreading it stands for, and the test files that exercise the place (found by grep
   of the feature and its callers). The text must occur once in its module; `tests/test_mutations.py` fails when a
   refactoring moves it, so the list follows the code instead of rotting.
2. **In `tests/`, not `bench/`.** It measures the tests, not the speed; it reads `tests/sqldump.py` and is checked by a
   test. `bench/` holds timings.
3. **A copy of the repository.** The tool copies the tracked and new files to OUT/copy, applies one mutation there,
   and restores it after: the working tree is never written, and a killed run leaves nothing behind. Bytecode is not
   written (`PYTHONDONTWRITEBYTECODE`): a mutated module and the original one may have the same size and second.
4. **"No effect" first, in seconds.** The SQL of every control of every model in the repository (386 statements) is
   compiled with the mutation and compared with the copy's own: a mutation that changes none of them is "no effect"
   without running a test. Survival curves, `@delta`, `@relative_change`, `drop_largest`, bridges, watermarks and `min_group` are in
   no control, so a mutation there is "no effect" on the controls; such mutations are run against their tests anyway
   (`--always-test`): the controls tell what changes cheaply, not what does not.
5. **The tests of the place, DuckDB only.** `DIFFTEST=quick`, `--hypothesis-seed=0` (the same requests every run: a
   result does not depend on luck), `--maxfail=1` (a killed mutant stops at its first failure), `-n 12`, the
   Hypothesis database removed before each run (an example saved under one mutant is not replayed under the next). `--runner` puts a command before pytest's.
6. **The score.** killed / (killed + survived - equivalent), per area and in all. A timeout is killed (PIT,
   Stryker). An equivalent mutation stays in the list with its reason (`equivalent=`), so a later change of the code
   that makes it tellable shows in the next run.

## The run

16 and 17 Dec 2026, DuckDB, `DIFFTEST=quick`, seed 0, every mutation with `--always-test`, against the tests as they
were before this work (the tests added below are not in this measure). The code moved during the run. Where a merge changed a mutated text, the list followed
the new text (`cohort_before_anchor`, `shift_as_of_cut_open`, `watermark_last_day_lost`; the last two run again on
the new code, killed again). One mutation was dropped: `delta_now_after_as_of` (the current side of `@delta` read past
as_of) lost its place when as_of came to cut every measure, the current side of `@delta` with it.

| area | mutations | killed | survived | equivalent | not run | score |
|---|---|---|---|---|---|---|
| filters | 3 | 2 | 1 | 0 | 0 | 67% |
| conditions | 12 | 11 | 1 | 1 | 0 | 100% |
| facts | 9 | 9 | 0 | 0 | 0 | 100% |
| cohorts | 9 | 8 | 1 | 0 | 0 | 89% |
| windows | 6 | 6 | 0 | 0 | 0 | 100% |
| trims | 8 | 7 | 1 | 0 | 0 | 88% |
| states | 4 | 4 | 0 | 0 | 0 | 100% |
| lookups | 2 | 2 | 0 | 0 | 0 | 100% |
| funnels | 3 | 3 | 0 | 0 | 0 | 100% |
| statement | 5 | 4 | 1 | 0 | 0 | 80% |
| calcs | 8 | 7 | 1 | 1 | 0 | 100% |
| survival | 5 | 5 | 0 | 0 | 0 | 100% |
| resolve | 1 | 1 | 0 | 0 | 0 | 100% |
| dialect | 12 | 10 | 2 | 0 | 0 | 83% |
| all | 87 | 79 | 8 | 2 | 0 | 93% |

The score before: 79 killed of 85 that are not equivalent, 93%. With the tests added below: 84 of 85, 99%; the
one left is `null_untyped`, which DuckDB cannot tell (below).

The controls' SQL on DuckDB changed for 70 of the 87 mutations; the other 17 (survival curves, `drop_largest`, bridges,
watermarks, anomalies, forecasts, `@relative_change`, the base dialect's NULLs) changed none of the 386 statements, and the
tests killed all of them but two (`min_group_unknown_kept`, `null_untyped`): the controls are a cheap first look, not the measure. Most mutations die in
the feature's own test files within seconds; about a third (the life windows, the windows over dates, `period`'s
edges) are caught only by test_engine or the differential test, which take 3 to 8 minutes on DuckDB.

The area `noise` came with step 25 of docs/design/noise.md.
The area `samples` came with the code it mutates (22 Dec 2026: samples with entities kept whole, stored samples, error
targets, sketches, candidates): 11 mutations, 10 killed by the feature's own test file at the first run; `pilot_without_correction`
by a case added for it (an error of 0.077, where the factor decides between two fractions). Two more came with the faults found by drawn requests
the same day (a cell of one stratum, a quantile under a nested measure). The area is not in the table.

### The survivors

| mutation | why no test caught it | what was done |
|---|---|---|
| filter_gt_inclusive | the quick run's drawn filters on `amount` never put `gt` at an amount the data has | a fixed request in the differential test: `gt 50, lt 150` by month (March and April differ) |
| complete_strict | no test asked `complete(x)` in a row whose last cohort day is exactly the last one old enough | a fixed request in the differential test: by cohort month as of 1 March, D30 (January's row turns false) |
| trim_bottom_inclusive | no test had an entity whose score is the lower threshold itself (the upper one was caught, by a request the min_group differential test drew) | `test_an_entity_whose_score_is_the_threshold_itself_is_kept` (test_trims_per.py): `drop_above: 0.5` and `drop_below: 0.5`, whose threshold is the middle customer's own revenue in a month with an odd number of customers |
| min_group_unknown_kept | the shop's min_group counts buyers, which is never empty: "cannot be told" never happened | `test_a_group_whose_condition_is_empty_is_merged_as_small` (test_engine.py): `revenue >= 1000` and a country whose only order has no amount |
| score_not_rounded | on DuckDB a score is added once, and no two of the shop's customers' revenues differ only in the last bit | `test_scores_equal_to_their_rounding_tie_and_the_tie_goes_to_the_entity_first_in_order` (test_trims_per.py): 0.1 + 0.2 against 0.3 under `drop_largest: 1` |
| null_untyped | DuckDB gives an untyped NULL stacked with typed rows the type of the others; it does not even reach DuckDB's own controls | a gap on DuckDB (below): PostgreSQL and ClickHouse do not forgive such a NULL |
| life_no_cohort_kept | equivalent | the next condition of the life window, the cohort date not after the last day old enough, is NULL on the same rows and drops them |
| running_range | equivalent | the window of `running(x)` partitions by every other key of the row and its level, or orders by every key: an answer's keys are unique, so no row has a peer and RANGE adds up what ROWS does |

Each new test fails with its mutation and passes without it (checked by calling the test with and without the
mutation, then by the tool on the branch, 17 Dec 2026: the five killed, each first by its new test).

What the survivors say about the tests: all of them sit on an edge that the data reaches only by chance. A drawn
request finds a slip where the data is dense (a day off at a window's edge moves hundreds of rows); it misses one
that needs a value exactly at a boundary (an amount equal to a filter's bound, a score equal to a quantile, a cohort
day equal to the last one old enough), an empty value where the model's own measures are never empty, or two floats
equal after rounding. The differential test keeps finding such slips when its strategies draw boundary values from
the data itself (an amount, a score, a date the data has) instead of from fixed lists: written as an item below.

## What is left

- `null_untyped`: the one survivor no DuckDB test can kill. The tests that would kill it are the existing ones, run
  on PostgreSQL and ClickHouse.
- The same list on the other six databases: the rounding (`steady_not_rounded`,
  `score_not_rounded`), the typed NULLs (`null_untyped`) and a CTE read twice are what DuckDB forgives; a mutation's
  `k` picks the backends of its tests.
- Draw boundary values from the data in the differential test (a filter's bound at an amount the data has, `as_of` at
  a cohort day's last day old enough), so that a new boundary slip is caught without a fixed request.
- Run the list after each large piece of meaning; a new place where a number is made gets its mutation in the list.

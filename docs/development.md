# How it is tested, and how to work on it

The two reference evaluators the engine is held to, the commands of a working copy, the tests' memory, CI, what the SQL costs, a command of your own package.
[Back to the README](../README.md).

## How the numbers are tested

[SEMANTICS.md](../SEMANTICS.md) states what every answer means. `tests/reference/` implements it row by row in plain Python and
`tests/test_differential.py` checks the engine against it on random requests (Hypothesis), on data with the dirt real
data has. Each of its tests draws 150 requests in five parts that xdist runs at once; `DIFFTEST=quick` draws 20 while
iterating (the full profile before a merge), `DIFFTEST_EXAMPLES=2000 pytest tests/test_differential.py` a longer run.

`tests/reference_cells/` is a second, independent reading written from SEMANTICS.md and "Measures in SQL" (Hyde and
Fremlin 2024; [our modifiers beside theirs](design/measures-in-sql.md)), not from `tests/reference/`: for each cell it builds the evaluation context as a predicate on the
fact's raw rows (the cell's keys, the request's filters, the measure's modifiers), takes those rows by brute force in
Python, then evaluates the measure's expression over them. It covers sums, counts, distinct counts, averages and the
other base aggregates, formulas, filters with `or` and `and`, filter modifiers, `@total`, `@by`, `@ignore`, life windows,
cohorts, shifts, `as_of`, request formulas and `@share`, `@delta`, `@relative_change`; anything else (trims, nesting, states,
funnels, date windows, bridges, dimensions from measures or states, `@anchor(name)`, the retail calendar, ...) raises
`NotCovered` naming it. `tests/test_reference_cells.py` holds hand cases on a small shop and drawn requests where the
engine, the first reference and the second are compared; a disagreement settled by hand SQL is recorded there.

## A working copy

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q -n auto      # PostgreSQL, ClickHouse, SQL Server, Trino and Oracle tests are skipped when unreachable
.venv/bin/python -m ruff check src tests bench examples
.venv/bin/python -m mypy                   # strict typing of src/maratus ([tool.mypy] in pyproject.toml)
.venv/bin/python tests/mutate.py run OUT   # mutation testing: the share of injected bugs the tests catch (docs/design/mutations.md)
.venv/bin/python tests/sql_budget.py diff   # what the SQL of each control costs now, against the numbers kept (below)
.venv/bin/python tests/spoil.py run OUT 0 30   # what the tests' data cannot tell: spoil the SQL, not the code (docs/design/spoiled-sql.md)
```

Test data is synthetic and generated in memory. No real data belongs in this repository.

To keep a test worker small, `tests/conftest.py` opens every DuckDB connection with two threads and a 2 GiB memory
limit and closes each module's connections at its end; `tests/reference/` bounds its memo, so a worker stays under
0.8 GB in the differential test's quick profile (`test_memory.py` holds these settings).

CI (`.github/workflows/tests.yml`) runs ruff, mypy and the DuckDB tests on Python 3.11, 3.12, 3.13 and 3.14.
`MARATUS_REQUIRE=postgres,clickhouse,trino` turns the skips of the other databases into failures where you run them yourself.

## What the SQL costs

A change of the compiler can be right and make a statement read a fact once more, which no comparison of rows shows. So the size, the CTEs and the reads of each
table are kept for every control of every model here, on DuckDB, PostgreSQL and ClickHouse (`sql_budget.json` beside the model, `bench/sql_budget.json` for the shop and
the packs), and `tests/test_sql_budget.py` fails when a statement reads a table more often, has two CTEs more or is a tenth longer; for the shop, when DuckDB's
plan scans a table more often. When the growth is worth it, `python tests/sql_budget.py write` keeps the new numbers and they are in the diff; after a saving
`write --all` keeps the smaller ones. No times are kept: on a shared machine they are noise (`bench/` measures them, by hand).

## A command of your own package

An installed package can add a command to the command line by an entry point, in its `pyproject.toml`:

```toml
[project.entry-points."maratus.commands"]
lint = "my_package.cli:main"
```

`python -m maratus lint query.sql --strict` then calls `main(["query.sql", "--strict"])` and exits with the number it returns
(nothing returned is 0). `--help` lists such commands with the package each comes from, and imports none of them: a package's code
runs only when its command is asked for. The library's own commands come first, so a package that offers `check` is listed as not
reached; a name offered by two packages is refused until one is uninstalled. A `ModelError` or a `QueryError` the command raises is
printed as the library prints its own, exit code 2.

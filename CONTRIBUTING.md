# Contributing

Thank you for looking. The most useful thing you can send is a **wrong number**: a model, a few rows, the request, what came back and what should have. Please make the rows up; no real data.

## A question or a bug

Open an issue with the smallest model and rows that show it, the version (`python -c "import maratus; print(maratus.__version__)"`), the database and the statement (`engine.sql(request)`).
A hole that lets a request read what it should not goes to [SECURITY.md](SECURITY.md) instead.

## A change

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]" -c constraints.txt      # Windows: .venv/Scripts/pip
.venv/bin/python -m pytest -q -n auto                      # DuckDB; tests of other databases are skipped when none is reachable
.venv/bin/python -m ruff check src tests bench examples
.venv/bin/python -m mypy
```

Python 3.11 or newer. `DIFFTEST=quick` in the environment makes the drawn tests short while you work. The whole suite takes minutes on a machine with many cores, much longer on a small one: run the files of your topic.

For a change of what an answer means, open an issue first. Then, in one commit:

1. an example worked out by hand: a few rows, the request, the right answer, and the plausible wrong one that the rows tell apart. It is the first test;
2. the rule in [SEMANTICS.md](SEMANTICS.md), in plain words. Where tools disagree we follow DAX, then MetricFlow and Cube, and say so in a note of [docs/design](docs/design);
3. the engine, and the reference evaluator in `tests/reference/`, written from the text of the rule and not from the engine;
4. the key in [docs/reference.md](docs/reference.md), if there is a new one.

What the tests hold you to:

- one request is one SQL statement, and the engine keeps nothing between calls;
- values of a request reach SQL as escaped literals only, its names are looked up in the model;
- a test compares rows with SQL written by hand against the raw tables, never with a stored output of the engine; a test of a fix fails without the fix;
- SQL is written for all the databases, through the dialect's methods. You need not run them all: say which you ran;
- when a measure cannot be computed the answer says so in a note. No number is dropped or changed silently;
- a new dependency, or a feature no real model asked for, needs a good reason. A change for speed comes with a time before and after.

Style: English, plain words, `mypy --strict`, lines up to 160 characters, short functions. A commit has a short title and a body that says what changed and why.
No data files: nothing in `.csv`, `.parquet` or `.duckdb`.

## Licence

By sending a contribution you agree that it is licensed under the [Apache License 2.0](LICENSE), as section 5 of it says. Send only what you have the right to give. If an idea comes from a paper or
another tool, name it: it goes into [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md).

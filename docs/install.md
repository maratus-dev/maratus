# Install

Into a virtual environment or a conda environment, from the sources, the extras, the clients of the other databases,
updating. [Back to the README](../README.md).

maratus needs Python 3.11 or newer and is installed with pip. DuckDB comes as an extra.

## Into a virtual environment

Linux and macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install "maratus[duckdb]"
python -m maratus demo
```

Windows, in PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install "maratus[duckdb]"
python -m maratus demo
```

The last line is the check. `demo` makes a small shop in memory and asks five questions of it, each with the SQL one
writes first, its wrong number and the answer of a request. When it prints them, the install works.

- On Debian and Ubuntu `python3 -m venv` needs the package `python3-venv`.
- In `cmd.exe` the second line is `.venv\Scripts\activate.bat`.
- When PowerShell says that running scripts is disabled, `Set-ExecutionPolicy -Scope Process RemoteSigned` allows it
  for that window.

## In a conda environment

There is no conda package. Make an environment with a Python of its own and use pip inside it:

```bash
conda create -n maratus python=3.12
conda activate maratus
pip install "maratus[duckdb]"
python -m maratus demo
```

## Extras

| extra | what it brings | what for |
|---|---|---|
| `duckdb` | duckdb | the database in process: the demo, the guide, a DuckDB file of your own |
| `mcp` | duckdb, mcp | the [MCP server](assistants.md) for an AI assistant |
| `excel` | xlsxwriter | answers saved as `.xlsx` ([out of Python](outputs.md)) |
| `bench` | duckdb, psycopg, clickhouse-connect, pymssql, trino, oracledb | the clients of every other database at once |
| `dev` | the test tools, ruff, mypy, pandas, polars, pyarrow | [working on the library](development.md) |

Several at once: `pip install "maratus[duckdb,mcp,excel]"`.

Without an extra, `pip install maratus` brings PyYAML and sqlglot alone (on Windows tzdata too: Python has no time zones there). That is enough to load a model and
to compile a request (`engine.sql(request)`), not to run it.

## The other databases

The engine takes a connection that you made, so it needs the client you already use and nothing more:

| database | client | `dialect=` |
|---|---|---|
| PostgreSQL, also with pg_duckdb | `pip install "psycopg[binary]"` | `postgres`, `pg_duckdb` |
| ClickHouse | `pip install clickhouse-connect` | `clickhouse` |
| Trino | `pip install trino` | `trino` |
| SQL Server | `pip install pymssql` | `mssql` |
| Oracle | `pip install oracledb` | `oracle` |

How each is connected, and what differs between them: [databases](databases.md).

## Updating

```bash
pip install --upgrade "maratus[duckdb]"
python -c "import maratus; print(maratus.__version__)"
```

The interface still changes from one version to the next: in a project, pin the version you tested.

## From the sources

```bash
git clone https://github.com/maratus-dev/maratus.git
cd maratus
pip install -e ".[duckdb]"
python -m maratus demo
```

Do it inside an environment, as above. The install follows the folder, so `git pull` updates it.
`pip install -e ".[dev]" -c constraints.txt` adds what the tests need, at the versions they last passed on
([working on the library](development.md)).

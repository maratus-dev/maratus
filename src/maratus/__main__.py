"""Command line, for a model whose tables are in a DuckDB file (or are files DuckDB reads):

    python -m maratus demo [--write DIR]            # a shop made in memory, five questions whose first SQL is wrong; --write: its model, data and a script
    python -m maratus check MODEL [DATABASE]
    python -m maratus reconcile MODEL [DATABASE] [--only TEXT[,TEXT...]] [--on DIALECT=CONNECTION ...]
    python -m maratus invariants MODEL [DATABASE] [--only TEXT] [--request JSON] [--measures M,...] [--sample N]   # checks without hand-written SQL
    python -m maratus contracts MODEL DATABASE [--request JSON] [--previous FILE ...] [--out FILE] [--only TEXT] [--measures M,...]
                                                               [--sample N] [--budget SECONDS]   # the contracts on live data, for a schedule
    python -m maratus mcp MODEL [DATABASE] [--refused FILE] [--allow-sql]   # an MCP server on stdio (pip install "maratus[mcp]")
    python -m maratus skill [--out DIR]             # the SKILL.md for an assistant that asks the MCP server; --out: a folder of skills to put it in
    python -m maratus schema MODEL [--answer]       # the JSON Schema of a request (of an answer)
    python -m maratus nearest MODEL --request JSON [--json]   # why a request is refused, and the nearest requests answered
    python -m maratus define MODEL --request JSON   # the measures a request defines, as entries of the model's YAML
    python -m maratus model-schema                  # the JSON Schema of a model file, for editors
    python -m maratus pack NAME                     # the start of a model built on a pack: its tables and columns to map
    python -m maratus profile MODEL DATABASE [--out FILE]   # every check of the data profile, for a pipeline; --profile FILE on other commands reads it
    python -m maratus materialize MODEL DATABASE [--out DIR] [--only TEXT[,TEXT...]]   # the model's saved requests
    python -m maratus rollup-sql MODEL NAME [--as-of DATE] [--month YYYY-MM] [--dialect D] [--comment]   # the SELECT that fills a rollup
    python -m maratus suggest-rollups MODEL LOG [--max N]   # rollups for the requests of a log (JSON Lines)
    python -m maratus rows MODEL DATABASE --request JSON --cell JSON [--measure M] [--columns D,...] [--limit N]   # the rows behind a cell
    python -m maratus change-by MODEL DATABASE --request JSON --dimension D [--shift N,UNIT] [--limit N]   # what explains a change
    python -m maratus difference MODEL DATABASE --request JSON [--to JSON] [--split formula|mix]   # why two numbers differ: the parts of their difference
    python -m maratus model-diff BEFORE AFTER [--data DATABASE] [--requests FILE] [--json]   # which requests a change of the model moves, and why
    python -m maratus difference-sql MODEL DATABASE --sql FILE [--request JSON] [--dialect D]   # why another tool's query gives another number
    python -m maratus difference-rows MODEL DATABASE --request JSON [--to JSON] [--cell JSON] [--columns a,b] [--limit N]   # for sums: the rows on one side only
    python -m maratus mix-rate MODEL DATABASE --request JSON --dimension D [--shift N,UNIT] [--volume M]   # a change split into mix and rate
    python -m maratus drivers MODEL DATABASE --request JSON [--dimensions D,...] [--shift N,UNIT] [--volume M]   # the dimensions that explain a change
    python -m maratus drivers-tree MODEL DATABASE --request JSON [--depth 2] [--branches 2] [--dimensions D,A+B,...]   # the change's decomposition tree
    python -m maratus revision MODEL DATABASE --request JSON --sent MOMENT [--dimension D] [--limit N]   # why a number sent then changed since
    python -m maratus revision-drivers MODEL DATABASE --request JSON --sent MOMENT [--dimensions D,...] [--volume M]   # the dimensions that explain it
    python -m maratus osi export MODEL [--json] [--out FILE]   # the model as an Apache Ossie document
    python -m maratus dbt import target/manifest.json [--out FILE]   # a draft model from a dbt project: keys, joins, facts, metrics, and what was not taken
    python -m maratus draft LOG DATABASE [--out DIR] [--dialect D]   # a draft model from a log of past SQL queries, with a report
    python -m maratus draft DATABASE --history SOURCE[=CONNECTION] [--since DAY] [--limit N] [--out DIR]   # the log read from a database
    python -m maratus osi import FILE [--core] [--date DATASET=COLUMN ...] [--out FILE] [--strict] [--trust]   # a document as a model
    python -m maratus features MODEL DATABASE --request JSON --dates D1,D2,... [--snapshots JSON | --lake CATALOG] [--out FILE]
                                                               # point-in-time features: the request as of each date, .parquet or .xlsx
    python -m maratus features MODEL DATABASE --request JSON --spine TABLE,KEY,DATE [--snapshots JSON | --lake CATALOG] [--out FILE]
                                                               # each entity of a spine table as of the day before its own date
    python -m maratus series MODEL DATABASE --request JSON [--out FILE]   # each series' history (item_id, timestamp, measures)
    python -m maratus serve MODEL DATABASE [--port 15432] [--host H --allow-remote] [--password-env VAR] [--user U] [--request JSON]
                                                               # a PostgreSQL endpoint for BI tools (Power BI, Tableau)

The exit code is 1 when the model disagrees with the tables (check), a control differs (reconcile), an invariant does
not hold (invariants), a contract fails or cannot run (contracts) or the request is refused (nearest), so they fit CI and a scheduler. `--only` may be given several times, each a list separated by commas (a comma
inside brackets, as in "last(1, month)", is part of the text): the names that contain any of them; 2 when the model cannot be loaded or a request is refused: the message on
stderr, `file:line: ...`, with no traceback.

`reconcile --on` runs the requests on other databases holding the same tables, the hand-written queries once on
DATABASE (DuckDB, the SQL they are written in): `--on postgres="host=127.0.0.1 dbname=shop user=me"` (pg_duckdb the
same), `--on clickhouse=127.0.0.1:8123/shop`, `--on mssql=USER:PASSWORD@127.0.0.1:1433/shop`,
`--on trino=127.0.0.1:8080/CATALOG/SCHEMA`, `--on oracle=me/secret@127.0.0.1:1521/FREEPDB1`, `--on duckdb` (DATABASE
itself); given again, every one of them.

`draft --history` reads the log from a database instead of a file: `postgres="host=127.0.0.1 dbname=shop user=me"`
(pg_stat_statements; a password from PGPASSWORD or ~/.pgpass, not the command line), `clickhouse=127.0.0.1:8123/shop`
(system.query_log), `snowflake=NAME` (ACCOUNT_USAGE.QUERY_HISTORY through the connection NAME of the connector's
connections.toml), `duckdb` (DATABASE's own QueryLog); the log's dialect is the source's unless --dialect says otherwise.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path, PureWindowsPath
from typing import Any

from . import Engine, ModelError, QueryError, Reconciliation, Report, SpineTable, answer_schema, load_profile, model_diff, plugged, save_profile
from .console import escaping
from .data_profile import describe as describe_profile
from .quack import opened
from .reconcile import chosen as is_chosen
from .reconcile import lines, texts
from .tree import BRANCHES, DEPTH

COMMANDS = ("check", "reconcile", "invariants", "contracts", "mcp", "skill", "schema", "model-schema", "describe", "profile", "nearest", "define", "materialize", "pack", "rollup-sql",
            "suggest-rollups", "model-diff", "rows", "change-by", "difference", "difference-rows", "difference-sql", "mix-rate", "drivers", "drivers-tree",
            "revision", "revision-drivers", "features", "series", "serve")
WITH_HELP = ("demo", "draft", "dbt", "osi")          # each reads its own arguments
DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")

HELD = re.compile(r'(?P<file>"[^"]+").*?(?:File is already open in|Conflicting lock is held in)\s*(?:(?P<who>[^\n]+?) \(PID (?P<pid>\d+)\))?', re.DOTALL)     # DuckDB's words on Windows, elsewhere

START = """Where to start:
  demo                          five questions whose first SQL gives a wrong number, on a shop made in memory
  draft LOG DATABASE            a first model from the SQL people already ran (a file of queries)
  dbt import MANIFEST           a first model of a dbt project
  check MODEL DATABASE          does the model fit its data
  describe MODEL                what can be asked of it
  mcp MODEL DATABASE            a server for an assistant

`demo`, `draft`, `dbt` and `osi` have a help of their own: COMMAND --help. docs/outputs.md and docs/imports.md have the rest."""


def main(argv: list[str] | None = None) -> int:
    with escaping():
        return _run(argv)


def _run(argv: list[str] | None) -> int:
    from .dbt import DbtError
    from .osi import OsiError
    try:
        args = sys.argv[1:] if argv is None else argv
        if args[:1] == ["draft"]:
            return _draft(args[1:])
        if args[:1] == ["dbt"]:
            return _dbt(args[1:])
        if args[:1] == ["demo"]:
            return _demo(args[1:])
        if args[:1] == ["osi"]:
            return _osi(args[1:])
        if args and args[0] not in COMMANDS and (theirs := plugged.offered().get(args[0])):
            return plugged.run(theirs, args[1:])
        return _main(argv)
    except (ModelError, QueryError, OsiError, DbtError) as e:
        print(f"{'model' if isinstance(e, ModelError) else 'document' if isinstance(e, OsiError) else 'manifest' if isinstance(e, DbtError) else 'request'} error: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        if e.filename is None:
            raise
        file = Path(e.filename)                                 # a mistyped path of a model, a profile, a file of requests: one line, as for a database
        why = "it is a folder" if file.is_dir() else "the file does not exist" if isinstance(e, FileNotFoundError) else e.strerror
        print(f'Cannot open file "{file.absolute()}": {why}', file=sys.stderr)
        return 2
    except Exception as e:
        if type(e).__name__ != "IOException" or not type(e).__module__.startswith(("duckdb", "_duckdb")):
            raise
        said = str(e).splitlines()[0]                           # a DuckDB file that is not there, or is held by another process: one line, no traceback
        if "a database file with version number" in said:
            import duckdb
            said += f" It was written by a newer DuckDB than the one installed ({duckdb.__version__}): upgrade the package, or write the file again with this one"
        elif (held := HELD.search(str(e))) is not None:         # the system's own words are in its language, garbled on some
            who = f" ({PureWindowsPath(held['who']).name}, PID {held['pid']})" if held["pid"] else ""
            said = (f"{said.split(': ')[0]}: {held['file']} is open in another process{who}: close it there (a notebook, a database client, a script still running) "
                    "or give the path of a copy; several processes open one DuckDB file only when all of them only read it")
        print(said, file=sys.stderr)
        return 2


def _demo(argv: list[str]) -> int:
    """`demo`: five traps of a small shop, on stdout; with --write, its model, its data and a script in a folder."""
    from . import demo
    ap = argparse.ArgumentParser(prog="python -m maratus demo", description="A shop made in memory and five questions whose first SQL gives a wrong number.")
    ap.add_argument("--write", metavar="DIR", help="leave the model, the shop as a DuckDB file and a script in this folder, to go on with")
    a = ap.parse_args(argv)
    try:
        if a.write is None:
            sys.stdout.write(demo.text(sys.stdout))
            return 0
        model, data, script = demo.write(Path(a.write))
    except (FileExistsError, RuntimeError) as e:          # a file in the way; DuckDB not installed
        print(f"demo: {e}", file=sys.stderr)
        return 2
    print(f"{model}, {data}, {script}\nnext:\n    python \"{script}\"\n    python -m maratus check \"{model}\" \"{data}\"")
    return 0


def _draft(argv: list[str]) -> int:
    """`draft LOG DATABASE`: the draft model of a query log (docs/design/drafts.md), its controls run on DATABASE; with
    --out, DIR/model.yaml and DIR/report.md, else the model on stdout and the report on stderr. Exit 1 when a control
    differs, 2 when the log cannot be read."""
    from .drafts import LogError, draft
    from .drafts.history import LIMIT
    ap = argparse.ArgumentParser(prog="python -m maratus draft")
    ap.add_argument("files", nargs="+", metavar="[LOG] DATABASE",
                    help="the queries (.jsonl, .ndjson, .json, .csv: QUERY_TEXT/query, USER_NAME/user, ...; or .sql), then the DuckDB file holding "
                         "the tables they read; with --history, the DuckDB file only")
    ap.add_argument("--history", metavar="SOURCE[=CONNECTION]", help="read the log from a database: postgres=CONNINFO, clickhouse=HOST:PORT/DB, "
                                                                    "snowflake=CONNECTION_NAME, duckdb (DATABASE's own QueryLog)")
    ap.add_argument("--since", help="--history: the first day of the log read (YYYY-MM-DD; not for postgres)")
    ap.add_argument("--limit", type=int, default=LIMIT, help=f"--history: the statements read at most ({LIMIT:,} when absent)")
    ap.add_argument("--out", help="the folder to write model.yaml and report.md to")
    ap.add_argument("--dialect", help="the SQL dialect of the log, as sqlglot names it (duckdb for a file, the source's for --history)")
    a = ap.parse_args(argv)
    if len(a.files) != (1 if a.history else 2):
        print(f"draft takes {'DATABASE with --history' if a.history else 'LOG DATABASE'}, not {' '.join(a.files)}", file=sys.stderr)
        return 2
    database = a.files[-1]
    try:
        if a.history:
            log, con, dialect = _history(a.history, database, a.since, a.limit)
            d = draft(log, con, a.dialect or dialect)
        else:
            d = draft(a.files[0], database, a.dialect or "duckdb")
    except (LogError, ValueError) as e:
        print(f"log error: {e}", file=sys.stderr)
        return 2
    if a.out:
        from pathlib import Path
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "model.yaml").write_text(d.yaml(), encoding="utf-8")
        (out / "report.md").write_text(d.report(), encoding="utf-8")
        print(f"{out / 'model.yaml'}, {out / 'report.md'}: {'every control gives its query' + chr(39) + 's numbers' if d.ok else 'a control differs (see the report)'}")
    else:
        sys.stdout.write(d.yaml())
        print(d.report(), file=sys.stderr)
    return 0 if d.ok else 1


HISTORY_DIALECTS = {"postgres": "postgres", "clickhouse": "clickhouse", "snowflake": "snowflake", "duckdb": "duckdb"}


def _history(spec: str, database: str, since: str | None, limit: int) -> tuple[list[dict[str, Any]], Any, str]:
    """`--history SOURCE[=CONNECTION]`: the log read through a connection to SOURCE, the DuckDB connection of the tables
    the queries read, and the log's dialect."""
    import datetime as dt

    from .drafts import read_history
    from .drafts.history import SOURCES
    source, _, where = spec.partition("=")
    if source not in SOURCES:
        raise ValueError(f"--history {spec}: SOURCE is one of {', '.join(SOURCES)}")
    day = dt.date.fromisoformat(since) if since else None
    tables = opened(database)
    log = read_history(tables if source == "duckdb" else _history_connection(source, where), source, since=day, limit=limit)
    return log, tables, HISTORY_DIALECTS[source]


def _history_connection(source: str, where: str) -> Any:
    """The connection a log is read through: psycopg (PostgreSQL), clickhouse-connect, the Snowflake connector (a named
    connection of its connections.toml, so that no secret is on the command line)."""
    if source == "snowflake":
        import importlib
        try:
            connector = importlib.import_module("snowflake.connector")
        except ImportError as e:
            raise SystemExit(f"--history snowflake needs its client: pip install snowflake-connector-python ({e})") from e
        return connector.connect(connection_name=where or None)
    if not where:
        raise ValueError(f"--history {source}: give its connection, {source}=...")
    return _connect(source, where)


def _dbt(argv: list[str]) -> int:
    """`dbt import target/manifest.json`: a draft model from a dbt project, what was not taken as comments at its top and on stderr."""
    from .dbt import from_dbt
    ap = argparse.ArgumentParser(prog="python -m maratus dbt")
    ap.add_argument("action", choices=["import"])
    ap.add_argument("file", help="target/manifest.json of the project, as `dbt parse` writes it; read as a file, nothing of dbt is run")
    ap.add_argument("--out", help="the file to write (stdout when absent)")
    a = ap.parse_args(argv)
    draft = from_dbt(a.file)
    if a.out:
        Path(a.out).write_text(draft.yaml(), encoding="utf-8")
    else:
        sys.stdout.write(draft.yaml())
    for n in draft.notes:
        print(n, file=sys.stderr)
    return 0


def _osi(argv: list[str]) -> int:
    """`osi export MODEL`: the model as an Ossie document (YAML, or JSON), what only the extension holds on stderr;
    `osi import FILE`: the document as a model's YAML, what was not read as comments at its top and on stderr (exit 1
    with --strict when there is any)."""
    from .osi import from_osi, to_osi
    ap = argparse.ArgumentParser(prog="python -m maratus osi")
    ap.add_argument("action", choices=["export", "import"])
    ap.add_argument("file", help="export: the model's YAML file; import: the Ossie document (YAML or JSON)")
    ap.add_argument("--out", help="the file to write (stdout when absent)")
    ap.add_argument("--json", action="store_true", help="export: JSON instead of YAML")
    ap.add_argument("--core", action="store_true", help="import: the core of the document only, not this library's extension")
    ap.add_argument("--date", action="append", metavar="DATASET=COLUMN", help="import: the column that dates the rows of a dataset with metrics")
    ap.add_argument("--strict", action="store_true", help="import: exit 1 when anything was not read or was read differently")
    ap.add_argument("--trust", action="store_true", help="import: run the document's SQL as written and read this library's extension, as a "
                                                       "model file's; without it every expression is checked and a subquery, a table or "
                                                       "file function is refused")
    a = ap.parse_args(argv)
    if a.action == "export":
        exported = to_osi(a.file)
        text, notes = exported.json() + "\n" if a.json else exported.yaml(), exported.notes
    else:
        dates = dict(d.split("=", 1) for d in a.date or [] if "=" in d)
        imported = from_osi(a.file, extension=not a.core, dates=dates, trust=a.trust)
        text, notes = imported.yaml(), imported.notes
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    for n in notes:
        print(n, file=sys.stderr)
    return 1 if a.action == "import" and a.strict and notes else 0


def _asks_help(argv: list[str] | None) -> bool:
    return not {"-h", "--help"}.isdisjoint(sys.argv[1:] if argv is None else argv)


def _main(argv: list[str] | None) -> int:
    ap = argparse.ArgumentParser(prog="python -m maratus", usage="%(prog)s COMMAND [MODEL] [DATABASE] [options]", formatter_class=argparse.RawDescriptionHelpFormatter,
                                 description=START + (plugged.told((*COMMANDS, *WITH_HELP)) if _asks_help(argv) else ""))
    ap.add_argument("command", choices=COMMANDS)
    ap.add_argument("model", nargs="?", help="the model's YAML file (every command but model-schema and skill)")
    ap.add_argument("database", nargs="?", help="a DuckDB file, opened read-only (for writing by materialize when it makes views or tables), or a DuckDB server, quack:HOST:PORT; "
                                                "rollup-sql: the rollup's name; suggest-rollups: the log of requests, JSON Lines")
    ap.add_argument("--only", action="append", help="reconcile, invariants, contracts, materialize: the controls (checks, saved requests) whose name contains "
                                                    "this text; several texts separated by commas, or --only given again: any of them")
    ap.add_argument("--profile", help="the data profile the command `profile` wrote, read instead of the one made at connection")
    ap.add_argument("--request", type=json.loads, help='invariants: keys added to every request, as JSON: {"period": "last 3 months"}; '
                                                       'contracts: the days checked, {"period": "last 90 days"} and as_of; '
                                                       "rows, change-by, mix-rate, drivers, drivers-tree, revision, revision-drivers, nearest, define: the request; "
                                                       "difference, difference-rows: the start request")
    ap.add_argument("--to", type=json.loads, help="difference, difference-rows: the end request, as JSON (absent: the start request's two measures, the first against the second)")
    ap.add_argument("--data", help="model-diff: the DuckDB file the requests run on (without it only their SQL is compared)")
    ap.add_argument("--requests", help="model-diff: a JSON file of requests by name ({\"q14\": {...}}), compared besides the models' saved ones")
    ap.add_argument("--split", choices=["formula", "mix"], help="difference: each part split by the terms of the measure's formula (formula), or the "
                                                              "totals row's parts into mix and rate by the groups of `by` (mix)")
    ap.add_argument("--cell", type=json.loads, help='rows, difference-rows: the cell of the answer, its keys of `by` as JSON: {"country": "DE", "month": "2026-02-01"}')
    ap.add_argument("--measure", help="rows: the measure whose rows are shown (the request's first by default)")
    ap.add_argument("--columns", action="append", help="rows, difference-rows: dimensions shown on each row, separated by commas")
    ap.add_argument("--limit", type=int, help="rows, difference-rows: at most N rows (100 by default); change-by, revision: at most N members (10 by default)")
    ap.add_argument("--dimension", help="change-by: the dimension whose members explain the change; mix-rate: whose groups split it (two separated by a comma: their pairs); "
                                        "revision: whose groups' changes are shown (a calendar key too: day)")
    ap.add_argument("--sent", help="revision, revision-drivers: the moment the number was sent, an ISO date and time (2026-04-02T09:30) or a date "
                                   "(the end of that day): the request as known then against as known now")
    ap.add_argument("--shift", help="change-by, mix-rate, drivers: N,UNIT, the period compared with (-1,year); the span just before by default")
    ap.add_argument("--volume", help="mix-rate, drivers, drivers-tree, revision-drivers: what a sum is a rate of (a measure: visitors), for a sum's volume, mix and rate")
    ap.add_argument("--dimensions", help="drivers, drivers-tree, revision-drivers: the dimensions searched, separated by commas, a pair joined by + (every dimension of the model by default)")
    ap.add_argument("--depth", type=int, help="drivers-tree: the levels of the tree, 1 to 3 (2 by default)")
    ap.add_argument("--branches", type=int, help="drivers-tree: the groups split again under each node, 1 to 5 (2 by default)")
    ap.add_argument("--measures", action="append", help="invariants, contracts: only these measures, separated by commas (or --measures given again)")
    ap.add_argument("--previous", action="append", help="contracts: the last run's report (JSON), whose reported days are checked again; a file not there "
                                                         "yet is a first run; given again, older reports too: the volumes' history (the newest is compared)")
    ap.add_argument("--budget", type=float, help="contracts: seconds; the contracts not started by then are skipped")
    ap.add_argument("--sample", type=int, help='invariants, contracts: "total = groups" by at most N of the dimensions of the model, spread over them '
                                               "(and by every calendar grain), for a big model")
    ap.add_argument("--on", action="append", metavar="DIALECT=CONNECTION",
                    help="reconcile: run the requests on this database (postgres, pg_duckdb: a libpq connection string; clickhouse: "
                         "HOST:PORT/DATABASE; mssql: USER:PASSWORD@HOST:PORT/DATABASE; trino: HOST:PORT/CATALOG/SCHEMA; "
                         "oracle: USER/PASSWORD@HOST:PORT/SERVICE; duckdb: DATABASE itself), the hand-written queries once on DATABASE; may be given again")
    ap.add_argument("--allow-sql", action="store_true", help="mcp: register the tool difference_sql, which takes a query from outside (SQL): "
                    "read through an allow-list, but the connection's tables are then the caller's to name; off by default (docs/design/difference.md)")
    ap.add_argument("--refused", help="mcp: a JSON Lines file every refused request is appended to (what the model could not answer)")
    ap.add_argument("--out", help="profile: the JSON file of the data profile, read first where it is there, so that only the tables changed since are read again; "
                                  "materialize: the folder of the .xlsx and Parquet files (. by default); features, series: the file written, "
                                  ".parquet (the notes in its metadata) or .xlsx; printed without it; contracts: the JSON report (-: on stdout "
                                  "instead of the text); skill: the folder of skills (~/.claude/skills), where measures/SKILL.md is written anew")
    ap.add_argument("--dates", action="append", help="features: the dates the features are computed as of, separated by commas (or --dates given again)")
    ap.add_argument("--snapshots", type=json.loads, help='features: the DuckLake snapshot each date (with --spine, each day before a date of the spine) reads, '
                                                     'as JSON: {"2026-02-28": 41, "2026-03-31": 57}')
    ap.add_argument("--spine", help="features: instead of --dates, a table of DATABASE with an entity's key and the day of its label in "
                                    "each row, as TABLE,KEY,DATE: each entity as of the day before its own date")
    ap.add_argument("--lake", help="features: the DuckLake catalog attached in DATABASE: each date (with --spine, each day before a date of "
                                   "the spine) reads its last snapshot made before the midnight after it")
    ap.add_argument("--answer", action="store_true", help="schema: the schema of an answer instead of a request")
    ap.add_argument("--json", action="store_true", help="nearest: the refusal and the alternatives as JSON")
    ap.add_argument("--as-of", help="rollup-sql: the day the rollup is built as of (today minus the model's as_of_lag when absent)")
    ap.add_argument("--dialect", default="duckdb", help="rollup-sql: the database's SQL: duckdb, postgres, pg_duckdb, clickhouse, mssql, trino, oracle; "
                    "difference-sql: the SQL dialect of the query, as sqlglot names it")
    ap.add_argument("--sql", help="difference-sql: a file holding the query from outside (one SELECT)")
    ap.add_argument("--comment", action="store_true", help="rollup-sql: the statement that writes the day it is built as of into the table's comment")
    ap.add_argument("--month", help="rollup-sql: only this month's rows (2026-03) of a rollup with `partition`")
    ap.add_argument("--max", type=int, help="suggest-rollups: at most N rollups; narrower ones are folded into wider ones first")
    ap.add_argument("--host", default="127.0.0.1", help="serve: the address to listen on (127.0.0.1; another one needs --allow-remote and a password)")
    ap.add_argument("--port", type=int, default=15432, help="serve: the port (15432, as Cube's SQL API)")
    ap.add_argument("--allow-remote", action="store_true", help="serve: listen on an address other machines reach (there is no TLS)")
    ap.add_argument("--password-env", metavar="VAR", help="serve: the environment variable that holds the password clients must give")
    ap.add_argument("--user", help="serve: the only user name accepted (any when absent)")
    a = ap.parse_args(argv)
    if a.command == "model-schema":
        from .model_schema import FILE
        print(FILE.read_text(encoding="utf-8"), end="")
        return 0
    if a.command == "skill":
        return _skill(a.out)
    if a.model is None:
        ap.error(f"{a.command} needs MODEL, the model's YAML file" + (" (or the name of a pack)" if a.command == "pack" else ""))
    if a.command == "pack":               # a pack's (a model file's) tables and columns, as a map to fill in
        from .extend import skeleton
        print(skeleton(a.model), end="")
        return 0
    if a.command == "schema":
        schema = answer_schema() if a.answer else Engine.from_file(a.model).request_schema()
        print(json.dumps(schema, ensure_ascii=False, indent=2))
        return 0
    if a.command == "describe":           # the model as markdown, for an assistant's system prompt
        print(Engine.from_file(a.model).describe(), end="")
        return 0
    if a.command == "nearest":            # why a request is refused, and the nearest requests the model answers; nothing is run
        if not isinstance(a.request, dict):
            raise QueryError("nearest needs --request, the request as JSON")
        found = Engine.from_file(a.model).nearest(a.request)
        print(json.dumps(found.as_dict(), ensure_ascii=False, indent=2, default=str) if a.json else found)
        return 1 if found.refused else 0
    if a.command == "define":             # the request's definitions as entries for the model, for a person to add
        if not isinstance(a.request, dict):
            raise QueryError("define needs --request, the request with `define` as JSON")
        print(Engine.from_file(a.model).define_yaml(a.request), end="")
        return 0
    if a.command == "profile":            # the costly checks, run in the pipeline, written to a file a server reads
        return _profile(a)
    if a.command == "materialize":
        return _materialize(a)
    if a.command == "model-diff":         # which requests change from one model to another, by how much and why
        return _model_diff(a)
    if a.command == "rollup-sql":         # the SELECT that fills a rollup, for dbt, an orchestrator or a script to run
        if a.database is None:
            ap.error("rollup-sql needs NAME, a rollup of the model")
        engine = Engine.from_file(a.model, dialect=a.dialect)
        print(engine.rollup_comment_sql(a.database, a.as_of) if a.comment else engine.rollup_sql(a.database, a.as_of, a.month))
        return 0
    if a.command == "suggest-rollups":    # the rollups that would answer the logged requests, as the model declares them
        if a.database is None:
            ap.error("suggest-rollups needs LOG, a file of requests (JSON Lines)")
        from .model import load
        from .suggest import read_log, suggest_rollups
        print(suggest_rollups(load(a.model), read_log(a.database), a.max), end="")
        return 0
    engine = Engine.from_file(a.model, con=a.database, profile=load_profile(a.profile) if a.profile else None)
    try:
        return _on_engine(engine, a)
    finally:
        if a.database is not None:       # else the file stays open until the engine is collected, and nobody opens it with other settings
            engine.con.close()


def _skill(out: str | None) -> int:
    """The skill that teaches an assistant to ask the MCP server: printed, or written into a folder of skills."""
    text = (Path(__file__).parent / "skills" / "measures" / "SKILL.md").read_text(encoding="utf-8")
    if out is None:
        print(text, end="")
        return 0
    file = Path(out).expanduser() / "measures" / "SKILL.md"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    print(file)
    return 0


def _on_engine(engine: Engine, a: argparse.Namespace) -> int:
    """The commands that ask an engine, over the database when one is given."""
    if a.command == "check" and a.database is None:       # loading has checked the model; there is no table to hold it against
        print(f"{a.model}: the model loads; no DATABASE was given, so its tables, columns and SQL expressions were not looked at")
        return 0
    if a.command == "serve":
        return _serve(engine, a)
    if a.command == "mcp":
        from .mcp_server import server
        server(engine, refused=a.refused, allow_sql=a.allow_sql).run("stdio")
        return 0
    if a.command in ("rows", "change-by", "difference", "difference-rows", "difference-sql", "mix-rate", "drivers", "drivers-tree", "revision", "revision-drivers"):
        return _drill(engine, a)
    if a.command in ("features", "series"):
        return _features(engine, a)
    if a.command == "reconcile" and a.on:
        return _reconcile_on(engine, a.on, texts(a.only))
    if a.command == "contracts":
        return _contracts(engine, a)
    report: Report | Reconciliation
    if a.command == "invariants":
        report = engine.invariants(request=a.request, only=texts(a.only), measures=texts(a.measures), sample=a.sample)
    else:
        report = engine.check() if a.command == "check" else engine.reconcile(only=texts(a.only))
    print(report)
    return 0 if report.ok else 1


def _contracts(engine: Engine, a: argparse.Namespace) -> int:
    """The contracts: the text on stdout, the JSON report in --out (on stdout instead with -); exit 1 when one fails."""
    report = engine.contracts(request=a.request, previous=a.previous, only=texts(a.only), measures=texts(a.measures), sample=a.sample, budget=a.budget)
    if a.out == "-":
        print(report.json())
    else:
        print(report)
    if a.out and a.out != "-":
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(report.json() + "\n")
    return 0 if report.ok else 1


def _serve(engine: Engine, a: argparse.Namespace) -> int:
    """The PostgreSQL endpoint until interrupted (Ctrl+C)."""
    import os

    from .pgwire import serve
    password = None
    if a.password_env:
        password = os.environ.get(a.password_env)
        if not password:
            print(f"--password-env {a.password_env}: the environment variable is not set", file=sys.stderr)
            return 2
    if a.request is not None and not isinstance(a.request, dict):
        raise QueryError('--request: keys added to every request, as JSON: {"as_of": "2026-03-31"}')

    def ready(port: int) -> None:
        print(f"listening on {a.host}:{port}: the table {engine.model.name} in schema public, any database name"
              f"{', a password' if password else ', no password'}; Ctrl+C stops", flush=True)
    try:
        serve(engine, a.host, a.port, password, a.user, a.allow_remote, a.request, ready)
    except ValueError as e:
        print(f"serve: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        pass
    return 0


def _model_diff(a: argparse.Namespace) -> int:
    """MODEL is the model before, DATABASE the model after; --data the data. Exit 1 when a number (a statement) changed."""
    if a.database is None:
        raise QueryError("model-diff needs AFTER, the model file after the change: model-diff BEFORE AFTER [--data DB]")
    from pathlib import Path
    requests = json.loads(Path(a.requests).read_text(encoding="utf-8")) if a.requests else None
    found = model_diff(a.model, a.database, a.data, requests)
    print(json.dumps(found.to_dict(), ensure_ascii=False, indent=2, default=str) if a.json else found.text(), end="" if not a.json else "\n")
    return 1 if found.changed else 0


def _drill(engine: Engine, a: argparse.Namespace) -> int:
    """The rows behind a cell, the members that explain a change, the difference between two requests, a change split into mix
    and rate, or the dimensions that explain it, printed as a table with their notes."""
    if a.command == "difference-sql":
        if not a.sql:
            raise QueryError("difference-sql needs --sql, a file holding the query from outside")
        from pathlib import Path
        result = engine.difference_sql(Path(a.sql).read_text(encoding="utf-8"), a.request, dialect=a.dialect or "duckdb")
        result.show(max_rows=None)
        return 0
    if not isinstance(a.request, dict):
        raise QueryError(f"{a.command} needs --request, the request as JSON")
    if a.command == "difference":
        result = engine.difference(a.request, a.to, split=a.split)
    elif a.command == "difference-rows":
        result = engine.difference_rows(a.request, a.to, a.cell, texts(a.columns) or (), a.limit or 100)
    elif a.command == "rows":
        if not isinstance(a.cell, dict):
            raise QueryError('rows needs --cell, the keys of the cell as JSON: {"country": "DE"}')
        result = engine.rows(a.request, a.cell, a.measure, texts(a.columns), a.limit or 100)
    elif a.command in ("revision", "revision-drivers"):
        if not a.sent:
            raise QueryError(f"{a.command} needs --sent, the moment the number was sent (2026-04-02T09:30, or a date)")
        if a.command == "revision":
            result = engine.revision(a.request, a.sent, a.dimension, a.limit or 10)
        else:
            result = engine.revision_drivers(a.request, a.sent, a.volume, _dimensions_arg(a.dimensions))
    elif a.command in ("drivers", "drivers-tree"):
        dims = _dimensions_arg(a.dimensions)
        if a.command == "drivers":
            result = engine.drivers(a.request, _shift_arg(a.shift), a.volume, dims)
        else:
            result = engine.drivers_tree(a.request, _shift_arg(a.shift), a.volume, dims, a.depth or DEPTH, a.branches or BRANCHES)
    else:
        if not a.dimension:
            raise QueryError(f"{a.command} needs --dimension, the dimension whose groups explain the change")
        if a.command == "mix-rate":
            result = engine.mix_rate(a.request, a.dimension.split(",") if "," in a.dimension else a.dimension, _shift_arg(a.shift), a.volume)
        else:
            result = engine.change_by(a.request, a.dimension, _shift_arg(a.shift), a.limit or 10)
    result.show(max_rows=None)
    return 0


def _dimensions_arg(text: str | None) -> list[str | list[str]] | None:
    """--dimensions A,B+C,D: the candidates, a pair joined by +."""
    if not text:
        return None
    return [d.split("+") if "+" in d else d for d in (x.strip() for x in text.split(",")) if d]


def _shift_arg(text: str | None) -> tuple[int, str] | None:
    """--shift N,UNIT as [n, unit]."""
    if not text:
        return None
    n, _, unit = text.partition(",")
    try:
        return int(n), unit.strip()
    except ValueError as e:
        raise QueryError("--shift: N,UNIT, a whole number and a unit (-1,year)") from e


def _features(engine: Engine, a: argparse.Namespace) -> int:
    """A feature table (the request as of each date) or the request's series, printed or written to --out."""
    if not isinstance(a.request, dict):
        raise QueryError(f"{a.command} needs --request, the request as JSON")
    if a.command == "series":
        result = engine.series(a.request)
    elif a.spine:
        names = a.spine.split(",")
        if len(names) != 3 or a.dates:
            raise QueryError("features --spine TABLE,KEY,DATE: a table, its key column and its date column, without --dates (each row has its own)")
        if a.lake and a.snapshots:
            raise QueryError("features: --lake finds the snapshots in the catalog; give --lake or --snapshots, not both")
        result = engine.features(a.request, spine=SpineTable(*names), snapshots=a.snapshots, lake=a.lake)
    else:
        dates = texts(a.dates)
        if not dates:
            raise QueryError("features needs --dates, the dates the features are computed as of: 2026-02-28,2026-03-31 (or --spine)")
        snapshots = engine.lake_snapshots(a.lake, dates) if a.lake else a.snapshots
        result = engine.features(a.request, dates, snapshots)
    if a.out is None:
        result.show(max_rows=None)
        return 0
    (result.to_xlsx if a.out.lower().endswith(".xlsx") else result.to_parquet)(a.out)
    print(f"{a.out}: {len(result)} rows", *(f"  note: {n}" for n in result.notes), sep="\n")
    return 0


def _reconcile_on(reference: Engine, specs: list[str], only: list[str] | None) -> int:
    """The controls with their queries run once on the reference DuckDB, each request on every database named: a line
    per control and database as each is known; 1 when one differs."""
    targets = {}
    for spec in specs:
        name, _, where = spec.partition("=")
        if name not in DIALECTS:
            raise QueryError(f"--on {spec}: expected DIALECT=CONNECTION, DIALECT one of {', '.join(DIALECTS)}")
        targets[name] = (Engine(reference.model, reference.tables, dialect=name), reference.con if name == "duckdb" else _connect(name, where))
    names = [c for c in reference.model.controls if is_chosen(c, only)]
    if not names:
        print("the model has no controls")
        return 0
    width, ok = max(map(len, names)), True
    for name, outcome in reference.reconcile_on(targets, only):
        ok &= outcome.ok
        print(*lines(outcome, width, where=f"{name:<11}"), sep="\n", flush=True)
    return 0 if ok else 1


def _connect(dialect: str, where: str) -> Any:
    """A connection to a database the engine's statements run on: psycopg 3 for PostgreSQL (autocommit), a
    clickhouse-connect client for ClickHouse (HOST:PORT/DATABASE), pymssql for SQL Server (USER:PASSWORD@HOST:PORT/DATABASE),
    Trino's DB-API (HOST:PORT/CATALOG/SCHEMA), python-oracledb for Oracle (USER/PASSWORD@HOST:PORT/SERVICE)."""
    try:
        if dialect in ("postgres", "pg_duckdb"):
            import psycopg
            return psycopg.connect(where, autocommit=True)
        if dialect == "mssql":
            import pymssql
            login, _, server = where.rpartition("@")
            user, _, password = login.partition(":")
            address, _, database = server.partition("/")
            host, _, port = address.partition(":")
            return pymssql.connect(server=host or "localhost", port=port or "1433", user=user, password=password, database=database, autocommit=True)
        if dialect == "trino":
            import trino
            host, _, rest = where.partition(":")
            port, _, path = rest.partition("/")
            catalog, _, schema = path.partition("/")
            return trino.dbapi.connect(host=host or "localhost", port=int(port or 8080), user="maratus",
                                       catalog=catalog or None, schema=schema or None)
        if dialect == "oracle":
            import oracledb
            return oracledb.connect(dsn=where)
        import clickhouse_connect
        host, _, rest = where.partition(":")
        port, _, database = rest.partition("/")
        return clickhouse_connect.get_client(host=host or "localhost", port=int(port or 8123), database=database or "default",
                                             settings={"max_query_size": 4_000_000})   # the largest requests pass 256 KiB
    except ImportError as e:
        raise SystemExit(f"--on {dialect} needs its client: pip install psycopg[binary] clickhouse-connect pymssql trino oracledb ({e})") from e


def _profile(a: argparse.Namespace) -> int:
    """`profile MODEL DATABASE [--out FILE]`: every check of the data profile without a budget, rows repeated whole too;
    FILE, when there, lends its results for the tables that have not changed, and is written again."""
    if a.database is None:
        print("profile needs DATABASE: the DuckDB file the checks read")
        return 2
    con = opened(a.database)
    try:
        engine = Engine.from_file(a.model, con=con, check_keys=False)
        previous = load_profile(a.out) if a.out and Path(a.out).exists() else None
        found = engine.read_profile(full=True, previous=previous)
    finally:
        con.close()
    if a.out:
        save_profile(found, a.out)
    print(describe_profile(found))
    return 0


def _materialize(a: argparse.Namespace) -> int:
    """The saved requests: views and tables in the DuckDB file (opened for writing only then), files in --out."""
    from .model import load
    model = load(a.model)
    only = texts(a.only)
    chosen = [s for s in model.saved.values() if is_chosen(s.name, only)]
    if not chosen:
        print("nothing to write: the model has no saved requests" + (f" with {', '.join(only)!r} in the name" if only else ""))
        return 1
    if a.database is None:
        print("materialize needs DATABASE: the DuckDB file the requests read (and where views and tables go)")
        return 2
    con = opened(a.database, read_only=all(s.kind in ("xlsx", "parquet") for s in chosen))
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
    try:
        for line in Engine(model, con=con).materialize(out=a.out or ".", only=only):
            print(line)
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

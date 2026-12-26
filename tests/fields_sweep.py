"""The questions of analysts (bench/<field>/check.py: public datasets, twenty questions each) asked on a live database and on DuckDB
over the same rows, and the two answers compared: rows, columns, refusals and the codes of the notes. check.py compares DuckDB with SQL by hand.

    python tests/fields_sweep.py trino saas taxi --data ../data --work ../work     # these fields; without a name all of them
    python tests/fields_sweep.py trino saas --data ... --work ... --ask q07          # one question again, equal before or not
    python tests/fields_sweep.py trino --work ... --report                           # the table of what was asked so far

    python tests/fields_sweep.py duckdb --work ...                                   # the answers of the DuckDB on the path, kept under its version; when those of
    PYTHONPATH=OLDER python tests/fields_sweep.py duckdb --work ... --against 2.0.1  # another version are there, compared with them

A field's tables are cut once into <work>/<field>.duckdb (CUT below: whole while small, else the rows of a sample of the entity's keys in every
table that has them, so that joins find their rows; only the columns the model names), loaded in the types people use in that database (KINDS), and
stay there for the next run (`--load` loads them again). Each answer is a line of <work>/<database>_<field>.jsonl; what was equal is not asked again
(`--all` asks everything). One process, one statement at a time: a statement is cut after MARATUS_QUERY_TIMEOUT seconds (120 here).
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import importlib.util
import json
import os
import re
import sys
import time
import traceback
import warnings
from decimal import Decimal
from pathlib import Path
from typing import Any

os.environ.setdefault("MARATUS_QUERY_TIMEOUT", "120")
from explain_sweep import PLAIN, ROOT, plain, unlike

# table -> which of its rows are kept; a table not named is whole. hash(x) % n = 0 keeps one key of n, and every row of it.
CUT: dict[str, dict[str, str]] = {
    "finance": {"expense": "hash(agency_number, unit_appropriation_number) % 60 = 0 OR agency_number IN (SELECT agency_number FROM expense GROUP BY 1 HAVING count(*) < 1500)", "revbudget": "hash(revenue_class_code) % 3 = 0"},
    "games": {t: "hash(pid) % 40 = 0" + (" AND hash(pid, Time_utc) % 20 = 0" if t in ("game_saved", "subtask_completed", "update_current_state") else "") for t in (
        "demographics", "exited_game", "game_saved", "item_purchased", "job_completed", "job_exited", "job_resumed", "job_started", "mood_reported", "player_logged_in",
        "study_prompt_answered", "study_reward_claimed", "study_reward_unlocked", "subtask_completed", "task_completed", "update_current_state")},
    "logistics": {"flights_2023": "hash(Tail_Number) % 500 = 0", "flights_2024": "hash(Tail_Number) % 500 = 0 OR FlightDate = DATE '2024-07-16'"},
    "saas": {"organizations": "hash(organization_id) % 5 = 0", "users": "hash(organization_id) % 5 = 0", "subscriptions": "hash(organization_id) % 5 = 0",
             "usage_events": "hash(organization_id) % 5 = 0", "invoices": "subscription_id IN (SELECT subscription_id FROM subscriptions WHERE hash(organization_id) % 5 = 0)"},
    "schools": {"attendance_2015_2018": "hash(school) % 40 = 0", "attendance_2018_2019": "hash(school_dbn) % 40 = 0", "math_2013_2023": "hash(geographic_division) % 40 = 0 OR report_category IN ('Citywide', 'Borough')",
                "ela_2013_2023": "hash(geographic_subdivision) % 40 = 0 OR report_category IN ('Citywide', 'Borough')", **dict.fromkeys(("demographics_2011_2016", "demographics_2013_2018", "demographics_2017_2022"), "hash(dbn) % 4 = 0")},
    "sensors": {"turbine_data": "hash(ts) % 40 = 0 OR ts::DATE BETWEEN '2021-08-08' AND '2021-08-16' OR ts::DATE BETWEEN '2022-03-13' AND '2022-03-21' OR ts::DATE BETWEEN '2022-12-12' AND '2022-12-15'",
                "grid_meter": "hash(ts) % 40 = 0 OR ts::DATE BETWEEN '2022-03-13' AND '2022-03-21'",
                "status": "hash(turbine, ts_start) % 40 = 0 OR status <> 'Informational'"},
    "staff": {"employment": "hash(t) % 800 = 0", "accessions": "hash(t) % 30 = 0", "separations": "hash(t) % 40 = 0"},
    "support": {"incident_event_log": "hash(number) % 4 = 0"},
    "survey": {"puf": "hash(SCRAM) % 120 = 0"},
    "taxi": {"yellow_trips": "hash(t) % 600 = 0", "green_trips": "hash(t) % 8 = 0", "fhvhv_trips": "hash(t) % 2000 = 0"},
}
# what people declare a column there: small a small number, code a text of one length, text any other, seconds and millis a time without fractions of one, money an amount in cents
KINDS: dict[str, dict[str, str]] = {
    "trino": {"small": "SMALLINT", "code": "CHAR({n})", "text": "VARCHAR({n})", "seconds": "TIMESTAMP(0)", "millis": "TIMESTAMP(3)", "money": "DECIMAL(20, 6)"},
    "mssql": {"small": "SMALLINT", "code": "CHAR({n})", "text": "NVARCHAR({n})", "seconds": "DATETIME2(0)", "millis": "DATETIME", "money": "MONEY"},
    "oracle": {"small": "NUMBER(5)", "code": "CHAR({n} CHAR)", "text": "VARCHAR2({n} CHAR)", "seconds": "DATE", "millis": "TIMESTAMP(3)", "money": "NUMBER"},
    "postgres": {"small": "SMALLINT", "code": "CHAR({n})", "text": "VARCHAR({n})", "seconds": "TIMESTAMP(0)", "millis": "TIMESTAMP(3)", "money": "NUMERIC"},
    "pg_duckdb": {"small": "SMALLINT", "code": "CHAR({n})", "text": "VARCHAR({n})", "seconds": "TIMESTAMP(0)", "millis": "TIMESTAMP(3)", "money": "NUMERIC(20, 6)"},
    "clickhouse": {"small": "Int16", "code": "FixedString({n})", "text": "LowCardinality(String)", "seconds": "DateTime('UTC')", "millis": "DateTime64(3, 'UTC')", "money": "Decimal(18, 2)"},
}

# the notes that may differ, each with the cause it was seen to have (docs/reference.md); the line of a question shows their text
UNCOUNTED = {"EMPTY_SKIPPED", "ORPHAN_ROWS"}            # counted inside the statement by DuckDB and the databases of COUNTS alone, Oracle not beside total rows
COUNTS = ("duckdb", "postgres", "pg_duckdb", "oracle")
_NOBODY = {"ORPHANS_NOT_COUNTED", "MISSING_CODES"}      # said where nothing is counted: that nobody did, and which codes are read as empty
SAID = {"trino": _NOBODY, "clickhouse": _NOBODY, "mssql": _NOBODY | {"CASE_IGNORED"},          # the usual collation of SQL Server is blind to case, and the answer says so
        "oracle": {"MISSING_CODES", "HOUR_OF_DATE"}}                                           # a DATE of Oracle holds a time or not


# ---- the questions and their tables ----------------------------------------------------------------------------------

def check_of(field: str) -> Any:
    """bench/<field>/check.py as a module, its folder first on the path (hand, common_engine are its neighbours)."""
    here = ROOT / "bench" / field
    sys.path.insert(0, str(here))
    for name in ("hand", "common_engine", "questions_requests"):
        sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location(f"check_{field}", here / "check.py")
    module = importlib.util.module_from_spec(spec)      # type: ignore[arg-type]
    sys.modules[spec.name] = module                     # type: ignore[union-attr]  (its dataclasses look themselves up)
    spec.loader.exec_module(module)                     # type: ignore[union-attr]
    return module


def questions(field: str, check: Any) -> dict[str, tuple[str, dict[str, Any]]]:
    """Question -> (model file, request), as check.py asks it; a question of several requests as q07, q07.2 ..."""
    if field == "schools":
        from questions_requests import QUESTIONS
        found = {n: q.request for n, q in QUESTIONS.items()}
    else:
        asked = check.requests() if field == "survey" else getattr(check, "REQUESTS", None) or check.QUESTIONS
        found = {n: q[0] if isinstance(q, tuple) else q.request if hasattr(q, "request") else q.get("request", q) for n, q in asked.items()}
    out = {}
    for name, request in sorted(found.items()):
        for i, one in enumerate(request if isinstance(request, list) else [request], 1):
            if one is not None:
                model = getattr(check.QUESTIONS[name], "model", "model.yaml") if field == "logistics" else "model.yaml"
                out[name if i == 1 else f"{name}.{i}"] = (model, check.request_of(one) if field == "finance" else one)
    return out


def cut(field: str, check: Any, data: Path, file: Path) -> None:
    """The tables the field's model names, cut, in a DuckDB file of their own."""
    import duckdb
    parquet = next(p for p in (data / field / "parquet", data / field) if list(p.glob("*.parquet"))).as_posix()
    part = file.with_suffix(".part")
    part.unlink(missing_ok=True)
    con = duckdb.connect(str(part))
    con.execute(f"SET memory_limit = '2GB'; SET temp_directory = '{file.parent.as_posix()}/spill'; SET preserve_insertion_order = false; CREATE SCHEMA src; USE src")
    if field in ("finance", "sensors"):
        con.execute((ROOT / "bench/finance/views.sql").read_text(encoding="utf-8").replace("{data}", parquet)) if field == "finance" else check.make_views(con, parquet)
    elif field == "survey":
        con.execute(f"CREATE VIEW puf AS SELECT * FROM read_parquet('{parquet}/pulse_puf.parquet') AS p JOIN read_parquet('{parquet}/pulse_repwgt.parquet') AS r USING (SCRAM, WEEK)")
    else:
        for f in sorted(Path(parquet).glob("*.parquet")):
            con.execute(f"CREATE VIEW \"{f.stem}\" AS SELECT * FROM read_parquet('{f.as_posix()}')")
    if field == "logistics":
        con.execute("CREATE VIEW airports AS " + (ROOT / "bench/logistics/airports.sql").read_text(encoding="utf-8"))
    said = " ".join(p.read_text(encoding="utf-8") for p in (ROOT / "bench" / field).glob("model*.yaml"))
    words = {w.lower() for w in re.findall(r"\w+", said)}
    for (name,) in con.execute("SELECT view_name FROM duckdb_views() WHERE schema_name = 'src' AND NOT internal ORDER BY 1").fetchall():
        if name.lower() not in words:
            continue
        shown = []
        for column, kind in [r[:2] for r in con.execute(f'DESCRIBE src."{name}"').fetchall()]:
            if column.lower() in words or re.fullmatch(r"[PH]WEIGHT\d+", column):
                scale = re.fullmatch(r"DECIMAL\(\d+,(\d+)\)", kind)
                to = kind if kind in PLAIN else f"DECIMAL(18,{scale[1]})" if scale else "BIGINT" if "INT" in kind else "TIMESTAMP" if kind.startswith("TIMESTAMP") else "VARCHAR"
                shown.append(f'CAST("{column}" AS {to}) AS "{column}"')
        con.execute(f'CREATE TABLE main."{name}" AS SELECT {", ".join(shown)} FROM src."{name}" AS t WHERE {CUT[field].get(name, "true")}')
    con.execute("USE main; DROP SCHEMA src CASCADE; CHECKPOINT")
    print(f"{field}: " + ", ".join(f"{t} {n}" for t, n in con.execute("SELECT table_name, estimated_size FROM duckdb_tables() ORDER BY 1").fetchall()), flush=True)
    con.close()
    part.rename(file)


def types_of(duck: Any, dialect: str, tables: list[str]) -> dict[str, dict[str, str]]:
    """table -> column -> the type people would give it there, when it is another than the tests' own (backends.py)."""
    out: dict[str, dict[str, str]] = {}
    for t in tables:
        out[t] = {}
        for column, kind in [r[:2] for r in duck.execute(f'DESCRIBE "{t}"').fetchall()]:
            c, what, n = f'"{column}"', None, 0
            one = duck.execute
            match kind:
                case "INTEGER" | "BIGINT" if not column.lower().endswith("id") and one(f'SELECT max(abs({c})) < 32000 FROM "{t}"').fetchone()[0]:
                    what = "small"
                case "VARCHAR":
                    low, n, distinct = one(f'SELECT min(length({c})), max(length({c})), count(DISTINCT {c}) FROM "{t}"').fetchone()
                    n = n or 1
                    what = "code" if low == n <= 3 and one(f"SELECT max(strlen({c})) = {n} FROM \"{t}\"").fetchone()[0] else "text"
                    n = n if what == "code" else max(80, n)
                    if dialect == "clickhouse" and what == "text" and distinct > 1000:
                        what = None
                case "TIMESTAMP":
                    what = next((w for w in ("second", "millisecond") if not one(f"SELECT count(*) FROM \"{t}\" WHERE {c} <> date_trunc('{w}', {c})").fetchone()[0]), None)
                    what = {"second": "seconds", "millisecond": "millis"}.get(what or "")
                case "DOUBLE" | "DECIMAL(18,2)" if one(f'SELECT max(abs({c})) < 1e9 AND bool_and({c} = round({c}, 2)) AND NOT bool_and({c} = round({c}, 0)) FROM "{t}"').fetchone()[0]:
                    what = "money"
            if what is not None:
                out[t][column] = KINDS[dialect][what].format(n=n)
    return out


# ---- one field on one database ---------------------------------------------------------------------------------------

def answered(engine: Any, request: dict[str, Any]) -> dict[str, Any]:
    from maratus import ModelError, QueryError
    t = time.perf_counter()
    try:
        r = engine.run(request)
        out = {"columns": list(r.columns), "rows": [tuple(x) for x in r.rows], "notes": sorted({getattr(n, "code", str(n)) for n in r.notes}), "sql": r.sql,
               "said": {getattr(n, "code", ""): str(n) for n in r.notes}}
    except (ModelError, QueryError) as e:
        out = {"refused": f"{type(e).__name__}: {e}"}
    except Exception as e:  # noqa: BLE001  (whatever the database says is what is looked for)
        cause = e.__cause__ or e
        out = {"error": f"{type(cause).__name__}: {cause}", "trace": traceback.format_exc()[-1500:]}
    return out | {"seconds": round(time.perf_counter() - t, 1)}


def compared(got: dict[str, Any], want: dict[str, Any], dialect: str) -> tuple[str, str]:
    if "error" in got or "error" in want:
        return "error", got.get("error") or f"DuckDB: {want['error']}"
    if "refused" in got or "refused" in want:
        if "refused" in got and "refused" in want:
            return "error", f"both refuse: {got['refused']}"            # every question of the fields was answered once
        return "differs", f"refused: {got.get('refused', 'no')} | DuckDB: {want.get('refused', 'no')}"
    if got["columns"] != want["columns"]:
        return "differs", f"columns {got['columns']} | DuckDB {want['columns']}"
    if dialect == "oracle":                 # its '' is NULL
        want = want | {"rows": [tuple(None if v == "" else v for v in r) for r in want["rows"]]}
    if (how := unlike(got["rows"], want["rows"])) is not None:
        return "differs", how
    there, here = set(got["notes"]) - set(want["notes"]), set(want["notes"]) - set(got["notes"])
    known = {c for c in there if c in SAID.get(dialect, ())} | {c for c in here if c in UNCOUNTED and (
        dialect not in COUNTS or dialect == "oracle" and any(x.startswith("is_total") for x in got["columns"]))}
    if there | here != known:
        return "differs", f"notes only there {sorted(there)}, only DuckDB {sorted(here)}"
    excused = [f"{c} {'there' if c in there else 'in DuckDB'}: {(got if c in there else want)['said'][c][:160]}" for c in sorted(known)]
    order = [list(map(near, r)) for r in got["rows"]] == [list(map(near, r)) for r in want["rows"]]
    return "equal", "; ".join([*excused, *([] if order else ["rows in another order"])])


def near(v: Any) -> Any:
    v = plain(v)
    return f"{v:.7g}" if isinstance(v, int | float) else v


def text(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v.isoformat() if isinstance(v, dt.date) else str(v)


def sweep(field: str, dialect: str, data: Path, work: Path, ask: list[str], everything: bool, load: bool) -> None:
    import duckdb

    from maratus import Engine
    check = check_of(field)
    file, lines = work / f"{field}.duckdb", work / f"{dialect}_{field}.jsonl"
    if not file.exists():
        cut(field, check, data, file)
    asked = questions(field, check)
    told = last(lines)
    left = [q for q in asked if (q.split(".")[0] in ask or q in ask if ask else everything or told.get(q, {}).get("verdict") != "equal")]
    if not left:
        return print(f"{field}: all {len(asked)} equal")
    os.environ["MARATUS_TEST_PREFIX"], os.environ["MARATUS_REQUIRE"] = f"fields_{field}_", dialect
    import backends
    db = importlib.reload(backends).connect(dialect)
    if db is None:
        raise SystemExit(f"{dialect} is not reachable")
    duck = duckdb.connect(str(file), read_only=True)
    duck.execute("SET memory_limit = '2GB'; SET threads = 4")
    tables = [r[0] for r in duck.execute("SELECT table_name FROM duckdb_tables() ORDER BY 1").fetchall()]
    if load or not loaded(db, duck, tables):
        t = time.perf_counter()
        db.load(duck, tables, types_of(duck, dialect, tables))
        print(f"{field}: loaded into {dialect} in {time.perf_counter() - t:.0f} s", flush=True)
    engines: dict[tuple[str, str], Any] = {}
    for q in left:
        model, request = asked[q]
        for name, con in (("duckdb", duck), (dialect, getattr(db, "con", None) or db.client)):
            if (model, name) not in engines:
                with warnings.catch_warnings(record=True) as heard:
                    warnings.simplefilter("always")
                    engines[model, name] = Engine.from_file(ROOT / "bench" / field / model, con=con, dialect=name, profile_seconds=600)    # every check, so that the notes are the same
                for w in heard:
                    print(f"   {name}, {model}: {str(w.message)[:1500]}")
        want, got = answered(engines[model, "duckdb"], request), answered(engines[model, dialect], request)
        verdict, how = compared(got, want, dialect)
        print(f"{field} {q}: {verdict}, {len(got.get('rows', []))} rows, {got['seconds']} s (DuckDB {want['seconds']}) {how.splitlines()[0][:600] if how else ''}", flush=True)
        with lines.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"question": q, "verdict": verdict, "how": how, "seconds": got["seconds"], "rows": len(got.get("rows", [])), "request": request,
                                "sql": got.get("sql"), "trace": got.get("trace")}, default=text) + "\n")


def by_version(field: str, work: Path, against: str | None) -> None:
    """The questions on the DuckDB of this process, over the cut tables as Parquet files (a version reads no database file of a newer one)."""
    import pickle

    import duckdb

    from maratus import Engine
    asked, folder = questions(field, check_of(field)), work / "parquet" / field
    if not folder.exists():
        folder.mkdir(parents=True)
        with duckdb.connect(str(work / f"{field}.duckdb"), read_only=True) as old:
            for (t,) in old.execute("SELECT table_name FROM duckdb_tables()").fetchall():
                old.execute(f"COPY \"{t}\" TO '{(folder / t).as_posix()}.parquet'")
    con = duckdb.connect()
    con.execute("SET memory_limit = '2GB'; SET threads = 2")
    for file in sorted(folder.glob("*.parquet")):
        con.execute(f"CREATE TABLE \"{file.stem}\" AS SELECT * FROM read_parquet('{file.as_posix()}')")
    engines: dict[str, Any] = {}
    out: dict[str, dict[str, Any]] = {}
    for q, (model, request) in asked.items():
        if model not in engines:
            with warnings.catch_warnings(record=True) as heard:
                warnings.simplefilter("always")
                engines[model] = Engine.from_file(ROOT / "bench" / field / model, con=con, profile_seconds=600)
            for w in heard:
                print(f"   {duckdb.__version__}, {model}: {str(w.message)[:1500]}")
        out[q] = answered(engines[model], request)
    (work / f"duckdb-{duckdb.__version__}_{field}.pickle").write_bytes(pickle.dumps(out))
    if against is None or against == duckdb.__version__:
        return print(f"{field}: {len(out)} answers of DuckDB {duckdb.__version__}, {sum('rows' in a for a in out.values())} with rows")
    wanted = pickle.loads((work / f"duckdb-{against}_{field}.pickle").read_bytes())
    with (work / f"duckdb-{duckdb.__version__}_{field}.jsonl").open("w", encoding="utf-8") as f:
        for q, got in out.items():
            verdict, how = compared(got, wanted[q], "duckdb")
            if verdict != "equal" or how:
                print(f"{field} {q}: {verdict}, {got['seconds']} s ({against}: {wanted[q]['seconds']}) {how.splitlines()[0][:600]}", flush=True)
            f.write(json.dumps({"question": q, "verdict": verdict, "how": how, "seconds": got["seconds"], "request": asked[q][1], "sql": got.get("sql"), "trace": got.get("trace")}, default=text) + "\n")


def loaded(db: Any, duck: Any, tables: list[str]) -> bool:
    try:
        return all(db.query(f"SELECT count(*) FROM {t}")[0][0] == duck.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables)
    except Exception:  # noqa: BLE001  (a table that is not there yet)
        return False


def last(lines: Path) -> dict[str, dict[str, Any]]:
    """The latest line of each question."""
    return {r["question"]: r for r in map(json.loads, lines.read_text(encoding="utf-8").splitlines())} if lines.exists() else {}


def report(work: Path, dialects: list[str]) -> None:
    print("field      " + "".join(f"{d:>32}" for d in dialects) + "\n           " + "    equal differs error  over 30 s" * len(dialects))
    for field in CUT:
        said = [last(work / f"{d}_{field}.jsonl") for d in dialects]
        cells = [collections.Counter(r["verdict"] for r in one.values()) + collections.Counter(slow=sum(r["seconds"] > 30 for r in one.values())) for one in said]
        print(f"{field:<11}" + "".join(f"{c['equal']:>9} {c['differs']:>7} {c['error']:>5} {c['slow']:>10}" for c in cells))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dialect", choices=["duckdb", *KINDS])
    ap.add_argument("fields", nargs="*", help=f"of {', '.join(CUT)} (default: all)")
    ap.add_argument("--data", type=Path, default=ROOT.parent / "data", help="the folder of the datasets, <data>/<field>/parquet")
    ap.add_argument("--work", type=Path, required=True, help="a folder outside the repository: the cut tables and the answers")
    ap.add_argument("--ask", nargs="*", default=[], help="these questions only")
    ap.add_argument("--all", action="store_true", help="what was equal before too")
    ap.add_argument("--load", action="store_true", help="load the tables again")
    ap.add_argument("--report", action="store_true", help="only the table of what was asked")
    ap.add_argument("--against", help="with duckdb: the version whose answers these are compared with")
    args = ap.parse_args(argv)
    if args.dialect == "duckdb":
        import duckdb
        for field in args.fields or list(CUT):
            by_version(field, args.work.resolve(), args.against)
        if args.against:
            report(args.work, [f"duckdb-{duckdb.__version__}"])
        return 0
    args.work.mkdir(parents=True, exist_ok=True)
    for field in [] if args.report else args.fields or list(CUT):
        sweep(field, args.dialect, args.data.resolve(), args.work.resolve(), args.ask, args.all, args.load)
    report(args.work, [args.dialect])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

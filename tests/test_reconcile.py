"""Controls: the model's requests checked against queries written by hand, on every backend."""
from __future__ import annotations

import duckdb
import pytest
import yaml
from backends import CH, MSSQL, ORA, ORA_PASSWORD, PG, TRINO
from conftest import DATA, MODEL

from maratus import Engine, ModelError, build
from maratus.__main__ import main
from maratus.reconcile import texts

BY_DAY = """SELECT order_date, count(DISTINCT customer_id), sum(amount) FROM {orders} GROUP BY 1"""


def _raw(**controls) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["controls"] = {name: {"request": {"measures": ["buyers", "revenue"], "by": ["day"]}, "sql": BY_DAY} | c for name, c in controls.items()}
    return raw


def test_the_controls_of_the_shop_model_agree_on_every_database(backend, con):
    # SQL Server: the hand-written queries add days to a date column (signup_date + 6), which T-SQL does not; Trino adds
    # only intervals to a date. The dialect cannot tell a date column from a number, so `signup_date + 6` is not
    # translated: on those two the hand-written queries run on DuckDB, in the SQL they are written in
    reference = Engine.from_file(MODEL, con=con) if backend.name in ("mssql", "trino") else None
    report = Engine.from_file(MODEL, dialect=backend.name).reconcile(_db(backend, con), reference=reference)
    assert report.ok and len(report.outcomes) == 4, str(report)
    assert report.outcomes[2].notes == ("arppu: shown only where buyers >= 20 (the model's guard)",)


def test_a_difference_is_reported_row_by_row(con):
    engine = Engine(build(_raw(
        same={},
        off_by_a_cent={"sql": BY_DAY.replace("sum(amount)", "sum(amount) + CASE WHEN order_date = DATE '2026-01-10' THEN 0.01 ELSE 0 END")},
        loose={"sql": BY_DAY.replace("sum(amount)", "sum(amount) * 1.001"), "tolerance": 0.01},
        fewer_days={"sql": BY_DAY.replace("GROUP BY", "WHERE order_date > DATE '2026-01-03' GROUP BY")},
        more_days={"sql": BY_DAY + " UNION ALL SELECT DATE '2030-01-01', 0, 0"},
        empty_is_not_zero={"sql": BY_DAY.replace("sum(amount)", "CAST(NULL AS DOUBLE)")},
        columns={"sql": BY_DAY.replace(", sum(amount)", "")},
        same_key={"sql": BY_DAY + " UNION ALL " + BY_DAY},
        failing={"sql": "SELECT order_date, 1, no_such_column FROM {orders}"},
    )))
    report = engine.reconcile(con)
    got = {o.name: o for o in report.outcomes}
    assert [n for n, o in got.items() if o.ok] == ["same", "loose"] and not report.ok
    assert got["off_by_a_cent"].problems == (f"row (2026-01-10): engine {_day(con, '2026-01-10')}, by hand {_day(con, '2026-01-10', 0.01)}",)
    assert all(p.startswith("extra row (2026-01-0") for p in got["fewer_days"].problems) and len(got["fewer_days"].problems) == 2
    assert got["more_days"].problems == ("missing row (2030-01-01): by hand (0, 0.0)",)
    assert len(got["empty_is_not_zero"].problems) == got["same"].rows and "by hand (" in got["empty_is_not_zero"].problems[0]
    assert "has 2 columns, the request 3" in got["columns"].problems[0]
    assert "the same key" in got["same_key"].problems[0]
    assert got["failing"].problems[0].startswith("the hand-written query failed:")
    text = str(report)
    assert text.splitlines()[0].startswith("ok      same") and "DIFFERS off_by_a_cent" in text


def _day(con, day: str, extra: float = 0) -> str:
    b, v = con.execute(f"SELECT count(DISTINCT customer_id), sum(amount) FROM orders WHERE order_date = DATE '{day}'").fetchone()
    return f"({b}, {v + extra})"


def test_a_control_may_give_the_rows_themselves(con):
    """`expect`: numbers known from elsewhere (last year's report), with the same tolerance and comparison as a query."""
    rows = [[d, b, round(v, 2)] for d, b, v in con.execute(BY_DAY.replace("{orders}", "orders") + " ORDER BY 1").fetchall()[:3]]
    request = {"measures": ["buyers", "revenue"], "by": ["day"], "period": [str(rows[0][0]), str(rows[2][0])]}
    wrong = [r[:2] + [r[2] + 1] for r in rows]
    raw = _expected(known={"request": request, "expect": rows, "tolerance": 1e-3}, wrong={"request": request, "expect": wrong})
    got = {o.name: o for o in Engine(build(raw)).reconcile(con).outcomes}
    assert got["known"].ok and got["known"].rows == 3, got["known"].problems
    assert got["wrong"].problems[0].startswith(f"row ({rows[0][0]}): engine ") and len(got["wrong"].problems) == 3


def _expected(**controls) -> dict:
    """A model whose controls give rows instead of a query, read back from YAML text as from a file (dates as dates)."""
    raw = _raw(**controls)
    for c in raw["controls"].values():
        del c["sql"]
    return yaml.safe_load(yaml.safe_dump(raw, sort_keys=False))   # in order: a funnel's steps are in order


@pytest.mark.parametrize("expect", [[1, 2], "rows", [[1, {"a": 1}]], None])
def test_expected_rows_are_a_list_of_lists_of_values(expect):
    with pytest.raises(ModelError, match="control x: expect must be a list of rows"):
        build(_expected(x={"expect": expect}))


def test_a_table_in_braces_follows_the_engine_s_tables():
    """{orders} reads what the engine reads (here a view without January), a plain `orders` reads the table itself."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("CREATE VIEW late_orders AS SELECT * FROM orders WHERE order_date >= DATE '2026-02-01'")
    engine = Engine(build(_raw(braces={}, plain={"sql": BY_DAY.replace("{orders}", "orders")})), {"orders": "late_orders"}, c)
    got = {o.name: o for o in engine.reconcile().outcomes}
    assert got["braces"].ok and got["plain"].problems[0].startswith("missing row (2026-01-")
    assert [o.name for o in engine.reconcile(only="pla").outcomes] == ["plain"]


@pytest.mark.parametrize("control, why", [
    ({"request": {"measures": ["nope"]}}, "control x: request: unknown measure"),
    ({"request": {"measures": ["revenue@D7@D14"]}}, "control x: request: .*another life window"),
    ({"request": "revenue"}, "control x: expected request"),
    ({"sql": "SELECT FROM WHERE"}, "control x: sql: not valid SQL"),
    ({"sql": "SELECT 1; SELECT 2"}, "control x: sql: expected one SELECT"),
    ({"sql": "SELECT * FROM {nope}"}, r"control x: sql: \{nope\} is not a table of the model"),
    ({"tolerance": 2}, "tolerance must be a number from 0 to 1"),
    ({"expected": 1}, "control x: expected request"),
    ({"expect": [[1, 2]]}, r"control x: expected request \(a mapping, as a query\), either sql"),
])
def test_a_control_is_checked_when_the_model_is_loaded(control, why):
    with pytest.raises(ModelError, match=why):
        build(_raw(x=control))


def test_the_command_line_reconciles_a_duckdb_file(tmp_path, capsys):
    db = tmp_path / "shop.duckdb"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)
    assert main(["reconcile", str(MODEL), str(db)]) == 0
    assert capsys.readouterr().out.startswith("ok      arpu_of_the_first_week_by_cohort")
    broken = _raw(wrong={"sql": BY_DAY.replace("sum(amount)", "sum(amount) + 1")})
    (tmp_path / "model.yaml").write_text(yaml.safe_dump(broken, sort_keys=False), encoding="utf-8")
    assert main(["reconcile", str(tmp_path / "model.yaml"), str(db)]) == 1
    assert "DIFFERS wrong" in capsys.readouterr().out
    assert main(["check", str(MODEL), str(db)]) == 0


def test_only_takes_several_names(tmp_path, capsys):
    """`--only` took one text; now a list separated by commas, or given again: any of them."""
    db = tmp_path / "shop.duckdb"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)
    assert main(["reconcile", str(MODEL), str(db), "--only", "by_day,first_quarter", "--only", "by_signup"]) == 0
    names = [line.split()[1] for line in capsys.readouterr().out.splitlines() if line.startswith("ok")]
    assert names == ["conversion_of_the_first_week_by_signup", "revenue_per_buyer_by_day", "revenue_of_the_first_quarter"], names
    assert texts(["month = last(1, month) by month, by channel"]) == ["month = last(1, month) by month", "by channel"]   # a comma in brackets stays


DUCK_ONLY = BY_DAY.replace("sum(amount)", "list_sum(list(amount))")       # DuckDB's own functions: not translated elsewhere


def _db(backend, con):
    return {"duckdb": con}.get(backend.name) or getattr(backend.other, "con", None) or backend.other.client


def test_a_reference_duckdb_runs_the_queries_as_they_are_written(backend, con):
    """The hand-written query runs on DuckDB, in its own SQL, and the request on the backend: a query written once
    checks the engine on PostgreSQL and ClickHouse, where translated it does not run."""
    model = build(_raw(duck_only={"sql": DUCK_ONLY}, by_day={}))
    engine = Engine(model, dialect=backend.name)
    referenced = engine.reconcile(_db(backend, con), reference=Engine(model, con=con))
    assert referenced.ok and [o.name for o in referenced.outcomes] == ["duck_only", "by_day"], str(referenced)
    if backend.name in ("postgres", "clickhouse"):
        plain = {o.name: o for o in engine.reconcile(_db(backend, con)).outcomes}
        assert plain["duck_only"].problems[0].startswith("the hand-written query failed") and plain["by_day"].ok


def test_each_query_runs_once_for_every_database(con):
    model = build(_raw(by_day={}, wrong={"sql": BY_DAY.replace("sum(amount)", "sum(amount) + 1")}))
    calls = []

    class Counted:
        def cursor(self):
            return self

        def execute(self, sql):
            calls.append(sql)
            return con.execute(sql)

    duck = Engine(model, dialect="duckdb")
    got = list(Engine(model, con=Counted(), check_keys=False).reconcile_on({"one": (duck, con), "two": (duck, con)}))
    assert [(n, o.name, o.ok) for n, o in got] == [("one", "by_day", True), ("two", "by_day", True), ("one", "wrong", False), ("two", "wrong", False)]
    calls = [c for c in calls if "version()" not in c]          # the version of DuckDB, asked once of the connection
    assert len(calls) == 2 and got[0][1].control_seconds == got[1][1].control_seconds
    with pytest.raises(ValueError, match="DuckDB's SQL"):
        list(Engine(model, dialect="postgres").reconcile_on({"one": (duck, con)}))


def test_the_command_line_reconciles_on_other_databases(backend, tmp_path, capsys):
    db = tmp_path / "shop.duckdb"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)
    assert main(["reconcile", str(MODEL), str(db), "--on", _on(backend), "--only", "by_day"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(f"ok      {backend.name:<11}revenue_per_buyer_by_day"), out
    assert main(["reconcile", str(MODEL), str(db), "--on", "nowhere=1"]) == 2


def _on(backend) -> str:
    """DIALECT=CONNECTION of the backend's database, where the tests loaded the shop's tables."""
    if backend.name == "duckdb":
        return "duckdb"
    if backend.name == "clickhouse":
        host, _, rest = CH.partition(":")
        return f"clickhouse={host}:{rest.partition('/')[0] or 8123}/{backend.other.client.database}"
    if backend.name == "mssql":
        return f"mssql={MSSQL.rpartition('/')[0]}/{backend.other.database}"
    if backend.name == "trino":
        return f"trino={TRINO}/{backend.other.schema}"
    if backend.name == "oracle":
        return f"oracle={backend.other.user}/{ORA_PASSWORD}@{ORA}"
    return f"{backend.name}={PG} options='-csearch_path={backend.other.schema}'"

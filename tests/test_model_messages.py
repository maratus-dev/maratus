"""What the command line and the loader say of a model, on the model alone."""
from __future__ import annotations

import copy
import os
import re
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest
import yaml
from conftest import MODEL

from maratus import Engine, QueryError
from maratus.__main__ import main
from maratus.model import ModelError, build

RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def test_check_without_a_database_checks_the_model_alone(capsys):
    """No DATABASE: no table is there to read, so none is called unreadable."""
    assert main(["check", str(MODEL)]) == 0
    out = capsys.readouterr().out.strip()
    assert "were not looked at" in out and "problem" not in out and len(out.splitlines()) == 1, out


def test_a_mistyped_path_is_one_line(tmp_path, capsys):
    """The model's path, a folder in its place, another file of the command: what was looked for, no traceback."""
    gone = tmp_path / "modle.yaml"
    for args, file, why in ((["check", str(gone)], gone, "the file does not exist"), (["describe", str(tmp_path)], tmp_path, "it is a folder"),
                            (["check", str(MODEL), "--profile", str(gone)], gone, "the file does not exist"), (["osi", "import", str(gone)], gone, "the file does not exist")):
        assert main(args) == 2
        assert capsys.readouterr().err == f'Cannot open file "{file}": {why}\n'


def test_a_database_held_by_another_process_says_what_to_do(tmp_path):
    """The file open for writing here, the command in a process of its own: who holds it, and what to do; reading beside a reader is no error."""
    file = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(file))
    said = _held(["check", str(MODEL), str(file)])
    con.close()
    assert re.fullmatch(rf'IO Error: "{re.escape(str(file))}" is open in another process \([^()]+, PID {os.getpid()}\): close it there \(a notebook, a database client, '
                        r"a script still running\) or give the path of a copy; several processes open one DuckDB file only when all of them only read it", said), said
    con = duckdb.connect(str(file), read_only=True)
    assert "another process" not in _held(["check", str(MODEL), str(file)])
    con.close()


def _held(args: list[str]) -> str:
    ran = subprocess.run([sys.executable, "-X", "utf8", str(Path(__file__).with_name("command.py")), *args], capture_output=True, check=False, text=True, encoding="utf-8", timeout=120)
    assert "Traceback" not in ran.stderr
    return ran.stderr.strip()


def test_a_lock_in_the_words_of_linux(monkeypatch, capsys):
    def connect(*_: object, **__: object) -> None:
        raise duckdb.IOException('IO Error: Could not set lock on file "/data/shop.duckdb": Conflicting lock is held in /usr/bin/python3.12 (PID 4210). '
                                 "See also https://duckdb.org/docs/stable/connect/concurrency")
    monkeypatch.setattr(duckdb, "connect", connect)
    assert main(["check", str(MODEL), "shop.duckdb"]) == 2
    assert capsys.readouterr().err.startswith('IO Error: "/data/shop.duckdb" is open in another process (python3.12, PID 4210): close it there')


def test_a_table_reached_twice_names_where_both_joins_are_written():
    """A fact whose own `joins` and whose `entity` column lead to the same table: the two chains read the same, the
    places they are written in do not."""
    raw = copy.deepcopy(RAW)
    raw["facts"]["orders"]["joins"]["customers"] = "campaign_id"
    with pytest.raises(ModelError, match=r"orders -> customers and orders -> customers \(the two joins to customers are `joins` of fact orders and "
                                         r"`entity: customer_id` of fact orders\).*remove one of the two joins"):
        build(raw)


@pytest.mark.parametrize(("entry", "said"), [
    ({"expr": "refund / orders"}, "unknown measure refund, did you mean refunds? (a formula refers only to measures)"),
    ({"expr": "Refund / orders"}, "unknown measure Refund, did you mean refunds? (a formula refers only to measures)"),
    ({"expr": "refunds / orders", "guard": "order > 3"}, "guard: unknown measure order, did you mean orders? (a guard refers only to measures)"),
    ({"expr": "refund_rates / orders"}, "unknown measure refund_rates (a formula refers only to measures)"),
    ({"expr": "weather / orders"}, "unknown measure weather (a formula refers only to measures)")],
    ids=["a name", "another case", "a guard", "not itself", "nothing near"])
def test_a_misspelt_measure_of_a_formula_is_named(entry, said):
    measures = {"orders": {"fact": "orders", "agg": "count"}, "refunds": {"fact": "orders", "agg": "sum", "expr": "amount"}, "refund_rate": entry}
    with pytest.raises(ModelError) as e:
        build({"facts": {"orders": {"table": "orders", "date": "day"}}, "measures": measures})
    assert str(e.value) == f"measure refund_rate: {said}"


def test_a_measure_of_a_fact_without_agg_is_told_so():
    """With `expr` and without: the missing key by its name, and what a formula takes, if one was meant."""
    for entry in ({"fact": "orders", "expr": "amount"}, {"fact": "orders"}):
        with pytest.raises(ModelError, match=r"measure x: `agg` is missing: .* e\.g\. `agg: sum` \(sum, .*; a formula over other measures takes `expr` without `fact`$"):
            build({"facts": {"orders": {"table": "orders", "date": "day"}}, "measures": {"x": entry}})


PRICES = {"facts": {"subscriptions": {"table": "subscriptions", "date": "paid_on"}, "prices": {"table": "price_list", "from": "valid_from", "until_next": "plan"}},
          "dimensions": {"plan": {"table": "subscriptions"}, "list_price": {"fact": "prices", "expr": "price", "per": "plan"}},
          "measures": {"list_value": {"fact": "subscriptions", "agg": "sum", "expr": "seats * {list_price}"}}}


def test_a_price_list_that_does_not_reach_the_plans_says_what_to_write():
    """The table of the plans, the joins and the dimension; with the table there already, the join alone."""
    with pytest.raises(ModelError) as e:
        build(PRICES)
    assert str(e.value) == ("dimension list_price: per: prices has no link to plan (a dimension of its table or of a table it joins): it takes a table of the values that both "
                            'prices and the facts that read the value join. In `tables`, `plans: {key: plan, sql: "SELECT DISTINCT plan FROM {price_list}"}`; on each of those '
                            "facts, `joins: {plans: COLUMN}`, COLUMN its column with the plan; and the dimension `plan: {table: plans}`")
    raw = copy.deepcopy(PRICES)
    raw["tables"], raw["dimensions"]["plan"] = {"plans": {"key": "plan"}}, {"table": "plans"}
    raw["facts"]["subscriptions"]["joins"] = {"plans": "plan"}
    with pytest.raises(ModelError, match=r"has no link to plan .*: give fact prices the join to its table, `joins: \{plans: COLUMN\}`, COLUMN its column with the key of plans$"):
        build(raw)


def test_the_dated_price_list_of_the_docs():
    """docs/measures.md, "A dated price list", as it is written there. By hand: 2 seats at 10 in January; 1 at 12 and 1 at 30 in February; a plan with no price, nothing."""
    page = (Path(__file__).parents[1] / "docs" / "measures.md").read_text(encoding="utf-8")
    recipe = page.split("**A dated price list.**")[1].split("```yaml\n")[1].split("```")[0]
    con = duckdb.connect()
    con.execute("""CREATE TABLE subscriptions AS SELECT * FROM (VALUES (DATE '2026-01-10', 'basic', 2), (DATE '2026-02-10', 'basic', 1), (DATE '2026-02-20', 'pro', 1),
                                                                       (DATE '2026-02-21', 'team', 5)) t(paid_on, plan, seats);
                   CREATE TABLE price_list AS SELECT * FROM (VALUES ('basic', DATE '2026-01-01', 10), ('basic', DATE '2026-02-01', 12), ('pro', DATE '2026-02-01', 30))
                                                                       t(plan, valid_from, price)""")
    answer = Engine.from_text(recipe, con=con).run({"measures": ["list_value"], "by": ["month", "plan"], "as_of": "2026-02-28"})
    assert {(str(m)[:7], plan): value for m, plan, value in answer.rows} == {("2026-01", "basic"): 20, ("2026-02", "basic"): 12, ("2026-02", "pro"): 30, ("2026-02", None): None}


def test_a_stock_added_over_dates_says_that_next_takes_one_column():
    raw = copy.deepcopy(RAW)
    raw["measures"]["held"] = {"fact": "orders", "agg": "sum", "expr": "amount", "kind": "stock"}
    with pytest.raises(QueryError, match=r"until_next: the column that says whose level a row is\).*`until_next` takes one column"):
        Engine(build(raw)).compile({"measures": ["held"], "as_of": "2026-05-09"})

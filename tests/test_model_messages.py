"""What the command line and the loader say of a model, on the model alone."""
from __future__ import annotations

import copy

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


def test_a_table_reached_twice_names_where_both_joins_are_written():
    """A fact whose own `joins` and whose `entity` column lead to the same table: the two chains read the same, the
    places they are written in do not."""
    raw = copy.deepcopy(RAW)
    raw["facts"]["orders"]["joins"]["customers"] = "campaign_id"
    with pytest.raises(ModelError, match=r"orders -> customers and orders -> customers \(the two joins to customers are `joins` of fact orders and "
                                         r"`entity: customer_id` of fact orders\).*remove one of the two joins"):
        build(raw)


def test_a_stock_added_over_dates_says_that_next_takes_one_column():
    raw = copy.deepcopy(RAW)
    raw["measures"]["held"] = {"fact": "orders", "agg": "sum", "expr": "amount", "kind": "stock"}
    with pytest.raises(QueryError, match=r"until_next: the column that says whose level a row is\).*`until_next` takes one column"):
        Engine(build(raw)).compile({"measures": ["held"], "as_of": "2026-05-09"})

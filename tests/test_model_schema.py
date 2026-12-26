"""The JSON Schema of a model file: shipped as built from the code's types and the reference's meanings, valid for every
model of the repository, and refusing what loading refuses for the shape (a schema cannot check names or SQL)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import jsonschema
import pytest
import yaml
from conftest import MODEL

from maratus import ModelError, build, load
from maratus.__main__ import main
from maratus.model_schema import FILE, meanings, schema
from maratus.model_schema import build as build_schema

ROOT = Path(__file__).resolve().parents[1]
MODELS = sorted(ROOT.glob("examples/*/model.yaml")) + sorted([*ROOT.glob("bench/*/model.yaml"), *ROOT.glob("bench/*/raw.yaml")]) + sorted(ROOT.glob("src/maratus/packs/*.yaml"))


def _validator() -> jsonschema.Draft202012Validator:
    s = schema()
    jsonschema.Draft202012Validator.check_schema(s)
    return jsonschema.Draft202012Validator(s)


def _plain(raw: dict) -> dict:
    """As an editor's YAML server sees the file: dates are text."""
    return json.loads(json.dumps(raw, default=str))


def test_the_shipped_schema_is_what_the_code_and_the_reference_give():
    built = build_schema(meanings((ROOT / "docs" / "reference.md").read_text(encoding="utf-8")))
    assert schema() == built, "run: python -m maratus.model_schema docs/reference.md"
    assert schema()["$defs"]["base measure"]["properties"]["guard"]["description"].startswith("where it does not hold, the measure is empty")


@pytest.mark.parametrize("path", MODELS, ids=lambda p: str(p.relative_to(ROOT)))
def test_every_model_of_the_repository_fits_the_schema(path):
    assert len(MODELS) >= 2
    errors = [f"{list(e.path)}: {e.message}" for e in _validator().iter_errors(_plain(yaml.safe_load(path.read_text(encoding="utf-8"))))]
    assert not errors, errors


@pytest.mark.parametrize("where, change", [
    (("measures", "revenue"), {"agregate": "sum"}),                     # a key misspelt
    (("measures", "aov"), {"fact": "orders"}),                          # a derived measure with a fact
    (("measures", "revenue"), {"agg": "summ"}),
    (("measures", "revenue"), {"life": "cohort"}),
    (("facts", "orders"), {"needs_period": 0}),
    (("funnels", "purchase"), {"within": "a day"}),
    (("modifiers", "no_whales"), {"trim": {"measure": "revenue", "drop_above": 1.5}}),
    (("saved", "monthly"), {"as": "csv"}),
    (("controls", "revenue_per_buyer_by_day"), {"expect": [[1]]}),       # sql and expect both
])
def test_what_the_schema_refuses_loading_refuses_too(where, change):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    bad = copy.deepcopy(raw)
    bad[where[0]][where[1]].update(change)
    assert not _validator().is_valid(_plain(bad)), change
    with pytest.raises(ModelError):
        build(bad)


def test_the_command_line_prints_the_schema(capsys):
    assert main(["model-schema"]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(FILE.read_text(encoding="utf-8"))
    with pytest.raises(SystemExit):
        main(["describe"])                  # every other command needs the model


SHOP = MODEL.read_text(encoding="utf-8")


@pytest.mark.parametrize("old, new, where, starts", [
    ("  aov: {expr: \"revenue / nullif(orders, 0)\"}", "  aov: {expr: \"revenue / nullif(nope, 0)\"}", "  aov:", "measure aov: "),
    ("  status: {table: orders, expr: status}", "  status: {table: nowhere, expr: status}", "  status:", "dimension status: "),
    ("    within: 2 hours", "    within: 2 parsecs", "    within: 2 parsecs", "funnel session_purchase: within"),
    ("  de: {filters: {country: DE}}", "  de: {filters: {county: DE}}", "  de:", "modifier de: "),
    ("  arpu: {expr: \"revenue / nullif(new_customers, 0)\"}", "  arpu: {expr: \"revenue / nullif(new_customers, 0)\", gaurd: x}", "  arpu:", "measure arpu: "),
])
def test_a_model_error_says_the_line_of_the_file(tmp_path, old, new, where, starts):
    """The line of what the error names (the key under it when the message names one), as `file:line: ...`."""
    assert SHOP.count(old) == 1
    text = SHOP.replace(old, new)
    path = tmp_path / "model.yaml"
    path.write_text(text, encoding="utf-8")
    line = next(n for n, x in enumerate(text.splitlines(), 1) if x.startswith(where))
    with pytest.raises(ModelError) as e:
        load(path)
    assert e.value.line == line and str(e.value).startswith(f"{path}:{line}: {starts}"), str(e.value)


def test_a_file_that_is_not_yaml_says_where_it_breaks(tmp_path):
    path = tmp_path / "model.yaml"
    path.write_text("name: t\nmeasures:\n  a: {fact: x\n  b: 1\n", encoding="utf-8")
    with pytest.raises(ModelError, match=r"model\.yaml:4: not valid YAML"):
        load(path)


def test_the_command_line_says_a_model_error_in_one_line(tmp_path, capsys):
    """Every analyst met a 20-line traceback above the one useful line: now that line alone, exit code 2."""
    path = tmp_path / "model.yaml"
    path.write_text(SHOP.replace("  status: {table: orders, expr: status}", "  status: {table: nowhere, expr: status}"), encoding="utf-8")
    assert main(["describe", str(path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"model error: {path}:") and "dimension status: " in err and len(err.splitlines()) == 1, err

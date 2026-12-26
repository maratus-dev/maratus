"""Every model of the repository loads, and every request it keeps compiles on DuckDB: the packs, the examples and the benches, whose data are not here.
A change of 25 Dec 2026 stopped a model of the benches from loading, and nothing said so: the file was checked against the schema and never loaded."""
from __future__ import annotations

import sys
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml
from fields_sweep import check_of, questions

from maratus import Engine
from maratus.features_saved import saved_dates

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("bench", "examples", "src/maratus/packs")
FEWEST_MODELS, FEWEST_REQUESTS = 20, 90         # the public tree leaves folders out (21 models and 104 requests there): fewer than this, and the test looks in the wrong place


def _is_model(path: Path) -> bool:
    """A file of its own keys is no model: the lists of questions, and the tables told in words (`about`) that the exam gives an assistant."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return isinstance(raw, dict) and "about" not in raw and bool({"tables", "facts", "measures", "extends"} & set(raw))


MODELS = [p for folder in FOLDERS for p in sorted((ROOT / folder).rglob("*.yaml")) if _is_model(p)]
FIELDS = sorted(p.parent.name for p in (ROOT / "bench").glob("*/check.py") if (p.parent / "model.yaml").exists())


@cache
def _engine(path: Path) -> Engine:
    return Engine.from_file(path)


def _kept(engine: Engine) -> Iterator[tuple[str, dict[str, Any]]]:
    """The requests a model keeps for itself, by name; those of a feature table are asked for their dates."""
    yield from ((f"control {c.name}", c.request) for c in engine.model.controls.values())
    yield from ((f"saved {s.name}", s.request) for s in engine.model.saved.values() if s.dates is None)


@pytest.mark.parametrize("path", MODELS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_a_model_loads_and_compiles_the_requests_it_keeps(path):
    engine = _engine(path)
    refused = {}
    for name, request in _kept(engine):
        try:
            assert engine.compile(request).sql
        except Exception as e:                  # noqa: BLE001 - each request that fails is named, not the first alone
            refused[name] = f"{type(e).__name__}: {e}"
    for s in engine.model.saved.values():
        if s.dates is not None:
            assert engine.compile_features(s.request, saved_dates(engine.model, s)).sql
    assert not refused, refused


def test_the_models_and_their_requests_are_found():
    assert len(MODELS) >= FEWEST_MODELS, [p.relative_to(ROOT).as_posix() for p in MODELS]
    assert sum(1 for p in MODELS for _ in _kept(_engine(p))) >= FEWEST_REQUESTS


@pytest.mark.parametrize("field", FIELDS)
def test_the_questions_of_a_field_compile(field, monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))            # check_of puts the field's folder on it
    asked = questions(field, check_of(field))
    refused = {}
    for name, (model, request) in asked.items():
        if request.get("as_of") == "data":                      # the last day of the data, read by a connection: none here
            request = {**request, "as_of": "2026-01-31"}
        try:
            assert _engine(ROOT / "bench" / field / model).compile(request).sql
        except Exception as e:                  # noqa: BLE001
            refused[name] = f"{type(e).__name__}: {e}"
    assert len(asked) >= 20 and not refused, refused

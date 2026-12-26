"""Experiments of a model (`experiments:`, docs/design/experiments.md): each read and checked when the model is loaded,
and the model an experiment's request is compiled against, built by the same loader from the model's own YAML with a
few objects more:

- the table `__x_<name>` (derived.py): one row per entity of the experiment's rows up to the request's as_of, its
  variant (empty when its rows name two), its first exposure, whether its rows name two variants, whether the entity
  table holds it;
- the entity's rows (derived.py) carry `__x_<name>_variant` and `__x_<name>_at` from it: the variant is a dimension
  named after the experiment, the exposure an anchor of that name and the default one;
- the fact `__x_<name>_units` (the entity table dated by the exposure: the units, the size of the cohort) and its count
  `__x_<name>_units`; the fact `__x_<name>_log` (the derived table, read whole in every row) and its counts: the units
  assigned to each variant (`__x_<name>_v<k>`), those in two variants, those the entity table does not hold;
- the filter modifier `__x_<name>_control`: the control variant.
"""
from __future__ import annotations

import copy
import datetime as dt
import math
from typing import Any

from .keys import _ident, _mapping
from .objects import Experiment, ModelError

PREFIX = "__x_"          # the names of an experiment's own objects (reserved: a model's names do not start with it)
EPS = 1e-9               # the shares of a split add up to 1 within this


def names(x: str) -> dict[str, str]:
    """The names of the objects an experiment adds, by role."""
    p = f"{PREFIX}{x}"
    return {"table": p, "raw": f"{p}_e", "variant": f"{p}_variant", "at": f"{p}_at", "units": f"{p}_units", "log": f"{p}_log",
            "mixed": f"{p}_mixed", "unknown": f"{p}_unknown", "control": f"{p}_control", "unit": f"{p}_unit", "seen": f"{p}_seen"}


def variant_measure(x: str, k: int) -> str:
    """The count of the units assigned to the k-th variant of the split."""
    return f"{PREFIX}{x}_v{k}"


def experiments_of(raw: dict[str, Any], taken: set[str]) -> dict[str, Experiment]:
    """`experiments:` read and checked; `taken`: the names of the model's dimensions, measures, modifiers, anchors and
    funnels, which an experiment's name may not be (it becomes the variant's dimension and the exposure's anchor)."""
    from .keys import MODEL_KEYS
    out: dict[str, Experiment] = {}
    section = _mapping(raw.get("experiments"), "experiments")
    if section and raw.get("entity") is None:
        raise ModelError("experiments: an experiment's unit is the entity, and the model has no `entity`")
    for name, v in section.items():
        what = f"experiment {name}"
        _ident(name, "experiment")
        if str(name).startswith(PREFIX):
            raise ModelError(f"{what}: names starting with {PREFIX} are the engine's own")
        if name in taken:
            raise ModelError(f"{what}: the name is a dimension, measure, modifier, anchor or funnel of the model already; in a request of "
                             f"the experiment it names the variant (a key of `by`) and the exposure (the anchor): give the experiment another name")
        v = _mapping(v, what, MODEL_KEYS["experiment"])
        for key in ("table", "entity", "variant", "exposed", "control", "split"):
            if v.get(key) is None:
                raise ModelError(f"{what}: needs {key} (table, entity, variant, exposed, control, split)")
        split = _split(_mapping(v["split"], f"{what}: split"), what)
        control = v["control"]
        if not isinstance(control, str) or control not in dict(split):
            raise ModelError(f"{what}: control {control!r} is not a variant of split ({', '.join(dict(split))})")
        where = v.get("where")
        if where is not None and (not isinstance(where, str) or not where.strip()):
            raise ModelError(f"{what}: where is SQL over the table's columns that keeps this experiment's rows (experiment_id = 'x')")
        ends = v.get("ends")
        if ends is not None:
            ends = _day(ends, f"{what}: ends")
        cuped = v.get("cuped")
        if cuped is not None and (isinstance(cuped, bool) or not isinstance(cuped, int) or not 1 <= cuped <= 3650):
            raise ModelError(f"{what}: cuped is the number of days before the exposure whose value of a measure adjusts it (14), got {cuped!r}")
        sequential = v.get("sequential")
        if sequential is not None and (isinstance(sequential, bool) or not isinstance(sequential, int) or sequential < 2):
            raise ModelError(f"{what}: sequential is the number of units at which the always-valid interval of a lift is tightest (the units "
                             f"planned, 5000), got {sequential!r}")
        loaded_at = v.get("loaded_at")
        if loaded_at is not None:
            if not isinstance(loaded_at, str) or not loaded_at.strip():
                raise ModelError(f"{what}: loaded_at is a column of {v['table']} (or SQL over it) holding the time a row was loaded, "
                                 f"e.g. loaded_at: loaded_at")
            from ..formula import FormulaError, dimensions_of, qualify
            try:
                qualify(loaded_at.strip(), str(v["table"]))
            except FormulaError as e:
                raise ModelError(f"{what}: loaded_at: {e}") from e
            if dimensions_of(loaded_at):
                raise ModelError(f"{what}: loaded_at reads {{{dimensions_of(loaded_at)[0]}}}; it reads columns of {v['table']} only")
            loaded_at = loaded_at.strip()
        out[name] = Experiment(name, _ident(v["table"], f"{what}: table"), _ident(v["entity"], f"{what}: entity"),
                               _ident(v["variant"], f"{what}: variant"), _ident(v["exposed"], f"{what}: exposed"), control, split,
                               None if where is None else where.strip(), ends, str(v.get("description", "")), cuped=cuped,
                               sequential=sequential, loaded_at=loaded_at)
    return out


def _split(value: dict[str, Any], what: str) -> tuple[tuple[str, float], ...]:
    out = []
    for variant, share in value.items():
        if not isinstance(variant, str) or not variant:
            raise ModelError(f"{what}: split: a variant is a value of the variant column as text, got {variant!r} (write numbers in quotes)")
        if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < share < 1:
            raise ModelError(f"{what}: split.{variant}: the planned share of the units, a number above 0 and below 1, got {share!r}")
        out.append((variant, float(share)))
    if len(out) < 2:
        raise ModelError(f"{what}: split names at least two variants (the control and one compared with it)")
    if not math.isclose(sum(s for _, s in out), 1.0, abs_tol=EPS):
        raise ModelError(f"{what}: split: the shares add up to {sum(s for _, s in out):g}, not 1")
    return tuple(out)


def _day(value: Any, what: str) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise ModelError(f"{what}: expected a date (2026-03-31), got {value!r}") from None


def trial_raw(raw: dict[str, Any], x: Experiment) -> dict[str, Any]:
    """The model's YAML (its `extends` resolved) with the objects of the experiment `x`; without what a request of the
    experiment does not read (the other experiments, controls, saved requests, rollups: a rollup's cohorts count from
    another anchor)."""
    n = names(x.name)
    out = copy.deepcopy({k: v for k, v in raw.items() if k not in ("experiments", "controls", "saved", "rollups", "samples")})
    e = out["entity"]
    table, key = e["table"], e["key"]
    own = (e.get("anchors") or {}).get(e.get("anchor"), e.get("anchor"))        # the entity's own anchor: whether it was there before
    out["tables"] = {**(out.get("tables") or {}), n["raw"]: {"table": table, "key": key}}
    e["anchors"] = {**(e.get("anchors") or {}), x.name: n["at"]}
    e["anchor"] = x.name
    out["facts"] = {**(out.get("facts") or {}),
                    n["units"]: {"table": table, "date": n["at"], "entity": key},
                    n["log"]: {"table": n["table"], "date": "first_exposed", "unlinked": "whole"}}
    out["dimensions"] = {**(out.get("dimensions") or {}),
                         x.name: {"table": table, "expr": n["variant"], "values": list(x.variants),
                                  "description": x.description or f"the variant of the experiment {x.name}"},
                         # CUPED's per-unit rows (experiments_cuped.py): the unit, and whether its entity was there before
                         # its exposure (Deng et al. 2013, 4.2: the covariate of the units with no pre-exposure data)
                         n["unit"]: {"table": table, "expr": key},
                         n["seen"]: {"table": table, "expr": f"CASE WHEN CAST({own} AS DATE) < CAST({n['at']} AS DATE) THEN 1 ELSE 0 END" if own else "0"}}     # no anchor: nobody says since when
    variants = {variant_measure(x.name, k): {"fact": n["log"], "agg": "count", "where": f"variant = '{v.replace(chr(39), chr(39) * 2)}'"}
                for k, v in enumerate(x.variants)}
    out["measures"] = {**(out.get("measures") or {}),
                       n["units"]: {"fact": n["units"], "agg": "count", "description": f"units exposed to the experiment {x.name}"},
                       n["mixed"]: {"fact": n["log"], "agg": "count", "where": "mixed = 1"},
                       n["unknown"]: {"fact": n["log"], "agg": "count", "where": "mixed = 0 AND unknown = 1"},
                       **variants}
    out["modifiers"] = {**(out.get("modifiers") or {}), n["control"]: {"filters": {x.name: [x.control]}}}
    return out

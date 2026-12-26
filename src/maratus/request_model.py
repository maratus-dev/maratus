"""The model as one request reads it: its time zone, parameters, paths through other roles, anchor and `define`."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from typing import Any

from .errors import Conflict, QueryError, UnknownDimension, _suggest
from .model import Model, ModelError, with_paths
from .model.params import at_values
from .model.zones import at_zone, zone_of
from .request_filters import allowed_value, filter_names
from .request_query import Query


def request_zone(body: dict[str, Any] | Query) -> str | None:
    """The request's `timezone`, checked: an IANA name (America/New_York); None when it has none."""
    if isinstance(body, Query):
        return body.timezone
    try:
        return zone_of(body.get("timezone"))
    except ModelError as e:
        raise QueryError(str(e).replace("a bare offset has no", "a bare offset (+03:00) has no")) from e


def request_paths(model: Model, body: dict[str, Any] | Query) -> Model:
    """The model with the dimensions a request reads through another role of their table (`acq_campaigns__channel`), in
    the request's time zone (read first: the rest is added to the model in it), with the measures it defines (`define`)."""
    from .define import names, parse_define, with_defined
    model = with_entity(model, entity_of(body))
    model = at_zone(model, request_zone(body))
    if model.unbound is not None or model.placed is not None:       # the request's values where the model reads a parameter ({report_currency})
        given = dict(body.params) if isinstance(body, Query) else body.get("filters")
        values = {p: v[0] if isinstance(v, list) and len(v) == 1 else v for p, v in given.items()} if isinstance(given, dict) else {}
        try:
            model = at_values(model, {p: v for p, v in values.items() if p in model.parameters and allowed_value(model.parameters[p], v)})
        except ModelError as e:         # each value is tried when the model is loaded, not every pair of two parameters
            raise QueryError(f"filters: the model cannot be read with these values together: {e}") from e
    if isinstance(body, Query):
        texts = [*body.by, *(d for d, _ in body.filters), *body.measures, *(t for _, t in body.formulas), *(d for w in body.filter_trees for d in w.dims()),
                 *(m for m, _ in body.having), *(n for x in body.define for n in [*(y for y in (x.of, x.measure) if y), *(x.filters.dims() if x.filters else [])])]
    else:
        formulas, having = body.get("formulas"), body.get("having")
        texts = [*(body.get("by") or []), *filter_names(body.get("filters")), *(body.get("measures") or []), *(formulas.values() if isinstance(formulas, dict) else ()),
                 *(having if isinstance(having, dict) else ()), *names(body.get("define"))]   # `having` may name a measure the answer does not show
    refuse_lost(model, [t for t in texts if isinstance(t, str)])
    try:
        model = with_paths(model, [t for t in texts if isinstance(t, str)])
    except ModelError as e:
        raise UnknownDimension(str(e)) from e
    if isinstance(body, Query):
        return with_defined(model, body.define)
    return with_defined(model, parse_define(model, define, asked_on(model, body)) if (define := body.get("define")) is not None else ())


def asked_on(model: Model, body: dict[str, Any]) -> dt.date:
    """The day a relative period of the request counts back from: its `as_of`, else the day of its `known_as_of`, else the model's default (`parse`
    refuses an as_of that is no date; `as_of: data` is a date by then)."""
    from .known import parse_known
    try:
        return as_of if isinstance(as_of := body.get("as_of"), dt.date) else dt.date.fromisoformat(str(as_of))
    except ValueError:
        known = parse_known(model, body, request_zone(body) or model.timezone)
        return (known[1] if known else None) or model.default_as_of()


def entity_of(body: Any) -> Any:
    """The entity a request picks (`entity`), None when it names none."""
    return body.entity if isinstance(body, Query) else body.get("entity") if isinstance(body, dict) else None


def with_entity(model: Model, name: Any) -> Model:
    """The model whose entity is the one of that name (model/choices.py): cohorts, life windows, steps of life, stages, trims, nested
    measures per entity and dimensions from measures are that one's. None: the model as it is."""
    ent = model.entity
    if name is None or (ent is not None and name == ent.name):
        return model
    if isinstance(name, str) and name in model.entities:
        return model.entities[name]
    if ent is None:
        raise QueryError("entity: the model has no entity, so none to choose")
    if not model.entities:
        raise QueryError(f"entity: the model has one entity, {ent.name}; others are declared in its `entities`")
    known = (ent.name, *model.entities)
    raise QueryError(f"entity: expected one of {', '.join(known)}, got {name!r}", _suggest(name, {n: n for n in known}) if isinstance(name, str) else None)


def refuse_lost(model: Model, texts: list[str]) -> None:
    """A request that names what the model leaves out for the entity it picks is refused with the reason."""
    if model.lost and (n := next((w for text in texts for w in re.findall(r"[A-Za-z_]\w*", text) if w in model.lost), None)) is not None:
        raise Conflict(f"{n}: not in a request whose entity is {model.entity.name if model.entity else 'none'}: {model.lost[n]}")


def with_anchor(model: Model, name: Any) -> Model:
    """The model whose entity's life starts on the anchor `name` (a name of entity.anchors): cohorts, `cohort`, life
    windows, steps of life, stages, trims and dimensions from measures all read that column. None: the model as it is."""
    if name is None:
        return model
    ent = model.entity
    if ent is None:
        raise QueryError("anchor: the model has no entity, so no anchor to choose")
    if not isinstance(name, str) or name not in ent.anchors:
        if not ent.anchors:
            raise QueryError("anchor: " + (f"the model has one anchor, {ent.anchor}; other ones are named in entity.anchors" if ent.anchor
                                           else f"the model's entity, {ent.table}, declares no day its life starts on (entity.anchor)"))
        raise QueryError(f"anchor: expected one of {', '.join(ent.anchors)}, got {name!r}",
                         _suggest(name, {a: a for a in ent.anchors}) if isinstance(name, str) else None)
    return replace(model, entity=replace(ent, anchor=ent.anchors[name]))

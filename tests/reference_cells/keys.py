"""What a request says before any measure: as_of, the anchor, the keys of `by`, dimensions, conditions and the dates of a row."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from .contexts import _CALENDAR_GRAINS, _RETAIL_GRAINS, _Ctx
from .expressions import _PLACEHOLDER, _eval_sql, _parse_sql, _prepare_sql
from .values import Allowed, NotCovered, _allowed, _convert_allowed, _passes, _plain, _to_date


class _Keys:
    # ---- setup helpers

    def _check_keys(self) -> None:
        supported = {"measures", "by", "period", "cohort", "as_of", "filters", "anchor", "fill", "guards", "formulas"}
        if not isinstance(self.req.get("measures"), list) or not self.req["measures"]:
            raise NotCovered("a request without measures")
        for k in self.req:
            if k not in supported:
                raise NotCovered(f"request key {k!r}")

    def _as_of(self) -> dt.date:
        v = self.req.get("as_of")
        if v is None:
            return self.m.default_as_of()
        d = _to_date(v)
        if d is None:
            raise NotCovered(f"as_of {v!r}")
        return d

    def _req_anchor(self) -> str | None:
        v = self.req.get("anchor")
        if v is None:
            return None
        if not isinstance(v, str) or self.entities is None:
            raise NotCovered(f"anchor {v!r}")
        if v in self.entities.anchors:
            return v
        for n in self.entities.anchors:
            if n.lower() == v.lower():
                return n
        raise NotCovered(f"anchor {v!r}")

    def _date_dim(self, d: str) -> bool:
        if d in self._date_cache:
            return self._date_cache[d]
        dim = self.m.dimensions.get(d)
        if dim is None and "__" in d:
            role, base = d.split("__", 1)
            if base in self.m.dimensions and role in self.m.tables:
                dim = self.m.dimensions[base]
        out = bool(dim is not None and dim.value_type == "date")
        self._date_cache[d] = out
        return out

    def _is_role_dim(self, name: str) -> bool:
        if "__" not in name:
            return False
        role, base = name.split("__", 1)
        bd = self.m.dimensions.get(base)
        return bool(bd is not None and role in self.m.tables and
                    (self.m.source(role) == self.m.source(bd.table) or role == bd.table))

    def _key_kind(self, name: str) -> tuple[str, str]:
        """(kind, grain) of a key of `by`: model, calendar or cohort."""
        if name in self.m.dimensions or self._is_role_dim(name):
            return "model", ""
        if name.startswith("cohort_"):
            g = name[len("cohort_"):]
            if g in (*_CALENDAR_GRAINS, *_RETAIL_GRAINS):
                if g.startswith("retail"):
                    if self.cal.has_retail:
                        raise NotCovered(f"by key {name!r}")
                    raise NotCovered(f"calendar key {name!r}: the model has no retail calendar")
                return "cohort", g
        if name in (*_CALENDAR_GRAINS, *_RETAIL_GRAINS):
            if name.startswith("retail"):
                if self.cal.has_retail:
                    raise NotCovered(f"by key {name!r}")
                raise NotCovered(f"calendar key {name!r}: the model has no retail calendar")
            return "calendar", name
        raise NotCovered(f"by key {name!r}")

    def _joined_dims(self, node: dict[str, Any]) -> set[str]:
        out: set[str] = set()
        for name, value in node.items():
            if name in ("or", "and"):
                for part in value:
                    out |= self._joined_dims(part)
            else:
                out.add(name)
        return out

    # ---- dimensions and raw-row eval

    def _dim_spec(self, fact: Any, name: str) -> tuple[str, tuple[Any, ...]] | None:
        dim = self.m.dimensions.get(name)
        if dim is not None:
            if dim.measure or dim.state or dim.take or dim.over or dim.of_facts or dim.pick or dim.per:
                kind = ("measure" if dim.measure else "state" if dim.state else "first/last value" if dim.take else
                        "dimension over dimensions" if dim.over else "dimension of facts" if dim.of_facts else "parameter dimension")
                raise NotCovered(f"{kind} {name!r}")
            if dim.bins:
                raise NotCovered(f"a column in bins {name!r}")
            route = self.m.route(fact, dim.table)
            if route is None:
                return None
            if any(h.to in self.m.bridges for h in route):
                raise NotCovered(f"bridge dimension {name!r}")
            return dim.expr, route
        if "__" in name:
            role, base = name.split("__", 1)
            bd = self.m.dimensions.get(base)
            if bd is not None and role in self.m.tables:
                if bd.measure or bd.state or bd.take or bd.over or bd.of_facts or bd.pick or bd.per or bd.bins:
                    raise NotCovered(f"dimension {name!r}")
                if self.m.source(role) == self.m.source(bd.table) or role == bd.table:
                    target = role if self.m.route(fact, role) is not None else bd.table
                    route = self.m.route(fact, target)
                    if route is None:
                        return None
                    if any(h.to in self.m.bridges for h in route):
                        raise NotCovered(f"bridge dimension {name!r}")
                    return bd.expr, route
        raise NotCovered(f"unknown dimension {name!r}")

    def _dim_value(self, fact: Any, row: dict[str, Any], name: str) -> Any:
        key = (id(row), fact.name, name)
        if key in self._dim_cache:
            return self._dim_cache[key]
        spec = self._dim_spec(fact, name)
        if spec is None:
            self._dim_cache[key] = None
            return None
        expr, route = spec
        cur = row
        for hop in route:
            kv = cur.get(hop.column)
            if kv is None:
                self._dim_cache[key] = None
                return None
            matches = self.data.lookup(hop.to, hop.key, kv)
            if not matches:
                self._dim_cache[key] = None
                return None
            if len(matches) > 1:
                raise NotCovered(f"repeated key in table {hop.to!r}")
            cur = matches[0]
        try:
            v = _eval_sql(_parse_sql(expr), cur)
        except NotCovered as e:
            raise NotCovered(f"dimension {name!r}: {e}") from e
        v = _plain(v)
        if self._date_dim(name) and isinstance(v, dt.datetime):
            v = v.date()
        self._dim_cache[key] = v
        return v

    def _dim_reachable(self, fact: Any, name: str) -> bool:
        return self._dim_spec(fact, name) is not None

    def _placeholders(self, text: str | None) -> list[str]:
        if not text:
            return []
        return [n for n in _PLACEHOLDER.findall(text) if n not in ("as_of",)]

    def _dim_values_for_text(self, fact: Any, row: dict[str, Any], text: str | None) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        for n in self._placeholders(text):
            if n == "day":
                raise NotCovered("state placeholder {day}")
            if n in self.m.parameters:
                raise NotCovered(f"parameter {n}")
            extra[n] = self._dim_value(fact, row, n)
        extra["as_of"] = self.as_of
        return extra

    def _eval_where_text(self, fact: Any, row: dict[str, Any], text: str) -> bool:
        extra = self._dim_values_for_text(fact, row, text)
        try:
            return _eval_sql(_parse_sql(_prepare_sql(text)[0]), {**row, **{f"__ph_{k}": v for k, v in extra.items()}}) is True
        except NotCovered as e:
            raise NotCovered(f"condition {text!r}: {e}") from e

    def _dim_ok(self, fact: Any, row: dict[str, Any], d: str, a: Allowed) -> bool:
        v = self._dim_value(fact, row, d)
        if self._date_dim(d) and isinstance(v, dt.datetime):
            v = v.date()
        return _passes(a, v)

    def _joined_holds(self, fact: Any, row: dict[str, Any], node: dict[str, Any], ignore: frozenset[str]) -> bool:
        for d, spec in node.items():
            if d in ("or", "and"):
                parts = [self._joined_holds(fact, row, c, ignore) for c in spec]
                if not (any(parts) if d == "or" else all(parts)):
                    return False
                continue
            if d in ignore:
                continue
            a = _convert_allowed(_allowed(spec), self._date_dim(d))
            if not self._dim_ok(fact, row, d, a):
                return False
        return True

    def _anchor_col(self, ctx: _Ctx) -> str | None:
        if self.entities is None:
            return None
        name = ctx.anchor or self.request_anchor
        if name is not None:
            return self.entities.anchors[name]
        return self.entities.anchor

    def _anchor_of(self, fact: Any, row: dict[str, Any], ctx: _Ctx) -> dt.date | None:
        if self.entities is None or not fact.entity:
            return None
        kv = row.get(fact.entity)
        if kv is None:
            return None
        key = (id(row), fact.name, ctx.anchor or self.request_anchor or "")
        if key in self._anchor_cache:
            return self._anchor_cache[key]
        rows = self.data.lookup(self.entities.table, self.entities.key, kv)
        if len(rows) > 1:
            raise NotCovered(f"repeated key in entity table {self.entities.table!r}")
        col = self._anchor_col(ctx)
        a = _to_date(rows[0].get(col)) if rows and col is not None else None
        self._anchor_cache[key] = a
        return a

    def _fact_date(self, fact: Any, row: dict[str, Any]) -> dt.date | None:
        if not fact.date:
            return None
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", fact.date) and fact.date in row:
            return _to_date(row[fact.date])
        return _to_date(_eval_sql(_parse_sql(fact.date), row))

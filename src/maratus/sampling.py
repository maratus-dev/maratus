"""What a sampled request needs before its statement is built: the entities it keeps whole and the stored samples it
reads; and the SELECTs that fill a stored sample's tables (docs/design/sampling.md).

The entities a sample keeps whole (`sample.whole`) are read off a request of their own, the measure that sizes them per
entity over the request's `period` (a stored sample's: over every day up to as_of), without its breakdown, filters and
cohort: any set chosen without the hash leaves the estimate unbiased, and one that does not move with the filters is
the same for every question of the period."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.noise_kinds import Told
from .builder.samples import NEED, RANGE, WHALES, has_interval, sample_kind, single
from .builder.strata import with_average_parts
from .dialect import DuckDB
from .errors import Conflict
from .model import Model, StoredSample, Whole
from .request import FEW, HIGH, LOW, PER_ENTITY, Query
from .resolve import Resolver
from .sample_spec import Sampling, StoredFact

PILOT = "__pilot"       # the CTE of the answer from the pilot sample of an error target
LADDER = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0)       # the fractions an error target chooses from
SIZES = "__sizes"       # the CTE of each entity's value of the measure that sizes it
Built = Mapping[str, dt.date | None]


def prepared_sample(model: Model, q: Query, tables: dict[str, str], d: DuckDB, built: Built | None = None,
                    aimed: bool = False) -> tuple[Model, Query]:
    """The model and the request a sampled statement is built from: the stored samples it reads (`built`: the day each
    of their tables was built as of), the CTEs its cut reads written, the parts of the averages added to the model
    where rows weigh differently. `aimed`: an answer, whose fraction an error target may choose; any other statement
    needs one named."""
    if q.sample is None:
        return model, q
    if q.sampling.error is not None and not aimed:
        raise Conflict("sample.error: an error target chooses the fraction of an answer; here name one (`sample_fraction` in the answer says which it chose)")
    stored, listed = _stored(model, q, tables, built or {})
    whole = q.sampling.whole
    ctes: list[exp.CTE] = []
    if listed is not None:           # the keys kept whole, as the stored sample has them
        ctes = [t.cte(WHALES, t.select([t.col("__k", quoted=False)], t.relation(f"{listed} AS __w")), materialized=d.once_t)]
    elif whole is not None:
        ctes = _whales(model, q if q.sampling.name is None else replace(q, period=None), whole, tables, d)
    asked, model = model, with_average_parts(model) if whole is not None else model
    if q.sampling.error is not None:
        ctes += _aim(asked, model, replace(q, sampling=replace(q.sampling, stored=stored)), tables, d)
        stored = ()                  # a table cannot be chosen by a fraction the statement finds: the answer reads the facts
    return model, replace(q, sampling=replace(q.sampling, ctes=tuple(ctes), stored=stored))


def _aim(asked: Model, model: Model, q: Query, tables: dict[str, str], d: DuckDB) -> list[exp.CTE]:
    """The CTEs __pilot (the request over the pilot's fraction p, with its intervals) and __need (the smallest fraction of
    LADDER that keeps every row's half width h within error * |value|, and its numbers).

    The sample's own interval has h^2 = z^2 S (1 - f) / f, S the sum of the entities' squared totals, so the pilot's h_p
    gives z^2 S = h_p^2 p / (1 - p), and f >= 1 / (1 + (error * value)^2 (1 - p) / (h_p^2 p)). A measure without one (a
    ratio, an average) takes the delta method's interval, h_p^2 = z^2 S / p: f >= 1 / (1 + (error * value)^2 / (h_p^2 p)).
    A row with too few entities in the pilot to tell (is_few_sampled), or of value 0, needs every one."""
    from .statement import _statement
    assert q.sample is not None and q.sampling.error is not None
    p = q.sample
    own = _own_intervals(asked, q)
    if not own and q.sampling.whole is not None:
        raise Conflict("sample.error with `whole` aims at sums and counts, whose interval is of the sampled entities alone; a ratio or an average "
                       "has none of its own: leave `whole` out, or name a fraction")
    told: list[Told] = []
    pilot = replace(q, sampling=replace(q.sampling, error=None), intervals=None if own else 0.95, fill=False, totals=False, subtotals=(), sets=(),
                    sort=q.sort if q.limit is not None else None)
    sql, _, _ = _statement(model, pilot, tables, d, told=told)
    if none := [(m, x.why) for m, x in zip(q.measures, told, strict=False) if x.kind == "none"]:
        raise Conflict(f"sample.error: {none[0][0]} has no interval to aim at ({none[0][1]}): name a fraction")

    def need(m: str) -> exp.Expr:
        value, low, high = (t.cast(t.col(n), "DOUBLE") for n in (m, f"{m}{LOW}", f"{m}{HIGH}"))
        h = t.paren(t.div(t.paren(t.minus(high, low)), t.lit(2.0)))
        k = q.sampling.error ** 2 * ((1 - p) if own else 1.0) / p           # type: ignore[operator]
        within = t.plus(t.lit(1.0), t.div(t.times(t.times(t.lit(k), value), t.fresh(value)), t.paren(t.times(h, t.fresh(h)))))
        return t.agg("max", t.case([(t.compare(t.cast(t.col(FEW), "INTEGER"), "=", t.lit(1)), t.lit(1.0)),
                                    (t.or_(t.is_null(t.fresh(h)), t.compare(t.fresh(h), "<=", t.lit(0))), t.lit(0.0)),
                                    (t.compare(t.fresh(value), "=", t.lit(0)), t.lit(1.0))], t.div(t.lit(1.0), t.paren(within))))
    needs = t.select([t.alias(t.func("coalesce", need(m), t.lit(1.0)), f"__n{j}", quoted=False) for j, m in enumerate(q.measures)], t.table(PILOT))
    rungs = [p, *(f for f in LADDER if f > p)]
    key = _Builder(model, q, tables, d).sample_key()

    def last(f: float) -> Any:           # the last hash in the sample
        n = round(f * RANGE)
        return f"{n - 1:08x}" if key is None else (n << (key.bits - 32)) - 1

    def by_rung(number: Callable[[float], Any], name: str) -> exp.Expr:
        met = [t.and_(*(t.compare(t.col(f"__n{j}", "u", quoted=False), "<=", t.lit(f)) for j in range(len(q.measures)))) for f in rungs[:-1]]
        found = t.case([(c, t.lit(number(f))) for c, f in zip(met, rungs[:-1], strict=True)], t.lit(number(rungs[-1])))
        return t.alias(found if name == "__t" else t.cast(found, "DOUBLE"), name, quoted=False)
    chosen = t.select([by_rung(lambda f: f, "__f"), by_rung(last, "__t"), by_rung(lambda f: 1 / f, "__s"), by_rung(lambda f: 1 / f ** 2, "__w"),
                       by_rung(lambda f: (1 - f) / f ** 2, "__v")], t.subquery(needs, "u"))
    return [t.cte(PILOT, sql), t.cte(NEED, chosen, materialized=d.once_t)]


def _own_intervals(model: Model, q: Query) -> bool:
    """Whether every requested measure has the sample's own interval, or is read in full."""
    for m in q.measures:
        r = Resolver(model, q.guards, q.period)
        i = single(r.ref(m), r.insts)
        if i is None or not (has_interval(model, i) or sample_kind(model, i) == "whole"):
            return False
    return True


def _stored(model: Model, q: Query, tables: dict[str, str], built: Built) -> tuple[tuple[StoredFact, ...], str | None]:
    """The facts the model's stored samples hold, each read from the smallest that covers the request's or not, and why;
    and the table of the keys kept whole, when it is read. A sample asked for by its name is read as it is, a plain
    fraction from any sample at least as large (the same entities, cut by the same hash); entities kept whole by a
    request's own words are in no table. A table built as of an earlier day than the request's lacks its last rows."""
    s = model.samples.get(q.sampling.name) if q.sampling.name else None
    if s is None and q.sampling.whole is not None or q.snapshot is not None:
        return (), None
    assert q.as_of is not None and q.sample is not None
    listed = None
    if s is not None and s.whole is not None:
        day = built.get(s.whole_table)
        if day is None or day < q.as_of:
            why = _late(day, q.as_of)
            return tuple(StoredFact(f, s.table(f), why=why) for f in s.facts), None
        listed = tables.get(s.whole_table, s.whole_table)
    fraction = q.sample
    chosen = [s] if s is not None else sorted((x for x in model.samples.values() if x.fraction >= fraction), key=lambda x: x.fraction)
    out: dict[str, StoredFact] = {}
    for x in chosen:
        for f in x.facts:
            if f in out and out[f].relation is not None:
                continue
            table, day = x.table(f), built.get(x.table(f))
            if day is None or day < q.as_of or (listed is not None and day != built.get(x.whole_table)):
                out.setdefault(f, StoredFact(f, table, why=_late(day, q.as_of)))
            else:
                out[f] = StoredFact(f, table, tables.get(table, table), exact=s is not None or (x.fraction == fraction and x.whole is None))
    return tuple(out.values()), listed


def _late(day: dt.date | None, as_of: dt.date) -> str:
    if day is None:
        return "not built"
    return f"built as of {day}, before the request's {as_of}" if day < as_of else f"built as of {day}, another day than its list of the entities kept whole"


def _whales(model: Model, q: Query, whole: Whole, tables: dict[str, str], d: DuckDB) -> list[exp.CTE]:
    """The CTEs __sizes (each entity's value of the measure) and __whales (the keys above the threshold)."""
    from .statement import _statement  # the statement these are parts of: imported when used
    sized = Query((whole.measure,), by=(PER_ENTITY,), per=(PER_ENTITY,), period=q.period, as_of=q.as_of, entity=q.entity, anchor=q.anchor, snapshot=q.snapshot, timezone=q.timezone,
                  guards=False, min_group=False, fill=False)
    sql, _, _ = _statement(model, sized, tables, d, info={})
    sizes = t.select([t.alias(t.col(PER_ENTITY, "s"), "__k", quoted=False), t.alias(t.cast(t.col(whole.measure, "s"), "DOUBLE"), "__v", quoted=False)],
                     t.subquery(sql, "s"), where=t.and_(t.not_(t.is_null(t.col(PER_ENTITY, "s"))), t.not_(t.is_null(t.col(whole.measure, "s")))))
    key, value = t.col("__k", "z", quoted=False), t.col("__v", "z", quoted=False)
    if whole.above_value is not None:
        keys = t.select([t.alias(key, "__k", quoted=False)], t.table(SIZES, "z"), where=t.compare(value, ">", t.lit(whole.above_value)))
    else:
        assert whole.above_quantile is not None
        cut = t.select([t.alias(d.quantile_t(t.col("__v", quoted=False), whole.above_quantile), "__qh", quoted=False)], t.table(SIZES))
        keys = t.select([t.alias(key, "__k", quoted=False)], t.table(SIZES, "z"), where=t.compare(value, ">", t.col("__qh", "x", quoted=False)),
                        joins=[t.join(t.subquery(cut, "x"), how="CROSS")])
    return [t.cte(SIZES, sizes), t.cte(WHALES, keys, materialized=d.once_t)]


def stored_table(model: Model, name: str) -> tuple[StoredSample, str | None] | None:
    """The stored sample and the fact whose rows the table `name` holds (None: the keys kept whole); None when no
    sample of the model has such a table."""
    for s in model.samples.values():
        if name in s.tables:
            return s, next((f for f in s.facts if s.table(f) == name), None)
    return None


def stored_sample_sql(model: Model, s: StoredSample, fact: str | None, as_of: dt.date, tables: dict[str, str], d: DuckDB) -> str:
    """The SELECT that fills one table of a stored sample: every row of the fact whose entity is in it, with `__as_of`,
    the day it is built as of; or the keys of the entities it keeps whole."""
    model = model.at(as_of)
    asked = Query((), as_of=as_of, sample=s.fraction, sampling=Sampling(whole=s.whole, name=s.name))
    model, q = prepared_sample(model, asked, tables, d)
    b = _Builder(model, q, tables, d)
    day = t.alias(d.date_t(as_of), "__as_of", quoted=False)
    if fact is None:
        sql = t.select([t.col("__k", quoted=False), day], t.table(WHALES))
        return d.finish(t.with_(sql, *q.sampling.ctes))
    f = model.facts[fact]
    cut = b.sample_cut_t(f, t.column(str(f.entity), "__r"))
    sql = t.select([t.star("__r"), day], b.rel_t(f.table, "__r"), where=cut)
    return d.finish(t.with_(sql, *q.sampling.ctes, *b.lookup_ctes_t()))

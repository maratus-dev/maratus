"""What a model says of its samples: samples stored in tables (`samples`), and a table's own sampling key (`sample_by`
of a fact, ClickHouse's SAMPLE BY)."""
from __future__ import annotations

import difflib
import re
from collections.abc import Collection
from typing import Any

from ..formula import parse_reference
from ..renamed import key_now
from .keys import MODEL_KEYS, _ident, _mapping
from .objects import Entity, Fact, Model, ModelError, SampleKey, StoredSample, Whole

SAMPLE_KEY = re.compile(r"\s*([A-Za-z0-9_]+)\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*")
HASHES = {"intHash32": 32, "murmurHash2_32": 32, "murmurHash3_32": 32, "xxHash32": 32, "intHash64": 64, "cityHash64": 64, "farmHash64": 64,
          "sipHash64": 64, "xxHash64": 64, "murmurHash2_64": 64, "murmurHash3_64": 64}     # ClickHouse's hashes to UInt32 and UInt64


def whole_of(spec: Any, measures: Collection[str], at: str, error: type[ValueError]) -> Whole:
    """The entities a sample keeps whole: `{measure: revenue, above_quantile: 0.99}` or `{measure: revenue, above_value: 1000}`."""
    def number(v: Any) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if not isinstance(spec, dict):
        raise error(f'{at}: expected the measure that sizes the entities and where the large ones start: {{"measure": "revenue", "above_quantile": 0.99}} '
                    f'or {{"measure": "revenue", "above_value": 1000}}')
    if extra := [k for k in spec if k not in MODEL_KEYS["sample whole"]]:
        if now := key_now("sample whole", str(extra[0])):
            raise error(f"{at}: {now}")
        raise error(f"{at}: unknown key {extra[0]!r} (it takes {', '.join(MODEL_KEYS['sample whole'])})")
    measure = spec.get("measure")
    ref = parse_reference(measure, frozenset(measures)) if isinstance(measure, str) else None
    if ref is None or ref.name not in measures:
        raise error(f"{at}.measure: expected a measure of the model, the size of an entity (revenue), not {measure!r}")
    if (spec.get("above_quantile") is None) == (spec.get("above_value") is None):
        raise error(f"{at}: expected one of `above_quantile` (of the entities' values, 0.99) and `above_value`")
    if (q := spec.get("above_quantile")) is not None:
        if not number(q) or not 0 < q < 1:
            raise error(f"{at}.above_quantile: expected a quantile between 0 and 1 (0.99: the entities above the 99 % quantile)")
        return Whole(str(measure), above_quantile=float(q))
    if not number(spec["above_value"]):
        raise error(f"{at}.above_value: expected a number, the value above which an entity is kept whole")
    return Whole(str(measure), above_value=float(spec["above_value"]))


def _of_groups(model: Model, f: Fact) -> bool:
    """Whether the fact's rows are made of groups, as of the request's day: its table, or one of the tables of its union."""
    return any(model.grouped(t) is not None for t in model.behind(f.table))


def stored_samples(raw: Any, model: Model) -> dict[str, StoredSample]:
    """`samples`: name -> {fraction, facts, whole, label}, each fact's rows of the sampled entities in the table
    <name>_<fact>, the keys kept whole in <name>_whole."""
    if model.entity is None:
        raise ModelError("samples: a sample is of entities (each with all of its rows), and the model has no entity")
    out: dict[str, StoredSample] = {}
    taken = {model.source(t) for t in model.tables} | {f.table for f in model.facts.values()} | {r.table for r in model.rollups.values()} | set(model.rollups)
    able = [f.name for f in model.facts.values() if f.entity and not f.of and why_live(f) is None and not _of_groups(model, f)]
    for name, v in _mapping(raw, "samples").items():
        what = f"sample {name}"
        v = _mapping(v, what, MODEL_KEYS["sample"])
        _ident(name, "sample (its tables are named <sample>_<fact>)")
        f = v.get("fraction")
        if isinstance(f, bool) or not isinstance(f, (int, float)) or not 0 < f < 1:
            raise ModelError(f"{what}: fraction: expected the fraction of the entities it holds, a number between 0 and 1 (0.1: one entity in ten)")
        facts = v.get("facts", able)
        if not isinstance(facts, list) or not facts or not all(isinstance(x, str) for x in facts) or len(set(facts)) != len(facts):
            raise ModelError(f"{what}: facts: expected a list of distinct facts with an entity (every one when absent)")
        for x in facts:
            fact = model.facts.get(x)
            if fact is None or fact.of:
                close = difflib.get_close_matches(x, able, n=1)
                raise ModelError(f"{what}: facts: unknown fact {x}" + (f", did you mean {close[0]}?" if close else ""))
            if not fact.entity:
                raise ModelError(f"{what}: facts: {x} has no entity, a sampled request reads it whole")
            if _of_groups(model, fact):
                raise ModelError(f"{what}: facts: {x} is on the table of groups {fact.table}, made as of the request's day: a sample keeps the rows of the "
                                 "fact it is made of")
            if why := why_live(fact):
                raise ModelError(f"{what}: facts: {x}: {why}")
        whole = None if v.get("whole") is None else whole_of(v["whole"], model.measures, f"{what}: whole", ModelError)
        s = StoredSample(str(name), float(f), tuple(facts), whole, str(v.get("description", "")))
        if clash := [t for t in s.tables if t in taken]:
            raise ModelError(f"{what}: table {clash[0]} is a table of the model; a stored sample's tables are its own: give the sample another name")
        taken.update(s.tables)
        out[s.name] = s
    return out


def why_live(f: Fact) -> str | None:
    """Why a fact's rows cannot be read from the sampled entities' alone (None: they can): what it reads of the rows
    around one goes along another key than the entity's, whose other rows the sample leaves out."""
    if f.along and f.entity not in f.sequence:
        return f"its previous rows go along {', '.join(f.sequence)}, not the entity: they are read from every row"
    if any(f.entity not in {a for a, b in p.tied if a == b} for p in f.pairs):
        return "its rows make pairs with those of other entities: they are read from every row"
    if f.sessions:
        return "its sessions are made of its rows when it is read: they are read from every row"
    if other := next((n for n, keys in f.row_number if f.entity not in keys), None):
        return f"{other} numbers its rows across entities: they are read from every row"
    if f.until == "until_next" and f.end != f.entity:
        return f"a row holds until the next of {f.end}, not of the entity: it is read from every row"
    return None


def hash_column(e: dict[str, Any]) -> str | None:
    """`hash` of the entity: the column of its table with the first eight hex digits of the md5 of the key."""
    return None if e.get("hash") is None else _ident(e["hash"], "entity: hash (the column with the first 8 hex digits of the md5 of the key)")


def sample_key(name: str, v: dict[str, Any], entity: str | None) -> SampleKey | None:
    """`sample_by` of a fact: the table's sampling key, a hash of the entity's column (`intHash32(user_id)`)."""
    said = v.get("sample_by")
    if said is None:
        return None
    m = SAMPLE_KEY.fullmatch(said) if isinstance(said, str) else None
    if m is None or m[1] not in HASHES:
        raise ModelError(f"fact {name}: sample_by: expected the table's SAMPLE BY, a hash of the entity's column (intHash32(user_id)), one of "
                         f"{', '.join(HASHES)}, got {said!r}")
    if entity is None or m[2] != entity:
        raise ModelError(f"fact {name}: sample_by: {said} is not a hash of the fact's entity" + (f", {entity}" if entity else " (it has none)")
                         + ": a sample keeps every row of an entity or none")
    return SampleKey(m[1], HASHES[m[1]])


def check_sample_keys(facts: dict[str, Fact], entity: Entity | None) -> None:
    """Every table's sampling key is the same hash: an entity is in the sample of every fact or of none."""
    said = {f.sample_by.function: f.name for f in facts.values() if f.sample_by}
    if said and entity is None:
        raise ModelError(f"fact {next(iter(said.values()))}: sample_by: a sample is of entities, and the model has no entity")
    if len(said) > 1:
        (a, x), (b, y) = list(said.items())[:2]
        raise ModelError(f"fact {y}: sample_by: {b}, and {x}'s is {a}: an entity would be in the sample of one and not of the other; name one of them")

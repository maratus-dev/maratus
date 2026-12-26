"""The candidates for a request with words the model has no name for: each unknown word replaced by the nearest names of
its kind, or the request without what it names."""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Literal

from .errors import QueryError, UnknownModifier, _dimension_words
from .formula import parse_reference
from .misread import no_measure
from .model import Model
from .nearest_near import norm as _norm
from .nearest_rewrite import (
    Candidate,
    Kind,
    _own,
    _refs,
    _rename_sort,
    _rename_subtotals,
    _with_measure,
    _without_filter,
    _without_key,
    _without_measure,
)
from .renamed import modifier_now
from .request import KEY_WORDS, REQUEST_KEYS, key_of, request_paths
from .request_filters import JOINS, filter_names, joined_filters, plain_filters
from .resolve import Resolver

SlotKind = Literal["key", "measure", "modifier", "dimension", "anchor"]

CUTOFF = 0.6            # the least likeness of a word and a name for the name to be offered
NAMES = 3               # names offered per unknown word
STOP = frozenset({"the", "and", "for", "per", "with", "from", "its", "that", "this", "one", "all", "any", "not"})


@dataclass(frozen=True, slots=True)
class Slot:
    """An unknown word of a request and where it stands: ("key", k), ("measures", i), ("having", name), ("modifier", i, j),
    ("by", i), ("filters", d), ("joined", d) for one under `or` or `and`, ("anchor",)."""
    kind: SlotKind
    word: str
    at: tuple[Any, ...]


def names(model: Model, body: dict[str, Any]) -> list[Candidate]:
    """For each unknown word of the request, the request with that word replaced by each of the nearest names of its
    kind (and every other unknown word by its nearest); with no name near, the request without what the word names.
    Unknown keys go first, each to its nearest key: only then can the words under them be read."""
    if keys := [s for s in slots(model, body) if s.kind == "key"]:
        return _keys_then_names(model, body, keys)
    if (misplaced := no_measure(body, REQUEST_KEYS, model.measures)) and misplaced[2]:
        word, _, instead = misplaced
        listed = dict.fromkeys(x for m in body["measures"] for x in (instead if m == word else [m]))
        return [Candidate(1, {**copy.deepcopy(body), "measures": list(listed)}, f"{', '.join(instead)} instead of {word}", "name")]
    found = [(s, _renamed(s) or _close(s.word, _entries(model, body, s.kind))) for s in slots(model, body)]
    out = []
    for n, (slot, close) in enumerate(found):
        others: list[tuple[Slot, tuple[str, str] | None]] = [(s, c[0] if c else None) for k, (s, c) in enumerate(found) if k != n]
        options: list[tuple[str, str] | None] = [*close] if close else [None]
        for k, option in enumerate(options):
            edited = _edits(model, body, [(slot, option), *others])
            if edited is not None:
                request, changes, kind = edited
                out.append(Candidate(1 + k / 10 if kind == "name" else 5, request, "; ".join(changes), kind))
    return out


def _renamed(slot: Slot) -> list[tuple[str, str]]:
    """The word that took the place of a renamed one: the only name offered for it."""
    now = modifier_now(slot.word) if slot.kind == "modifier" else None
    return [(now, "the word was renamed")] if now else []


def _keys_then_names(model: Model, body: dict[str, Any], keys: list[Slot]) -> list[Candidate]:
    """Every unknown key replaced by its nearest key (dropped when none is near or that key is there already), then the
    unknown words of the renamed request, each change said in one sentence."""
    entries = _entries(model, body, "key")
    edits: list[tuple[Slot, tuple[str, str] | None]] = []
    for s in keys:
        close = [c for c in _close(s.word, entries) if c[0] not in body]
        edits.append((s, close[0] if close else None))
    if (edited := _edits(model, body, edits)) is None:
        return []
    renamed, said, kind = edited
    head, cost = "; ".join(said), 1.0 if kind == "name" else 5.0
    inner = names(model, renamed)
    if not inner:
        return [Candidate(cost, renamed, head, kind)]
    return [Candidate(max(cost, c.cost), c.request, f"{head}; {c.change}", c.kind if kind == "name" else kind) for c in inner]


def _edits(model: Model, body: dict[str, Any], edits: list[tuple[Slot, tuple[str, str] | None]]) -> tuple[dict[str, Any], list[str], Kind] | None:
    """The request with each unknown word replaced by its name, or what it names dropped (None): the replacements first,
    then the drops from the last position back, so that no position moves under another edit."""
    out, said = body, list[str]()
    kind: Kind = "name"
    for slot, option in edits:
        if option is not None:
            name, why = option
            if (edited := _replace(model, out, slot, name)) is None:
                return None
            out = edited
            said.append(f"{name} instead of {slot.word}: {why}")
    for slot, option in sorted(((s, o) for s, o in edits if o is None), key=lambda e: -_position(e[0])):
        if (dropped := _drop_slot(model, out, slot)) is None:
            return None
        out, change, kind = dropped
        said.append(change)
    return out, said, kind


def _position(slot: Slot) -> int:
    """The position of a word in its list (measures, by), for dropping from the last one back."""
    match slot.at:
        case ("measures", n) | ("by", n) | ("modifier", ("measures", n), _):
            return int(n)
        case _:
            return -1


def slots(model: Model, body: dict[str, Any]) -> list[Slot]:
    """The words of a request the model has no name for."""
    out = [Slot("key", str(k), ("key", k)) for k in body if k not in REQUEST_KEYS]
    try:
        m = request_paths(model, body)
    except QueryError:
        m = model
    known = frozenset([*m.measures, *_own(body)])
    def measure(text: Any, at: tuple[Any, ...]) -> None:
        if not isinstance(text, str):
            return
        r = parse_reference(text, known)
        if r is None:
            if (base := text.split("@")[0]) not in known:
                out.append(Slot("measure", base, at))
            return
        if r.name not in m.measures:
            return
        for j, mod in enumerate(r.mods):
            try:
                Resolver(m).ref(f"{r.name}@{mod}")
            except UnknownModifier:
                out.append(Slot("modifier", mod, ("modifier", at, j)))
            except (QueryError, ValueError):
                pass
    for n, text in enumerate(body.get("measures") or [] if isinstance(body.get("measures"), list) else []):
        measure(text, ("measures", n))
    for name in body.get("having") or {} if isinstance(body.get("having"), dict) else {}:
        measure(name, ("having", name))
    for n, d in enumerate(body.get("by") or [] if isinstance(body.get("by"), list) else []):
        try:
            key_of(m, d)
        except QueryError:
            if isinstance(d, str):
                out.append(Slot("dimension", d, ("by", n)))
    plain = {*m.dimensions, *m.parameters, *m.axes}
    out += [Slot("dimension", d, ("filters", d)) for d in plain_filters(body.get("filters"))
            if isinstance(d, str) and d not in plain]
    out += [Slot("dimension", d, ("joined", d)) for d in dict.fromkeys(filter_names(joined_filters(body.get("filters")))) if d not in plain]
    anchor = body.get("anchor")
    if isinstance(anchor, str) and model.entity and model.entity.anchors and anchor not in model.entity.anchors:
        out.append(Slot("anchor", anchor, ("anchor",)))
    return out


def _entries(model: Model, body: dict[str, Any], kind: SlotKind) -> list[tuple[str, str, str]]:
    """(name, a text it goes by, how: name | synonym | description) of every name of that kind."""
    match kind:
        case "key":
            return [*((k, k, "name") for k in REQUEST_KEYS), *((k, w, "synonym") for w, k in KEY_WORDS.items())]
        case "measure":
            return [*((n, t, how) for n, x in model.measures.items() for t, how in ((n, "name"), *((s, "synonym") for s in x.synonyms), (x.description, "description"))),
                    *((n, n, "name") for n in _own(body))]
        case "dimension":
            dims = [(n, t, how) for n, x in model.dimensions.items() for t, how in ((n, "name"), *((s, "synonym") for s in x.synonyms), (x.description, "description"))]
            return [*dims, *((n, n, "name") for n in dict.fromkeys(_dimension_words(model).values()) if n not in model.dimensions)]
        case "modifier":
            return [(n, t, how) for n, x in model.modifiers.items() for t, how in ((n, "name"), (x.description, "description"))]
        case "anchor":
            return [(n, n, "name") for n in (model.entity.anchors if model.entity else {})]


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text) if len(t) >= 3 and t not in STOP}


CLOSEST = "the closest name"          # of the first name only: another is offered when the request with the first cannot be answered


def _close(word: str, entries: list[tuple[str, str, str]]) -> list[tuple[str, str]]:
    """The names nearest a word, at most NAMES, each with why: the same word in other case, a synonym, a word of its
    description, a close spelling."""
    w, best = _norm(word), dict[str, tuple[float, str]]()
    for name, text, how in entries:
        if not text:
            continue
        t = _norm(text)
        within = bool(_tokens(w)) and _tokens(w) <= _tokens(t)
        if how == "description":
            score, why = (0.7, f"its description says {text!r}") if within else (0.0, "")
        elif w == t:
            score, why = 1.0, ("the same name in other case" if how == "name" else f"{word!r} is a synonym of it")
        else:
            score = max(SequenceMatcher(None, w, t).ratio(), 0.8 if within else 0.0)
            why = CLOSEST if how == "name" else f"its synonym {text!r} is close"
        if score >= CUTOFF and score > best.get(name, (0.0, ""))[0]:
            best[name] = (score, why)
    ranked = sorted(best.items(), key=lambda kv: (-kv[1][0], -SequenceMatcher(None, w, _norm(kv[0])).ratio(), kv[0]))
    return [(name, "a close name" if j and why == CLOSEST else why) for j, (name, (_, why)) in enumerate(ranked[:NAMES])]


def _replace(model: Model, body: dict[str, Any], slot: Slot, name: str) -> dict[str, Any] | None:
    """The request with the slot's word replaced by `name`; None when that cannot be written (the key is there already)."""
    out = copy.deepcopy(body)
    match slot.at:
        case ("key", k):
            if name in out:
                return None
            return {(name if x == k else x): v for x, v in out.items()}
        case ("measures", n):
            old = out["measures"][n]
            out["measures"][n] = name + old[len(slot.word):]
            _rename_sort(out, old, out["measures"][n])
        case ("having", m):
            out["having"] = {(name + m[len(slot.word):] if x == m else x): v for x, v in out["having"].items()}
        case ("modifier", ("measures", n), j):
            r = next(r for i, r in _refs(model, body) if i == n)
            mods = [name if k == j else x for k, x in enumerate(r.mods)]
            old = out["measures"][n]
            out["measures"][n] = "@".join([r.name, *mods])
            _rename_sort(out, old, out["measures"][n])
        case ("modifier", ("having", m), j):
            r = parse_reference(m, frozenset(model.measures))
            assert r is not None
            new = "@".join([r.name, *(name if k == j else x for k, x in enumerate(r.mods))])
            out["having"] = {(new if x == m else x): v for x, v in out["having"].items()}
        case ("by", n):
            if name in out["by"]:
                return None
            out["by"][n] = name
            _rename_subtotals(out, slot.word, name)
            _rename_sort(out, slot.word, name)
        case ("filters", d):
            if name in out["filters"]:
                return None
            out["filters"] = {(name if x == d else x): v for x, v in out["filters"].items()}
        case ("joined", d):
            out["filters"] = plain_filters(out["filters"]) | _rename_joined(joined_filters(out["filters"]), d, name)
        case ("anchor",):
            out["anchor"] = name
        case _:
            return None
    return out


def _rename_joined(spec: Any, old: str, new: str) -> Any:
    if isinstance(spec, list):
        return [_rename_joined(x, old, new) for x in spec]
    if not isinstance(spec, dict):
        return spec
    return {(new if k == old else k): (_rename_joined(v, old, new) if k in JOINS else v) for k, v in spec.items()}


def _drop_slot(model: Model, body: dict[str, Any], slot: Slot) -> tuple[dict[str, Any], str, Kind] | None:
    """The request without what an unknown word names, when no name is near it: the model has nothing of the sort."""
    why = f"the model has no {slot.kind} named {slot.word!r} or close to it"
    match slot.at:
        case ("measures", n) if len(body["measures"]) > 1:
            return _without_measure(body, n), f"without {body['measures'][n]}: {why}", "without_measure"
        case ("by", n):
            return _without_key(body, slot.word), f"without the breakdown by {slot.word}: {why}", "without_dimension"
        case ("filters", d):
            return _without_filter(body, d), f"without the filter on {d}: {why}", "without_filter"
        case ("modifier", ("measures", n), j):
            r = next(r for i, r in _refs(model, body) if i == n)
            text = "@".join([r.name, *(x for k, x in enumerate(r.mods) if k != j)])
            return _with_measure(body, n, text), f"{text} instead of {body['measures'][n]}: without @{slot.word}, {why}", "without_modifier"
        case ("key", k):
            return {x: v for x, v in body.items() if x != k}, f"without {k}: {why}", "without_key"
        case _:
            return None

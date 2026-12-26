"""The catalog in steps, for an assistant: `overview` names what the model has, a line each; `find` looks for words in it; `details` tells all of the names asked for.

A model of hundreds of measures does not come whole: past ROOM characters the overview gives the names without their lines, past it again only the first
names, and says how many it left out and how to find them (docs/assistants.md)."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .catalog import catalog, counted_as, explain
from .data_gaps import FactDays
from .errors import UnknownMeasure, _dimension_words, _measure_words, _suggest
from .model import Model
from .topics import topics, written

ROOM = 9_000            # characters of the names (with their lines) in an overview: some 2,500 tokens
LINE = 160              # of one line
FOUND = 25              # names a search gives
SHOWN = 6               # values of a dimension in its line
Known = Mapping[str, tuple[str, ...]]
SECTIONS = ("measures", "dimensions", "modifiers")
BEFORE = {"cohort_": "the one the entity's life started in", "stage_": "new (its life started in it) or returning", "lifecycle_": "new, returning, resurrecting or dormant"}
EXAMPLES = {"examples": "worked requests of this model that were checked: start from the closest"}


def overview(model: Model, known: Known | None = None, days: Sequence[FactDays] = ()) -> dict[str, Any]:
    """What can be asked: the names with a line each, the calendar keys of `by`, the parameters, how a request is written and the topics that tell the rest.
    `days`: from which day to which each fact has rows (the engine's data profile): what an assistant needs to choose a period."""
    cat = catalog(model, known)
    named, said = _fitted({s: {x["name"]: _line(model, s, x) for x in cat[s]} for s in SECTIONS if cat[s]})
    reach = {d.fact: [d.first.isoformat(), d.last.isoformat()] for d in days if not d.part}
    return {"model": model.name, **named, **({"data_days": reach} if reach else {}), "calendar": calendar_words(cat["calendar"]), **({"parameters": cat["parameters"]} if cat.get("parameters") else {}),
            "request": written(model), "topics": {**topics(model), **(EXAMPLES if model.controls or model.saved else {})}, "next": said}


def calendar_words(keys: Sequence[str]) -> dict[str, str]:
    """The keys of `by` that are dates, times and steps of life: each once, and the prefixes that go before a period."""
    plain = [k for k in keys if not k.startswith(tuple(BEFORE))]
    out = {"keys": ", ".join(plain)}
    for prefix, said in BEFORE.items():
        if rest := [k.removeprefix(prefix) for k in keys if k.startswith(prefix)]:
            out[prefix] = f"before {f'a period, {rest[0]} to {rest[-1]}' if rest == plain[:len(rest)] else ', '.join(rest)}: {said}"
    return out


def find(model: Model, text: str, known: Known | None = None) -> dict[str, Any]:
    """The names whose name, synonyms, words, formula or values hold the words of `text`, the nearest first, a line each."""
    cat, words = catalog(model, known), _words(text)
    entries = [(s, x["name"], _line(model, s, x), [x["name"], *x.get("synonyms", [])], json.dumps({k: v for k, v in x.items() if k not in UNSEARCHED}, ensure_ascii=False, default=str))
               for s in (*SECTIONS, "parameters", "experiments") for x in cat.get(s, [])]
    entries += [("calendar", k, "a key of `by`", [k], "") for k in cat["calendar"]] + [("topics", k, v, [k], v) for k, v in topics(model).items()]
    ranked = sorted(((_score(words, names, rest), i) for i, (_, _, _, names, rest) in enumerate(entries)), key=lambda x: (-x[0], x[1]))
    hits = [entries[i] for score, i in ranked if score > 0]
    out: dict[str, Any] = {"search": text}
    for s, name, line, _, _ in hits[:FOUND]:
        out.setdefault(s, {})[name] = line
    if len(hits) > FOUND:
        out["next"] = f"the nearest {FOUND} of {len(hits)}: more words narrow it"
    elif not hits:
        near = _suggest(text, {**_measure_words(model), **_dimension_words(model)})
        out["next"] = ((f"nothing of that name; the closest is {near}" if near else "nothing in the model is named or described by it")
                       + ": try another word for it, or read every name (catalog without arguments); when none fits, the model does not hold it: say so")
    else:
        out["next"] = "catalog(names=[...]) for how one is counted and what it can be broken down by" + ("; catalog(topic=...) for a topic" if "topics" in out else "")
    return out


def details(model: Model, names: Sequence[str], known: Known | None = None) -> dict[str, Any]:
    """All the catalog says of each name: a measure with what it counts and the dimensions it can be broken down by, a reference with modifiers
    (arpu@D7@paid) written out, a dimension, a modifier, a parameter, an experiment, a calendar key."""
    cat = catalog(model, known)
    named = {x["name"]: x for s in ("experiments", "parameters", "modifiers", "dimensions", "measures") for x in cat.get(s, [])}
    out: dict[str, Any] = {}
    for name in names:
        if name in model.measures:
            out[name] = {**named[name], "counts": explain(model, name), **_caveat(model, cat, name)}
        elif name in named:
            out[name] = named[name]
        elif name in cat["calendar"]:
            out[name] = {"name": name, "kind": "calendar key of `by`"}
        elif name.startswith("@") and name[1:] in named:
            out[name] = named[name[1:]]
        elif (role := next((d for d in cat["dimensions"] if name in d.get("through", ())), None)) is not None:
            out[name] = {k: v for k, v in role.items() if k not in ("facts", "through")} | {"name": name, "role_of": role["name"]}
        elif called := {k: v for k, v in cat["built_in_modifiers"].items() if _head(k) == _head(name)}:
            out[name] = {"name": name, "kind": "built-in modifier", "written": called}
        else:
            out[name] = {"counts": _explained(model, name)}
    return {"names": out}


UNSEARCHED = ("dimensions", "facts", "kind", "base_measures", "table", "through")     # lists of other names: every measure has them


def _head(modifier: str) -> str:
    """The word a built-in modifier starts with: D of D7 and D<n>, shift of shift(-1, month)."""
    m = re.match(r"@?(D|DAY|[a-z_]+)(?=$|[\d(<+])", modifier)
    return m.group(1) if m else ""


def _explained(model: Model, name: str) -> str:
    try:
        return explain(model, name)
    except UnknownMeasure as e:
        near = e.suggestion or _suggest(name, _dimension_words(model))
        raise UnknownMeasure(f"{name!r} is no name of the catalog", near) from e


def _caveat(model: Model, cat: Mapping[str, Any], name: str) -> dict[str, str]:
    fact = model.measures[name].fact
    return next(({"fact_caveat": f["caveat"]} for f in cat.get("facts", ()) if f["name"] == fact), {})


def _line(model: Model, section: str, x: Mapping[str, Any]) -> str:
    """One line on a name: what it is, what else it is called, a dimension's values."""
    if section == "measures":
        said = x.get("description") or counted_as(model, x)
    elif section == "modifiers":
        said = x.get("description") or _kept(x)
    else:
        said = x.get("description") or (f"{x['name']} of {x['table']}" if x.get("table") else x.get("kind", ""))
    values = x.get("values") or x.get("known") or x.get("examples") or () if section == "dimensions" else ()
    also = f"; also {', '.join(x['synonyms'])}" if x.get("synonyms") else ""
    some = f": {', '.join(map(str, values[:SHOWN]))}{', ...' if len(values) > SHOWN else ''}" if values else ""
    line = " ".join(f"{said}{some}{also}".split())
    return line if len(line) <= LINE else line[:LINE - 3].rstrip() + "..."


def _kept(m: Mapping[str, Any]) -> str:
    """What a modifier of the model keeps: its conditions, or whom it trims or caps."""
    if m["kind"] == "filter":
        return "only " + " and ".join([*(f"{d}: {json.dumps(v, ensure_ascii=False, default=str)}" for d, v in m.get("filters", {}).items()), *([m["where"]] if m.get("where") else [])])
    whose = f"{m.get('per') or 'entities'} by {m['measure']}"
    if m["kind"] == "cap":
        return f"values above the {m['quantile']} quantile of {whose} capped at it"
    cuts = [f"above the {m['drop_above']} quantile" if m.get("drop_above") else "", f"below the {m['drop_below']} quantile" if m.get("drop_below") else "",
            f"the largest {m['drop_largest']}" if m.get("drop_largest") else ""]
    return f"without {whose}: {', '.join(c for c in cuts if c)}"


def _fitted(lines: dict[str, dict[str, str]]) -> tuple[dict[str, Any], str]:
    """The names in ROOM: with their lines, else alone, else as many as fit; and what to ask next, which says what was left out."""
    told = "catalog(names=[...]) for how a measure is counted and what it can be broken down by, catalog(topic=...) for the rest of a request"
    if len(json.dumps(lines, ensure_ascii=False)) <= ROOM:
        return dict(lines), told
    names = {s: list(x) for s, x in lines.items()}
    size, cut = len(json.dumps(names, ensure_ascii=False)), ""
    if size > ROOM:
        names = {s: x[:max(10, len(x) * ROOM // size)] for s, x in names.items()}
        cut = " and only the first of them (" + ", ".join(f"{len(names[s])} of {len(lines[s])} {s}" for s in names) + ")"
    return dict(names), f"a large model: the names without their lines{cut}. catalog(search=...) finds them by any word, with a line each; {told}"


def _words(text: str) -> list[str]:
    """The words of a search: without case and without the s of a plural."""
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"\w+", text.lower())]


def _score(words: Sequence[str], names: Sequence[str], rest: str) -> int:
    """How near an entry is: its name or a synonym is the text, holds all its words, some of them; its words, formula or values do."""
    if not words:
        return 0
    called = [_words(n.replace("_", " ").replace(".", " ")) for n in names]
    whole = [w for text in words for w in text.split("_") if w]
    if whole in called:
        return 1000
    title, text = " ".join(n.lower() for n in names), rest.lower()
    in_name, in_text = sum(w in title for w in whole), sum(w in text for w in whole)
    return (500 if in_name == len(whole) else 0) + 20 * in_name + (50 if in_text == len(whole) else 0) + in_text



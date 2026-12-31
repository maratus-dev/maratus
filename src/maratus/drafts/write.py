"""The draft written out: the model's YAML, a comment with the sources and certainty above each entry, and the report
in markdown (what was found, from which queries, the disagreements with their differences, the controls, what was left out
and why). Texts of the log reach the YAML quoted by PyYAML, and its comments on one line, escaped."""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import yaml

from .mine import Plan, Source

Sure = Literal["high", "medium", "low"]
ORDER = ("name", "tables", "entity", "facts", "dimensions", "measures", "modifiers", "controls")
HEAD = ("# A DRAFT read from a query log by maratus (python -m maratus draft): every entry says the",
        "# queries it came from and how sure the reading is. Read it, keep what is right, rename, and only then use it.")


@dataclass(frozen=True, slots=True)
class Said:
    """How sure the draft is of an entry, and why."""
    sure: Sure
    why: str


class _Dumper(yaml.SafeDumper):
    pass


def _text(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|" if "\n" in value else None)


_Dumper.add_representer(str, _text)


def printable(text: Any) -> str:
    """A text on one line of a comment: line breaks and other control characters escaped."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(text))


def flow(value: Any) -> str:
    return yaml.dump(value, Dumper=_Dumper, default_flow_style=True, width=100_000, allow_unicode=True, sort_keys=False).strip().removesuffix("...").strip()


def queries(s: Source) -> str:
    who = f" by {', '.join(s.authors)}" if s.authors else ""
    nums = ", ".join(str(n) for n in s.queries[:12]) + (f" and {len(s.queries) - 12} more" if len(s.queries) > 12 else "")
    return f"quer{'y' if len(s.queries) == 1 else 'ies'} {nums}{who}"


def model_yaml(model: dict[str, Any], said: dict[tuple[str, str], Said], notes: Sequence[str] = ()) -> str:
    lines = list(HEAD)
    lines += [f"#   note: {printable(n)}" for n in notes]
    for section in ORDER:
        if section not in model:
            continue
        value = model[section]
        if section == "name":
            lines.append(f"name: {flow(value)}")
            continue
        lines.append("")
        if section == "entity":
            if (s := said.get(("entity", "entity"))) is not None:
                lines.append(f"# {s.sure}: {printable(s.why)}")
            lines.append(f"entity: {flow(value)}")
            continue
        lines.append(f"{section}:")
        for name, entry in value.items():
            if (s := said.get((section, name))) is not None:
                lines.append(f"  # {s.sure}: {printable(s.why)}")
            if section == "controls":
                lines.append(f"  {name}:")
                lines.append(f"    request: {flow(entry['request'])}")
                block = yaml.dump({"sql": entry["sql"]}, Dumper=_Dumper, allow_unicode=True, width=100_000, sort_keys=False)
                lines += ["    " + ln for ln in block.rstrip("\n").splitlines()]
            else:
                lines.append(f"  {name}: {flow(entry)}")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class Disagreement:
    """A disagreement: the measure name the queries share, its versions (model measure, written out, definition in
    words, source), and the difference from the first to each other, as printed, or the reason it was refused."""
    alias: str
    versions: tuple[tuple[str, str, str, Source], ...]
    differences: tuple[tuple[str, str, int], ...]  # (heading, the difference as printed, its rows)


FOLD = 40  # a difference of more rows is folded in the report (<details>)


def report(title: str, plan: Plan, model: dict[str, Any], said: dict[tuple[str, str], Said], disagreements: Sequence[Disagreement],
           reconciled: str, counts: dict[str, int], skipped: Sequence[tuple[int, str]], dropped: Sequence[tuple[str, str, str]],
           readings: Sequence[Any] = (), missed: Sequence[tuple[str, tuple[int, ...]]] = ()) -> str:
    out = [f"# A draft of the business rules from {title}", ""]
    measures = model.get("measures", {})
    out.append(f"{counts['entries']} entries in the log; {counts['read']} queries read, {counts['unread']} not read, {counts['skipped']} skipped. "
               f"Drafted: {len(model.get('facts', {}))} facts, {len(model.get('dimensions', {}))} dimensions, {len(measures)} measures, "
               f"{len(model.get('modifiers', {}))} modifiers, {len(model.get('controls', {}))} controls; {len(disagreements)} disagreements. "
               f"A draft for a person to accept: every entry below names the queries it came from and how sure the reading is.")
    if disagreements:
        out += ["", "## Disagreements", "",
                ("One name, several definitions in the queries. Each version is a measure of its own; none is called by the plain name. "
                "The difference splits the difference between the first version and each other one into a part per difference of their "
                "definitions (engine.difference), over all the data up to as_of: in all, then by the calendar grain the queries of both use. "
                "Each version's own controls stay: each passes against its authors' queries or says why not.")]
        for b in disagreements:
            out += ["", f"### {b.alias}", "", "| version | written out | definition | from |", "|---|---|---|---|"]
            out += [f"| `{v[0]}` | `{v[1]}` | {_cell(v[2])} | {queries(v[3])} |" for v in b.versions]
            for head, body, rows in b.differences:
                table = ["```text", body.rstrip(), "```"]
                if rows > FOLD:
                    out += ["", "<details>", f"<summary>{head} {rows} rows</summary>", "", *table, "", "</details>"]
                else:
                    out += ["", head, "", *table]
    out += _entries("Measures", "measures", model, said, lambda n, e: _measure_words(e))
    out += _entries("Modifiers (conditions the queries repeat, or that are part of a definition)", "modifiers", model, said, lambda n, e: f"`{e['where']}`" if "where" in e else f"filters `{json.dumps(e['filters'])}`")
    out += _entries("Dimensions", "dimensions", model, said, lambda n, e: f"`{e['table']}.{e.get('expr', n)}`")
    out += _entries("Facts", "facts", model, said, lambda n, e: f"`{e['table']}` dated by `{e['date']}`" + (f", entity `{e['entity']}`" if "entity" in e else "")
                    + (f", joins {', '.join(f'`{t}` by `{c}`' for t, c in e.get('joins', {}).items())}" if e.get("joins") else ""))
    out += _entries("Tables and joins", "tables", model, said, lambda n, e: ", ".join(
        ([f"a role of `{e['table']}`"] if "table" in e else []) + ([f"key `{e['key']}`"] if "key" in e else [])
        + [f"joins `{t}` by `{c}`" for t, c in e.get("joins", {}).items()]))
    out += ["", "## Entity", ""]
    if "entity" in model:
        e = model["entity"]
        others = "".join(f", or from `{c}` (`@anchor({n})`)" for n, c in (e.get("anchors") or {}).items())
        out.append(f"`{e['table']}` by `{e['key']}`, lives from `{e['anchor']}`{others}: {plan.entity_why}.")
    else:
        out.append(f"None: {plan.entity_why}.")
    out += ["", "## Controls", "", "Every query read is a control: the request next to the query itself (`reconcile` runs both).", "",
            "```text", reconciled.rstrip() or "no controls", "```"]
    if readings:
        out += ["", "## Other readings", "",
                ("Where a query admits another definition (a rule of its measure left out: the gross of a net; the fact dated by "
                 "another date column of its table: created, paid), its number over the query's period next to the reading's. "
                 "Not in the model and not verified: pick the one you mean, and make a number you know a control (`expect`)."), ""]
        for r in readings:
            others = "; ".join(f"{_number(v)} {w}" for w, v in r.others)
            out.append(f"- `{r.control}`, `{r.measure}`: {_number(r.value)} as read; {_cell(others)}")
    if missed:
        out += ["", "## Easily missed in the queries", "",
                ("What a query's SQL does that its reader may not see, counted in the data. The draft counts as the query does; whether it was meant, "
                 "only its author knows."), ""]
        out += [f"- quer{'y' if len(ns) == 1 else 'ies'} {', '.join(str(n) for n in ns)}: {_cell(text)}" for text, ns in missed]
    out += ["", "## Not read, left out", ""]
    for n, why in skipped:
        out.append(f"- query {n}: {_cell(why)}")
    for section, name, error in dropped:
        out.append(f"- {section} `{name}` left out of the model: {_cell(error)}")
    out += [f"- {_cell(n)}" for n in plan.notes]
    if not skipped and not dropped and not plan.notes:
        out.append("Nothing.")
    return "\n".join(out) + "\n"


def _entries(title: str, section: str, model: dict[str, Any], said: dict[tuple[str, str], Said], words: Any) -> list[str]:
    entries = model.get(section) or {}
    if not entries:
        return []
    out = ["", f"## {title}", "", "| name | what | sure | why |", "|---|---|---|---|"]
    for name, e in entries.items():
        s = said.get((section, name), Said("medium", ""))
        out.append(f"| `{name}` | {_cell(words(name, e))} | {s.sure} | {_cell(s.why)} |")
    return out


def _measure_words(e: dict[str, Any]) -> str:
    if "of" in e:
        per = e["per"] if isinstance(e["per"], str) else ", ".join(e["per"])
        return f"`{e['agg']}` of `{e['of']}` per `{per}`"
    if "expr" in e and "fact" not in e:
        return f"`{e['expr']}`"
    inner = e.get("expr", "*")
    text = f"count(DISTINCT {inner})" if e["agg"] == "count_distinct" else f"{e['agg']}({inner})"
    return f"`{text}` of `{e['fact']}`" + (f" where `{e['where']}`" if "where" in e else "")


def _number(v: Any) -> str:
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return "empty" if v is None else str(v)
    return f"{v:,.2f}" if isinstance(v, float) or hasattr(v, "as_tuple") else f"{v:,}" if isinstance(v, int) else str(v)


def _cell(text: Any) -> str:
    return printable(text).replace("|", "\\|")

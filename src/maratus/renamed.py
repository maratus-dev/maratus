"""Words of a model or a request that were renamed: an old one is refused with the word that took its place, never read as an alias."""
from __future__ import annotations

import re

# Keys and values of a model, by the section they stood in (MODEL_KEYS): the old word -> what is written now. A renamed key needs a line here and
# nothing else (model/keys.py refuses it); a renamed value also needs its loader to add `value_now` to its error.
OLD_KEYS: dict[str, dict[str, str]] = {
    "fact": {"last": "last_day", "following": "next", "cap": "latest_end", "design": "survey", "source": "source` of the table in `tables: {<table>: {source: ...}}"},
    "fact versions": {"read": "default", "by": "version", "order": "values"},
    "dimension": {"lasts": "longest", "label": "description"},
    "base measure": {"ended": "ended_by", "union": "merge_overlaps", "window": "life: false` for `window: event`, `life: true` for `entity", "label": "description", "entity_values": "one_entity_per_value"},
    "fact changes": {"ties": "pick"},
    "sample": {"label": "description"},
    "experiment": {"label": "description"},
    "dimension of a state": {"label": "description"},
    "dimension from a measure": {"label": "description"},
    "first or last value": {"label": "description"},
    "dimension of facts": {"label": "description"},
    "dimension over dimensions": {"label": "description"},
    "parameter": {"label": "description"},
    "derived measure": {"label": "description"},
    "nested measure": {"label": "description"},
    "filter modifier": {"label": "description", "filter": "filters"},
    "trim modifier": {"label": "description"},
    "cap modifier": {"label": "description"},
    "funnel": {"label": "description"},
    "control": {"label": "description"},
    "saved request": {"label": "description"},
    "rollup": {"label": "description"},
    "definition": {"label": "description", "where": "filters"},
    "fact survey": {"samples": "waves"},
    "intervals": {"replicates": "bootstrap"},
    "table union": {"of": "parts"},
    "table hierarchy": {"levels": "max_levels"},
    "retail calendar": {"ends": "year_ends"},
    "trim": {"top": "drop_above", "bottom": "drop_below", "top_n": "drop_largest", "by": "measure", "empty": "unranked: drop` for `empty: false"},
    "cap": {"top": "quantile", "by": "measure"},
    "sample whole": {"top": "above_quantile", "above": "above_value", "by": "measure"},
    "request": {"where": "filters"},
    "table groups": {"by": "per"},
    "fact sessions": {"by": "per"},
}
OLD_VALUES: dict[tuple[str, str], dict[str, str]] = {
    ("base measure", "read"): {"last": "closing", "first": "opening", "any": "touching", "days": "each_day", "start": "started", "end": "ended"},
}


def key_now(section: str, key: str) -> str | None:
    """What to say of an old key of a section: "`last` is now `last_day`"; None for a key that was not renamed."""
    new = OLD_KEYS.get(section, {}).get(key)
    return None if new is None else f"`{key}` is now `{new}`"


def sql_refused(value: object) -> str | None:
    """What to say of SQL given to a request's or a definition's `where`, which `filters` cannot hold as it is; None for a mapping, whose key was only renamed."""
    if not isinstance(value, str):
        return None
    sql = " ".join(value.split())
    return ("`where`: a request takes no SQL. `filters` compares a dimension with values (`\"filters\": {\"price\": {\"gt\": 100}}`); a condition over columns is a dimension of the model, "
            f"`dimensions: {{chosen: {{table: ..., expr: \"{sql if len(sql) <= 80 else sql[:80] + '...'}\"}}}}`, and then `\"filters\": {{\"chosen\": [true]}}`")


def value_now(section: str, key: str, value: object) -> str:
    """What to add to the error for an old value of a key: "; `read: last` is now `read: closing`"; "" for any other."""
    new = OLD_VALUES.get((section, key), {}).get(value) if isinstance(value, str) else None
    return "" if new is None else f"; `{key}: {value}` is now `{key}: {new}`"

MODIFIERS: dict[str, str] = {
    "change": "relative_change",
    "all": "total",
}                                                                   # a modifier's old word -> the word now


LIFE_IN_DAYS = {"W": 7, "M": 30}                                    # @W4, @M3: the first weeks and months (of 30 days) of a life


def _in_days(word: str) -> str | None:
    """@W4 and @M3 in days, the one way to write them now: D28, D90; None for another word."""
    m = re.fullmatch(r"([WM])([1-9]\d{0,3})", word, re.IGNORECASE)
    return f"D{int(m[2]) * LIFE_IN_DAYS[m[1].upper()]}" if m else None


def modifier_now(mod: str) -> str | None:
    """A modifier written with the word it has now, its brackets kept (`all(country)` -> `total(country)`, inside `share(...)` too); None when
    its word was not renamed."""
    m = re.fullmatch(r"(share\(\s*)?(\w+)(.*)", mod, re.DOTALL | re.IGNORECASE)
    new = MODIFIERS.get(m[2].lower()) or _in_days(m[2]) if m else None
    return f"{m[1] or ''}{new}{m[3]}" if m and new else None


def old_modifier(mod: str) -> str:
    """The end of the error for a modifier no model has: the new words of an old one ('' for any other)."""
    if now := modifier_now(mod):
        old, new = (re.sub(r"^share\(\s*", "", x, flags=re.IGNORECASE).split("(")[0].rstrip(")") for x in (mod, now))
        return f" (`@{old}` is now `@{new}`: write @{now})"
    return ""

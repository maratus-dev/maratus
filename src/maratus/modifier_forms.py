"""What to write for a modifier no model has: the form of the built-in one it stands near (`shift(1)` -> `@shift(1, month)`), by the word or by what
another tool calls it (lag, yoy, rolling), with the numbers and the unit already given."""
from __future__ import annotations

import difflib
import re

from .model.refs import UNIT_WORDS

ELSEWHERE = {"lag": "shift", "prev": "shift", "previous": "shift", "prior": "shift", "offset": "shift", "yoy": "relative_change", "mom": "relative_change", "growth": "relative_change",
             "pct_change": "relative_change", "diff": "delta", "difference": "delta", "rolling": "last", "trailing": "last", "moving": "last", "window": "last", "ytd": "to_date",
             "mtd": "to_date", "qtd": "to_date", "cumulative": "to_date", "like_for_like": "same_entities"}
UNIT = {"yoy": "year", "mom": "month", "ytd": "year", "qtd": "quarter", "mtd": "month"}
BACK = ("lag", "prev", "previous", "prior")      # their 1 is the row before
MEANT = {"shift": "so many periods away and their unit, -1 the one before", "parallel": "so many whole periods away and their unit, -1 the one before",
         "delta": "the change against the period so many units away, -1 the one before", "relative_change": "the change against the period so many units away, as a part of it, -1 the one before",
         "same_entities": "the entities present in the period so many units away too", "last": "so many units up to the last day of the row", "to_date": "from the start of the unit to the last day of the row"}
LIVES = re.compile(r"(?:d|day|days|life|first)_?\(?\s*(\d{1,4})?.*", re.IGNORECASE | re.DOTALL)


def right_form(mod: str) -> str:
    """The end of the error for an unknown modifier: the form meant; "" when none is near."""
    m = re.fullmatch(r"\s*(\w+)\s*(?:\((.*)\)?)?\s*", mod, re.DOTALL)
    if m is None:
        return ""
    word, args = m[1].lower(), m[2] or ""
    if word == "version":
        return ": write @version(first), @version(last) or @version(previous)"
    known = word if word in MEANT else ELSEWHERE.get(word) or next(iter(difflib.get_close_matches(word, MEANT, n=1, cutoff=0.75)), None)
    if known is None:
        if not (days := LIVES.fullmatch(mod.strip())) or not re.fullmatch(r"(d|day|days|life|first)(_?\d.*)?", word):
            return ""
        n = str(int(days[1])) if days[1] and int(days[1]) else "7"
        return f": days of life are @D{n} (the first {n} days), @DAY{n} (day {n} alone, 0 the first), @DAY{n}+ (from day {n} on) or @life(1, {n})"
    number = re.search(r"-?[1-9]\d{0,3}", args)
    unit = found[0].lower() if (found := re.search(UNIT_WORDS, args, re.IGNORECASE)) else UNIT.get(word)
    match known:
        case "to_date":
            form = f"to_date({unit if unit not in (None, 'day') else 'month'})"
        case "last":
            form = f"last({number[0].lstrip('-') if number else 7}, {unit or 'day'})"
        case _:
            away = number[0] if number else "-1"
            steps = "-" + away.lstrip("-") if word in BACK else away
            form = f"{known}({steps}, {unit or 'month'})"
    return f": write @{form}, {MEANT[known]}"

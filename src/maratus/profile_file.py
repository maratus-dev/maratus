"""A data profile as a JSON file: written by the command `profile` in the pipeline, read by a server (`Engine(...,
profile=...)`, `--profile`), and read again by the next run to take what has not changed (data_profile.py)."""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .data_gaps import FactDays
from .data_profile import Done, FactData, Profile, Unchecked
from .profile_db import Server
from .repeated_sums import RepeatedSum
from .totals_likely import Likely

VERSION = 1


def dump_profile(p: Profile) -> dict[str, Any]:
    """The profile as JSON data."""
    out = asdict(p)
    for f in out["facts"]:
        for k in ("last_day", "last_held"):
            f[k] = None if f[k] is None else f[k].isoformat()
    for d in out["days"]:
        d["first"], d["last"], d["gaps"] = str(d["first"]), str(d["last"]), [[str(a), str(b)] for a, b in d["gaps"]]
    return {"version": VERSION, **out}


def save_profile(p: Profile, path: str | Path) -> None:
    Path(path).write_text(json.dumps(dump_profile(p), ensure_ascii=False, indent=1), encoding="utf-8")


def _tuples(v: Any) -> Any:
    return tuple(_tuples(x) for x in v) if isinstance(v, list) else v


def load_profile(path: str | Path) -> Profile:
    """The profile written by `save_profile`; ValueError for a file of another version."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.pop("version", None) != VERSION:
        raise ValueError(f"{path}: not a data profile of version {VERSION}; write it again with the command `profile`")
    facts = tuple(FactData(**{**f, **{k: None if f.get(k) is None else dt.date.fromisoformat(f[k]) for k in ("last_day", "last_held")}}) for f in data.pop("facts"))
    unchecked = tuple(Unchecked(**u) for u in data.pop("unchecked"))
    done = tuple(Done(d["id"], tuple(d["versions"]), d["result"]) for d in data.pop("done"))
    day = dt.date.fromisoformat
    days = tuple(FactDays(d["fact"], day(d["first"]), day(d["last"]), tuple((day(a), day(b)) for a, b in d["gaps"]), d.get("part", "")) for d in data.pop("days", []))
    server = data.pop("server")
    totals = tuple(Likely(**x) for x in data.pop("totals", []))
    sums = tuple(RepeatedSum(**{**x, "measures": tuple(x["measures"])}) for x in data.pop("repeated_sums", []))
    keys = data.pop("keys")
    return Profile(facts=facts, days=days, totals=totals, repeated_sums=sums, unchecked=unchecked, done=done,
                   server=Server(server["zone"], server["days_ahead"], server["ignores_case"], _tuples(server["columns_ignoring_case"])),
                   keys=None if keys is None else _tuples(keys), **{k: _tuples(v) for k, v in data.items()})

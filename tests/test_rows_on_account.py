"""Every row of a fact on account: counted in the answer, left out by what the request itself says, or left out for a reason a note of the answer names.

PQS takes a row and asks for a query that must return it; here every row is asked after at once. The amount of row k is 4 to the power k, so the digits of a sum in
base 4 say how many times each row is in it: a row taken away would change the number by exactly its amount. No reference evaluator is needed, only `left_out`
below: a few lines a row, which say why it may be missing. On 25 December 2026 an answer left the customers too young for a life window out and said nothing
(the note YOUNG_COHORTS came that evening); these tests fail without it (tests/mutations/warnings.py).

Checked: sums and counts of a fact of customers (with guests, customers the table does not know and customers without a first day), of one with a `watermark` and of
one without customers; over life windows, trims (the largest customer of each row of the answer, guests kept or left out), filters and keys through joins with missing keys, `period`,
`cohort`, as_of; in the rows of the breakdown and in the total row. A row must be in the cell its own day, cohort and values say, once.

A row whose key finds no row of its table has no value there, so a filter on that dimension leaves it out, and the filter is the reason (tests/test_orphans.py holds
it as meant); counted in the empty group of a key, it must be told of (ORPHAN_ROWS). A row that several rules leave out needs a note only when none of them is the request's own.

Not checked: averages, distinct counts and formulas (a digit says nothing there), caps, shifts and windows over dates (a row is counted in several rows of the answer),
samples (the sum is scaled back), facts of intervals; nor whether the words of a note are right, only that its code is there."""
from __future__ import annotations

import datetime as dt
import random
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache

import duckdb
import pytest
from drawn_parts import EXAMPLES, parts, run_part
from hypothesis import event
from hypothesis import strategies as st

from maratus import Engine, build

FIRST, DAYS = dt.date(2026, 1, 1), 120
YOUNG = {"YOUNG_COHORTS", "AFTER_AS_OF", "PARTLY_LIVED"}
ORPHAN, NOBODY, UNDATED = {"ORPHAN_ROWS", "ORPHANS_IN_DATA"}, {"ROWS_WITHOUT_ENTITY"}, {"ROWS_WITHOUT_DATE"}
ASKED: set[str] = set()                # the request itself leaves the row out
BEFORE = {"DATED_BEFORE_ANCHOR"}       # a row dated before the day its customer came is in no cohort and no day of life from 0 on (SEMANTICS section 5)

MODEL = {
    "tables": {"people": {"key": "id"}, "ads": {"key": "ad"}},
    "entity": {"table": "people", "key": "id", "anchor": "came"},
    "facts": {"people": {"date": "came", "entity": "id"},
              "sales": {"date": "day", "entity": "who", "joins": {"ads": "ad"}},
              "paid": {"date": "day", "entity": "who", "joins": {"ads": "ad"}, "watermark": "max(day) - INTERVAL 20 DAY"},
              "costs": {"date": "day", "joins": {"ads": "ad"}}},
    "dimensions": {"country": {"table": "people"}, "channel": {"table": "ads"}},
    "measures": {"sold": {"fact": "sales", "agg": "sum", "expr": "worth"}, "sales": {"fact": "sales", "agg": "count"},
                 "received": {"fact": "paid", "agg": "sum", "expr": "worth"}, "payments": {"fact": "paid", "agg": "count"},
                 "cost": {"fact": "costs", "agg": "sum", "expr": "worth"}, "bills": {"fact": "costs", "agg": "count"}},
    "modifiers": {"no_top1": {"trim": {"measure": "sold", "drop_largest": 1}}, "known_no_top1": {"trim": {"measure": "sold", "drop_largest": 1, "unranked": "drop"}},
                  "ad": {"filters": {"channel": "ad"}}, "not_ad": {"filters": {"channel": {"not": ["ad"]}}}},
}
COUNTS = {"sold": ("sales", "sales"), "received": ("payments", "paid"), "cost": ("bills", "costs")}       # a sum -> the count of the same rows, their fact
LIVES = {"D7": (0, 6), "D30": (0, 29), "life(3, 20)": (3, 20), "DAY10": (10, 10), "DAY5+": (5, None), "life(-10, 5)": (-10, 5)}
CHANNEL = {"ad": lambda v: v == "ad", "not_ad": lambda v: v != "ad"}
FILTERS = {"country": [(["DE"], lambda v: v == "DE"), ({"not": ["DE"]}, lambda v: v != "DE"), ({"empty": True}, lambda v: v is None), ({"empty": False}, lambda v: v is not None)],
           "channel": [(["ad"], lambda v: v == "ad"), ({"not": ["ad"]}, lambda v: v != "ad"), ({"empty": False}, lambda v: v is not None)]}


@dataclass(frozen=True, slots=True)
class Row:
    k: int                      # its place: its amount is 4 ** k
    day: dt.date | None
    who: int | None
    ad: int | None


@dataclass(frozen=True, slots=True)
class Shop:
    """The rows of one drawn shop, and an engine over them."""
    engine: Engine
    people: dict[int, tuple[dt.date | None, str | None]]
    ads: dict[int, str | None]
    facts: dict[str, list[Row]]
    marked: dt.date             # the last day known of `paid`


@cache
def shop(seed: int) -> Shop:
    """A few customers and some forty rows a fact; one in eight has no customer, one the table does not know, no day or no ad."""
    r = random.Random(seed)

    def day() -> dt.date:
        return FIRST + dt.timedelta(days=r.randrange(DAYS))

    def maybe(x, none=None):
        return none if r.randrange(8) == 0 else x
    people = {i: (maybe(day()), maybe(r.choice(["DE", "FR"]))) for i in range(1, 10)}
    ads = {1: "ad", 2: "mail", 3: None}
    facts = {f: [Row(k, maybe(day()), maybe(maybe(r.randint(1, 9), 99)) if f != "costs" else None, maybe(maybe(r.randint(1, 3), 77))) for k in range(40)] for f in ("sales", "paid", "costs")}
    con = duckdb.connect()

    def table(name: str, columns: str, rows: list[tuple]) -> None:
        con.execute(f"CREATE TABLE {name} ({columns})")
        con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(rows[0]))})", rows)
    table("people", "id INT, came DATE, country VARCHAR", [(i, *x) for i, x in people.items()])
    table("ads", "ad INT, channel VARCHAR", list(ads.items()))
    for f, rows in facts.items():
        table(f, "worth DECIMAL(38, 0), day DATE, who INT, ad INT", [(4 ** x.k, x.day, x.who, x.ad) for x in rows])
    marked = max(x.day for x in facts["paid"] if x.day) - dt.timedelta(days=20)
    return Shop(Engine(build(MODEL), con=con), people, ads, facts, marked)


def parsed(ref: str) -> tuple[str, tuple[int, int | None] | None, str | None, list[str]]:
    name, *mods = ref.split("@")
    return name, next((LIVES[m] for m in mods if m in LIVES), None), next((m for m in mods if "top1" in m), None), [m for m in mods if m in CHANNEL]


def month(d: dt.date | None) -> dt.date | None:
    return d and d.replace(day=1)


def left_out(s: Shop, fact: str, x: Row, life, channels: list[str], req: dict, by: list[str]) -> set[str] | None:
    """Why a row is not in a measure of the fact before any trim: None, it must be; ASKED, the request says so; else the codes one of which must be among the notes."""
    why = list(reasons(s, fact, x, life, channels, req, by))
    return None if not why else ASKED if ASKED in why else set().union(*why)


def reasons(s: Shop, fact: str, x: Row, life, channels: list[str], req: dict, by: list[str]) -> Iterator[set[str]]:
    """Every rule that leaves the row out."""
    as_of = dt.date.fromisoformat(req["as_of"])
    known = min(as_of, s.marked) if fact == "paid" else as_of
    period, cohort = ([dt.date.fromisoformat(d) for d in req[k]] if k in req else None for k in ("period", "cohort"))
    owned, cohorts = fact != "costs", bool(life or cohort or "cohort_month" in by)
    came, country = s.people.get(x.who, (None, None))
    channel = s.ads.get(x.ad)
    passes = [FILTERS["country"][req["_country"]][1](country)] if "_country" in req else []
    passes += [FILTERS["channel"][req["_channel"]][1](channel)] if "_channel" in req else []
    if not all([*passes, *(CHANNEL[c](channel) for c in channels)]):
        yield ASKED                             # a key that finds no row has no value: the filter is the reason (tests/test_orphans.py holds it as meant)
    if x.day is not None and x.day > as_of:
        yield ASKED
    elif x.day is not None and x.day > known:
        yield {"WATERMARK"}
    start = came if owned else x.day            # the day its cohort is counted from
    if x.day is None and (life or period or cohort or owned and cohorts):
        yield UNDATED
    elif not life and period and not period[0] <= x.day <= period[1]:
        yield ASKED
    if cohorts and start is None:
        if owned and x.day is not None:
            yield BEFORE if x.who in s.people and (life is None or life[0] >= 0) else NOBODY
    elif cohorts:
        first, last = life or (0, None)
        lived = (x.day - start).days if owned and x.day is not None else max(first, 0)
        if lived < 0 <= first:
            yield BEFORE
        elif lived < first or last is not None and lived > last:
            yield ASKED
        if start > as_of or any(not p[0] <= start <= p[1] for p in (period if life else None, cohort) if p):
            yield ASKED                         # nobody comes after as_of: it is not known yet
        if life and start + dt.timedelta(days=max(0, first if last is None else last)) > known:
            yield YOUNG | ({"WATERMARK"} if known < as_of else set())


def cell(s: Shop, fact: str, x: Row, life, by: list[str]) -> tuple:
    """The row of the answer a row is counted in."""
    came, country = s.people.get(x.who, (None, None))
    start = came if fact != "costs" else x.day
    of = {"month": month(start if life else x.day), "cohort_month": month(start), "country": country, "channel": s.ads.get(x.ad)}
    return tuple(of[d] for d in by)


def account(s: Shop, ref: str, req: dict, by: list[str]) -> tuple[dict[tuple, set[int]], dict[int, set[str]]]:
    """Of a measure in the rows by `by`: the places of the rows each cell must hold, and why each other row is in none."""
    name, life, trim, channels = parsed(ref)
    fact = COUNTS[name][1]

    def held(f: str) -> dict[tuple, list[Row]]:
        cells = defaultdict(list)
        for x in s.facts[f]:
            why = left_out(s, f, x, life, channels, req, by)
            if why is None:
                cells[cell(s, f, x, life, by)].append(x)
            elif f == fact:
                out[x.k] = why
        return cells
    out: dict[int, set[str]] = {}
    cells = held(fact)
    if trim and fact != "costs":
        ranked = cells if fact == "sales" else held("sales")
        for key, rows in cells.items():
            scores = defaultdict(int)
            for x in ranked.get(key, []):
                if x.who is not None:
                    scores[x.who] += 4 ** x.k
            top = max(scores, key=scores.__getitem__) if scores else None
            for x in rows:
                if x.who is None and trim.startswith("known"):
                    out[x.k] = {"NOT_RANKED"}
                elif x.who is not None and x.who == top:
                    out[x.k] = ASKED
    return {key: kept for key, rows in cells.items() if (kept := {x.k for x in rows if x.k not in out})}, out


def orphaned(s: Shop, ref: str, want: dict[tuple, set[int]], by: list[str]) -> list[int]:
    """The rows counted in the empty group of a key of `by` because their own key finds no row of its table."""
    lost = {x.k for x in s.facts[COUNTS[ref.split("@")[0]][1]]
            if "country" in by and x.who is not None and x.who not in s.people or "channel" in by and x.ad is not None and x.ad not in s.ads}
    return sorted(lost & set().union(*want.values()))


def digits(value) -> dict[int, int]:
    """How many times each row is in a sum, by its place."""
    n, k, out = int(value or 0), 0, {}
    while n:
        n, d = divmod(n, 4)
        if d:
            out[k] = d
        k += 1
    return out


def check(req: dict) -> None:
    s = shop(req["shop"])
    asked = {k: v for k, v in req.items() if not k.startswith("_") and k != "shop"}
    asked["measures"] = [m for ref in req["measures"] for m in (ref, "@".join([COUNTS[ref.split("@")[0]][0], *ref.split("@")[1:]]))]
    answer = s.engine.run(asked)
    codes = {n.code for n in answer.notes}
    levels = [(req["by"], [r for r in answer.rows if not (req.get("totals") and r[-1])])] + ([([], [r for r in answer.rows if r[-1]])] if req.get("totals") else [])
    for ref in req["measures"]:
        j = answer.columns.index(ref)
        for by, rows in levels:
            want, out = account(s, ref, req, by)
            if orphans := orphaned(s, ref, want, by):
                assert ORPHAN & codes, f"{asked}\n{ref}: rows {orphans} are in an empty group for a key that finds no row, and no note says so; notes: {sorted(codes)}\n{answer.sql}"
            for k, why in out.items():
                assert why is ASKED or not why or why & codes, f"{asked}\n{ref}: row {k} is left out and no note says why ({' or '.join(sorted(why))}); notes: {sorted(codes)}\n{answer.sql}"
            got = {tuple(r[:len(by)]): r[j:j + 2] for r in rows}
            assert len(got) == len(rows), f"{asked}: a key twice"
            for key in {*got, *want}:
                total, count = got.get(key, (None, None))
                held = digits(total)
                assert held == dict.fromkeys(want.get(key, ()), 1), \
                    f"{asked}\n{ref} at {key}: rows {held} (place: times), by the account {sorted(want.get(key, ()))}; left out: { {k: sorted(v) for k, v in out.items()} }\n{answer.sql}"
                assert (count or 0) == len(held), f"{asked}\n{ref} at {key}: {count} rows counted, {len(held)} summed"
    event(f"notes: {', '.join(sorted(codes & (YOUNG | ORPHAN | NOBODY | UNDATED | {'WATERMARK', 'NOT_RANKED'})))}")


@st.composite
def requests(draw, lives=True, trims=True, joins=True):
    def ref() -> str:
        name = draw(st.sampled_from(["sold", "sold", "received", "cost"]))
        mods = [draw(st.sampled_from([x for x in [*LIVES, "D30"] if name != "cost" or LIVES[x][0] >= 0]))] if lives and draw(st.integers(0, 3)) else []
        mods += [draw(st.sampled_from(["no_top1", "known_no_top1"]))] if trims and name != "cost" and draw(st.booleans()) else []
        return "@".join([name, *mods, *([draw(st.sampled_from(list(CHANNEL)))] if joins and draw(st.integers(0, 3)) == 0 else [])])
    refs = list(dict.fromkeys(ref() for _ in range(draw(st.integers(1, 2)))))
    keys = ["month", "cohort_month", "channel", *(["country"] if not any(m.startswith("cost") for m in refs) else [])]
    req = {"shop": draw(st.integers(0, 11)), "measures": refs, "by": draw(st.lists(st.sampled_from(keys), max_size=2, unique=True)),
           "as_of": str(FIRST + dt.timedelta(days=draw(st.integers(20, DAYS + 40)))), "fill": False}

    def days() -> list[str]:
        a = draw(st.integers(0, DAYS))
        return [str(FIRST + dt.timedelta(days=x)) for x in (a, a + draw(st.integers(0, 80)))]
    if draw(st.booleans()):
        req["period"] = days()
    if draw(st.integers(0, 4)) == 0:
        req["cohort"] = days()
    for d in ("country", "channel"):
        if joins and d in keys and draw(st.integers(0, 3)) == 0:
            n = draw(st.integers(0, len(FILTERS[d]) - 1))
            req.setdefault("filters", {})[d] = FILTERS[d][n][0]
            req[f"_{d}"] = n
    if req["by"] and draw(st.integers(0, 2)) == 0:
        req["totals"] = True
    return req


KINDS = {"lives": lambda: requests(trims=False, joins=False), "trims": lambda: requests(joins=False), "joins": lambda: requests(lives=False, trims=False), "all": requests}
SHARDS = parts(EXAMPLES)
CASES = {"lives": [        # the customers too young for the window, in one number: nothing said so until 25 December 2026
    {"shop": 0, "measures": ["cost@D7"], "by": [], "as_of": "2026-01-21", "fill": False}, {"shop": 0, "measures": ["sold@D30"], "by": [], "as_of": "2026-04-01", "fill": False},
    {"shop": 4, "measures": ["sold@D30"], "by": ["cohort_month"], "as_of": "2026-04-01", "fill": False}]}


@pytest.mark.parametrize("shard", range(SHARDS))
@pytest.mark.parametrize("kind", KINDS)
def test_every_row_is_counted_or_its_absence_is_said(kind, shard):
    run_part(lambda req: check(req), f"account_{kind}", KINDS[kind](), CASES.get(kind, []), EXAMPLES, shard, SHARDS)

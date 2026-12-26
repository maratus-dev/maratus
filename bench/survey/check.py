"""Ask the twenty questions of questions.md through the engine and compare with hand/qNN.sql.

Usage: python check.py DATA_DIR [qNN ...] [--wrong] [--sabotage]

One request per question, no arithmetic on the answer in Python (percentages, millions and rounding are in the request).
A margin of error comes as the interval (columns __low and __high): the hand standard errors, margins and z are compared
as the bounds they make, not as columns.
Every value of every row of the hand answer is compared: a number within half a unit of the last decimal the hand SQL
rounds to (the engine rounds nothing), text exactly, the rows in the order of their keys. --wrong also asks the natural
first request of each question; --sabotage moves one hand number and expects the check to fail.
"""
import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from maratus import Engine
from maratus.errors import QueryError

Z = 1.6448536269514722  # the hand answers' 90 % multiplier


def connect(data: str) -> duckdb.DuckDBPyConnection:
    tmp = (HERE.parents[1] / ".slot" / "tmp").resolve()
    tmp.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{tmp.as_posix()}'")
    # the published file and its companion of replicate weights side by side, one row each: the fact's design names them
    con.execute(f"CREATE VIEW puf AS SELECT * FROM read_parquet('{data}/pulse_puf.parquet') AS p"
                f" JOIN read_parquet('{data}/pulse_repwgt.parquet') AS r USING (SCRAM, WEEK)")
    return con


def define(of: str, where: dict) -> dict:
    return {"of": of, "filters": where}


def asked(defs: dict, formulas: dict, waves: list | None = None, by: list | None = None, **more) -> dict:
    req = {"measures": list(formulas), "define": defs, "formulas": formulas, **more}
    if waves:
        req["filters"] = {"wave": waves}
    if by:
        req["by"] = by
    return req


def pct(num: str, den: str) -> str:
    return f"100 * {num} / {den}"


def mil(x: str) -> str:
    return f"{x} / 1000000"


def not88(dim: str) -> dict:
    return {dim: {"empty": False}}  # -88 is declared missing


def share_of(base: str, dim: str, chosen: list, valid: dict, extra: dict | None = None) -> tuple[dict, str]:
    """Definitions `yes` and `valid` of a base measure, and the percentage of one over the other."""
    keep = extra or {}
    defs = {"yes": define(base, {**keep, dim: chosen}), "valid": define(base, {**keep, **valid})}
    return defs, pct("yes", "valid")


def q05() -> dict:
    defs, p = share_of("households", "snap", [1], not88("snap"))
    return asked(defs, {"n": "yes", "p": p, "m": mil("yes")}, [63], ["wave"])


def q09() -> dict:
    seen = {"price_change": [1]}
    defs = {"low": define("adults", {**seen, "cope_lower_price": [1]}), "low_v": define("adults", {**seen, **not88("cope_lower_price")}),
            "no": define("adults", {**seen, "cope_none": [1]}), "no_v": define("adults", {**seen, **not88("cope_none")})}
    return asked(defs, {"a": pct("low", "low_v"), "b": pct("no", "no_v"), "m": mil("low_v")}, [63], ["wave"])


def q12() -> dict:
    snap = {"snap": [1]}
    yes, valid = {**snap, "free_food": [1]}, {**snap, "free_food": [1, 2]}
    defs = {"y": define("adults", yes), "v": define("adults", valid), "yu": define("respondents", yes), "vu": define("respondents", valid)}
    return asked(defs, {"a": pct("y", "v"), "b": pct("yu", "vu"), "m": mil("y")}, [63], ["wave"])


def q15() -> dict:
    yes, valid = {"children": ["yes"], "school_meals": [1]}, {"children": ["yes"], **not88("school_meals")}
    defs = {"y": define("adults", yes), "v": define("adults", valid), "yu": define("respondents", yes), "vu": define("respondents", valid)}
    return asked(defs, {"a": pct("y", "v"), "b": pct("yu", "vu"), "m": mil("v")}, [63], ["wave"])


def requests() -> dict[str, dict]:
    disability = {"yes": define("adults", {"disability": ["yes"]}), "valid": define("adults", {"disability": ["yes", "no"]})}
    rent = {"tenure": [3]}
    q = {
        "q01": asked({}, {"w": "adults", "n": "respondents", "m": mil("adults")}, None, ["wave"]),
        "q02": asked(*_with(share_of("adults", "vaccinated", [1], {"vaccinated": [1, 2]}), lambda p: {"p": p, "m": mil("valid")}), [63], ["wave"]),
        "q03": asked(*_with(share_of("adults", "food_sufficiency", [3, 4], {"food_sufficiency": [1, 2, 3, 4]}),
                            lambda p: {"p": p, "a": mil("yes"), "b": mil("valid")})),
        "q04": asked(disability, {"p": pct("yes", "valid")}, [63], ["wave"]),
        "q05": q05(),
        "q06": asked(*_with(share_of("households", "rent_current", [2], {"rent_current": [1, 2]}, rent),
                            lambda p: {"p": p, "m": mil("yes")}), [63], ["wave"]),
        "q07": asked(*_with(share_of("adults", "gad2", ["positive"], {"gad2": ["positive", "negative"]}), lambda p: {"p": p}), None, ["wave"]),
        "q08": asked({"low": define("adults", {"income": [1, 2, 3]}), "valid": define("adults", {"income": {"between": [1, 8]}}),
                      "miss": define("adults", {"income": {"empty": True}})},
                     {"p": pct("low", "valid"), "q": pct("miss", "adults")}, [63], ["wave"]),
        "q09": q09(),
        "q10": asked({"c": define("adults", {"used_credit": [1]}), "cv": define("adults", not88("used_credit")),
                      "s": define("adults", {"used_savings": [1]}), "sv": define("adults", not88("used_savings"))},
                     {"a": pct("c", "cv"), "b": pct("s", "sv")}, [63], ["wave"]),
        "q11": asked({"hard": define("adults", {"expense_difficulty": [3, 4]}), "very": define("adults", {"expense_difficulty": [4]}),
                      "valid": define("adults", {"expense_difficulty": [1, 2, 3, 4]})},
                     {"a": pct("hard", "valid"), "b": pct("very", "valid")}, [63], ["region", "region_name"]),
        "q12": q12(),
        "q13": asked({"pr": define("adults", {"private_insurance": [1]}), "prv": define("adults", {"private_insurance": [1, 2]}),
                      "pu": define("adults", {"public_insurance": [1]}), "puv": define("adults", {"public_insurance": [1, 2]}),
                      "prm": define("adults", {"private_insurance": {"empty": True}}), "pum": define("adults", {"public_insurance": {"empty": True}})},
                     {"a": pct("pr", "prv"), "b": pct("pu", "puv"), "c": pct("prm", "adults"), "d": pct("pum", "adults")}, [63], ["wave"]),
        "q14": asked({"am": define("adults", {"anxious": {"empty": True}}), "dm": define("adults", {"disability_unanswered": ["yes"]}),
                      "pos": define("adults", {"gad2": ["positive"]}), "valid": define("adults", {"gad2": ["positive", "negative"]})},
                     {"a": pct("am", "adults"), "b": pct("dm", "adults"), "c": pct("pos", "valid"), "d": pct("pos", "adults")}, [60, 61, 62], ["wave"]),
        "q15": q15(),
        "q16": {"measures": ["p", "m"], "formulas": {"p": "100 * fi_share", "m": mil("fi_people")},
                "by": ["wave"], "filters": {"wave": [63]}, "intervals": 0.9},
        "q17": {"measures": ["a", "b", "d"],
                "formulas": {"a": "100 * fi_share@wk52", "b": "100 * fi_share@wk63", "d": "100 * fi_change"}, "intervals": 0.9},
        "q18": {"measures": ["total", "mean", "households_m"], "by": ["wave"], "filters": {"wave": [63]},
                "formulas": {"total": mil("food_spend"), "mean": "spend_mean", "households_m": mil("food_reporters")}, "intervals": 0.9},
        "q19": {"measures": ["p"], "formulas": {"p": "100 * fi_share"}, "by": ["state"], "totals": True,
                "filters": {"wave": [63]}, "intervals": 0.9},
        "q20": asked({"ever_long": define("adults", {"long_covid": [1]}), "yes": define("adults", {"had_covid": [1], "long_covid": [1]}),
                      "valid": define("adults", {"had_covid": [1], "long_covid": [1, 2]})},
                     {"a": pct("ever_long", "adults"), "b": pct("yes", "valid"), "c": mil("yes"), "d": mil("valid")}, [63], ["wave"]),
    }
    return q


def _with(made: tuple[dict, str], formulas) -> tuple[dict, dict]:
    defs, p = made
    return defs, formulas(p)


# The decimals of each value column of the hand SQL, in order (None: compared exactly).
DECIMALS = {
    "q01": [0, 0, 3], "q02": [3, 3], "q03": [3, 3, 3], "q04": [3], "q05": [0, 3, 3], "q06": [3, 3], "q07": [3],
    "q08": [3, 3], "q09": [3, 3, 3], "q10": [3, 3], "q11": [3, 3], "q12": [3, 3, 3], "q13": [3, 3, 3, 3],
    "q14": [3, 3, 3, 3], "q15": [3, 3, 3], "q16": [3, 3, 3, 3, 3, 3],
    "q17": [3, 3, 3, 3, 3], "q18": [2, 2, 2, 2, 2, 2, 2], "q19": [3, 2, 2], "q20": [3, 3, 2, 2],
}


def rows_of(name: str, result) -> list[tuple]:
    """The engine's rows cut to the shape of the hand answer: the keys, then the values (an estimate, its two bounds)."""
    at = {c: i for i, c in enumerate(result.columns)}
    rows = [tuple(r) for r in result.rows]

    def take(row: tuple, *names: str) -> tuple:
        return tuple(row[at[n]] for n in names)

    bounds = ("__low", "__high")
    if name == "q16":
        return [take(r, "wave", "p", *(f"p{b}" for b in bounds), "m", *(f"m{b}" for b in bounds)) for r in rows]
    if name == "q17":
        return [take(r, "a", "b", "d", *(f"d{b}" for b in bounds)) for r in rows]
    if name == "q18":
        return [take(r, "wave", "total", *(f"total{b}" for b in bounds), "mean", *(f"mean{b}" for b in bounds), "households_m") for r in rows]
    if name == "q19":  # the three areas asked for, out of every state and the total
        label = {"13": "Georgia", "56": "Wyoming"}
        out = {"United States": take(next(r for r in rows if r[at["is_total"]]), "p", "p__low", "p__high")}
        for r in rows:
            if not r[at["is_total"]] and r[at["state"]] in label:
                out[label[r[at["state"]]]] = take(r, "p", "p__low", "p__high")
        return [(a, *out[a]) for a in ("United States", "Georgia", "Wyoming")]
    return rows


def shaped(name: str, hand: list[tuple]) -> list[tuple]:
    """The hand answer in the engine's shape: an estimate and its interval (the hand's standard errors and z are not given)."""
    if name == "q16":
        return [(w, p, lo, hi, m, m - moe_m, m + moe_m) for w, p, _se, _moe, lo, hi, m, _se_m, moe_m in hand]
    if name == "q17":
        return [(a, b, d, lo, hi) for _f, _t, a, b, d, _se, _moe, lo, hi, _z, _words in hand]
    if name == "q18":
        return [(63, t, t - moe_t, t + moe_t, mean, mean - moe, mean + moe, hh) for t, _s, moe_t, mean, _sm, moe, hh in
                [r[-7:] for r in hand]]
    if name == "q19":
        return [(area, p, lo, hi) for area, p, _se, _moe, lo, hi in hand]
    return hand


def compare(name: str, got: list[tuple], hand: list[tuple]) -> list[str]:
    bad: list[str] = []
    if len(got) != len(hand):
        return [f"rows: engine {len(got)}, hand {len(hand)}"]
    decimals = DECIMALS[name]
    for n, (g, h) in enumerate(zip(got, hand, strict=True)):
        keys = len(h) - len(decimals)
        if len(g) != len(h):
            return [f"columns: engine {len(g)}, hand {len(h)}: {g} / {h}"]
        for i, (a, b) in enumerate(zip(g, h, strict=True)):
            d = None if i < keys else decimals[i - keys]
            slack = 1.0 if name in ("q16", "q18") else 0.5  # a bound made of a rounded estimate and a rounded margin
            same = a == b if d is None else abs(float(a) - float(b)) <= slack * 10 ** -d + 1e-9 * max(1.0, abs(float(b)))
            if not same:
                bad.append(f"row {n} column {i}: engine {a!r}, hand {b!r}")
    return bad


def hand_rows(con, data: str, name: str) -> tuple[list[tuple], float]:
    sql = (HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", data)
    start = time.perf_counter()
    rows = con.execute(sql).fetchall()
    return rows, time.perf_counter() - start


def wrong_requests() -> dict[str, dict]:
    """The request a hurried user writes first, one per question (the plausible wrong answer of questions.md)."""
    week = {"wave": [63]}

    def over_all(dim: str, chosen: list, base: str = "adults", waves=week, by: list | None = None) -> dict:
        req = {"measures": ["p"], "define": {"yes": define(base, {dim: chosen})}, "formulas": {"p": pct("yes", base)}}
        if waves:
            req["filters"] = waves
        if by:
            req["by"] = by
        return req

    return {
        "q01": {"measures": ["adults"]},
        "q02": over_all("vaccinated", [1]),
        "q03": over_all("food_sufficiency", [3, 4], waves=None),
        "q04": over_all("disability", ["yes"]),
        "q05": {"measures": ["p"], "define": {"x": define("adults", {"snap": [1]})}, "formulas": {"p": pct("x", "adults")}, "filters": week},
        "q06": over_all("rent_current", [2], "households"),
        "q07": over_all("anxious", [4], waves=None, by=["wave"]),
        "q08": over_all("income", [1, 2, 3]),
        "q09": over_all("cope_lower_price", [1]),
        "q10": over_all("used_credit", [1]),
        "q11": {"measures": ["adults"], "by": ["region", "expense_difficulty"], "filters": week},
        "q12": over_all("free_food", [1]),
        "q13": over_all("private_insurance", [1]),
        "q14": over_all("gad2", ["positive"], waves={"wave": [60, 61, 62]}, by=["wave"]),
        "q15": over_all("school_meals", [1]),
        "q16": {"measures": ["fi_share"], "filters": week, "intervals": 0.9},
        "q17": {"measures": ["fi_share"], "by": ["wave"], "filters": {"wave": [52, 63]}, "intervals": 0.9},
        "q18": {"measures": ["food_spend", "adults"], "filters": week, "intervals": 0.9},
        "q19": {"measures": ["fi_share"], "by": ["state"], "totals": True, "filters": week, "intervals": 0.9},
        "q20": {"measures": ["adults"], "by": ["long_covid"], "filters": week},
    }


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if not args:
        raise SystemExit(__doc__)
    data = Path(args[0]).resolve().as_posix()
    names = args[1:] or list(requests())
    con = connect(data)
    engine = Engine.from_file(HERE / "model.yaml", con=con)
    failed = []
    for name in names:
        hand, hand_seconds = hand_rows(con, data, name)
        hand = shaped(name, hand)
        if "--sabotage" in flags:  # one number of the hand answer moved by 0.01: the check must notice
            last = list(hand[-1])
            i = next(i for i in range(len(last) - 1, -1, -1) if isinstance(last[i], (int, float)))
            last[i] = float(last[i]) + 1.0
            hand = [*hand[:-1], tuple(last)]
        start = time.perf_counter()
        result = engine.run(requests()[name])
        seconds = time.perf_counter() - start
        got = rows_of(name, result)
        bad = compare(name, got, hand)
        print(f"== {name}: {'OK' if not bad else 'DIFFERS'}; rows {len(hand)}, values {len(hand) * len(DECIMALS[name])};"
              f" engine {seconds:.3f} s, hand {hand_seconds:.3f} s")
        for line in bad[:6]:
            print("   ", line)
        for note in result.notes:
            if note.code != "DEFINED":
                print(f"    {note.code}: {note}")
        if bad:
            failed.append(name)
        if "--wrong" in flags:
            req = wrong_requests()[name]
            try:
                wrong = engine.run(req)
            except QueryError as e:  # an error is an answer too: it is printed
                print("    wrong request refused:", e)
                continue
            print("    wrong request:", list(wrong.columns))
            keep = wrong.rows
            if name == "q19":
                keep = [r for r in wrong.rows if r[0] in ("13", "56") or r[-1] is True]
            for r in keep[:14]:
                print("     ", r)
            print("    notes:", [note.code for note in wrong.notes])
    print("differs:", failed or "none")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

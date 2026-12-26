"""Ask the twenty questions of the engine and compare with the hand SQL: python -X utf8 check.py DATA_DIR [qNN ...] [--sabotage]

DATA_DIR is the data set's folder (with parquet/ in it) or the parquet folder. --sabotage adds 1 to one number of the hand
answer of each question, which must then fail: a check of the check.

One request per question. The answers are reshaped to the hand
rows (columns matched, a total row's numbers put beside each row, one row of columns cut into one row per group), with no
arithmetic.
"""

import datetime
import sys
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import hand

from maratus import Engine

HERE = Path(__file__).resolve().parent
TABLES = ["plans", "organizations", "users", "subscriptions", "invoices", "usage_events"]
AS_OF = "2025-12-31"
YEAR = ["2025-01-01", "2025-12-31"]

Row = dict[str, Any]
Rows = list[tuple[Any, ...]]


def month(value: Any) -> str:
    return value.strftime("%Y-%m")


def split(answer: list[Row]) -> tuple[list[Row], Row | None]:
    """The rows of the breakdown, and the totals row if the request asked for one."""
    return [r for r in answer if not r.get("is_total")], next((r for r in answer if r.get("is_total")), None)


def labelled(answer: list[Row], keys: list[str], columns: list[str]) -> Rows:
    """Rows of the answer as tuples, the totals row's keys written 'all' as the hand SQL writes them."""
    return [tuple("all" if r.get("is_total") else r[k] for k in keys) + tuple(r[c] for c in columns) for r in answer]


# ---------------------------------------------------------------- the requests
QUESTIONS: dict[str, tuple[list[dict[str, Any]], Callable[..., tuple[Rows, Rows]]]] = {}
VERDICT: dict[str, str] = {}
TOLERANCE: dict[str, float] = {}


def question(name: str, verdict: str, *requests: dict[str, Any], tolerance: float = 1e-6) -> Callable[[Callable], Callable]:
    """Register a question: its verdict, its requests, the absolute tolerance (the hand SQL rounds some columns)."""
    def register(shape: Callable) -> Callable:
        QUESTIONS[name] = ([{"as_of": AS_OF, **r} for r in requests], shape)
        VERDICT[name], TOLERANCE[name] = verdict, tolerance
        return shape

    return register


@question("q01", "SAID", {"measures": ["paying_orgs", "mrr", "arr"], "by": ["tier", "billing_interval"], "totals": True})
def q01(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    return labelled(a, ["tier", "billing_interval"], ["paying_orgs", "mrr", "arr"]), hand_rows


@question("q02", "SAID", {"measures": ["event_users", "event_orgs", "events", "anonymous_events"], "by": ["day"], "period": ["2025-12-18", AS_OF]})
def q02(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    return labelled(a, ["day"], ["event_users", "event_orgs", "events", "anonymous_events"]), hand_rows


@question("q03", "SAID", {"measures": ["charges@unpaid_charge", "charge_orgs@unpaid_charge", "billed@unpaid_charge"],
                          "by": ["charge_outcome", "sub_state"], "period": ["2025-12-02", AS_OF]})
def q03(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    return labelled(a, ["charge_outcome", "sub_state"], ["charges@unpaid_charge", "charge_orgs@unpaid_charge", "billed@unpaid_charge"]), hand_rows


@question("q04", "SAID", {"measures": ["new_orgs@after(2025-12-25)", "new_orgs", "new_orgs@ever_paid", "new_users@after(2025-12-25)", "new_users"],
                          "by": ["channel"], "period": ["2025-12-01", AS_OF]})
def q04(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["new_orgs@after(2025-12-25)", "new_orgs", "new_orgs@ever_paid", "new_users@after(2025-12-25)", "new_users"]
    return labelled(a, ["channel"], columns), hand_rows


@question("q05", "SAID", {"measures": ["seats", "active_members", "seats_over", "mrr", "orgs_over_limit", "extra_users"],
                          "by": ["org", "tier_now"], "filters": {"tier_now": {"empty": False}}, "having": {"seats_over": {"gt": 0}},
                          "sort": "seats_over", "limit": 20, "totals": True})
def q05(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    rows, total = split(a)
    assert total is not None
    got = [(r["org"], r["tier_now"], r["seats"], r["active_members"], r["seats_over"], r["mrr"],
            total["orgs_over_limit"], total["extra_users"]) for r in rows]
    return got, hand_rows


@question("q06", "SAID", {"measures": ["mrr_before", "first_mrr", "reactivation_mrr", "expansion_mrr", "contraction_mrr", "churned_mrr", "mrr"],
                          "by": ["month"], "period": YEAR})
def q06(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["mrr_before", "first_mrr", "reactivation_mrr", "expansion_mrr", "contraction_mrr", "churned_mrr", "mrr"]
    return [(month(r["month"]), *[r[c] for c in columns]) for r in a], hand_rows


@question("q07", "SAID", {"measures": ["paying_at_start", "churned_orgs", "logo_churn_rate", "gained_orgs", "paying_orgs"], "by": ["month"], "period": YEAR},
          tolerance=5e-5)
def q07(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["paying_at_start", "churned_orgs", "logo_churn_rate", "gained_orgs", "paying_orgs"]
    return [(month(r["month"]), *[r[c] for c in columns]) for r in a], hand_rows


@question("q08", "SAID", {"measures": ["paying_orgs@shift(-1, year)", "paying_orgs", "mrr@shift(-1, year)", "mrr", "net_retention", "gross_retention"],
                          "by": ["tier_year_ago"], "filters": {"tier_year_ago": {"empty": False}}, "totals": True}, tolerance=5e-5)
def q08(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["paying_orgs@shift(-1, year)", "paying_orgs", "mrr@shift(-1, year)", "mrr", "net_retention", "gross_retention"]
    return labelled(a, ["tier_year_ago"], columns), hand_rows


@question("q09", "SAID", {"measures": ["cancellations", "cancelled_mrr", "cancellations_returned"], "by": ["cancel_reason"],
                          "period": ["2025-10-01", AS_OF], "sort": "cancelled_mrr"})
def q09(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    return labelled(a, ["cancel_reason"], ["cancellations", "cancelled_mrr", "cancellations_returned"]), hand_rows


@question("q10", "SAID", {"define": {"dau": {"of": "event_users", "agg": "avg", "per": "day"}},
                          "formulas": {"stickiness": "dau / nullif(event_users, 0)"},
                          "measures": ["event_users", "dau", "stickiness", "event_orgs"], "by": ["month"], "period": YEAR}, tolerance=0.05)
def q10(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    # tolerance 0.05: the hand rounds DAU to one decimal; stickiness is checked to 5e-5 below
    assert all(abs(float(r["stickiness"]) - float(h[3])) <= 5e-5 for r, h in zip(a, hand_rows, strict=True))
    return [(month(r["month"]), r["event_users"], r["dau"], r["stickiness"], r["event_orgs"]) for r in a], hand_rows


@question("q11", "SAID", {"measures": ["paying_orgs", "paying_orgs@silent", "silent_share", "mrr", "mrr@silent", "paying_orgs@no_person"],
                          "formulas": {"silent_share": "paying_orgs@silent / nullif(paying_orgs, 0)"},
                          "by": ["tier_now"], "filters": {"tier_now": {"empty": False}}, "totals": True}, tolerance=5e-5)
def q11(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["paying_orgs", "paying_orgs@silent", "silent_share", "mrr", "mrr@silent", "paying_orgs@no_person"]
    return labelled(a, ["tier_now"], columns), hand_rows


@question("q12", "SAID", {"measures": ["charges", "billed", "billed@paid_charge", "billed@refunded_charge", "billed@open_charge", "billed@failed_charge",
                                       "collection_rate", "charges_paid_twice", "excess_paid"], "by": ["month"], "period": YEAR}, tolerance=5e-5)
def q12(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["charges", "billed", "billed@paid_charge", "billed@refunded_charge", "billed@open_charge", "billed@failed_charge",
               "collection_rate", "charges_paid_twice", "excess_paid"]
    return [(month(r["month"]), *[r[c] for c in columns]) for r in a], hand_rows


@question("q13", "SAID", {"measures": ["new_orgs", "new_orgs@ever_paid", "ever_paid_share", "paying_orgs", "mrr", "arpa"],
                          "formulas": {"ever_paid_share": "new_orgs@ever_paid / nullif(new_orgs, 0)"}, "by": ["channel"]}, tolerance=0.005)
def q13(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["new_orgs", "new_orgs@ever_paid", "ever_paid_share", "paying_orgs", "mrr", "arpa"]
    return labelled(a, ["channel"], columns), hand_rows


@question("q14", "SAID", {"measures": ["paying_orgs@total(event_type)", "event_orgs", "adoption"], "formulas": {"adoption": "event_orgs / nullif(paying_orgs@total(event_type), 0)"},
                          "by": ["tier_now", "event_type"], "filters": {"tier_now": {"empty": False}}, "period": ["2025-12-04", AS_OF]}, tolerance=5e-5)
def q14(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    return labelled(a, ["tier_now", "event_type"], ["paying_orgs@total(event_type)", "event_orgs", "adoption"]), hand_rows


@question("q15", "SAID", {"measures": ["paying_orgs", "seats", "active_members", "seat_utilisation", "users_per_seat", "orgs_without_users", "orgs_over_limit"],
                          "by": ["tier_now"], "filters": {"tier_now": {"empty": False}}, "totals": True}, tolerance=5e-5)
def q15(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["paying_orgs", "seats", "active_members", "seat_utilisation", "users_per_seat", "orgs_without_users", "orgs_over_limit"]
    return labelled(a, ["tier_now"], columns), hand_rows


@question("q16", "SAID", {"entity": "customers", "measures": ["paying_orgs", "mrr", "first_orgs", "first_mrr_of_cohort", "net_retention_of_cohort", "logo_retention"],
                          "formulas": {"first_orgs": "first(paying_orgs)", "first_mrr_of_cohort": "first(mrr)",
                                       "net_retention_of_cohort": "mrr / nullif(first(mrr), 0)", "logo_retention": "paying_orgs / nullif(first(paying_orgs), 0)"},
                          "by": ["cohort_quarter", "life_calendar_month"], "cohort": ["2023-01-01", "2025-12-31"]}, tolerance=5e-5)
def q16(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    # life_calendar_month 0 is the first paying month, k months after it step k
    got = [(f"{r['cohort_quarter'].year}-Q{(r['cohort_quarter'].month + 2) // 3}", r["life_calendar_month"], r["first_orgs"], r["paying_orgs"],
            r["first_mrr_of_cohort"], r["mrr"], r["net_retention_of_cohort"], r["logo_retention"])
           for r in a if r["life_calendar_month"] in (3, 6, 12)]
    return got, hand_rows


@question("q17", "SAID", {"entity": "members", "measures": ["joined", "active_of_members", "retention"],
                          "formulas": {"joined": "new_members@total(life_calendar_month)", "retention": "active_of_members / nullif(joined, 0)"},
                          "by": ["member_kind", "cohort_month", "life_calendar_month"], "cohort": ["2025-01-01", "2025-09-30"]}, tolerance=5e-5)
def q17(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    got = [(r["member_kind"], month(r["cohort_month"]), r["joined"], r["life_calendar_month"], r["retention"])
           for r in a if r["life_calendar_month"] in (1, 2, 3)]
    # the hand rows are wide (month_1, month_2, month_3): one row per month after joining
    want = [(h[0], h[1], h[2], k, h[2 + k]) for h in hand_rows for k in (1, 2, 3)]
    return got, want


@question("q18", "SAID", {"measures": ["new_orgs", "paying_orgs@DAY90", "share"], "formulas": {"share": "paying_orgs@DAY90 / nullif(new_orgs, 0)"},
                          "by": ["activated"], "cohort": ["2025-01-01", "2025-09-30"]}, tolerance=5e-5)
def q18(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    return labelled(a, ["activated"], ["new_orgs", "paying_orgs@DAY90", "share"]), hand_rows


@question("q19", "SAID", {
    "measures": ["last_days", "usage_before", "usage_last", "ratio", "used_before", "share_halved", "share_silent"],
    "formulas": {"ratio": "usage_last / usage_before", "share_halved": "halved / used_before", "share_silent": "went_silent / last_days"},
    "by": ["sub_fate"], "period": ["2025-01-01", "2026-01-01"], "as_of": "2026-01-01", "filters": {"days_subscribed": {"gt": 59}, "day": {"not": ["2025-12-30"]}}}, tolerance=5e-4)
def q19(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    return labelled(a, ["sub_fate"], ["last_days", "usage_before", "usage_last", "ratio", "used_before", "share_halved", "share_silent"]), hand_rows


@question("q20", "SAID", {
    "measures": ["charges@had_failure", "charges@had_failure@recovered_charge", "recovery_rate", "median_days_to_pay@had_failure@paid_charge",
                 "billed@had_failure@unpaid_charge", "cancellations@non_payment", "nonpayment_with_unpaid"],
    "formulas": {"recovery_rate": "charges@had_failure@recovered_charge / nullif(charges@had_failure, 0)"},
    "by": ["tier"], "period": YEAR, "totals": True}, tolerance=5e-5)
def q20(hand_rows: Rows, a: list[Row]) -> tuple[Rows, Rows]:
    columns = ["charges@had_failure", "charges@had_failure@recovered_charge", "recovery_rate", "median_days_to_pay@had_failure@paid_charge",
               "billed@had_failure@unpaid_charge", "cancellations@non_payment", "nonpayment_with_unpaid"]
    return labelled(a, ["tier"], columns), hand_rows


# ---------------------------------------------------------------- comparison
def norm(value: Any) -> Any:
    if isinstance(value, (Decimal, int)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, datetime.datetime):
        return value.date()
    return value


def same(a: Any, b: Any, tolerance: float) -> bool:
    a, b = norm(a), norm(b)
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= tolerance + 1e-9
    return a == b


def ordered(rows: Rows) -> Rows:
    return sorted(rows, key=lambda r: tuple((str(norm(v)) if not isinstance(norm(v), float) else f"{norm(v):020.3f}") for v in r[:4]))


def differences(got: Rows, want: Rows, tolerance: float) -> list[str]:
    if len(got) != len(want):
        return [f"{len(got)} rows, the hand answer {len(want)}"]
    bad = []
    for g, w in zip(ordered(got), ordered(want), strict=True):
        if len(g) != len(w) or not all(same(x, y, tolerance) for x, y in zip(g, w, strict=True)):
            bad.append(f"engine {[str(v) for v in g]}\n      hand   {[str(v) for v in w]}")
    return bad


def sabotage(rows: Rows) -> Rows:
    for index, value in enumerate(rows[-1]):
        if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
            return [*rows[:-1], (*rows[-1][:index], value + 1, *rows[-1][index + 1:])]
    return rows


def connect(data_dir: str) -> duckdb.DuckDBPyConnection:
    con = hand.connect()
    for table in TABLES:
        con.execute(f"CREATE VIEW {table} AS SELECT * FROM read_parquet('{hand.parquet_dir(data_dir)}/{table}.parquet')")
    return con


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--sabotage"]
    if not args:
        sys.exit(__doc__)
    broken = "--sabotage" in sys.argv
    con = connect(args[0])
    engine = Engine.from_file(str(HERE / "model.yaml"), con=con)
    failed = []
    for name in args[1:] or sorted(QUESTIONS):
        requests, shape = QUESTIONS[name]
        start = time.perf_counter()
        results = [engine.run(r) for r in requests]
        seconds = time.perf_counter() - start
        answers = [[dict(zip(r.columns, row, strict=True)) for row in r.rows] for r in results]
        start = time.perf_counter()
        _, hand_rows = hand.run(con, args[0], name)
        hand_seconds = time.perf_counter() - start
        got, want = shape(hand_rows, *answers)
        if broken:
            want = sabotage(want) if want else want
        bad = differences(got, want, TOLERANCE[name])
        state = "not compared" if VERDICT[name] == "NOT SAID" else ("DIFFERS" if bad else "equal")
        print(f"{name} {VERDICT[name]:8} {state}: {len(want)} rows compared, engine {seconds:.2f} s, hand {hand_seconds:.2f} s")
        for result in results:
            print("   notes:", ", ".join(sorted({n.code for n in result.notes})) or "none")
        for line in bad[:5]:
            print("     ", line)
        if bad:
            failed.append(name)
    print("differ:", ", ".join(failed) or "none")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

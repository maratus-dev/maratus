"""The twenty questions asked of the engine, one request each: check.py DATA_DIR [qNN ...].

The engine's rows are compared, every value of every row, with those of hand/qNN.sql. Text, dates and whole numbers
must be equal; a number the hand query rounds to d digits may differ by half a unit of that digit (the engine does not
round). Empty equals empty. --spoil changes one number of each hand answer, which must make its check fail.
"""

import datetime
import math
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb

from maratus import Engine

HERE = Path(__file__).resolve().parent


@dataclass
class Question:
    request: dict[str, Any]
    columns: list[str]  # the engine's columns in the order of the hand query's
    digits: dict[str, int] = field(default_factory=dict)  # engine column -> digits the hand query keeps
    ordered: bool = True  # the request's sort is the hand query's ORDER BY; else both sides are sorted
    model: str = "model.yaml"
    month_as_number: bool = False


def day(value: str) -> dict[str, Any]:
    return {"period": [value, value]}


YEAR = {"period": ["2024-01-01", "2024-12-31"], "as_of": "2024-12-31"}
JULY = {"period": ["2024-07-01", "2024-07-31"], "as_of": "2024-12-31"}


def four(*names: str) -> dict[str, int]:
    return dict.fromkeys(names, 4)


QUESTIONS: dict[str, Question] = {}


def question(name: str, request: dict[str, Any], columns: list[str], **kw: Any) -> None:
    request.setdefault("as_of", "2024-12-31")
    QUESTIONS[name] = Question(request, columns, **kw)


question("q01", {"measures": ["scheduled", "cancelled", "diverted", "completion_factor", "ontime_rate", "d0_rate"], "by": ["network"], **day("2024-07-16")},
         ["network", "scheduled", "cancelled", "diverted", "completion_factor", "ontime_rate", "d0_rate"],
         digits=four("completion_factor", "ontime_rate", "d0_rate"), ordered=False)
question("q02", {"measures": ["scheduled", "cancelled", "departed_late15", "disrupted_rate"], "by": ["origin"], **day("2024-07-16"),
                 "having": {"scheduled": {"between": [100, None]}}, "sort": [["disrupted_rate", "desc"], ["origin", "asc"]], "limit": 10},
         ["origin", "scheduled", "cancelled", "departed_late15", "disrupted_rate"], digits=four("disrupted_rate"))
question("q03", {"measures": ["scheduled", "cancelled", "cancelled_carrier", "cancelled_weather", "cancelled_nas", "cancelled_security", "cancel_rate"],
                 "by": ["operating_carrier"], "period": ["2024-07-15", "2024-07-21"], "sort": [["cancelled", "desc"], ["operating_carrier", "asc"]]},
         ["operating_carrier", "scheduled", "cancelled", "cancelled_carrier", "cancelled_weather", "cancelled_nas", "cancelled_security", "cancel_rate"],
         digits=four("cancel_rate"))
question("q04", {"measures": ["cancelled", "diverted", "arrived_3h_late", "arrived_after_midnight"], "by": ["network"], **day("2024-07-16")},
         ["network", "cancelled", "diverted", "arrived_3h_late", "arrived_after_midnight"], ordered=False)
question("q05", {"measures": ["first_departures", "first_on_schedule", "first_d0_rate", "first_avg_delay"], "by": ["origin"], **day("2024-07-16"),
                 "filters": {"origin": ["ATL", "CLT", "DEN", "DFW", "ORD"]}},
         ["origin", "first_departures", "first_on_schedule", "first_d0_rate", "first_avg_delay"], digits={"first_d0_rate": 4, "first_avg_delay": 1}, ordered=False)
question("q06", {"measures": ["scheduled", "ontime_rate", "late_rate", "cancel_rate", "divert_rate"], "by": ["network"], **YEAR,
                 "sort": [["ontime_rate", "desc"], ["network", "asc"]]},
         ["network", "scheduled", "ontime_rate", "late_rate", "cancel_rate", "divert_rate"],
         digits=four("ontime_rate", "late_rate", "cancel_rate", "divert_rate"))
question("q07", {"measures": ["scheduled", "share_of_network", "ontime_rate", "cancel_rate"], "by": ["network", "operating_carrier"], **YEAR,
                 "formulas": {"share_of_network": "scheduled / scheduled@total(operating_carrier)"},
                 "sort": [["network", "asc"], ["scheduled", "desc"], ["operating_carrier", "asc"]]},
         ["network", "operating_carrier", "scheduled", "share_of_network", "ontime_rate", "cancel_rate"],
         digits=four("share_of_network", "ontime_rate", "cancel_rate"))
question("q08", {"measures": ["delay_cause_minutes", "carrier_share", "weather_share", "nas_share", "security_share", "late_aircraft_share"], "by": ["dest"],
                 "period": ["2024-06-01", "2024-08-31"], "formulas": {"busiest": "rank(scheduled)"}, "having": {"busiest": {"between": [None, 10]}},
                 "sort": [["delay_cause_minutes", "desc"], ["dest", "asc"]]},
         ["dest", "delay_cause_minutes", "carrier_share", "weather_share", "nas_share", "security_share", "late_aircraft_share"],
         digits=four("carrier_share", "weather_share", "nas_share", "security_share", "late_aircraft_share"))
question("q09", {"measures": ["scheduled_2023", "scheduled", "completion_2023", "completion_factor", "ontime_2023", "ontime_rate", "change_points"],
                 "by": ["month"], **YEAR,
                 "formulas": {"scheduled_2023": "scheduled@shift(-1, year)", "completion_2023": "completion_factor@shift(-1, year)",
                              "ontime_2023": "ontime_rate@shift(-1, year)", "change_points": "100 * (ontime_rate - ontime_rate@shift(-1, year))"}},
         ["month", "scheduled_2023", "scheduled", "completion_2023", "completion_factor", "ontime_2023", "ontime_rate", "change_points"],
         digits={**four("completion_2023", "completion_factor", "ontime_2023", "ontime_rate"), "change_points": 2}, ordered=False, month_as_number=True)
question("q10", {"measures": ["scheduled", "ontime_rate", "avg_late_minutes", "avg_signed_delay", "cancel_rate"], "by": ["origin", "dest"], **YEAR,
                 "sort": [["scheduled", "desc"], ["origin", "asc"], ["dest", "asc"]], "limit": 10},
         ["origin", "dest", "scheduled", "ontime_rate", "avg_late_minutes", "avg_signed_delay", "cancel_rate"],
         digits={**four("ontime_rate", "cancel_rate"), "avg_late_minutes": 2, "avg_signed_delay": 2})
question("q11", {"measures": ["chronic_flight_months", "chronic_flights", "runs_over_4_months"], "by": ["network"], **YEAR,
                 "sort": [["chronic_flight_months", "desc"], ["network", "asc"]]},
         ["network", "chronic_flight_months", "chronic_flights", "runs_over_4_months"])
question("q12", {"measures": ["block_flights", "scheduled_hours", "actual_hours", "minutes_over", "over_rate"], "by": ["operating_carrier"], **YEAR,
                 "formulas": {"scheduled_hours": "scheduled_block_min / 60.0", "actual_hours": "actual_block_min / 60.0",
                              "minutes_over": "(actual_block_min - scheduled_block_min) / block_flights", "over_rate": "over_schedule / block_flights"},
                 "sort": [["actual_hours", "desc"], ["operating_carrier", "asc"]]},
         ["operating_carrier", "block_flights", "scheduled_hours", "actual_hours", "minutes_over", "over_rate"],
         digits={"scheduled_hours": 0, "actual_hours": 0, "minutes_over": 2, "over_rate": 4})
question("q13", {"measures": ["taxi_departures", "avg_taxi_out", "p90_taxi_out", "unimpeded", "excess_hours"], "by": ["origin"],
                 "period": ["2024-06-01", "2024-06-30"], "formulas": {"excess_hours": "excess_taxi_min / 60.0", "busiest": "rank(taxi_departures)"},
                 "having": {"busiest": {"between": [None, 10]}}, "sort": [["avg_taxi_out", "desc"], ["origin", "asc"]]},
         ["origin", "taxi_departures", "avg_taxi_out", "p90_taxi_out", "unimpeded", "excess_hours"],
         digits={"avg_taxi_out": 2, "p90_taxi_out": 1, "unimpeded": 1, "excess_hours": 0})
question("q14", {"measures": ["flown_flights", "late15_departure_rate", "avg_late_departure_minutes"], "by": ["scheduled_hour"], **YEAR},
         ["scheduled_hour", "flown_flights", "late15_departure_rate", "avg_late_departure_minutes"],
         digits={"late15_departure_rate": 4, "avg_late_departure_minutes": 2}, ordered=False)
question("q15", {"measures": ["turns", "median_scheduled_ground", "median_actual_ground", "delay_added_rate"], "by": ["operating_carrier"], **JULY,
                 "sort": [["turns", "desc"], ["operating_carrier", "asc"]]},
         ["operating_carrier", "turns", "median_scheduled_ground", "median_actual_ground", "delay_added_rate"], digits=four("delay_added_rate"))
question("q16", {"measures": ["departures", "late15_rate", "late_with_known_inbound", "share_inbound_also_late"], "by": ["leg_of_day"],
                 "period": ["2024-07-01", "2024-09-30"]},
         ["leg_of_day", "departures", "late15_rate", "late_with_known_inbound", "share_inbound_also_late"],
         digits=four("late15_rate", "share_inbound_also_late"), ordered=False)
question("q17", {"measures": ["connections", "lost_leg", "too_tight", "broken_rate"], "by": ["period_of_month"], **JULY, "filters": {"network": ["DL"], "dest": ["ATL"]}},
         ["period_of_month", "connections", "lost_leg", "too_tight", "broken_rate"], digits=four("broken_rate"), ordered=False)
question("q18", {"measures": ["days_with_flights", "scheduled", "cancelled", "share_of_cancellations", "weather_coded_share", "share_of_late_minutes"],
                 "by": ["day_type"], **YEAR,
                 "formulas": {"share_of_cancellations": "cancelled / cancelled@total(day_type)", "weather_coded_share": "cancelled_weather / cancelled",
                              "share_of_late_minutes": "late_minutes / late_minutes@total(day_type)"}},
         ["day_type", "days_with_flights", "scheduled", "cancelled", "share_of_cancellations", "weather_coded_share", "share_of_late_minutes"],
         digits=four("share_of_cancellations", "weather_coded_share", "share_of_late_minutes"), ordered=False)
question("q19", {"measures": ["aircraft", "aircraft_days", "block_hours_per_aircraft_day", "legs_per_aircraft_day"], "by": ["operating_carrier"], **JULY,
                 "sort": [["block_hours_per_aircraft_day", "desc"], ["operating_carrier", "asc"]]},
         ["operating_carrier", "aircraft", "aircraft_days", "block_hours_per_aircraft_day", "legs_per_aircraft_day"],
         digits={"block_hours_per_aircraft_day": 2, "legs_per_aircraft_day": 2})
question("q20", {"measures": ["cancelled_until_normal", "worst_rate", "threshold", "first_normal_day", "days_to_normal"], "by": ["network"], **JULY,
                 "formulas": {"worst_rate": "worst_day_rate@after(2024-07-19)@before(2024-07-26)"},
                 "sort": [["cancelled_until_normal", "desc"], ["network", "asc"]]},
         ["network", "cancelled_until_normal", "worst_rate", "threshold", "first_normal_day", "days_to_normal"],
         digits=four("worst_rate", "threshold"))


def connect(data: str) -> duckdb.DuckDBPyConnection:
    tmp = (HERE.parent.parent / ".slot" / "tmp").resolve()
    tmp.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='2GB'; SET temp_directory='{tmp.as_posix()}'")
    for year in (2023, 2024):
        con.execute(f"CREATE VIEW flights_{year} AS SELECT * FROM read_parquet('{data}/flights_{year}.parquet')")
    con.execute("CREATE TABLE airports AS " + (HERE / "airports.sql").read_text(encoding="utf-8"))
    return con


def plain(value: Any) -> Any:
    if isinstance(value, datetime.datetime):
        return value.date()
    return value


def same(got: Any, want: Any, digits: int | None) -> bool:
    got, want = plain(got), plain(want)
    if got is None or want is None:
        return got is None and want is None
    if isinstance(want, (str, datetime.date)):
        return str(got) == str(want)
    tolerance = 0.5 * 10 ** -digits + 1e-9 if digits is not None else 1e-9
    return math.isclose(float(got), float(want), rel_tol=0, abs_tol=tolerance)


def by_keys(row: list[Any]) -> list[str]:
    return [str(plain(v)) for v in row[:2]]


def check(name: str, data: str, spoil: bool) -> None:
    q = QUESTIONS[name]
    con = connect(data)
    try:
        sql = (HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", data)
        start = time.time()
        hand = [list(r) for r in con.execute(sql).fetchall()]
        hand_seconds = time.time() - start
        if spoil:
            at = next(i for i, v in enumerate(hand[-1]) if i and isinstance(v, (int, float)))
            hand[-1][at] += 1
        start = time.time()
        answer = Engine.from_file(HERE / q.model, con=con).run(q.request)
        seconds = time.time() - start
        names = list(answer.columns)
        got = [[row[names.index(c)] for c in q.columns] for row in answer.rows]
    except (duckdb.Error, ValueError, KeyError) as error:  # a question the engine cannot say is a result, not a crash
        print(f"== {name}: ERROR {type(error).__name__}: {error}")
        return
    finally:
        con.close()
    if q.month_as_number:
        got = [[row[0].month, *row[1:]] for row in got]
    if not q.ordered:
        hand, got = sorted(hand, key=by_keys), sorted(got, key=by_keys)
    wrong = [
        (i, column, g, h)
        for i, (grow, hrow) in enumerate(zip(got, hand, strict=False))
        for column, g, h in zip(q.columns, grow, hrow, strict=True)
        # q20: a network normal on the 19th has cancelled nothing until then: the engine says 0, the hand query leaves it empty
        if not (same(g, h, q.digits.get(column)) or (column == "cancelled_until_normal" and g == 0 and h is None))
    ]
    verdict = "SAME" if not wrong and len(got) == len(hand) else "DIFFERS"
    values = min(len(got), len(hand)) * len(q.columns)
    print(f"== {name}: {verdict}: engine {len(got)} rows, hand {len(hand)} rows, {values} values compared; engine {seconds:.1f} s, hand {hand_seconds:.1f} s")
    for w in wrong[:5]:
        print(f"   row {w[0]} {w[1]}: engine {w[2]!r}, hand {w[3]!r}   (row {got[w[0]][:2]})")
    for note in answer.notes:
        print(f"   note: {str(note)[:260]}")


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--spoil"]
    root = Path(args[0])
    data = (root / "parquet" if (root / "parquet").is_dir() else root).as_posix()
    for name in args[1:] or list(QUESTIONS):
        if name not in QUESTIONS:
            print(f"== {name}: not asked here")
            continue
        check(name, data, "--spoil" in sys.argv)


if __name__ == "__main__":
    main()

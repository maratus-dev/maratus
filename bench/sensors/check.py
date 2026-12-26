"""Ask the 20 sensor questions through the engine and compare each with hand/qNN.sql.

Usage:
    python check.py DATA_DIR [qNN ...]

DATA_DIR holds the published Parquet files. The engine model is model.yaml beside this script.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import duckdb

from maratus import Engine

BASE = Path(__file__).resolve().parent
MODEL = BASE / "model.yaml"
HAND = BASE / "hand"


def make_views(con, data_dir: str) -> None:
    d = data_dir.rstrip("/")
    con.execute(
        "CREATE OR REPLACE VIEW turbines AS SELECT Title AS title, \"Rated power (kW)\" AS rated_power_kw, "
        f"\"Commercial Operations Date\" AS commercial_ops_date FROM read_parquet('{d}/turbines.parquet')"
    )
    con.execute(
        "CREATE OR REPLACE VIEW turbine_data AS SELECT turbine, \"# Date and time\" AS ts, "
        "\"Power (kW)\" AS power_kw, \"Wind speed (m/s)\" AS wind_ms, "
        "\"Energy Export (kWh)\" AS export_kwh, \"Energy Export counter (kWh)\" AS export_counter_kwh, "
        "\"Energy Import (kWh)\" AS import_kwh, \"Energy Budget - Default (kWh)\" AS budget_kwh, "
        "\"Energy Theoretical (kWh)\" AS theoretical_kwh, "
        "\"Lost Production to Downtime (kWh)\" AS lost_downtime_kwh, "
        "\"Lost Production to Performance (kWh)\" AS lost_perf_kwh, "
        "\"Lost Production to Curtailment (Total) (kWh)\" AS lost_curtail_total_kwh, "
        "\"Lost Production Total (kWh)\" AS lost_total_kwh, \"Production Factor\" AS production_factor, "
        "\"Performance Index\" AS performance_index, \"Data Availability\" AS data_availability, "
        "\"Time-based System Avail.\" AS time_system_avail, \"Time-based Contractual Avail.\" AS time_contractual_avail "
        f"FROM read_parquet('{d}/turbine_data.parquet')"
    )
    con.execute(
        "CREATE OR REPLACE VIEW status AS SELECT turbine, \"Timestamp start\" AS ts_start, "
        "\"Timestamp end\" AS ts_end, Status AS status, Message AS message "
        f"FROM read_parquet('{d}/status.parquet')"
    )
    con.execute(
        "CREATE OR REPLACE VIEW grid_meter AS SELECT \"# Date and time\" AS ts, "
        f"\"Grid Meter Energy Export (kWh)\" AS meter_export_kwh FROM read_parquet('{d}/grid_meter.parquet')"
    )


DAY = ["2022-03-15", "2022-03-15"]
WEEK_MAR22 = ["2022-03-14", "2022-03-20"]
WEEK_AUG21 = ["2021-08-09", "2021-08-15"]
YEAR_2022 = ["2022-01-01", "2022-12-31"]

# Each question: one request, the hand columns it answers (hand column -> engine column), tolerances that
# cover only the rounding of the hand SQL, the row key, and the verdict with a comment.
QUESTIONS = {
    "q01": {
        "request": {"measures": ["export_kwh", "capacity_factor"], "by": ["turbine"], "period": DAY, "totals": True},
        "columns": [("turbine", "turbine"), ("energy_kwh", "export_kwh"), ("capacity_factor", "capacity_factor")],
        "tol": {"energy_kwh": 0.05, "capacity_factor": 0.00005},
        "total_key": "Kelmarsh farm",
        "verdict": "SAID",
        "comment": "One request; capacity factor is export over the energy at rated power of the recorded 10-minute rows.",
    },
    "q02": {
        "request": {"measures": ["stop_events", "stop_minutes", "stop_hours"], "by": ["turbine", "message"],
                    "period": ["2022-12-14", "2022-12-14"]},
        "columns": [("turbine", "turbine"), ("stop_events", "stop_events"), ("stop_minutes", "stop_minutes"),
                    ("stop_hours", "stop_hours"), ("reason", "message")],
        "tol": {"stop_minutes": 0.05, "stop_hours": 0.005},
        "verdict": "SAID",
        "comment": "Stop time is read: duration (cut to the period, overlaps once); the reason is the message dimension.",
    },
    "q03": {
        "request": {"measures": ["intervals", "missing_intervals", "missing_hours", "data_availability"],
                    "by": ["turbine"], "period": ["2021-08-12", "2021-08-12"]},
        "columns": [("turbine", "turbine"), ("intervals", "intervals"), ("missing_intervals", "missing_intervals"),
                    ("missing_hours", "missing_hours"), ("data_availability", "data_availability")],
        "tol": {"missing_hours": 0.005, "data_availability": 0.00005},
        "verdict": "SAID",
        "comment": "One request; no warning that Data Availability is a data-arrival flag, not turbine availability.",
    },
    "q04": {
        "request": {"measures": ["curtailed_turbine_hours", "lost_curtailment_kwh", "export_kwh", "theoretical_kwh"],
                    "by": ["turbine"], "period": ["2022-09-30", "2022-09-30"], "totals": True},
        "columns": [("turbine", "turbine"), ("curtailed_turbine_hours", "curtailed_turbine_hours"),
                    ("lost_curtailment_kwh", "lost_curtailment_kwh"), ("export_kwh", "export_kwh"),
                    ("theoretical_kwh", "theoretical_kwh")],
        "tol": {"curtailed_turbine_hours": 0.005, "lost_curtailment_kwh": 0.05, "export_kwh": 0.05, "theoretical_kwh": 0.05},
        "total_key": "Kelmarsh farm",
        "verdict": "SAID",
        "comment": "Farm hours are the total of turbine-hours (56.0), not farm clock hours.",
    },
    "q05": {
        "request": {"measures": ["intervals", "missing_wind", "missing_power", "mean_wind_valid_ms", "mean_wind_zerofill_ms",
                                 "mean_power_valid_kw", "mean_power_zerofill_kw"],
                    "by": ["turbine"], "period": ["2022-09-08", "2022-09-08"]},
        "columns": [("turbine", "turbine"), ("intervals", "intervals"), ("missing_wind", "missing_wind"),
                    ("missing_power", "missing_power"), ("mean_wind_valid_ms", "mean_wind_valid_ms"),
                    ("mean_wind_zerofill_ms", "mean_wind_zerofill_ms"), ("mean_power_valid_kw", "mean_power_valid_kw"),
                    ("mean_power_zerofill_kw", "mean_power_zerofill_kw")],
        "tol": {c: 0.005 for c in ("mean_wind_valid_ms", "mean_wind_zerofill_ms")} | {"mean_power_valid_kw": 0.05, "mean_power_zerofill_kw": 0.05},
        "verdict": "SAID",
        "comment": "avg ignores NULL; the zero-fill average is an explicit measure, not a note on the valid average.",
    },
    "q06": {
        "request": {"measures": ["actual_kwh", "budget_kwh", "variance_kwh", "variance_pct", "capacity_factor"],
                    "by": ["turbine"], "period": WEEK_MAR22, "totals": True},
        "columns": [("turbine", "turbine"), ("actual_kwh", "actual_kwh"), ("budget_kwh", "budget_kwh"),
                    ("variance_kwh", "variance_kwh"), ("variance_pct", "variance_pct"), ("capacity_factor", "capacity_factor")],
        "tol": {"actual_kwh": 0.05, "budget_kwh": 0.05, "variance_kwh": 0.05, "variance_pct": 0.005, "capacity_factor": 0.00005},
        "total_key": "Kelmarsh farm",
        "verdict": "SAID",
        "comment": "One request; budget sums per turbine row, so the total is the farm budget.",
    },
    "q07": {
        "request": {"measures": ["stop_events@total(message)", "stop_hours@total(message)", "longest_stop_hours@total(message)", "longest_stop_hours"],
                    "by": ["turbine", "message"], "period": WEEK_MAR22, "formulas": {"reason_rank": "rank(longest_stop_hours, turbine)"},
                    "having": {"reason_rank": [1]}},
        "columns": [("turbine", "turbine"), ("stop_events", "stop_events@total(message)"), ("downtime_hours", "stop_hours@total(message)"),
                    ("longest_stop_hours", "longest_stop_hours@total(message)"), ("main_reason", "message")],
        "tol": {"downtime_hours": 0.005, "longest_stop_hours": 0.005},
        "verdict": "SAID",
        "comment": "The main reason is the message ranked first by its longest stop; the turbine's totals stand beside it through @total(message).",
    },
    "q08": {
        "request": {"measures": ["actual_kwh", "theoretical_kwh", "lost_downtime_kwh", "lost_performance_kwh",
                                 "lost_curtailment_kwh", "lost_total_kwh", "reconciliation_gap_kwh"],
                    "by": ["turbine"], "period": WEEK_MAR22, "totals": True},
        "columns": [("turbine", "turbine"), ("actual_kwh", "actual_kwh"), ("theoretical_kwh", "theoretical_kwh"),
                    ("lost_downtime_kwh", "lost_downtime_kwh"), ("lost_performance_kwh", "lost_performance_kwh"),
                    ("lost_curtailment_kwh", "lost_curtailment_kwh"), ("lost_total_kwh", "lost_total_kwh"),
                    ("reconciliation_gap_kwh", "reconciliation_gap_kwh")],
        "tol": {c: 0.05 for c in ("actual_kwh", "theoretical_kwh", "lost_downtime_kwh", "lost_performance_kwh", "lost_curtailment_kwh", "lost_total_kwh")}
        | {"reconciliation_gap_kwh": 0.005},
        "total_key": "Kelmarsh farm",
        "verdict": "SAID",
        "comment": "One request; negative performance loss keeps its sign; the gap is a formula over unrounded sums.",
    },
    "q09": {
        "request": {"measures": ["intervals", "missing_intervals", "missing_hours", "data_availability"],
                    "by": ["turbine"], "period": WEEK_AUG21},
        "columns": [("turbine", "turbine"), ("intervals", "intervals"), ("missing_intervals", "missing_intervals"),
                    ("missing_hours", "missing_hours"), ("data_availability", "data_availability")],
        "tol": {"missing_hours": 0.005, "data_availability": 0.00005},
        "verdict": "SAID",
        "comment": "One request, same as q03 over a week.",
    },
    "q10": {
        "request": {"measures": ["curtailed_turbine_hours", "lost_curtailment_kwh", "export_kwh", "theoretical_kwh",
                                 "lost_pct_of_theoretical"],
                    "by": ["turbine"], "period": ["2022-09-26", "2022-10-02"], "totals": True},
        "columns": [("turbine", "turbine"), ("curtailed_turbine_hours", "curtailed_turbine_hours"),
                    ("lost_curtailment_kwh", "lost_curtailment_kwh"), ("export_kwh", "export_kwh"),
                    ("theoretical_kwh", "theoretical_kwh"), ("lost_pct_of_theoretical", "lost_pct_of_theoretical")],
        "tol": {"curtailed_turbine_hours": 0.005, "lost_curtailment_kwh": 0.05, "export_kwh": 0.05, "theoretical_kwh": 0.05,
                "lost_pct_of_theoretical": 0.0005},
        "total_key": "Kelmarsh farm",
        "verdict": "SAID",
        "comment": "One request; an event starting before the week is cut to it by read: duration.",
    },
    "q11": {
        "request": {"measures": ["icing_events", "icing_hours", "export_kwh", "budget_kwh", "variance_pct", "lost_downtime_kwh"],
                    "by": ["turbine"], "period": ["2022-12-12", "2022-12-18"]},
        "columns": [("turbine", "turbine"), ("icing_events", "icing_events"), ("icing_hours", "icing_hours"),
                    ("export_kwh", "export_kwh"), ("budget_kwh", "budget_kwh"), ("variance_pct", "variance_pct"),
                    ("lost_downtime_kwh", "lost_downtime_kwh")],
        "tol": {"icing_hours": 0.005, "export_kwh": 0.05, "budget_kwh": 0.05, "variance_pct": 0.005, "lost_downtime_kwh": 0.05},
        "verdict": "SAID",
        "comment": "One request; icing time is a duration under a condition on the message.",
    },
    "q12": {
        "request": {"measures": ["warning_turbines", "warning_hours"], "by": ["message"],
                    "period": ["2021-03-15", "2021-03-21"], "having": {"warning_hours": {"gt": 0.016666666666666666}},
                    "sort": ["warning_hours", "desc"]},
        "columns": [("Message", "message"), ("turbines", "warning_turbines"), ("turbine_hours", "warning_hours")],
        "tol": {"turbine_hours": 0.005},
        "verdict": "SAID",
        "comment": "Breakdown by message; count_distinct turbine and clipped warning hours in one request.",
    },
    "q13": {
        "request": {"measures": ["intervals", "valid_readings", "mean_wind_valid_ms", "mean_wind_zerofill_ms", "zerofill_bias_ms"],
                    "by": ["turbine"], "period": WEEK_AUG21},
        "columns": [("turbine", "turbine"), ("intervals", "intervals"), ("valid_readings", "valid_readings"),
                    ("mean_wind_valid_ms", "mean_wind_valid_ms"), ("mean_wind_zerofill_ms", "mean_wind_zerofill_ms"),
                    ("zerofill_bias_ms", "zerofill_bias_ms")],
        "tol": {"mean_wind_valid_ms": 0.005, "mean_wind_zerofill_ms": 0.005, "zerofill_bias_ms": 0.005},
        "verdict": "SAID",
        "comment": "Same as q05 over a week; valid mean ignores NULL, bias is its difference from zero-fill.",
    },
    "q14": {
        "request": {"measures": ["negative_power_intervals", "negative_power_kwh", "metered_import_kwh"],
                    "by": ["turbine"], "period": WEEK_MAR22},
        "columns": [("turbine", "turbine"), ("negative_power_intervals", "negative_power_intervals"),
                    ("negative_power_kwh", "negative_power_kwh"), ("metered_import_kwh", "metered_import_kwh")],
        "tol": {"negative_power_kwh": 0.005, "metered_import_kwh": 0.005},
        "verdict": "SAID",
        "comment": "The 10/60 conversion is in the measure's expression; a row filter keeps negative power only.",
    },
    "q15": {
        "request": {"measures": ["weighted_ratio", "simple_mean_production_factor", "simple_mean_performance_index", "pf_overstatement_pct"],
                    "by": ["turbine"], "period": WEEK_MAR22},
        "columns": [("turbine", "turbine"), ("weighted_ratio", "weighted_ratio"),
                    ("simple_mean_production_factor", "simple_mean_production_factor"),
                    ("simple_mean_performance_index", "simple_mean_performance_index"),
                    ("pf_overstatement_pct", "pf_overstatement_pct")],
        "tol": {c: 0.00005 for c in ("weighted_ratio", "simple_mean_production_factor", "simple_mean_performance_index")}
        | {"pf_overstatement_pct": 0.05},
        "verdict": "SAID",
        "comment": "Energy-weighted ratio as a ratio of sums; simple means as avgs in the same request.",
    },
    "q16": {
        "request": {"measures": ["actual_kwh", "theoretical_kwh", "lost_downtime_kwh", "lost_performance_kwh",
                                 "lost_curtailment_kwh", "lost_total_kwh", "reconciliation_gap_kwh",
                                 "net_loss_pct_of_theoretical"],
                    "by": ["year"], "period": ["2019-01-01", "2022-12-31"]},
        "columns": [("year", "year"), ("actual_kwh", "actual_kwh"), ("theoretical_kwh", "theoretical_kwh"),
                    ("lost_downtime_kwh", "lost_downtime_kwh"), ("lost_performance_kwh", "lost_performance_kwh"),
                    ("lost_curtailment_kwh", "lost_curtailment_kwh"), ("lost_total_kwh", "lost_total_kwh"),
                    ("reconciliation_gap_kwh", "reconciliation_gap_kwh"),
                    ("net_loss_pct_of_theoretical", "net_loss_pct_of_theoretical")],
        "tol": {c: 0.5 for c in ("actual_kwh", "theoretical_kwh", "lost_downtime_kwh", "lost_performance_kwh",
                                 "lost_curtailment_kwh", "lost_total_kwh", "reconciliation_gap_kwh")}
        | {"net_loss_pct_of_theoretical": 0.0005},
        "year_key": True,
        "verdict": "SAID",
        "comment": "One request by year; hand values are rounded to whole kWh (tolerance 0.5).",
    },
    "q17": {
        "request": {"measures": ["meter_kwh", "turbine_kwh", "meter_minus_turbine_kwh", "diff_pct"],
                    "by": ["month"], "period": ["2019-01-01", "2019-09-30"], "totals": True},
        "columns": [("month", "month"), ("meter_kwh", "meter_kwh"), ("turbine_kwh", "turbine_kwh"),
                    ("meter_minus_turbine_kwh", "meter_minus_turbine_kwh"), ("diff_pct", "diff_pct")],
        "tol": {"meter_kwh": 0.05, "turbine_kwh": 0.05, "meter_minus_turbine_kwh": 0.05, "diff_pct": 0.00005},
        "month_key": True,
        "total_key": "total",
        "verdict": "SAID",
        "comment": "One request over two facts; repeated 30-minute meter rows are summed as published (their value is one third).",
    },
    "q18": {
        "request": {"measures": ["curtailed_turbine_hours", "lost_curtailment_kwh", "export_kwh", "theoretical_kwh",
                                 "lost_pct_of_theoretical"],
                    "by": ["turbine"], "period": YEAR_2022, "totals": True},
        "columns": [("turbine", "turbine"), ("curtailed_turbine_hours", "curtailed_turbine_hours"),
                    ("lost_curtailment_kwh", "lost_curtailment_kwh"), ("export_kwh", "export_kwh"),
                    ("theoretical_kwh", "theoretical_kwh"), ("lost_pct_of_theoretical", "lost_pct_of_theoretical")],
        "tol": {"curtailed_turbine_hours": 0.005, "lost_curtailment_kwh": 0.05, "export_kwh": 0.05, "theoretical_kwh": 0.05,
                "lost_pct_of_theoretical": 0.0005},
        "total_key": "Kelmarsh farm",
        "verdict": "SAID",
        "comment": "Farm hours in the total row are turbine-hours (294.50), not 53.67 clock hours.",
    },
    "q19": {
        "request": {"measures": ["stop_events", "stop_hours", "derived_time_availability", "scada_time_system_availability",
                                 "scada_time_contractual_availability", "scada_data_availability"],
                    "by": ["turbine"], "period": YEAR_2022},
        "columns": [("turbine", "turbine"), ("stop_events", "stop_events"), ("stop_hours_union", "stop_hours"),
                    ("derived_time_availability", "derived_time_availability"),
                    ("scada_time_system_availability", "scada_time_system_availability"),
                    ("scada_time_contractual_availability", "scada_time_contractual_availability"),
                    ("scada_data_availability", "scada_data_availability")],
        "tol": {"stop_hours_union": 0.005, "derived_time_availability": 0.00005,
                "scada_time_system_availability": 0.00005, "scada_time_contractual_availability": 0.00005,
                "scada_data_availability": 0.00005},
        "verdict": "SAID",
        "comment": "One request; merge_overlaps: turbine counts overlapping stops once, availability divides by the recorded hours.",
    },
    "q20": {
        "request": {"measures": ["interval_export_kwh", "counter_difference_kwh", "export_minus_counter_kwh",
                                 "power_integral_kwh", "power_minus_export_kwh", "power_diff_pct", "rows_over_342",
                                 "kwh_reported_over_342"],
                    "by": ["turbine"], "period": YEAR_2022},
        "columns": [("turbine", "turbine"), ("interval_export_kwh", "interval_export_kwh"),
                    ("counter_difference_kwh", "counter_difference_kwh"),
                    ("export_minus_counter_kwh", "export_minus_counter_kwh"),
                    ("power_integral_kwh", "power_integral_kwh"),
                    ("power_minus_export_kwh", "power_minus_export_kwh"), ("power_diff_pct", "power_diff_pct"),
                    ("rows_over_342", "rows_over_342"), ("kwh_reported_over_342", "kwh_reported_over_342")],
        "tol": {c: 0.05 for c in ("interval_export_kwh", "counter_difference_kwh", "export_minus_counter_kwh",
                                  "power_integral_kwh", "power_minus_export_kwh", "kwh_reported_over_342")}
        | {"power_diff_pct": 0.0005},
        "verdict": "SAID",
        "comment": "One request; the growth of the export counter is a counter of the fact, gaps included.",
    },
}


# The natural hurried request behind each "plausible wrong answer" of questions.md, where the engine can express it.
WRONG_ATTEMPTS = {
    "q01": [
        ("mean_power_total_row", {"measures": ["export_kwh", "mean_power_valid_kw"], "by": ["turbine"], "period": DAY, "totals": True}),
    ],
    "q03": [
        ("missing_intervals_as_hours", {"measures": ["missing_intervals"], "by": ["turbine"], "period": ["2021-08-12", "2021-08-12"]}),
    ],
    "q04": [
        ("capacity_estimate", {"measures": ["curtailed_turbine_hours", "lost_curtailment_kwh", "estimated_loss_kwh"], "by": ["turbine"],
                               "period": ["2022-09-30", "2022-09-30"], "totals": True,
                               "formulas": {"estimated_loss_kwh": "curtailed_turbine_hours * 2050"}}),
    ],
    "q05": [
        ("mean_wind_only", {"measures": ["mean_wind_valid_ms"], "by": ["turbine"], "period": ["2022-09-08", "2022-09-08"]}),
    ],
    "q06": [
        ("theoretical_as_budget", {"measures": ["actual_kwh", "theoretical_kwh", "theoretical_variance_pct"], "by": ["turbine"], "period": WEEK_MAR22, "totals": True,
                                   "formulas": {"theoretical_variance_pct": "100 * (actual_kwh / theoretical_kwh - 1)"}}),
    ],
    "q08": [
        ("downtime_loss_only", {"measures": ["lost_downtime_kwh", "lost_total_kwh"], "by": ["turbine"], "period": WEEK_MAR22, "totals": True}),
    ],
    "q09": [
        ("missing_intervals_as_hours", {"measures": ["missing_intervals"], "by": ["turbine"], "period": WEEK_AUG21}),
    ],
    "q13": [
        ("mean_wind_only", {"measures": ["mean_wind_valid_ms"], "by": ["turbine"], "period": WEEK_AUG21}),
    ],
    "q14": [
        ("raw_negative_power_sum", {"measures": ["negative_power_raw_sum", "metered_import_kwh"], "by": ["turbine"], "period": WEEK_MAR22}),
    ],
    "q15": [
        ("simple_mean_production_factor", {"measures": ["weighted_ratio", "simple_mean_production_factor"], "by": ["turbine"], "period": WEEK_MAR22}),
    ],
    "q16": [
        ("downtime_loss_as_total_loss", {"measures": ["lost_downtime_kwh", "lost_total_kwh"], "by": ["year"], "period": ["2019-01-01", "2022-12-31"]}),
    ],
    "q18": [
        ("capacity_estimate", {"measures": ["curtailed_turbine_hours", "lost_curtailment_kwh", "estimated_loss_kwh"], "by": ["turbine"],
                               "period": YEAR_2022, "totals": True,
                               "formulas": {"estimated_loss_kwh": "curtailed_turbine_hours * 2050"}}),
    ],
    "q19": [
        ("data_and_contractual_as_system_availability",
         {"measures": ["scada_data_availability", "scada_time_contractual_availability", "scada_time_system_availability"],
          "by": ["turbine"], "period": YEAR_2022}),
    ],
    "q20": [
        ("delete_rows_over_342", {"measures": ["interval_export_kwh", "kwh_reported_over_342", "export_after_deleting_over_342_kwh"],
                                  "by": ["turbine"], "period": YEAR_2022, "totals": True,
                                  "formulas": {"export_after_deleting_over_342_kwh": "interval_export_kwh - kwh_reported_over_342"}}),
    ],
}


def row_key(row, spec, is_total):
    if is_total:
        return spec["total_key"]
    key = row[0]
    if spec.get("year_key"):
        return str(key)[:4]
    if spec.get("month_key"):
        return str(key)[:7]
    return str(key)


def compare(spec, hand_cols, hand_rows, engine_cols, engine_rows):
    mismatches = []
    missing = list(spec.get("missing_hand_columns", []))
    flag_idx = engine_cols.index("is_total") if "is_total" in engine_cols else None
    engine_by_key = {}
    for row in engine_rows:
        is_total = bool(row[flag_idx]) if flag_idx is not None else False
        engine_by_key[row_key(row, spec, is_total)] = row
    hand_by_key = {str(row[0]): row for row in hand_rows}
    if set(engine_by_key) != set(hand_by_key):
        mismatches.append(f"keys differ: engine={sorted(engine_by_key)} hand={sorted(hand_by_key)}")
    for key in sorted(set(engine_by_key) & set(hand_by_key)):
        erow = engine_by_key[key]
        hrow = hand_by_key[key]
        ecols = {name: erow[i] for i, name in enumerate(engine_cols)}
        hcols = {name: hrow[i] for i, name in enumerate(hand_cols)}
        for hcol, ecol in spec["columns"]:
            if hcol in ("turbine", "year", "month"):
                continue
            if ecol not in ecols:
                mismatches.append(f"{key}.{hcol}: engine column {ecol} missing")
                continue
            ev, hv = ecols[ecol], hcols[hcol]
            if ev is None or hv is None:
                if ev is not hv:
                    mismatches.append(f"{key}.{hcol}: engine={ev} hand={hv}")
                continue
            try:
                tol = float(spec["tol"].get(hcol, 0.0)) + 1e-9
                if abs(float(ev) - float(hv)) > tol:
                    mismatches.append(f"{key}.{hcol}: engine={ev} hand={hv} tol={tol}")
            except (TypeError, ValueError):
                if str(ev) != str(hv):
                    mismatches.append(f"{key}.{hcol}: engine={ev} hand={hv}")
    return mismatches, missing


def run_hand(con, qid: str, data_dir: str):
    sql = (HAND / f"{qid}.sql").read_text(encoding="utf-8").replace("{data}", data_dir)
    t0 = time.perf_counter()
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    return cols, rows, time.perf_counter() - t0


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip())
        return 2
    data_dir = os.path.abspath(argv[1]).replace("\\", "/")
    qids = argv[2:] or [f"q{i:02d}" for i in range(1, 21)]
    tmp_dir = os.path.join(os.getcwd(), ".slot", "tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute("SET temp_directory='" + tmp_dir.replace("\\", "/") + "'")
    make_views(con, data_dir)
    engine = Engine.from_file(str(MODEL), con=con)

    failures = 0
    for qid in qids:
        spec = QUESTIONS.get(qid)
        if spec is None:
            print(f"unknown question {qid}")
            failures += 1
            continue
        print(f"\n== {qid} ==")
        print("request: " + json.dumps(spec["request"], ensure_ascii=False))
        hand_cols, hand_rows, hand_sec = run_hand(con, qid, data_dir)
        t0 = time.perf_counter()
        try:
            res = engine.run(spec["request"])
        except Exception as exc:  # noqa: BLE001
            print(f"engine ERROR: {type(exc).__name__}: {exc}")
            failures += 1
            continue
        engine_sec = time.perf_counter() - t0
        mismatches, missing = compare(spec, hand_cols, hand_rows, list(res.columns), list(res.rows))
        print(f"rows: engine={len(res.rows)} hand={len(hand_rows)}")
        print(f"seconds: engine={engine_sec:.3f} hand={hand_sec:.3f}")
        notes = list(res.notes)
        if notes:
            for n in notes:
                code = getattr(n, "code", "")
                print(f"note [{code}]: {n}")
        else:
            print("notes: none")
        if missing:
            print("not asked (no engine expression): " + ", ".join(missing))
        if mismatches:
            print(f"comparison: DIFFER ({len(mismatches)} mismatches)")
            for m in mismatches:
                print("  " + m)
        else:
            print("comparison: OK")
        print(f"verdict: {spec['verdict']}")
        print("comment: " + spec["comment"])
        for name, request in WRONG_ATTEMPTS.get(qid, []):
            print("wrong attempt " + name + ": " + json.dumps(request, ensure_ascii=False))
            t0 = time.perf_counter()
            try:
                wres = engine.run(request)
            except Exception as exc:  # noqa: BLE001
                print(f"  engine ERROR: {type(exc).__name__}: {exc}")
                continue
            wsec = time.perf_counter() - t0
            print(f"  rows ({wsec:.3f}s): " + json.dumps(list(wres.rows), default=str))
            wnotes = [(getattr(n, "code", ""), str(n)) for n in wres.notes]
            if wnotes:
                for code, text in wnotes:
                    print(f"  note [{code}]: {text}")
            else:
                print("  notes: none")
        if mismatches:
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

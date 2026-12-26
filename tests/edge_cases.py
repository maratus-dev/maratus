"""Requests that tell a wrong comparison in the engine's SQL from the right one on the edge shops: (the shop, the model, the request), and above each what was
spoiled where. `spoil.py search` found them and made them small; no request of the drawn tests had caught those places on the dirty shop
(docs/design/spoiled-sql.md)."""
from __future__ import annotations

from typing import Any, Final

CASES: Final[list[tuple[str, str, dict[str, Any]]]] = [
    # a table written as text: __z.balance >= _: >= to >
    ("some", "plain", {"measures": ["tz_viewers@low_wallet"], "by": [], "as_of": "2026-02-23"}),
    # builder/beside.py known_rows_t: a term of OR dropped
    ("some", "plain", {"measures": ["climb"], "by": ["country"], "as_of": "2026-02-01"}),
    # builder/beside.py known_rows_t: the one condition dropped
    ("edges", "plain", {"measures": ["events_n"], "by": ["paid_before"], "as_of": "2026-03-01"}),
    # builder/conditions.py conds_t: a term of AND dropped
    ("few", "plain", {"measures": ["longest_stretch"], "by": ["life_quarter"], "as_of": "2026-06-04", "period": ["2026-04-09", "2026-04-11"], "totals": True}),
    # builder/conditions.py conds_t: a term of OR dropped
    ("edges", "plain", {"measures": ["tickets_opened@parallel(1, week)"], "by": [], "as_of": "2026-05-12", "cohort": ["2026-04-04", "2026-04-22"]}),
    # builder/conditions.py conds_t: a term of AND dropped
    ("edges", "plain", {"measures": ["buyers@shift(-1, month)"], "by": ["month", "lifecycle_month"], "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-04-30", "filters": {"lifecycle_month": {"in": ["returning", "dormant"]}}}),
    # builder/conditions.py conds_t: a term of AND dropped
    ("edges", "plain", {"measures": ["buyers@shift(-1, month)", "buyers"], "by": ["month", "lifecycle_month"], "period": ["2026-02-28", "2026-05-01"], "as_of": "2026-02-28", "filters": {"lifecycle_month": {"in": ["returning", "dormant"]}}}),
    # builder/conditions.py filled_t: < to <=
    ("some", "plain", {"measures": ["tips_each@cheap_d30"], "by": [], "as_of": "2026-05-01"}),
    # builder/dormant.py dormant_spine_t: <= to <
    ("edges", "plain", {"measures": ["buyers"], "by": ["month", "lifecycle_month"], "as_of": "2026-02-01", "filters": {"lifecycle_month": {"in": ["returning", "dormant"]}}}),
    # builder/durations.py covered_t.value: a term of OR dropped
    ("edges", "plain", {"measures": ["longest_stretch"], "by": ["life_quarter"], "as_of": "2026-06-04", "totals": True}),
    # builder/moments.py split_stages_t: <= to <; builder/moments.py split_stages_t: a term of OR dropped
    ("some", "plain", {"measures": ["ticket_days"], "by": ["stage_month"], "as_of": "2026-02-10"}),
    # builder/moments.py split_stages_t: a term of OR dropped
    ("edges", "plain", {"measures": ["ticket_days"], "by": ["stage_month"], "as_of": "2026-02-10"}),
    # builder/moments.py split_stages_t: a term of AND dropped
    ("few", "plain", {"measures": ["ticket_days"], "by": ["stage_month"], "as_of": "2026-04-01"}),
    # builder/state_rows.py day_spans_t: <= to <
    ("edges", "plain", {"measures": ["cohort_held"], "by": [], "as_of": "2026-05-24", "filters": {"plan_then": {"empty": True}, "came_group": {"in": [1]}}}),
    # builder/state_running.py running_ctes_t: > to >=
    ("some", "min_group", {"measures": ["open_at_7"], "by": ["country"], "as_of": "2026-03-28"}),
    # builder/state_running.py split_days_t: a term of AND dropped
    ("edges", "plain", {"measures": ["ticket_hours"], "by": [], "as_of": "2026-04-05", "period": ["2026-02-22", "2026-05-22"], "filters": {"acq_agencies__agency": {"not": ["Northwind"]}, "plan_then": {"not": ["legacy"]}}}),
    # calcs_anomaly.py anomaly_sql_t: IS NOT DISTINCT FROM to =; calcs_anomaly.py with_medians_t: IS NOT DISTINCT FROM to =
    ("edges", "plain", {"measures": ["f1"], "by": ["week", "channel"], "as_of": "2026-04-02", "formulas": {"f1": "expected_high(orders, 3, 1.2, mad) - expected_low(orders, 3, 1.2, mad)"}}),
    # calcs_forecast.py forecast_sql_t: >= to >
    ("few", "plain", {"measures": ["f2"], "by": ["week", "country"], "as_of": "2026-04-02", "period": "last 12 weeks", "formulas": {"f2": "forecast_high(aov, 3, theta, auto)"}}),
    # calcs_forecast.py forecast_sql_t: frame's end moved by one; calcs_forecast.py fitted: a term of AND dropped
    ("edges", "plain", {"measures": ["f3"], "by": ["week"], "as_of": "2026-04-02", "period": "last 12 weeks", "formulas": {"f3": "forecast(orders, 2, holt, auto) + backtest_mae(orders, 2, naive)"}}),
    # calcs_forecast.py zone: a term of AND dropped
    ("edges", "marked", {"measures": ["f1"], "by": ["month"], "as_of": "2026-04-30", "period": ["2026-03-24", "2026-04-11"], "formulas": {"f1": "forecast(new_customers, 2, smooth, auto)"}}),
    # calcs_season.py season_ctes_t: COALESCE dropped
    ("few", "plain", {"measures": ["f2"], "by": ["week", "country"], "as_of": "2026-03-01", "period": "last 12 weeks", "formulas": {"f2": "forecast_high(aov, 2, winters, 0.3, 0.2, 0.2, season, auto)"}}),
    # calcs_shrunk.py fitted: > to >=
    ("edges", "plain", {"measures": ["f1"], "by": ["month", "country"], "as_of": "2026-04-20", "formulas": {"f1": "shrunk(orders@refunded, orders)"}}),
    # calcs_shrunk.py fitted: >= to >
    ("few", "plain", {"measures": ["f2"], "by": ["month", "country"], "as_of": "2026-04-20", "formulas": {"f2": "shrunk(orders@refunded, orders, country)"}}),
    # calcs_shrunk.py ok: > to >=
    ("few", "plain", {"measures": ["big_orders", "f1@came_paid"], "by": ["plan_then"], "as_of": "2026-05-30", "formulas": {"f1": "shrunk(orders@refunded, orders)"}}),
    # calcs_smooth.py run_ctes_t: a term of AND dropped
    ("edges", "plain", {"measures": ["f2"], "by": ["week", "channel"], "as_of": "2026-04-02", "period": "last 12 weeks", "formulas": {"f2": "backtest_mape(revenue, 2, holt, auto)"}}),
    # calcs_smooth.py needed: >= to >
    ("edges", "marked", {"measures": ["f1"], "by": ["month"], "as_of": "2026-04-01", "period": ["2026-02-15", "2026-04-01"], "formulas": {"f1": "forecast(new_customers, 2, smooth, auto)"}}),
    # calcs_streak.py streak_sql_t: a term of AND dropped
    ("edges", "plain", {"measures": ["cash", "f1@low_wallet"], "by": ["acq_agency", "cohort_month"], "as_of": "2026-02-23", "formulas": {"f1": "streak(buyers >= previous(buyers))"}}),
    # calcs_streak.py before: frame's end moved by one
    ("edges", "plain", {"measures": ["f1"], "by": ["acq_agency", "cohort_month"], "as_of": "2026-05-02", "formulas": {"f1": "streak(buyers >= previous(buyers))"}}),
    # survival.py ctes_t: a term of AND dropped
    ("edges", "plain", {"measures": ["f1"], "by": ["cohort_week", "life_month", "country"], "as_of": "2026-04-30", "formulas": {"f1": "projected_high(revenue, 0.99)"}}),
    # survival.py ctes_t: a term of AND dropped
    ("edges", "plain", {"measures": ["f2"], "by": ["cohort_week", "life_week"], "as_of": "2026-04-02", "formulas": {"f2": "projected_high(buyers, 0.8)"}}),
]

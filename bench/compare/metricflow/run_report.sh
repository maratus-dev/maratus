#!/usr/bin/env bash
# Builds the dbt project and runs the cohort report as ONE MetricFlow request.
# MF_BIN: the folder of the dbt and mf commands (default .venv/Scripts, a venv in this folder; .venv/bin elsewhere than Windows).
# as_of: change the 5 literals in models/semantic/metrics.yml AND pass --vars (rebuilds the whale-score table).
set -euo pipefail
cd "$(dirname "$0")"
BIN=${MF_BIN:-.venv/Scripts}
export DBT_PROFILES_DIR=. PYTHONUTF8=1 PYTHONIOENCODING=utf-8 DO_NOT_TRACK=1 DBT_SEND_ANONYMOUS_USAGE_STATS=false
"$BIN/dbt" build --vars '{as_of: "2026-03-20"}'
METRICS=new_customers,arpu_d7,arpu_d30,arpu_d30_no_whales,retention_day30
GROUP_BY=customer__first_order_date__month
WHERE="{{ TimeDimension('customer__first_order_date', 'day') }} between '2026-01-01' and '2026-03-31'"
mkdir -p generated
"$BIN/mf" query --metrics $METRICS --group-by $GROUP_BY --where "$WHERE" --order $GROUP_BY --decimals 10
"$BIN/mf" query --metrics $METRICS --group-by $GROUP_BY --where "$WHERE" --order $GROUP_BY --explain \
  | sed -n '/^WITH\|^SELECT/,$p' > generated/cohort_report.sql

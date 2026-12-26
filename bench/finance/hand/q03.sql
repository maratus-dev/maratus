-- Agencies that spent more than planned, year to date, latest statement (millions; positive = over plan)
with o as (select * from read_parquet('{data}/fps_obligation.parquet'))
select agen as agency, act as actual_ytd, plan as plan_ytd, act - plan as over_plan,
       round(100.0 * (act - plan) / nullif(plan, 0), 1) as over_pct
from o
where pub_dt = (select max(pub_dt) from o) and curr_ytd = 'Year-to-Date' and act > plan and agen <> 'Intra-City Expenses'
order by over_plan desc, agency

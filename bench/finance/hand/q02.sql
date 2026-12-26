-- The ten revenue lines furthest from plan, year to date, latest statement (millions)
with r as (select * from read_parquet('{data}/fps_revenue.parquet'))
select dscrpt as revenue_line, act as actual_ytd, plan as plan_ytd, act - plan as better_worse,
       round(100.0 * (act - plan) / nullif(plan, 0), 1) as variance_pct
from r
where pub_dt = (select max(pub_dt) from r) and curr_ytd = 'Year-to-Date' and dscrpt <> 'Intra-City Revenue'
order by abs(act - plan) desc, revenue_line
limit 10

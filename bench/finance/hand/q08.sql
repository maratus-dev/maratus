-- FY2026 revenue month by month: the month as first reported, the statement's own year to date,
-- and how much earlier months were restated since the statement before (millions, net of intra-city)
with r as (
    select pub_dt, mnth, curr_ytd, sum(act) as act, sum(plan) as plan
    from read_parquet('{data}/fps_revenue.parquet')
    where fisc_yr = 2026 and dscrpt <> 'Intra-City Revenue'
    group by all
),
m as (
    select mnth, (month(strptime(mnth, '%B')) + 5) % 12 + 1 as fiscal_month, max(pub_dt) as statement_date,
           sum(act) filter (where curr_ytd = 'Current') as month_actual,
           sum(plan) filter (where curr_ytd = 'Current') as month_plan,
           sum(act) filter (where curr_ytd = 'Year-to-Date') as ytd_reported,
           sum(plan) filter (where curr_ytd = 'Year-to-Date') as ytd_plan
    from r group by mnth
)
select fiscal_month, mnth as month, statement_date, month_actual, month_plan, month_actual - month_plan as better_worse,
       ytd_reported, ytd_plan,
       ytd_reported - coalesce(lag(ytd_reported) over (order by fiscal_month), 0) - month_actual as restatement_of_earlier_months
from m
order by fiscal_month

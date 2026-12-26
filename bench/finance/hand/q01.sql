-- Revenue: the latest month and the year to date against plan, net of intra-city revenue (millions)
with r as (select * from read_parquet('{data}/fps_revenue.parquet'))
select curr_ytd as period, fisc_yr, mnth as month, sum(act) as actual, sum(plan) as plan,
       sum(act) - sum(plan) as better_worse, round(100.0 * (sum(act) - sum(plan)) / sum(plan), 2) as variance_pct
from r
where pub_dt = (select max(pub_dt) from r) and dscrpt <> 'Intra-City Revenue'
group by all
order by period

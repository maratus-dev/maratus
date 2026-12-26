-- How much of the year's expense plan is used up after two months, this year and a year earlier (millions)
with o as (select * from read_parquet('{data}/fps_obligation.parquet') where curr_ytd = 'Year-to-Date'),
last as (select distinct fisc_yr, mnth from o where pub_dt = (select max(pub_dt) from o)),
ytd as (
    select o.fisc_yr, o.pub_dt, o.mnth, sum(o.act) as actual_ytd
    from o, last
    where o.mnth = last.mnth and o.fisc_yr in (last.fisc_yr, last.fisc_yr - 1)
    group by all
),
fy as (
    select pub_dt, fisc_yr, sum(amt) as full_year_plan
    from read_parquet('{data}/fps_forecast.parquet')
    where rev_exp = 'Expenditures'
    group by all
)
select ytd.fisc_yr, ytd.mnth as through_month, ytd.pub_dt as statement_date, actual_ytd, full_year_plan,
       round(100.0 * actual_ytd / full_year_plan, 2) as used_pct,
       round(100.0 * ((month(strptime(ytd.mnth, '%B')) + 5) % 12 + 1) / 12, 2) as straight_line_pct
from ytd join fy on fy.pub_dt = ytd.pub_dt and fy.fisc_yr = ytd.fisc_yr::varchar
order by ytd.fisc_yr desc

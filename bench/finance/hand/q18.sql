-- The FY2026 year-end estimate, statement by statement, against the adopted budget (millions, net of intra-city).
-- Year end = all twelve months plus the "Post June" period. The publication of 2026-09-16 holds four statements (fisc_yr 2026_FEB..MAY).
with f as (
    select pub_dt, fisc_yr, mon, rev_exp, amt from read_parquet('{data}/fps_forecast.parquet') where fisc_yr like '2026%'
),
v as (
    select pub_dt, fisc_yr,
           case when length(fisc_yr) > 4 then (month(strptime(right(fisc_yr, 3), '%b')) + 5) % 12 + 1 end as own_month,
           sum(amt) filter (where rev_exp = 'Revenues') as revenue,
           sum(amt) filter (where rev_exp = 'Expenditures') as spending,
           sum(amt) filter (where mon = 'Post June' and rev_exp = 'Revenues') as revenue_post_june
    from f group by all
),
m as (
    select pub_dt, (month(strptime(mnth, '%B')) + 5) % 12 + 1 as fiscal_month, mnth
    from (select distinct pub_dt, mnth from read_parquet('{data}/fps_revenue.parquet') where fisc_yr = 2026)
),
b as (
    select sum(adopted_budget_amount) / 1e6 as adopted
    from read_parquet('{data}/expense_budget.parquet')
    where publication_date = (select max(publication_date) from read_parquet('{data}/expense_budget.parquet'))
      and coalesce(trim(intra_city_purchase_code), '') = ''
),
-- the newest file's adopted column is FY2026
s as (
    select m.fiscal_month, m.mnth as statement_month, v.pub_dt as publication_date, v.revenue, v.spending, v.revenue_post_june
    from v join m on m.pub_dt = v.pub_dt and (v.own_month is null or v.own_month = m.fiscal_month)
)
select fiscal_month, statement_month, publication_date, revenue as revenue_year_end, spending as spending_year_end,
       round(revenue - adopted) as revenue_above_adopted, round(spending - adopted) as spending_above_adopted,
       revenue - spending as gap, revenue_post_june
from s, b
order by fiscal_month

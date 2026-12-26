-- Cash at the end of the last closed month, and at the end of the same month a year earlier (millions)
with c as (select * from read_parquet('{data}/fps_cash_flow.parquet')),
r as (select distinct pub_dt, fisc_yr, mnth from read_parquet('{data}/fps_revenue.parquet')),
last as (select fisc_yr, mnth from r where pub_dt = (select max(pub_dt) from r)),
pubs as (
    select r.pub_dt, r.fisc_yr, r.mnth from r, last where r.mnth = last.mnth and r.fisc_yr in (last.fisc_yr, last.fisc_yr - 1)
)
select p.fisc_yr, p.mnth as month, p.pub_dt as statement_date,
       sum(c.amt) filter (where c.dscrpt = 'Beginning Balance') as opening_balance,
       sum(c.amt) filter (where c.dscrpt = 'Ending Balance') as closing_balance
from pubs p
join c on c.pub_dt = p.pub_dt and c.fisc_yr = p.fisc_yr::varchar and c.mon = p.mnth
group by all
order by p.fisc_yr desc

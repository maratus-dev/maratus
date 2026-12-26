-- Second way: the closing balance as July's opening balance plus all flows up to the month
with c as (
    select * from read_parquet('{data}/fps_cash_flow.parquet')
    where (pub_dt, fisc_yr) in (('2026-12-07', '2027'), ('2025-11-03', '2026'))
)
select fisc_yr,
       sum(amt) filter (where dscrpt = 'Beginning Balance' and mon = 'July')
       + sum(amt) filter (where infl_outfl like 'Inflows%' and mon in ('July', 'August'))
       - sum(amt) filter (where infl_outfl like 'Outflows%' and mon in ('July', 'August')) as closing_balance
from c
group by fisc_yr
order by fisc_yr desc

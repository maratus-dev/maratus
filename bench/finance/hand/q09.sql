-- The current fiscal year's month-end cash: closed months and forecast, lowest point marked (millions).
-- The month after the statement month is marked apart: in past years its closing balance never moved afterwards (see q20).
with c as (select * from read_parquet('{data}/fps_cash_flow.parquet')),
latest as (select max(pub_dt) as pub_dt from c),
closed as (
    select (month(strptime(max(mnth), '%B')) + 5) % 12 + 1 as through
    from read_parquet('{data}/fps_revenue.parquet') as v, latest l
    where v.pub_dt = l.pub_dt
),
m as (
    select (month(strptime(mon, '%B')) + 5) % 12 + 1 as fiscal_month, mon as month,
           sum(amt) filter (where infl_outfl like 'Inflows%') as inflows,
           sum(amt) filter (where infl_outfl like 'Outflows%') as outflows,
           sum(amt) filter (where dscrpt = 'Ending Balance') as closing_balance
    from c, latest l
    where c.pub_dt = l.pub_dt and mon <> 'Adjustments'
    group by all
)
select fiscal_month, month, case when fiscal_month <= through then 'actual' when fiscal_month = through + 1 then 'balance probably known' else 'forecast' end as kind,
       inflows, outflows, closing_balance,
       case when closing_balance = min(closing_balance) over () then 'lowest' else '' end as mark
from m, closed
order by fiscal_month

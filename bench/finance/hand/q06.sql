-- Revenue year to date by source against the same period of the previous fiscal year (millions, net of intra-city)
with r as (select * from read_parquet('{data}/fps_revenue.parquet') where curr_ytd = 'Year-to-Date'),
last as (select distinct fisc_yr, mnth from r where pub_dt = (select max(pub_dt) from r)),
x as (
    select r.fisc_yr, r.fisc_yr = last.fisc_yr as is_now,
           case when dscrpt = 'General Property Tax' then '01 Real property tax'
                when dscrpt = 'Personal Income Tax' then '02 Personal income tax'
                when dscrpt = 'General Sales Tax' then '03 Sales tax'
                when dscrpt in ('General Corporation Tax', 'Banking Corporation Tax', 'Unincorporated Business Tax') then '04 Business taxes'
                when dscrpt like '%Tax%' or dscrpt in ('Star Program', 'Second Home Surcharge', 'Tax Audit Revenues') then '05 Other taxes and audits'
                when dscrpt like 'Federal Grants%' then '07 Federal grants'
                when dscrpt like 'State Grants%' then '08 State grants'
                when dscrpt in ('Other Categorical Grants', 'Unrestricted Intgvt. Aid', 'Inter-Fund Revenues', 'Disallowances') then '09 Other grants, aid, transfers'
                else '06 Miscellaneous (charges, fines, water, interest)' end as source,
           act
    from r, last
    where r.mnth = last.mnth and r.fisc_yr in (last.fisc_yr, last.fisc_yr - 1) and dscrpt <> 'Intra-City Revenue'
),
g as (
    select coalesce(source, '99 Total') as source,
           sum(act) filter (where not is_now) as prior_ytd, sum(act) filter (where is_now) as current_ytd
    from x
    group by rollup (source)
)
select source, prior_ytd, current_ytd, current_ytd - prior_ytd as change,
       round(100.0 * (current_ytd - prior_ytd) / nullif(prior_ytd, 0), 1) as change_pct
from g
order by source

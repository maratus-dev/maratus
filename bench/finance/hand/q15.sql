-- Actual revenue by category, FY2019-FY2025 (millions). The "TOTAL CITYWIDE REVENUES" rows are not a category.
with a as (
    select fiscal_year, revenue_category as category, sum(revenue_amount) as amount
    from read_parquet('{data}/revenue_actuals.parquet')
    where fiscal_year between 2019 and 2025 and revenue_category <> 'TOTAL CITYWIDE REVENUES'
    group by all
),
u as (
    select * from a
    union all
    select fiscal_year, 'zz TOTAL', sum(amount) from a group by fiscal_year
)
select category,
       sum(amount) filter (where fiscal_year = 2019) as fy2019, sum(amount) filter (where fiscal_year = 2020) as fy2020,
       sum(amount) filter (where fiscal_year = 2021) as fy2021, sum(amount) filter (where fiscal_year = 2022) as fy2022,
       sum(amount) filter (where fiscal_year = 2023) as fy2023, sum(amount) filter (where fiscal_year = 2024) as fy2024,
       sum(amount) filter (where fiscal_year = 2025) as fy2025,
       round(100 * (pow(sum(amount) filter (where fiscal_year = 2025)::double
                        / nullif(sum(amount) filter (where fiscal_year = 2019), 0), 1.0 / 6) - 1), 2) as yearly_growth_pct
from u
group by category
order by category

-- Overtime budget by agency: the newly adopted year against the previous year's budget as modified (dollars -> millions)
with e as (
    select * from read_parquet('{data}/expense_budget.parquet')
    where publication_date = (select max(publication_date) from read_parquet('{data}/expense_budget.parquet'))
      and object_code_name in ('OVERTIME', 'OVERTIME UNIFORM FORCES', 'PY OVERTIME')
)
select agency_number, max(agency_name) as agency,
       round(sum(adopted_budget_amount) / 1e6, 1) as prior_year_adopted_m,
       round(sum(current_modified_budget_amount) / 1e6, 1) as prior_year_modified_m,
       round(sum(financial_plan_amount) / 1e6, 1) as new_year_adopted_m,
       round((sum(financial_plan_amount) - sum(current_modified_budget_amount)) / 1e6, 1) as new_minus_prior_modified_m
from e
group by agency_number
order by sum(financial_plan_amount) desc, agency_number
limit 10

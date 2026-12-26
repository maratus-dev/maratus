-- The published files as tables, under the names the model reads. One value is computed here, the year of the cash flow and forecast: `fisc_yr` is
-- text that holds the year and, in one upload, the statement ('2026', '2026_APR'), so it tells the versions of a year apart. Every other computed
-- value is SQL of the model.
CREATE OR REPLACE VIEW stmt_revenue AS SELECT * FROM read_parquet('{data}/fps_revenue.parquet');
CREATE OR REPLACE VIEW stmt_obligation AS SELECT * FROM read_parquet('{data}/fps_obligation.parquet');
CREATE OR REPLACE VIEW stmt_ps AS SELECT * FROM read_parquet('{data}/fps_personal_service.parquet');
CREATE OR REPLACE VIEW cash_flow AS SELECT *, CAST(left(fisc_yr, 4) AS INTEGER) AS fy FROM read_parquet('{data}/fps_cash_flow.parquet');
CREATE OR REPLACE VIEW forecast AS SELECT *, CAST(left(fisc_yr, 4) AS INTEGER) AS fy FROM read_parquet('{data}/fps_forecast.parquet');
CREATE OR REPLACE VIEW expense AS SELECT * FROM read_parquet('{data}/expense_budget.parquet');
CREATE OR REPLACE VIEW revbudget AS SELECT * FROM read_parquet('{data}/revenue_budget.parquet');
CREATE OR REPLACE VIEW actuals AS SELECT * FROM read_parquet('{data}/revenue_actuals.parquet');

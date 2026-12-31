"""The functions a formula of a request may call, each as it is written and in one line of words: what the JSON Schema of a request, and an assistant
that asks for them by topic (topics.py), read. docs/formulas.md tells them at length."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

FunctionTopic = Literal["formulas", "forecasts", "cohorts", "noise"]      # the topic of topics.py that tells the function


@dataclass(frozen=True, slots=True)
class Function:
    """`written`: how it is called, one way or several; `names`: the functions the line tells, the first the one it is known by."""
    topic: FunctionTopic
    names: tuple[str, ...]
    written: str
    words: str


SCALARS = ("nullif", "coalesce", "greatest", "least", "abs", "round", "power", "sqrt", "ln", "exp")          # of one row's values, as SQL's

FUNCTIONS = (
    Function("formulas", ("running",), "running(x), running(x, key)", "the sum of x so far along the date or step of life of `by`, for each value of the other keys; with keys, "
             "restarting on these only (running(revenue, year): year to date). Right for sums and counts, not for distinct people: those are buyers@to_date(year)"),
    Function("formulas", ("previous", "next"), "previous(x), previous(x, n), next(x)", "x one row (n rows) back or ahead along it"),
    Function("formulas", ("first",), "first(x)", "x in the first row along it: retention / first(retention)"),
    Function("formulas", ("rank",), "rank(x), rank(x, key), rank(x, all), rank(x, key, all_levels)", "1 for the largest x among the rows of one date of `by`; among the rows with the "
             "same values of these keys; among every row of the answer; among the rows of every level of subtotals. rank(-x): the smallest first"),
    Function("formulas", ("streak", "current_streak"), "streak(late_share > 0.3), current_streak(c)", "for how many periods in a row, up to the row's, the condition has held; "
             "the run the last whole period ends"),
    Function("formulas", ("elapsed",), "elapsed(month), elapsed(x, month)", "the share of the row's month gone by as_of, by its days or by x's profile a year back: plan * elapsed(month) "
             "is the plan to date, revenue / elapsed(month) the run rate"),
    Function("cohorts", ("average",), "average(x), average(x, weight)", "x averaged over the cohorts whose rows are complete, weighted: average(retention, new_customers)"),
    Function("cohorts", ("complete",), "complete(x)", "a flag: whether every cohort of the row has lived x's life window by as_of"),
    Function("cohorts", ("lived",), "lived(x, w)", "the share of the row's cohort, counted by w, that has lived it: lived(arpu@D30, new_customers)"),
    Function("cohorts", ("payback",), "payback(x, target)", "the first step at which running(x) reaches the target: payback(arpu, cac@total(life_month))"),
    Function("cohorts", ("survival", "survival_low", "survival_high"), "survival(x, n), survival_low(x, n), survival_high(x, n)",
             "the Kaplan-Meier curve along the step of life over the cohorts that have lived it, n the size at the start; its 95 % band"),
    Function("cohorts", ("projected", "projected_low", "projected_high"), "projected(x), projected(x, tail, n), projected_low(x), projected_high(x)",
             "the cells of a cohort triangle not lived yet, filled by the chain-ladder in rows with is_estimate, n steps past the last one found with a tail; Mack's 95 % band"),
    Function("forecasts", ("forecast",), "forecast(x, n, METHOD)", "x carried n periods past the last whole one, those rows flagged is_forecast. METHOD: auto (each series' best by a backtest); "
             "naive, drift, snaive; linear, linear_season, log_linear; moving, k; smooth, alpha; holt, alpha, beta; damped, alpha, beta, phi; theta, alpha; "
             "winters, alpha, beta, gamma (winters_mul); croston, alpha (croston_sba). The word auto in place of the factors chooses them: forecast(revenue, 3, holt, auto). "
             "After the method, season, auto finds the season's length in the data"),
    Function("forecasts", ("forecast_low", "forecast_high"), "forecast_low(x, n, METHOD), forecast_high(x, n, METHOD), forecast_high(x, n, linear, 0.9)", "the bounds of its 95 % (or another level's) prediction interval; "
             "a moving average and croston have none"),
    Function("forecasts", ("backtest_mase", "backtest_mae", "backtest_mape"), "backtest_mase(x, h, METHOD), backtest_mae(x, h, METHOD), backtest_mape(x, h, METHOD), backtest_mase(x, h, drift, folds, 4)",
             "the method's error on the series' own last h whole periods, held out; MASE below 1: better than the naive forecast"),
    Function("forecasts", ("zscore",), "zscore(x, n), zscore(x, n, mad)", "x against the mean and standard deviation of the n rows before it (mad: median and absolute deviation)"),
    Function("forecasts", ("anomaly",), "anomaly(x, n, k), anomaly(x, n, k, mad, above)", "a flag: that score beyond k either way, or on one side (above, below); \"having\": {\"spike\": true} keeps those rows"),
    Function("forecasts", ("expected", "expected_low", "expected_high"), "expected(x, n), expected_low(x, n, k), expected_high(x, n, k)", "the mean of the n rows before, and k deviations below and above: "
             "the band of that flag"),
    Function("noise", ("shrunk",), "shrunk(x, n), shrunk(x, n, key), shrunk(x, n, all)", "the rate x / n of a small group pulled towards the rate of the rows beside it (empirical Bayes)"),
)


def called(topic: str) -> set[str]:
    """The names of a topic's functions; none for a topic without any."""
    return {n for f in FUNCTIONS if f.topic == topic for n in f.names}


def told(topic: str) -> dict[str, str]:
    """The functions of a topic: how each is written -> what it gives."""
    return {f.written: f.words for f in FUNCTIONS if f.topic == topic}

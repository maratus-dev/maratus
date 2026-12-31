"""Notes of an answer: what the numbers cannot show. Every note has a stable code that a program (an agent, a web page)
can branch on, and a text for people; the text may change between versions, the code does not."""
from __future__ import annotations

import datetime as dt
from typing import Any, Literal, Self, get_args

from .model.joined import as_written

NoteCode = Literal["NO_LINK", "NO_ROWS", "GUARD", "GUARD_OFF", "NOT_TRIMMED", "TRIM_POOLED", "CAP_OTHER_MEASURE", "TRIM_KEYS_DIFFER", "SHARE_ALWAYS_ONE",
    "YOUNG_ENTITIES", "LEFT_OUT", "QUANTILE_GROUPS", "PEERS", "MIN_GROUP_MERGED", "OTHERS", "EMPTY_IN_OTHER", "SPINE_TOO_LONG", "CALC_NOT_IN_TOTALS", "HAVING_NOT_IN_TOTALS", "TOTALS_SHOWN",
    "DIFFERENCE_PARTS", "DIFFERENCE_JOINED", "DIFFERENCE_EMPTY", "DIFFERENCE_ROWS", "DIFFERENCE_SPLIT", "DIFFERENCE_OUTSIDE", "DIFFERENCE_PAIRED", "DIFFERENCE_NOISE",
    "SPLIT_COMPARED", "SPLIT_NOT_ADDITIVE", "SPLIT_EMPTY", "SPLIT_ONE_PERIOD", "SPLIT_NO_BASE", "SPLIT_SIMPSON",
    "DRIVERS_CHANGE", "DRIVERS_OWN", "DRIVERS_NOTHING", "DRIVERS_SKIPPED", "DRIVERS_CUT", "DRIVERS_TREE", "DRIVERS_TREE_SKIPPED",
    "LIFE_UNBOUNDED", "NOT_COHORT_SIZE", "DATED_BEFORE_ANCHOR", "TOTALS_WIDER", "STATE_DAY", "STATE_DAYS", "STATE_AXIS", "WHOLE_TABLE", "ARRIVALS", "AFTER_AS_OF", "DORMANT_SO_FAR", "CHART_POINTS", "HOUR_OF_DATE", "HOUR_TWICE", "HOURS_SO_FAR", "ROW_CLOCKS", "TIMEZONE_UNUSED", "BY_CLOCKS", "LIFE_MIXED", "VALUE_REPEATED", "NOT_IN_FORCE", "MANY_VALUES", "ALLOCATED", "WHOLE_ROWS",
    "ROWS_CUT", "APPROXIMATE", "CANDIDATES", "CHANGE_NOT_ADDITIVE", "CHANGE_COMPARED", "COMPARE_SAME", "WATERMARK", "NOT_RANKED", "PARTLY_LIVED",
    "SERIES_CUT", "FORECAST", "FORECAST_FACTORS", "FORECAST_METHOD", "FORECAST_SEASON", "BACKTEST", "ANOMALY", "PROJECTED", "SAMPLED", "NOT_ESTIMATED", "PADDED", "YOUNG_COHORTS", "NOISE", "SURVEY_INTERVALS", "SURVEY_NO_REPLICATES",
    "WITHIN_NOISE", "INTERVAL_CLIPPED", "INTERVAL_FEW_ENTITIES", "INTERVAL_FEW_ALONE", "INTERVAL_TIED_THRESHOLD", "DEFINED", "WINDOW_SO_FAR", "UNUSED_NAME", "SPINE", "SPINE_LEFT_OUT", "FILTER_VALUE_NEAR", "FILTER_MATCHED_NOTHING", "PERIOD_CUTS_TOO", "KEY_REPEATED", "KEY_READ_ONCE", "KEY_ROWS_DIFFER",
    "KEYS_NOT_CHECKED", "DATA_ENDS", "DATA_GAP", "ROWS_WITHOUT_DATE", "ROWS_WITHOUT_ENTITY", "OTHER_ENTITY", "ENTITY_NOT_DECLARED", "PROFILE_NOT_CHECKED", "ORPHAN_ROWS", "UNITS_MIXED", "SNAPSHOT_SUMMED",
    "VERSIONS", "VERSION_NOT_KEPT", "VERSION_ROWS", "VERSION_ALONE", "STORED_TOTALS", "TOTALS_LIKELY", "SUM_REPEATED", "COUNTER_FELL", "COUNTER_GAP", "ROWS_UNORDERED",
    "SAME_ENTITIES", "SAME_ENTITIES_LEFT_OUT", "SAME_ENTITIES_PARTLY", "KNOWN_AS_OF", "REVISION", "REVISION_NOT_ADDITIVE", "EXPERIMENT", "EXPERIMENT_ENDED", "SAMPLE_RATIO",
    "SAMPLE_RATIO_MISMATCH", "VARIANTS_MIXED", "UNITS_UNKNOWN", "CUPED", "EXPOSURE_DAY", "PEEKING", "SEQUENTIAL", "FDR", "REGRESSION_TO_MEAN",
    "ORPHANS_NOT_COUNTED",
    "RUNNING_NOT_ADDITIVE", "PER_EMPTY_LEFT_OUT", "NO_ROWS_NO_GROUP", "FILTER_DISJOINT", "STREAK_FROM_PERIOD", "SERIES_PER_PART",
    "AS_OF_DATA", "SQL_AS_OF_NOW", "SHARE_ABOVE_ONE", "START_COUNTED", "ROWS_ABOVE_TOTAL", "SHARE_IN_TOTAL", "TOTAL_ROUNDED", "SHARE_OF_FILTERED", "DISTINCT_SUMMED", "EMPTY_SKIPPED", "MISSING_CODES", "TIED_AT_CUT",
    "INTERVALS_ENDED_EARLY", "INTERVALS_OVERLAP", "ROWS_REPEATED", "COLUMN_TYPE", "CASE_IGNORED", "SERVER_DATE", "ORPHANS_IN_DATA", "CAVEAT", "PARAMETER_DEFAULT",
    "HIERARCHY_BROKEN", "HIERARCHY_NOT_CHECKED",
    "LIFETIME_FIT", "LIFETIME_UNSURE", "PER_VALUE", "PRIVATE"]

CODES: dict[NoteCode, str] = {
    "NO_LINK": "a measure is empty in the rows broken down by a dimension its fact has no link to (or a funnel's step in the rows "
               "of a step of life or the life stage), and in every row when it is a dimension of a filter or of the measure",
    "NO_ROWS": "the request has no rows: no measure makes rows of the breakdown; the note names measures that do",
    "GUARD": "a measure is shown only where the model's guard holds",
    "GUARD_OFF": "a measure is shown without its guard, which the request turned off; or the groups of a fit without the model's min_group",
    "NOT_TRIMMED": "a measure of a fact without an entity (with a trim's `per`, without a link to that dimension) is not trimmed: it is taken whole",
    "CAP_OTHER_MEASURE": "a measure under a cap of another measure is not changed by it",
    "TRIM_POOLED": "a trim's or a cap's threshold in a comparison (@delta, @relative_change) read over the scores of both sides compared "
                   "(each group's quantile of the entities of both), so that both sides are cut at one value; a side's value can "
                   "differ from the measure asked alone",
    "TRIM_KEYS_DIFFER": "a trimmed measure falls in other rows of the breakdown than the ones its outliers are ranked in",
    "SHARE_ALWAYS_ONE": "a share whose part and whole are the same, or of a dimension the answer is not broken down by: always 1",
    "COMPARE_SAME": "a shift that brings no other period into a row, so that the measure is beside itself: the context already has the shift; no `period` and no calendar key says "
                    "which days to compare and the shift leaves no row out (always 0); a breakdown or a filter by a column read from the row's own date (a joined table of dates), "
                    "or by the cohort of a life window, which a shift does not move",
    "WATERMARK": "a fact with a watermark is read up to its own last day of data, where that comes before as_of: that day is the "
                 "fact's as_of, so nothing after it is read and its measures are empty where as_of would leave them empty",
    "AS_OF_DATA": "the request is as of the last complete day of its data (`as_of: data`): the day, and the facts whose last days of data "
                  "decide it",
    "SQL_AS_OF_NOW": "the answer reads a table given by SQL (`sql`) that makes a row of several rows, as of a day before the last complete one: as_of "
                     "does not reach inside the query, whose rows are made of everything the tables hold now",
    "YOUNG_ENTITIES": "a dimension from a life-window measure has no value for entities too young for the window",
    "LEFT_OUT": "a dimension from a measure has no value (not 0) for the entities its measure leaves out (a trim, a condition on the entity's own dimensions): they are in its empty row",
    "QUANTILE_GROUPS": "a dimension in groups by the quantiles of a measure (`bins: {quantiles: 4}`): which entities are ranked (every one with rows of the measure, "
                       "or those of `among`; not those the filters keep), and that equal values share a group",
    "PEERS": "a dimension from a measure put together over the entities most like the row's (`peers`): who they are, never the entity itself; those as near as the last are "
             "all in, and one without rows adds nothing",
    "MIN_GROUP_MERGED": "rows of small groups are merged into the row is_other",
    "OTHERS": "everything `limit` leaves out is one row, is_other (`others`): which groups were kept, and by what",
    "EMPTY_IN_OTHER": "a measure has no value in the row is_other (in the totals row of the rows shown, `totals: shown`)",
    "SPINE_TOO_LONG": "too many periods to fill in: only the rows with data are shown",
    "CALC_NOT_IN_TOTALS": "running, first, rank, previous, next, payback, average, forecast, zscore, anomaly, expected, survival and streak are empty in the totals row "
                          "(and in subtotal rows without the key they go along): they go along the rows of the breakdown",
    "SERIES_PER_PART": "a calculation along a date beside a part of it that names no period with it (day_of_week beside month) goes from one month to the next for each day of the week by itself",
    "STREAK_FROM_PERIOD": "a run of streak(...) that began before the start of `period` is counted from there, so it may be longer than it shows",
    "HAVING_NOT_IN_TOTALS": "the totals row (and the subtotal rows) count the rows that `having` leaves out",
    "TOTALS_SHOWN": "the totals row counts the rows shown alone (`totals: shown`), those `having` and `limit` keep, computed again from their rows",
    "LIFE_UNBOUNDED": "a breakdown by a step of life without a cohort key, `cohort` or `period` shows only the steps that every "
                      "cohort up to as_of has lived: the youngest is as_of itself",
    "NOT_COHORT_SIZE": "a measure of the entity's own table, dated by SQL over the anchor instead of by the anchor's column, is read by steps of life: it "
                       "counts the entities in the step of that date, the first, and is not the size of the cohort in every step",
    "DATED_BEFORE_ANCHOR": "a fact counted by cohort or by days of life from 0 on has rows dated before their entity's anchor, or of an entity without one (by the data profile), which no cohort and no "
                           "day of life counts; or a window in hours, found by the time of a row, is broken down by a step of life, which is one of dates: there may be rows "
                           "dated before their entity's anchor, which lie in no step, so the steps may add up to less than the window",
    "TOTALS_WIDER": "the totals row (a subtotal row) of a breakdown by cohort or step of life also counts rows no row of the breakdown shows, "
                    "when the cohort or the step is added up",
    "STATE_DAY": "a state (a measure of a fact of intervals) without a calendar key is read on one day, which the note names",
    "STATE_DAYS": "a state read over days (any, days, average) without a calendar key and without `period` is read from the "
                   "first day of its fact's data to as_of, which the note names",
    "STATE_AXIS": "a state by a key of a second time axis is read on each entity's own days of each step, and counted for an entity "
                  "once it has lived the whole step by as_of",
    "WHOLE_TABLE": "a measure of a table taken whole (`unlinked: whole`: a calendar's days) read without `period` and without a calendar key "
                   "counts every row of the table up to as_of, also the days before the other measures have rows: an average per day divides by them all",
    "ARRIVALS": "the starts of a fact of intervals counted by a cohort also count, on its entity's anchor day, a row already "
                "held when that day comes: the opening plus the starts less the ends is then the closing in every row",
    "AFTER_AS_OF": "nothing after as_of is known: a measure is empty, not 0, in a row `fill` adds after it, and in every row when `period` "
                   "or `cohort` starts after it (shifted forward: where the days it asks for do); a life window is empty in the rows "
                   "whose cohorts are all too young for it",
    "CHART_POINTS": "the rows are those a line chart of the width asked for needs (`chart`): the first, the last, the smallest and the largest of each "
                    "pixel column, not every row of the answer",
    "HOUR_OF_DATE": "a key of hours or minutes, or a filter on the hour of the day, reads the date of a fact without a `time`: a date alone lies at 00:00",
    "HOUR_TWICE": "the clocks go back in the days of the answer: the hour that comes twice is one row, which counts both",
    "TIMEZONE_UNUSED": "the request names a `timezone`, and no row the answer reads holds an instant: their days are read as written, whatever the zone",
    "ROW_CLOCKS": "the days are those of each row's own zone (`zone` of its table), which a request's timezone does not move, or whose last one is not over everywhere yet",
    "BY_CLOCKS": "the SQL of a measure or a dimension takes the time between two moments by the clocks on the wall, an hour off across a change of them: the form is named",
    "HOURS_SO_FAR": "as_of is today: the hours after now are not added to the answer",
    "DORMANT_SO_FAR": "the dormant rows of a period not over by as_of count the entities active in the period before and not back yet: the "
                      "number can only fall until the period ends",
    "LIFE_MIXED": "a measure of the request (a formula of the request or of the model, a share) reads measures with a life window "
                  "and measures without one (or a shorter one): in a row with cohorts too young for the window its two sides count "
                  "different cohorts (not said when no row can hold one: a window of one day, a `cohort` of old enough ones)",
    "VALUE_REPEATED": "a measure's value is read through a dimension of another fact's table or from a measure (an order's review on its "
                      "items): a row of that table is counted once per row of the fact, not once per row of the answer",
    "NOT_IN_FORCE": "a measure's value reads a dimension of a state (a rate at the row's date): a row with none in force has no value",
    "MANY_VALUES": "a breakdown by a dimension reached through a bridge: a row with several of its values is counted in each, so "
                   "the rows add up to more than the total",
    "ALLOCATED": "a dimension reached through a weighted bridge (`bridge: {column, weight}`), for a weighted measure (`sum`, `count`): a row "
                 "with several values of it is split among them by its share, so the rows add up to the total (a total counts it once, a filter "
                 "only the share of the values it keeps, and a row whose key has no row in the bridge is counted whole)",
    "WHOLE_ROWS": "a measure over a weighted bridge (`bridge: {column, weight}`) that a weight has no meaning for (`count_distinct`, `median`, "
                  "`quantile`, `min`, `max`) when the weighted dimension is only filtered (`filters`, a filter modifier or the measure's "
                  "`where`) and is not among the keys of its rows (`by`, `per`): each row with at least one member that passes is counted once, "
                  "with no weight, as over a bridge without weights, while sums and counts over the same bridge still read its share (so a sum "
                  "divided by such a count is a share over whole rows); the note names the measures, the filter and the bridge",
    "ROWS_CUT": "only the first rows are shown: of an answer (the MCP server's limit), of the rows behind a cell (its `limit`)",
    "APPROXIMATE": "the request asked for sketches in place of exact distinct counts or quantiles: the note names the measures read so, how large "
                   "the error is, and which have no interval and why (or says that the database computes them exactly)",
    "CANDIDATES": "the largest groups were chosen on a sample of the entities and then counted exactly: how many were counted, on which "
                  "sample they were chosen; a group the sample missed is not shown",
    "CHANGE_NOT_ADDITIVE": "the members' changes of a measure that is not a sum or a count do not add up to the whole's change: no share is given",
    "CHANGE_COMPARED": "which period the changes compare `period` with",
    "DIFFERENCE_PARTS": "how the parts of a difference between two requests are computed: each difference's change averaged over every order "
                    "of the differences (its Shapley value), so that they add up to the end's value less the start's",
    "DIFFERENCE_JOINED": "a difference takes the measure's differences (its name, its modifiers) as one part: the steps taking them one at a "
                     "time cannot be computed, or its share or comparison differs",
    "DIFFERENCE_EMPTY": "a step of a difference has no value in some rows (empty, not 0): the parts of those rows are empty",
    "DIFFERENCE_SPLIT": "a difference's parts split inside the measure: by the terms of its formula, or in the totals row into mix and rate; and "
                    "the rows where the split is not given, with the reason",
    "DIFFERENCE_OUTSIDE": "how a query from outside is read as a request of the model, and what it counts otherwise (the gaps, the part `the query -> its reading`)",
    "DIFFERENCE_PAIRED": "a filter modifier on one side of a difference and the same condition as a filter of the request on the other: one part, "
                     "or none where they count the same rows (and why they may not)",
    "DIFFERENCE_NOISE": "a difference with `intervals`: what the intervals of its start, end, parts and whole difference are (the delta method over "
                    "every step's entities' totals side by side), and which have none and why",
    "DIFFERENCE_ROWS": "the rows a difference's two requests count on one side only: how many on each side and what their values add up to (the "
                   "end's less the start's is the cell's difference)",
    "SPLIT_COMPARED": "which periods a split into mix and rate compares, and what its parts are",
    "SPLIT_NOT_ADDITIVE": "the groups of a split do not add up to the whole (a row in several groups) or the measure is not its parts: no part is given",
    "SPLIT_EMPTY": "a split's denominator (or volume) is 0 over all the groups in a period: no group has a share, no part is given",
    "SPLIT_ONE_PERIOD": "groups of a split with a denominator in one period only (new or gone): no rate in the other, their whole part is mix",
    "SPLIT_NO_BASE": "groups of a split with a numerator but no denominator in a period: their part of the change is in none of the parts",
    "SPLIT_SIMPSON": "every group's rate moved one way and the whole's the other (Simpson's paradox): the mix outweighs the rates",
    "DRIVERS_CHANGE": "the change the search for its drivers explains: the measure in both periods",
    "DRIVERS_OWN": "ranked dimensions built from the measure's own base measures: they explain the change by construction",
    "DRIVERS_NOTHING": "dimensions that explain nothing of the change (below min_share, or one group)",
    "DRIVERS_SKIPPED": "dimensions the search leaves out, each with its reason (too many groups, no link, groups that do not add up, refused)",
    "DRIVERS_CUT": "the search took the first max_dimensions dimensions; the others are named",
    "DRIVERS_TREE": "a decomposition tree's nodes: each split by its best dimension, every part in the whole's units, adding up level by level",
    "DRIVERS_TREE_SKIPPED": "a node of a decomposition tree is not split: filtered to its group, its numbers are not the group's",
    "NOT_RANKED": "a trim or a cap does not rank the rows without an entity (a guest's order) or without a value of its `per`: a trim "
                  "keeps them whole, or leaves them out with `unranked: drop`; a cap leaves them as they are",
    "PARTLY_LIVED": "not finished: a life window counts only the part of a row's cohort old enough for it by as_of (the cohort period that holds the last day old enough): complete(x) marks such rows",
    "SERIES_CUT": "a series (engine.series) leaves out the rows it cannot place: the period as_of cuts through (a part of a period "
                  "reads as a drop) and the rows without a date",
    "FORECAST": "a forecast's values in the rows flagged is_forecast are estimates (the note says by what, fitted on which periods), "
                "and rows were added past `period` to hold them (every measure still counts `period` only)",
    "FORECAST_FACTORS": "the smoothing factors a forecast with `auto` chose for each series (also in the columns <measure>__alpha, "
                        "__beta, __gamma, __phi), read from the answer's rows",
    "FORECAST_SEASON": "the length of the season found in the values of each series (season, auto; also in the column <measure>__season)",
    "FORECAST_METHOD": "the method forecast(x, n, auto) chose for each series by its error on the periods held out (also in the column "
                       "<measure>__method), read from the answer's rows",
    "BACKTEST": "a backtest's values are the error of a forecast method on the series' own last periods, held out and forecast "
                "from the periods before them (the note says which periods, the method, the error), the same on every row of a series",
    "ANOMALY": "how a z-score or an anomaly flag of a formula was decided: against which rows, the mean and the sample standard "
               "deviation or the median and the median absolute deviation, the threshold, and where it is empty",
    "PROJECTED": "projected(x) adds the cells of the triangle the cohorts have not lived by as_of, marked is_estimate: its values there "
                 "are estimates (the chain-ladder of the older cohorts' growth from step to step), and every other measure is empty there",
    "SAMPLED": "the request read a sample of the entities (`sample`): the note says which measures are scaled back (with an interval or "
               "without one), which are read from the sample as they are, and which are read in full; and when is_few_sampled is true "
               "(a cell with too few sampled entities for its interval); which entities are kept whole, and whether the sample is drawn "
               "by a table's own hash (ClickHouse's SAMPLE BY), another one than on the other databases",
    "NOT_ESTIMATED": "a measure a sample of entities cannot estimate (a distinct count of other values than the entity; with "
                     "entities kept whole, a quantile and a standard deviation) is empty",
    "PADDED": "the database compares text with its trailing spaces cut (SQL Server, ANSI padding): a filter value that ends with a "
              "space is the same value there as without its trailing spaces",
    "YOUNG_COHORTS": "a nested measure per a cohort key (the average cohort) counts a cohort in a life window or a step of life once the "
                     "whole of it has lived it by as_of: a cohort a part of which has is no group yet; and the cohorts too young for a life window that the answer "
                     "leaves out where no row and no other note says so (`run`: only when the data has such cohorts, where the data profile knows it)",
    "NOISE": "the request asked for intervals (`intervals`): the note says what they are (the entities' own totals, the delta method "
             "for a measure of several instances), which measures have one, which are exact, and which have none and why",
    "SURVEY_INTERVALS": "the request asked for intervals (`intervals`) of measures weighted by the sample design of a fact (`survey`): they come from the "
                     "publisher's replicate weights, the note says which, by which method, and how the variance is summed",
    "SURVEY_NO_REPLICATES": "the interval of a measure weighted by a survey's weight whose fact gives no replicate weights: the rows are taken as independent "
                        "draws, so it is not the survey's margin of error",
    "WITHIN_NOISE": "a comparison (@delta, @relative_change; a difference's part or whole difference) whose interval holds 0 in some rows: there the "
                    "change is within the noise of the entities' own totals, not a rise or a fall",
    "FDR": "a search (`drivers`, `drivers_tree`) that checks the noise tried many groups: how many tests, how many would look real by chance at "
           "the level, how many pass the Benjamini-Hochberg correction of the false discovery rate; a group that does not pass is not named as a cause",
    "REGRESSION_TO_MEAN": "a search names a group that had been the furthest against the change at the start (the lowest group, then it rises): a group "
                          "picked for being extreme moves back toward the average by chance alone, so part of its move is expected, not a result",
    "INTERVAL_CLIPPED": "a measure that cannot be negative (a count, a sum of values never below 0; @relative_change of one: below -1) "
                        "whose interval by the delta method passed that bound in some rows: its low bound is clipped there, "
                        "so the interval is approximate in those rows",
    "INTERVAL_FEW_ENTITIES": "a sum or an average over groups (a nested measure) in rows with fewer than 100 entities behind the value, all of the "
                             "groups together: its interval may be too narrow there (counted in the statement the answer comes from)",
    "INTERVAL_FEW_ALONE": "a distinct count of other values than the entity (the campaigns used), or a count of groups, in rows where none of them is "
                          "held by one entity alone, so nothing moves it and both ends are empty, and in rows where fewer than 5 are: nearly every value "
                          "has been found, and the interval may be too narrow (counted in the statement the answer comes from)",
    "INTERVAL_TIED_THRESHOLD": "a trimmed or capped measure in rows where its threshold sits between scores that many entities share (a count of rows per entity: "
                               "3 for 81 % of the entities, 4 with the next draw of them): the threshold jumps, which its interval does not hold, so it "
                               "may be far too narrow there; or near a gap in the scores, which it may jump (counted in the statement the answer comes from)",
    "UNUSED_NAME": "a formula of `formulas` or a definition of `define` that nothing names (`measures`, `having`, `sort`, "
                   "`sample.whole.measure`, or a formula that is itself named): it is not in the answer",
    "DEFINED": "measures and values per entity the request defined (`define`), each in words: in no model, so no one owns their definitions yet",
    "WINDOW_SO_FAR": "the `period` of a definition ends after as_of: the value per entity is counted up to as_of, so 0 is not yet 'did not'",
    "SPINE": "a feature table over a spine (Feast's entity dataframe): each row is as of the day before its spine_date (nothing of the "
             "label's day is read), and its measures are empty where the entity has no row of their facts up to that day",
    "SPINE_LEFT_OUT": "pairs of a spine whose key the entity table does not hold have no row in the feature table: the note counts them",
    "FILTER_VALUE_NEAR": "a filter value is not one of its dimension's examples but differs from one only by case or spaces: it is "
                         "compared as written, and the note names the example",
    "FILTER_MATCHED_NOTHING": "a filter of the request names values that are in no row of the data (its dimension's table, or the "
                              "fact's rows of the period): the note says which, and how the data writes them when only case or "
                              "spaces differ (looked for in the statement the answer comes from)",
    "PERIOD_CUTS_TOO": "`period` and a filter on another date ask for the same days: `period` cuts the rows by their own date too, so what happened later to those the "
                       "filter keeps is not counted",
    "KEY_REPEATED": "a table with a key has rows that repeat a value of it, and the answer counts them as they stand (a fact's own rows, or a table no one "
                    "row per key can be made of): the numbers over those rows are too large (read in the engine's data profile, once)",
    "KEY_ROWS_DIFFER": "a filter, a condition, a value, `by` or a cohort of the answer reads a column on which the rows of a repeated key differ: it is empty for them, so their "
                       "rows are left out by the condition, or are in the empty group; the note names the column and how many keys (by the engine's data profile)",
    "KEY_READ_ONCE": "a table the answer reads by its key has rows that repeat a value of the key (by the engine's data profile): it is read one row "
                     "per value, so nothing is counted twice; a column has the value every row of the key has, and is empty where they differ",
    "KEYS_NOT_CHECKED": "the engine has no data profile (check_keys=False, or it was made without a connection), or its profile did not "
                        "check these keys (its budget spent, profile_seconds=0), and the answer joins tables by their keys: a key that "
                        "repeats would count rows more than once, with no note",
    "HIERARCHY_BROKEN": "the data of a hierarchy the answer reads is not a tree (by the data profile): a circle, a way up longer than its "
                        "`max_levels`, a node with two parents, a parent or an end of a pair that is no node, a node not paired with itself: "
                        "the note says how many nodes and what the numbers do with them",
    "HIERARCHY_NOT_CHECKED": "the answer reads a hierarchy whose data was not checked to be a tree (no data profile, or its budget spent)",
    "DATA_ENDS": "the request's period runs past the last day with rows of a fact it reads (by the data profile), and the fact has "
                 "no watermark: its measures there count no rows because none are loaded, not because nothing happened; "
                 "of a fact of intervals those that still hold are counted, and none that starts later; of measures in days of life, which "
                 "cohorts are shown as whole though the data ends before their last day",
    "DATA_GAP": "a fact the answer reads has no row at all, for anybody, in a period of the answer (by the data profile): a sum of it is 0 "
                "there whether nothing happened or nothing was loaded; the note names the periods",
    "ROWS_WITHOUT_DATE": "a fact the answer reads has rows without a date (by the data profile): the request's period holds none of them, nor does a cohort or a day of life",
    "ROWS_WITHOUT_ENTITY": "a fact the answer counts per entity (a cohort, a life window, a trim, a value per entity) has rows without "
                           "an entity (by the data profile): no such count holds them",
    "OTHER_ENTITY": "the request picks one of the model's `entities`: which names of the answer are values of each of them and not of the "
                    "model's `entity`, and which facts name none of them",
    "ENTITY_NOT_DECLARED": "a fact that declares no entity is counted in a cohort or a life window by its rows' own dates, though its table has a column that names "
                           "the entity: likely a forgotten `entity` in the model (`entity: null` says it is meant)",
    "PROFILE_NOT_CHECKED": "the data profile did not read a fact the answer reads (its budget spent, profile_seconds=0): whether the "
                           "period runs past its data, or rows without a date or an entity are left out, is not known",
    "ORPHAN_ROWS": "rows the answer reads have a key that finds no row of the table joined by it (dbt's relationships): every value "
                   "read through that table is empty for them, so they are in the empty group of its dimensions (counted in the "
                   "statement the answer comes from)",
    "EXPERIMENT": "a request of an experiment: one row per variant, each unit counted from its first exposure, the measures per unit "
                  "where they add up over units, the lift against the control with its interval",
    "EXPERIMENT_ENDED": "a request of an experiment as of a day after its planned end (`ends`) is read up to that end",
    "SAMPLE_RATIO": "the units an experiment assigned to each variant against its planned split: Pearson's chi-square, its p-value",
    "SAMPLE_RATIO_MISMATCH": "the units an experiment assigned do not follow its planned split (chi-square p < 0.001): the comparison must "
                             "not be read, the numbers are shown as they are",
    "VARIANTS_MIXED": "units of an experiment exposed to two variants or more: counted in none",
    "UNITS_UNKNOWN": "units of an experiment that are not rows of the entity table: no measure counts them",
    "CUPED": "an experiment's measures adjusted by each unit's value before its exposure (CUPED), and those not adjusted, with why",
    "EXPOSURE_DAY": "facts an experiment reads that have dates, not moments (no `time`): the rows of a unit's exposure day are counted whole, "
                    "those before the exposure too",
    "PEEKING": "a request of an experiment: whether its intervals hold for this reading (at its planned end) or only for one reading at a "
               "size fixed in advance (before its end, or without one)",
    "SEQUENTIAL": "an experiment read with always-valid intervals of its lifts (mSPRT): they hold however often it is read",
    "RUNNING_NOT_ADDITIVE": "running (or payback) over a measure whose values do not add up along the rows (a distinct count, a state, a ratio, a median "
                            "or a quantile): its sum adds the rows' values, so it is not the measure over the rows so far, which is x@to_date",
    "PER_EMPTY_LEFT_OUT": "a nested measure per a dimension counts the groups that have a value of it, and the inner answer has groups without one (their rows have none): "
                          "they are in no group, though a breakdown by the dimension shows them as a row; counted in the statement `run` sends, where the data has any",
    "NO_ROWS_NO_GROUP": "a nested measure over a formula that tests for 0 or empty (`CASE WHEN members = 0 THEN 1 ELSE 0 END` per entity): a group is a value of "
                        "`per` that a measure of the formula has rows for, so those without any row are not counted, though the formula is not 0 there; "
                        "a measure of the entity's own table in the formula makes them groups",
    "FILTER_DISJOINT": "a measure's own filter (a modifier) and the request's filters on one dimension have no value in common, and filters are ANDed: "
                       "nothing can be counted (@ignore(d) before the modifier lets the modifier replace the request's filter)",
    "SHARE_ABOVE_ONE": "a share (`x@share(...)`) or a rate of counts (a count divided by a count, by its name or description a rate, a share, a conversion) is above 1 "
                       "in some rows: what it counts is not a part of what it divides by there",
    "START_COUNTED": "a count of entities in the days of life from the first one (`players@D7`) over the size of their cohort is 1 in every row: whoever started is "
                     "counted on the day of the start, so it is no retention",
    "ROWS_ABOVE_TOTAL": "with `totals`, the rows of a distinct count add up to more than its total: one met in several rows is counted in each, once in the total",
    "SHARE_IN_TOTAL": "with `totals`, a product with a share of the whole (`x / x@total(k) * y`): its rows do not add up to the totals row, where the share is 1",
    "TOTAL_ROUNDED": "with total rows, the rounded rows of a sum add up to another number than its rounded total, which is counted and then rounded",
    "SHARE_OF_FILTERED": "a share of a total over a dimension (`x@share(d)`, `x / x@total(d)`) in a request with a filter on d: the total is of the values the filter keeps, not of "
                         "all; `x / x@total(d)@ignore(d)` is the share of all",
    "DISTINCT_SUMMED": "a nested sum of a distinct count (players per day, added up) is more than the distinct count of the same rows: one met in several groups is "
                       "added once for each; counted in the statement `run` sends",
    "EMPTY_SKIPPED": "an average, a median or a quantile left out the rows without a value, 5 % or more of those it reads (any number, of any measure, when its column has "
                     "codes of `missing`); counted in the statement `run` sends",
    "MISSING_CODES": "a key of the breakdown reads a column with codes of missing answers (`missing`): how many rows have no value of it; or the codes a key or a measure read "
                     "as empty where the rows are not counted",
    "TIED_AT_CUT": "a trim's cut, or `limit`, falls between entities (rows) that are equal in what they are ranked by: how many, and what is done with them; counted in "
                   "the statement `run` sends",
    "CAVEAT": "the model's author wrote a caveat (`caveat`) on a measure, a fact or a dimension the answer reads: the text as written",
    "PARAMETER_DEFAULT": "a parameter that is a day is read at its default, the request gives none, and the default is another day than as_of",
    "UNITS_MIXED": "a formula adds, subtracts or compares a count with a value (or units that differ) where a side declares no `unit:`: "
                   "likely meaningless, as money plus items; two declared units that differ are refused",
    "SNAPSHOT_SUMMED": "a fact the data profile finds to look like a daily snapshot (a row per entity and day, on nearly every day) is read "
                       "with a sum or a count over rows of several days: if its rows are levels (a balance), the sum means nothing",
    "VERSIONS": "a fact holds several publications of a record (`versions`): which of them each measure reads (the last, the first, the one before "
                "the last, among those the request's conditions on the version keep)",
    "VERSION_NOT_KEPT": "@version of a measure whose fact declares no `versions`: it is not changed by it",
    "VERSION_ROWS": "records of a fact with `versions` have several rows in one version (counted by the data profile), each of them counted: two "
                    "publications `by` does not tell apart, or lines the model does not name (`lines`, `per`)",
    "STORED_TOTALS": "a fact holds rows that are totals of its other rows (`stored_totals`): whether each measure read the totals or the rows beside them",
    "TOTALS_LIKELY": "a column of a fact has a value named as a total (All Grades, Total, Overall) that the model does not declare, and the answer adds its rows to "
                     "the others",
    "ROWS_UNORDERED": "rows of a fact are at one moment and nothing orders them (`ties`), and the answer reads their order (row_number, the row before or after, the end of an interval by the "
                      "next row): the number follows how the rows are stored; how many, by the data profile",
    "SUM_REPEATED": "a sum adds up a value that is the same on every row of one key of its fact (the freight of an order, on each of its lines), by the data profile: "
                    "the sum by the rows and once per key",
    "COUNTER_FELL": "how many readings of a counter are below the one before, and what the fact's `reset` makes of them",
    "COUNTER_GAP": "how much of a counter's growth is over a gap in the readings that began before the period, and how many counters were last read before the period's last day",
    "VERSION_ALONE": "@version(previous): how many of the records read have one version only, so that a difference with it takes them whole",
    "SAME_ENTITIES": "@same_entities (like-for-like): only the rows of the entities present in both compared periods (or, with all, "
                     "in every period of the answer) are counted; presence is a row of the measure's fact or of entity.present",
    "SAME_ENTITIES_LEFT_OUT": "how many entities (in a period of the answer) a like-for-like measure counted and how many it left out, "
                              "with presence in one period only (pair form) or in some periods only (all); counted in the statement `run` sends",
    "SAME_ENTITIES_PARTLY": "a measure of another fact counts all its entities beside a like-for-like one: two columns of a row about different entities",
    "KNOWN_AS_OF": "the answer reads each fact's rows loaded by the moment of `known_as_of` (its `loaded_at`), and the exposures of "
                   "an experiment by the experiment's `loaded_at`; one without is read whole, and the dimensions' tables as they are now",
    "REVISION": "a number as known at a moment and as known now, as of the same day: the change, and the rows loaded after that "
                "moment that made it",
    "REVISION_NOT_ADDITIVE": "the measure of a revision is not a sum or a count, so the groups' changes do not add up to the whole's: "
                             "no share is given",
    "ORPHANS_NOT_COUNTED": "nobody counted whether there are rows with a key that finds no row of the joined table, so there may be "
                           "none: a database that does not count orphans inside the answer's statement (ClickHouse, Trino, SQL Server), "
                           "or a rollup that answers a join whose count it cannot tell: the joins the answer reads a dimension through "
                           "whose orphans are not accepted have no count; such rows, "
                           "if any, fall into the empty group of what is read through the table",
    "INTERVALS_ENDED_EARLY": "a fact of intervals the answer reads has rows that end before they start (by the data profile): they hold on no day",
    "INTERVALS_OVERLAP": "a fact of intervals the answer reads has rows of one entity that hold at the same time (by the data profile), and the "
                         "answer adds up or averages its values over the rows held: each of them is counted",
    "ROWS_REPEATED": "a fact the answer reads has rows that repeat another row in every column (read by the command `profile`)",
    "COLUMN_TYPE": "a column the answer reads is kept in a type that does not fit the model's use of it (a date as text, a join key of another "
                   "family, instants not declared `zoned`), by the data profile",
    "CASE_IGNORED": "the database compares text without its case (its collation, or the column's), and the answer compares such a column (a "
                    "breakdown, a filter, a condition of a modifier, a measure or a funnel's step): values that differ by case only are one value",
    "SERVER_DATE": "the request names no `as_of`, and the database's current date differs from the engine's, which `as_of` is taken from",
    "ORPHANS_IN_DATA": "rows of a fact, over all its history, have a key that finds no row of the table joined by it (by the data profile), for "
                       "a join the answer's own statement does not count",
    "PER_VALUE": "`by` has a parameter of the model: the rows of each of its values are the whole answer with that value, over the same rows of the "
                 "data, so the rows of different values are compared and never added up",
    "PRIVATE": "the rows behind a cell leave out what the model keeps private (`private` of a table): whose row it is, or the value a distinct count counts (1: the row has one); "
               "over MCP, a statement that reads such a column is not shown",
    "LIFETIME_FIT": "the parameters Engine.lifetime fitted (BG/NBD; Gamma-Gamma with `money`), their log-likelihood and what a column counts",
    "LIFETIME_UNSURE": "why a fitted lifetime is to be trusted less: few entities with a repeat purchase, a spread of values without a finite mean, or a value that goes with the number of purchases",
}
assert set(CODES) == set(get_args(NoteCode)), "every code is in NoteCode and has a description"


class Note(str):
    """The text of a note (a plain string everywhere a string is expected) with its code."""
    code: NoteCode

    def __new__(cls, code: NoteCode, text: str) -> Self:
        if code not in CODES:
            raise ValueError(f"unknown note code {code!r}")
        note = super().__new__(cls, as_written(text))
        note.code = code
        return note

    def __getnewargs__(self) -> tuple[NoteCode, str]:  # type: ignore[override]  # pickled with its code: str's own gives the text only
        return self.code, str(self)


class LeftOut(Note):
    """A YOUNG_COHORTS of a life window (young_notes.py), with what the data profile holds it to."""
    after: dt.date                          # the last cohort day old enough: the cohorts after it are left out
    starts: tuple[tuple[str, ...], ...]     # whose lives, each by the facts whose last day of data is the last day one starts on (none: not known)


class Partly(Note):
    """A PARTLY_LIVED that names rows of the answer: `run` leaves it out where the answer has none of them, and says `instead` who is left out. Where it has, `later`
    says who is after the last of them, the cohorts wholly too young: no row of the answer stands for them."""
    instead: tuple[LeftOut, ...] = ()
    later: tuple[LeftOut, ...] = ()


class Unranked(Note):
    """A NOT_RANKED, said by the compiler as a rule: `run` leaves it out where the rows the answer reads have none such (Unsaid), or by the data profile where the
    statement does not count them."""
    fact: str               # whose rows they are
    guests: bool            # rows without an entity, which the profile counts; else without a value of the trim's `per`


class Unsaid(Note):
    """The text of a compiled note that the counts of the statement `run` sends found nothing of: `run` leaves the note out."""


def as_dict(note: Any) -> dict[str, str]:
    """A note as JSON data: {"code": ..., "text": ...}."""
    return {"code": note.code, "text": str(note)}

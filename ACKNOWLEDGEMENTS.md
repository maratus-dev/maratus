# Acknowledgements

This library stands on the work of many people. For almost a hundred years researchers have worked out when an aggregate may be aggregated again, what a measure means in the context
of a query, how cohorts, windows and the two times of data behave (when a thing happened and when it became known), and how large the error of a number is. The makers of other tools
showed how to turn this into a language in which questions are easy to ask. We brought their ideas together in one SQL statement and want to name everyone we learned from.

The ideas, formulas, definitions and ways of testing come from the papers and tools below; the software all of it runs on is named at the end.

If your name should be here, open an issue.

## What a measure is, and when it may be added up

| who | work | what was taken |
|---|---|---|
| Julian Hyde, John Fremlin | [Measures in SQL](https://arxiv.org/abs/2406.00251), 2024 | a measure as an expression with a context that operators change; the second reference evaluator of the tests is written from this paper |
| Jim Gray, Surajit Chaudhuri, Adam Bosworth, Andrew Layman, Don Reichart, Murali Venkatrao, Frank Pellow, Hamid Pirahesh | [Data Cube](https://doi.org/10.1023/A:1009726021843), 1997 | subtotals over any subset of keys; which aggregates can be merged from a summary and which must be computed again; the warning about totals stored beside rows |
| Hans-J. Lenz, Arie Shoshani | [Summarizability in OLAP and Statistical Data Bases](https://doi.org/10.1109/SSDM.1997.621175), 1997 | flow, stock and rate as the kind of a measure, its unit, and the notes on totals that do not add up |
| Hans-J. Lenz, Bernhard Thalheim | [A Formal Framework of Aggregation for the OLAP-OLTP Model](https://www.jucs.org/jucs_15_1/a_formal_framework_of), 2009 | the conditions under which an aggregate over a hierarchy or over time is right |
| Jose-Norberto Mazón, Jens Lechtenbörger, Juan Trujillo | [A survey on summarizability issues in multidimensional modeling](https://doi.org/10.1016/j.datak.2009.07.010), 2009 | the list of ways a total goes wrong, against which the joins were reviewed |
| Eric Simon, Bernd Amann | [Controlling the Correctness of Aggregation Operations During Sessions of Interactive Analytic Queries](https://arxiv.org/abs/2111.13927), 2021 | checking an aggregation when it is asked, by the measure's kind and unit |
| Il-Yeol Song, William Rowen, Carl Medsker, Edward Ewen | [An Analysis of Many-to-Many Relationships Between Fact and Dimension Tables in Dimensional Modeling](https://ceur-ws.org/Vol-39/paper6.pdf), 2001 | bridges with weights |
| Torben Bach Pedersen, Christian S. Jensen, Curtis E. Dyreson | [Extending Practical Pre-Aggregation in On-Line Analytical Processing](https://www.vldb.org/conf/1999/P61.pdf), 1999 | which rollups may answer a request; hierarchies of any depth |
| Carlos A. Hurtado, Alberto O. Mendelzon | [OLAP Dimension Constraints](https://doi.org/10.1145/543613.543636), 2002 | when a rollup by a key answers the attributes of that key |
| Damianos Chatziantoniou, Kenneth A. Ross | [Querying Multiple Features of Groups in Relational Databases](https://www.vldb.org/conf/1996/P295.PDF), 1996 | several aggregates over differently filtered rows of one group in one pass |
| Bart Kuijpers, Alejandro Vaisman | [A Formal Algebra for OLAP](https://arxiv.org/abs/1609.05020), 2016 | how operations on a cube compose |
| Edmon Begoli, Jesús Camacho-Rodríguez, Julian Hyde, Michael J. Mior, Daniel Lemire | [Apache Calcite](https://arxiv.org/abs/1802.10233), 2018 | one statement written for many databases; what makes a key of a query unique |

## Cohorts, windows and time

| who | work | what was taken |
|---|---|---|
| Dawei Jiang, Qingchao Cai, Gang Chen, H. V. Jagadish, Beng Chin Ooi, Kian-Lee Tan, Anthony K. H. Tung | [Cohort Query Processing](https://arxiv.org/abs/1601.00182), 2016 | attributes taken at a customer's birth: the first or last value under a condition |
| Viktor Leis, Kan Kundhikanjana, Alfons Kemper, Thomas Neumann | [Efficient Processing of Window Functions in Analytical SQL Queries](https://doi.org/10.14778/2794367.2794375), 2015 | the exact meaning and the cost of window frames |
| Krishna Kulkarni, Jan-Eike Michels | [Temporal features in SQL:2011](https://doi.org/10.1145/2380776.2380786), 2012 | `as_of` and `known_as_of`: the time a row is about and the time it was known |
| Alberto O. Mendelzon, Alejandro A. Vaisman | [Temporal Queries in OLAP](https://www.vldb.org/conf/2000/P242.pdf), 2000 | a dimension read as it was on the row's day or as it is now |
| Edward L. Kaplan, Paul Meier | [Nonparametric Estimation from Incomplete Observations](https://doi.org/10.1080/01621459.1958.10501452), 1958 | the survival curve; its band is Major Greenwood's formula of 1926 |
| Thomas Mack | [Distribution-free Calculation of the Standard Error of Chain Ladder Reserve Estimates](https://doi.org/10.2143/AST.23.2.2005092), 1993 | the error of a projected cohort |
| Peter S. Fader, Bruce G. S. Hardie, Ka Lok Lee | ["Counting Your Customers" the Easy Way](https://doi.org/10.1287/mksc.1040.0098), 2005; [the Gamma-Gamma model](http://www.brucehardie.com/notes/025/), 2013 | the expected purchases and the value of a customer |

## How sure a number is

| who | work | what was taken |
|---|---|---|
| Alex Deng, Ulf Knoblich, Jiannan Lu | [Applying the Delta Method in Metric Analytics](https://arxiv.org/abs/1803.06336), 2018 | the interval of a ratio, with the customer as the unit |
| Alex Deng, Ya Xu, Ron Kohavi, Toby Walker | [Improving the Sensitivity of Online Controlled Experiments by Utilizing Pre-Experiment Data](https://doi.org/10.1145/2433396.2433413), 2013 | CUPED |
| Ramesh Johari, Leo Pekelis, David J. Walsh | [Always Valid Inference](https://arxiv.org/abs/1512.04922), 2015 | experiments that may be read every day |
| Steven R. Howard, Aaditya Ramdas, Jon McAuliffe, Jasjeet Sekhon | [Time-uniform, nonparametric, nonasymptotic confidence sequences](https://arxiv.org/abs/1810.08240), 2021 | the tuning of those intervals |
| Nicholas Chamandy, Omkar Muralidharan, Amir Najmi, Siddartha Naidu | [Estimating Uncertainty for Massive Data Streams](https://research.google/pubs/estimating-uncertainty-for-massive-data-streams/), 2012 | the Poisson bootstrap inside the statement |
| Bradley Efron, Robert J. Tibshirani | [An Introduction to the Bootstrap](https://doi.org/10.1201/9780429246593), 1993 | the bootstrap |
| Peter J. Bickel, David A. Freedman | [Some Asymptotic Theory for the Bootstrap](https://doi.org/10.1214/aos/1176345637), 1981 | where it fails, and so where no interval is given |
| Eytan Bakshy, Dean Eckles | [Uncertainty in Online Experiments with Dependent Data](https://arxiv.org/abs/1304.7406), 2013 | resampling customers, never rows |
| Cyrille Dubarry | [Confidence intervals for AB-test](https://arxiv.org/abs/1501.07768), 2015 | intervals of a ratio of sums and of a relative change |
| C. H. Bryan Liu, Emma J. McCoy | [Measuring e-Commerce Metric Changes in Online Experiments](https://arxiv.org/abs/2210.17187), 2022 | saying which dependence an interval does not count |
| Karen K. Yuen | [The two-sample trimmed t for unequal population variances](https://doi.org/10.1093/biomet/61.1.165), 1974 | the variance of a trimmed mean |
| Robert J. Serfling | [Approximation Theorems of Mathematical Statistics](https://doi.org/10.1002/9780470316481), 1980 | an interval that counts the threshold of a trim as drawn too |
| Roger Koenker | [Quantile Regression](https://doi.org/10.1017/CBO9780511754098), 2005 | the bandwidth at a threshold |
| Jason Wang, Pauline Burke | [Measuring Average Treatment Effect from Heavy-tailed Data](https://arxiv.org/abs/1905.09252), 2019 | one threshold for both sides of a comparison |
| Kevin Charette, Tristan Boudreault | [Integrating CUPED with Trimmed Mean Techniques](https://arxiv.org/abs/2510.03468), 2025 | the check of the intervals of a trim |
| Carl N. Morris | [Parametric Empirical Bayes Inference](https://doi.org/10.1080/01621459.1983.10477920), 1983 | `shrunk`: small groups pulled to the whole, with an interval that counts the prior's own error |
| Joel C. Kleinman | [Proportions with Extraneous Variance](https://doi.org/10.1080/01621459.1973.10481332), 1973 | the spread between groups |
| Robert E. Kass, Duane Steffey | [Approximate Bayesian Inference in Conditionally Independent Hierarchical Models](https://doi.org/10.1080/01621459.1989.10478825), 1989 | the correction of that interval |
| Jiming Jiang, P. Lahiri, Shu-Mei Wan | [A unified jackknife theory for empirical best prediction with M-estimation](https://doi.org/10.1214/aos/1043351257), 2002 | the comparison it was tested against |
| Guang Yong Zou, Allan Donner | [Construction of confidence limits about effect measures](https://doi.org/10.1002/sim.3095), 2008 | the interval of a difference from the intervals of its two sides |
| C. J. Clopper, E. S. Pearson | [The Use of Confidence or Fiducial Limits](https://doi.org/10.1093/biomet/26.4.404), 1934 | exact limits of a share |
| Yoav Benjamini, Yosef Hochberg | [Controlling the False Discovery Rate](https://doi.org/10.1111/j.2517-6161.1995.tb02031.x), 1995 | how many of many groups may be called changed |
| William G. Cochran; Carl-Erik Särndal, Bengt Swensson, Jan Wretman | *Sampling Techniques*, 1977; [Model Assisted Survey Sampling](https://doi.org/10.1007/978-1-4612-4378-6), 1992 | the error of an answer over a sample |
| Adrian G. Barnett, Jolieke C. van der Pols, Annette J. Dobson | [Regression to the mean: what it is and how to deal with it](https://doi.org/10.1093/ije/dyh299), 2005 | the warning beside a group chosen for being extreme |
| Boris Iglewicz, David C. Hoaglin | *How to Detect and Handle Outliers*, 1993 | the score of an anomaly and its threshold of 3.5 |
| Joseph L. Schafer | [Multiple imputation: a primer](https://doi.org/10.1177/096228029900800102), 1999 | from what share of missing values on an average is worth a warning |

The replicate weights of a survey (balanced half samples, Fay's method, the jackknives) are computed as the U.S. Census Bureau documents them and as R's `survey` package does.

## Why a number changed

| who | work | what was taken |
|---|---|---|
| Evelyn M. Kitagawa | [Components of a Difference Between Two Rates](https://doi.org/10.1080/01621459.1955.10501299), 1955 | a change of an average split into mix and rate |
| Prithwis Das Gupta | [Standardization and Decomposition of Rates](https://www.census.gov/library/publications/1993/demo/p23-186.html), 1993 | the same for a product of several factors |
| Ronald Oaxaca; Alan S. Blinder | [Male-Female Wage Differentials](https://doi.org/10.2307/2525981), 1973; [Wage Discrimination](https://doi.org/10.2307/144855), 1973 | the comparison of decompositions, and why no side is taken as the reference |
| Lloyd S. Shapley | [A Value for n-Person Games](https://doi.org/10.1515/9781400881970-018), 1953 | each term's part, averaged over every order |
| Anthony F. Shorrocks | [Decomposition procedures for distributional analysis](https://doi.org/10.1007/s10888-011-9214-z), 2013 | that value used to decompose a number |
| Guillermo Owen | [Values of Games with a Priori Unions](https://doi.org/10.1007/978-3-642-45494-3_7), 1977 | terms that come in groups |

## Forecasts

| who | work | what was taken |
|---|---|---|
| Rob J. Hyndman, Anne B. Koehler, J. Keith Ord, Ralph D. Snyder | [Forecasting with Exponential Smoothing](https://doi.org/10.1007/978-3-540-71918-2), 2008 | the variance of a forecast, in closed form |
| Rob J. Hyndman, George Athanasopoulos | [Forecasting: Principles and Practice](https://otexts.com/fpp3/), 3rd edition | the simple methods, their intervals and the way a method is judged |
| Rob J. Hyndman, Yeasmin Khandakar | [Automatic Time Series Forecasting](https://doi.org/10.18637/jss.v027.i03), 2008 | the idea of a method chosen by the data |
| Rob J. Hyndman, Anne B. Koehler | [Another look at measures of forecast accuracy](https://doi.org/10.1016/j.ijforecast.2006.03.001), 2006 | the scaled error of a backtest |
| Charles C. Holt; Peter R. Winters | [Forecasting seasonals and trends](https://doi.org/10.1016/j.ijforecast.2003.09.015), 1957; [Forecasting Sales](https://doi.org/10.1287/mnsc.6.3.324), 1960 | trend and season |
| Everette S. Gardner, Ed McKenzie | [Forecasting Trends in Time Series](https://doi.org/10.1287/mnsc.31.10.1237), 1985 | the damped trend |
| V. Assimakopoulos, K. Nikolopoulos; Rob J. Hyndman, Baki Billah | [The theta model](https://doi.org/10.1016/S0169-2070%2800%2900066-2), 2000; [Unmasking the Theta method](https://doi.org/10.1016/S0169-2070%2801%2900143-1), 2003 | the theta method and its simple form |
| J. D. Croston; Aris A. Syntetos, John E. Boylan | [Forecasting and Stock Control for Intermittent Demands](https://doi.org/10.1057/jors.1972.50), 1972; [The accuracy of intermittent demand estimates](https://doi.org/10.1016/j.ijforecast.2004.10.001), 2005 | forecasts of what sells now and then |
| Lydia Shenstone, Rob J. Hyndman | [Stochastic models underlying Croston's method](https://doi.org/10.1002/for.963), 2005 | why such a forecast is given without an interval |
| Allan D. R. McQuarrie | [A small-sample correction for the Schwarz SIC](https://doi.org/10.1016/S0167-7152%2898%2900294-6), 1999 | finding a season in a short series |

## Summaries of many rows

| who | work | what was taken |
|---|---|---|
| Tony F. Chan, Gene H. Golub, Randall J. LeVeque | [Algorithms for Computing the Sample Variance](https://doi.org/10.1080/00031305.1983.10483115), 1983 | a standard deviation merged from rollups |
| Philippe Flajolet, Éric Fusy, Olivier Gandouet, Frédéric Meunier | [HyperLogLog](https://doi.org/10.46298/dmtcs.3545), 2007 | approximate distinct counts and their error |
| Ted Dunning, Otmar Ertl | [Computing Extremely Accurate Quantiles Using t-Digests](https://arxiv.org/abs/1902.04023), 2019 | approximate quantiles |
| Michael Greenwald, Sanjeev Khanna | [Space-Efficient Online Computation of Quantile Summaries](https://doi.org/10.1145/375663.375670), 2001 | the rank error of a summary |
| Zohar Karnin, Kevin Lang, Edo Liberty | [Optimal Quantile Approximation in Streams](https://arxiv.org/abs/1603.05346), 2016 | the same for the databases that use KLL |
| Uwe Jugel, Zbigniew Jerzak, Gregor Hackenbroich, Volker Markl | [M4: A Visualization-Oriented Time Series Data Aggregation](https://doi.org/10.14778/2732951.2732953), 2014 | few rows that draw the same picture |

## Tests that need no right answer

| who | work | what was taken |
|---|---|---|
| Manuel Rigger, Zhendong Su | [Finding Bugs in Database Systems via Query Partitioning](https://doi.org/10.1145/3428279), 2020; [Non-Optimizing Reference Engine Construction](https://arxiv.org/abs/2007.08292), 2020; [Pivoted Query Synthesis](https://arxiv.org/abs/2001.04174), 2020 | a request equals the sum of its parts: the checks `invariants` makes from a model |
| Yue Jia, Mark Harman | [An Analysis and Survey of the Development of Mutation Testing](https://doi.org/10.1109/TSE.2010.62), 2011 | breaking the code on purpose to test the tests |
| Goran Petrović, Marko Ivanković | [State of Mutation Testing at Google](https://doi.org/10.1145/3183519.3183521), 2018 | few mutations, written where a slip is likely |
| David R. MacIver, Zac Hatfield-Dodds and contributors | [Hypothesis](https://doi.org/10.21105/joss.01891), 2019 | requests drawn at random and shrunk to the smallest that fails |

## Assistants and semantic layers

Juan Sequeda, Dean Allemang and Bryon Jacob ([2023](https://arxiv.org/abs/2311.07509)), Michael Rumiantsau and Ivan Fokeev ([2026](https://arxiv.org/abs/2604.25149)) and Ha Jeong
Kim and colleagues ([2026](https://arxiv.org/abs/2606.31041)) measured how much oftener a language model is right when it asks a layer of definitions than when it writes SQL itself.
That result is why this library has a server for assistants.

## The tools we learned from

We learned from their documentation. What each of them does, and what we took from it, is told in the notes of [docs/design](docs/design).

- **DAX and Power BI** (Microsoft): filter context, `CALCULATE`, `USERELATIONSHIP`, calculation groups, semi-additive measures, the empty cell instead of an error. Where tools disagree on
  what a number means, DAX is followed first. **SQLBI** (Marco Russo, Alberto Ferrari) explained it to everybody, and to us.
- **dbt and MetricFlow** (dbt Labs): the metric types, cumulative and conversion metrics, saved queries, contracts and tests beside a model.
- **Cube**: rollups chosen by the request, a model as YAML, access from many clients.
- **LookML and Looker** (Google): joins that trust a declared key, symmetric aggregates (whose problem is solved here another way), aggregate awareness, drilling into rows.
- **Malloy**: aggregation that does not multiply, nesting, ungrouped aggregates.
- **Tableau**: level-of-detail expressions, table calculations, forecasts.
- **Snowflake** semantic views, **Databricks** metric views, **Rill** metrics views and watermarks, **GoodData** MAQL, **ChartMogul** (how subscription numbers are defined).
- **Amplitude, Mixpanel, PostHog**: funnels, retention and which periods of a cohort are not over yet.
- **GrowthBook, Statsig, Eppo**: experiments, capping, sequential intervals.
- **Apache Ossie / Open Semantic Interchange**: the format models are exchanged in.
- **Feast** and **Featuretools**: features as they were on a day. **Great Expectations** and **Soda**: checks of data. **data-diff**: finding the rows that differ.
- **SQLancer**, **PIT**, **Stryker** and **mutmut**: how to look for wrong answers and for tests that see nothing.
- **statsforecast**, **statsmodels**, **lifelines**, **lifetimes**, **ChainLadder** (R), **survey** (R), **pandas** and **SciPy**: the numbers ours were compared with.
- **Ibis**: SQL built as a tree, one compiler per database.
- **ostrict** (github.com/noscn/ostrict): a `demo` of traps to run in a minute, columns no request may read, a first draft of a model from a dbt project.

## The software this stands on

[DuckDB](https://duckdb.org), whose SQL the models are written in; [sqlglot](https://github.com/tobymao/sqlglot) by Toby Mao and contributors, which writes it for the other databases;
[PyYAML](https://pyyaml.org); [the Model Context Protocol](https://modelcontextprotocol.io) and its Python SDK; PostgreSQL, pg_duckdb, ClickHouse, Trino, Oracle and SQL Server; and for the tests
pytest, Hypothesis, NumPy, pandas, Polars, PyArrow, SciPy, Ruff and mypy.

## The data

The people and institutions who publish the datasets the models in `bench/` read are named, with their licences, in [bench/SOURCES.md](bench/SOURCES.md).

## The photograph

The spider at the end of README.md is a male *Maratus volans* photographed by Jürgen Otto: [the photograph](https://commons.wikimedia.org/wiki/File:MalePeacockSpider.jpg), [CC BY-SA 2.0](https://creativecommons.org/licenses/by-sa/2.0/), resized here. The copy stays under CC BY-SA 2.0 and is not under the Apache licence of the code.

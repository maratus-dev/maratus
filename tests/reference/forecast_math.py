"""The arithmetic of forecasts and anomalies over a series: the calls' patterns, the methods, their intervals and Student's t
(SEMANTICS section 5, formulas over rows)."""
from __future__ import annotations

import itertools
import math
import re
import statistics
from typing import Any

from .vocabulary import Refused

WORDS_AFTER = r"((?:\s*,\s*(?:[\d.]+|auto|smoothing|folds|season))*)"      # a method's numbers and words
BACKTEST_CALL = re.compile(r"(?<![\w.])backtest_(mae|mase|mape)\(\s*(__m\d+|[\w@(), -]+?)\s*,\s*(\d+)\s*,\s*(\w+)" + WORDS_AFTER + r"\s*\)",
                           re.IGNORECASE)
FORECAST_CALL = re.compile(r"(?<![\w.])forecast(_low|_high)?\(\s*(__m\d+|[\w@(), -]+?)\s*,\s*(\d+)\s*,\s*(\w+)" + WORDS_AFTER + r"\s*\)", re.IGNORECASE)


def words_after(text: str | None) -> list:
    """The numbers and the words after a method, in order."""
    return [v if v.isalpha() else float(v) for v in (w.strip().lower() for w in (text or "").split(",")[1:])]


ANOMALY_CALL = re.compile(r"(?<![\w.])(zscore|anomaly|expected_low|expected_high|expected)\((__m\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?"
                          r"((?:,\s*(?:mad|above|below)\s*)*)\)", re.IGNORECASE)
MAD_SCALE = 1 / statistics.NormalDist().inv_cdf(0.75)
GRID = [i / 10 for i in range(1, 10)]


def run_once(method: str, a: float, b: float, g: float, seq: list, m: int) -> list | None:
    """The smoothing run over the values (None: an empty one), as written in Hyndman and Athanasopoulos' component form,
    from the textbook's first state: [level, trend, seasons (oldest first), sum of squared one-step errors, their count,
    (alpha, beta, gamma)]; None where a value it reads is empty (or, multiplicative, not above 0)."""
    mul = method == "winters_mul"
    if m == 1:              # no season found: Holt's trend from the same first two values, the season 0 (1)
        if len(seq) < 2 or any(v is None or (mul and v <= 0) for v in seq):
            return None
        lv, tr, sse, rel = seq[1], seq[1] - seq[0], 0.0, 0.0
        for y in seq[2:]:
            f = lv + tr
            if mul and f == 0:
                return None
            new = a * y + (1 - a) * f
            lv, tr, sse = new, b * (new - lv) + (1 - b) * tr, sse + (y - f) ** 2
            rel = rel + (y / f - 1) ** 2 if mul and f > 0 and rel is not None else None
        return [lv, tr, 1.0 if mul else 0.0, sse, len(seq) - 2, (a, b, None if g == 0.1 else g, rel)]
    if method == "smooth":
        if not seq:
            return None
        state, rest = [seq[0]], seq[1:]
    elif method in ("holt", "damped"):
        if len(seq) < 2:
            return None
        state, rest = [seq[1], seq[1] - seq[0]], seq[2:]
    else:
        first = seq[:2 * m]
        if len(seq) < 2 * m or any(v is None for v in first) or (mul and min(first) <= 0):
            return None
        lv = sum(seq[:m]) / m
        tr = (sum(seq[m:2 * m]) - sum(seq[:m])) / (m * m)
        state, rest = [lv, tr, *((v / lv if mul else v - lv) for v in seq[:m])], seq[m:]
    sse, count, rel = 0.0, 0, 0.0            # rel: the squared relative errors, of the multiplicative seasons
    for y in rest:
        if y is None or (mul and y <= 0):
            return None
        if method == "smooth":
            f = state[0]
            state = [a * y + (1 - a) * state[0]]
        elif method == "holt":
            f = state[0] + state[1]
            lv = a * y + (1 - a) * (state[0] + state[1])
            state = [lv, b * (lv - state[0]) + (1 - b) * state[1]]
        elif method == "damped":                  # g is phi
            f = state[0] + g * state[1]
            lv = a * y + (1 - a) * (state[0] + g * state[1])
            state = [lv, b * (lv - state[0]) + (1 - b) * g * state[1]]
        else:
            l0, b0, s0 = state[0], state[1], state[2]
            if mul and (s0 == 0 or l0 + b0 == 0):
                return None
            f = (l0 + b0) * s0 if mul else l0 + b0 + s0
            lv = a * y / s0 + (1 - a) * (l0 + b0) if mul else a * (y - s0) + (1 - a) * (l0 + b0)
            season = g * y / (l0 + b0) + (1 - g) * s0 if mul else g * (y - l0 - b0) + (1 - g) * s0
            state = [lv, b * (lv - l0) + (1 - b) * b0, *state[3:], season]
        sse, count = sse + (y - f) ** 2, count + 1
        rel = rel + (y / f - 1) ** 2 if mul and f > 0 and rel is not None else None
    return [*state, sse, count, (a, b, g, rel)]


def ets_mam(level: float, trend: float, seasons: list[float], a: float, b: float, g: float, q: float, ahead: int) -> list[float]:
    """The variance of the value 1 .. ahead periods after a state of ETS(M,A,M) with normal relative errors of variance q (b
    the trend's factor of the innovations form; the seasons oldest first), from every second moment of the state: the
    level, the trend and each season, all products of one of the first two with one of the seasons, propagated as a matrix
    (Hyndman, Koehler, Ord and Snyder 2005, class 3). The engine carries five numbers for one season at a time."""
    m, out = len(seasons), []
    # the state as the vector of the products (level, trend) x (season of the next period, the one after, ...): a period
    # maps it by P + e Q + e^2 R, its second moments are E[(P + e Q + e^2 R) V (P + e Q + e^2 R)']
    x = [[level * s, trend * s] for s in seasons]
    v = [x[i // 2][i % 2] for i in range(2 * m)]
    second = [[p * r for r in v] for p in v]
    first = list(v)
    trans: list[list[dict[int, float]]] = [[], [], []]
    for j in range(m):                       # the season at place j after the period: the one at j + 1 before it, the last the one passed, (1 + g e) times
        source, gain = (j + 1, 0.0) if j < m - 1 else (0, g)
        lv, tr = 2 * source, 2 * source + 1
        # level' = (level + trend)(1 + a e), trend' = trend + b e (level + trend)
        trans[0] += [{lv: 1.0, tr: 1.0}, {tr: 1.0}]
        trans[1] += [{lv: a + gain, tr: a + gain}, {lv: b, tr: b + gain}]
        trans[2] += [{lv: a * gain, tr: a * gain}, {lv: b * gain, tr: b * gain}]
    moments = {(0, 0): 1.0, (0, 1): 0.0, (1, 1): q, (0, 2): q, (1, 2): 0.0, (2, 2): 3 * q * q}
    for _ in range(ahead):
        mean, square = first[0] + first[1], second[0][0] + 2 * second[0][1] + second[1][1]
        out.append((1 + q) * square - mean * mean)
        n = 2 * m
        fresh = [[0.0] * n for _ in range(n)]
        for (i, k), w in ((p, moments[min(p), max(p)]) for p in itertools.product(range(3), repeat=2)):
            if w:
                for r in range(n):
                    for c in range(n):
                        fresh[r][c] += w * sum(x * y * second[s][d] for s, x in trans[i][r].items() for d, y in trans[k][c].items())
        first = [sum(x * first[s] for s, x in trans[0][r].items()) + q * sum(x * first[s] for s, x in trans[2][r].items()) for r in range(n)]
        second = fresh
    return out


def smoothing(method: str, given: list | None, seq: list, m: int) -> list | None:
    """The run of the factors given, or of the grid's set with the smallest sum of squared one-step errors (compared to 9
    places of its share of the largest; ties to the smallest alpha, then beta, then gamma; gamma at most 1 - alpha)."""
    k = {"smooth": 1, "holt": 2}.get(method, 3)
    if given:
        g = [*given, 0.0, 0.0][:3]
        return run_once(method, g[0], g[1], g[2], seq, m)
    thirds = [0.8, 0.85, 0.9, 0.95, 0.98] if method == "damped" else GRID if k > 2 else [0.0]     # the damped trend's phi
    sets = [(a, b, c) for a in GRID for b in (GRID if k > 1 else [0.0]) for c in thirds
            if k < 3 or method == "damped" or round(a * 10) + round(c * 10) <= 10]
    runs = [run_once(method, a, b, c, seq, m) for a, b, c in sets]
    sse = [r[-3] if r is not None else None for r in runs]
    top = max((v for v in sse if v is not None), default=None)
    pick = min(range(len(sets)), key=lambda i: (sse[i] is None, 0 if sse[i] is None or not top else round(sse[i] / top, 9), sets[i]))
    return runs[pick]


def from_state(method: str, state: list | None, h: int, side: str, level: float) -> float | None:
    """The forecast h periods after the state of a run, or a bound of its interval (Hyndman and Athanasopoulos' variance
    of the h-step error, sigma^2 the mean squared one-step error)."""
    if state is None:
        return None
    a, b, g, rel = state[-1]
    sse, count = state[-3], state[-2]
    lv, tr = state[0], (state[1] if method != "smooth" else 0.0)
    seasons = state[2:-3]
    m = 0 if method in ("winters", "winters_mul") and len(seasons) == 1 else len(seasons)     # one place: no season found, Holt's trend
    value = lv + (sum(g ** i for i in range(1, h + 1)) if method == "damped" else h) * tr
    if method == "damped" and side and count:   # Hyndman's sum: 1 + the squares of alpha + beta (phi + ... + phi^j), j < h
        v = 1 + sum((a + a * b * sum(g ** i for i in range(1, j + 1))) ** 2 for j in range(1, h))
        half = statistics.NormalDist().inv_cdf(1 - (1 - level) / 2) * math.sqrt(sse / count * v)
        return value - half if side == "_low" else value + half
    if m:
        value = value * seasons[(h - 1) % m] if method == "winters_mul" else value + seasons[(h - 1) % m]
    if not side:
        return value
    if not count:
        return None
    beta = a * b
    if method == "winters_mul":
        if rel is None:
            return None
        half = statistics.NormalDist().inv_cdf(1 - (1 - level) / 2) * math.sqrt(max(ets_mam(lv, tr, seasons, a, beta, g if m else 0.0, rel / count, h)[-1], 0))
        return value - half if side == "_low" else value + half
    v = 1 + (h - 1) * (a * a + (a * beta * h + beta * beta * h * (2 * h - 1) / 6 if method != "smooth" else 0))
    if m:
        k = (h - 1) // m
        v += g * k * (2 * a + g + beta * m * (k + 1))
    half = statistics.NormalDist().inv_cdf(1 - (1 - level) / 2) * math.sqrt(sse / count * v)
    return value - half if side == "_low" else value + half


def estimate(method: str, params: list[float], past: list[tuple[int, Any]], h: int, x0: int, side: str, level: float) -> float | None:
    """The forecast h periods ahead (x0: the row's place) from the values before, (place, value) in order; or from the
    state of a smoothing run (past: [(0, state)])."""
    if past and past[0][0] == 0:
        return from_state(method, past[0][1], h, side, level)
    ys = [y for _, y in past]
    match method:
        case "moving":
            last = ys[-int(params[0]):]
            return sum(last) / len(last) if last else None
        case "smooth":
            if not ys:
                return None
            level_ = ys[0]
            for y in ys[1:]:
                level_ = params[0] * y + (1 - params[0]) * level_
            return level_
        case "holt":
            if len(ys) < 2:
                return None
            a, b = params
            lv, tr = ys[1], ys[1] - ys[0]
            for y in ys[2:]:
                new = a * y + (1 - a) * (lv + tr)
                lv, tr = new, b * (new - lv) + (1 - b) * tr
            return lv + h * tr
        case "linear":
            n = len(past)
            if n < (3 if side else 2):
                return None
            mx, my = sum(x for x, _ in past) / n, sum(ys) / n
            sxx = sum((x - mx) ** 2 for x, _ in past)
            slope = sum((x - mx) * (y - my) for x, y in past) / sxx
            line = my + slope * (x0 - mx)
            if not side:
                return line
            s = math.sqrt(sum((y - my - slope * (x - mx)) ** 2 for x, y in past) / (n - 2))
            half = student_t(1 - (1 - level) / 2, n - 2) * s * math.sqrt(1 + 1 / n + (x0 - mx) ** 2 / sxx)
            return line - half if side == "_low" else line + half
    raise Refused(f"forecast method {method}")


SIMPLE = ("naive", "drift", "snaive", "linear_season", "log_linear", "theta", "croston", "croston_sba", "damped")


def simple_estimate(method: str, params: list, fitted: list, h: int, side: str, level: float, m: int) -> float | None:
    """The forecast h periods after the last period fitted (fitted: every period before the first forecast, in order,
    None where its value is empty or a part), or a bound of its interval, of a method that is a closed form: written as
    the textbooks state each (Hyndman and Athanasopoulos, 3rd ed.: 5.2 and table 5.2, 7.4; Hyndman and Billah 2003;
    Croston 1972, Syntetos and Boylan 2005; Gardner and McKenzie's damped trend), not as the engine's window functions."""
    z = statistics.NormalDist().inv_cdf(1 - (1 - level) / 2)
    pts = [(x, y) for x, y in enumerate(fitted, 1) if y is not None]
    T = len(fitted)
    x0 = T + h
    def bound(value, variance):
        if not side:
            return value
        if variance is None:
            return None
        return value - z * math.sqrt(variance) if side == "_low" else value + z * math.sqrt(variance)
    match method:
        case "naive" | "drift":
            if len(pts) < (1 if method == "naive" else 2):
                return None
            (x1, y1), (xl, yl) = pts[0], pts[-1]
            steps = [fitted[i] - fitted[i - 1] for i in range(1, T) if fitted[i] is not None and fitted[i - 1] is not None]
            ahead = x0 - xl
            if method == "naive":
                var = sum(d * d for d in steps) / len(steps) * ahead if steps else None
                return bound(yl, var)
            c = (yl - y1) / (xl - x1)
            var = (sum((d - c) ** 2 for d in steps) / (len(steps) - 1) * ahead * (1 + ahead / (xl - x1))) if len(steps) > 1 else None
            return bound(yl + c * ahead, var)
        case "snaive":
            source = T - m + 1 + (h - 1) % m          # the same period of the last season
            value = fitted[source - 1] if source >= 1 else None
            diffs = [fitted[i] - fitted[i - m] for i in range(m, T) if fitted[i] is not None and fitted[i - m] is not None]
            if value is None:
                return None
            return bound(value, sum(d * d for d in diffs) / len(diffs) * ((h - 1) // m + 1) if diffs else None)
        case "linear_season":
            return season_regression(pts, m, x0, side, level)
        case "log_linear":
            if len(pts) < (3 if side else 2) or any(y <= 0 for _, y in pts):
                return None
            line = estimate("linear", [], [(x, math.log(y)) for x, y in pts], h, x0, side, level)
            return math.exp(line) if line is not None and line <= 700 else None
        case "theta":
            if len(pts) < 2:
                return None
            a = params[0]
            level_ = pts[0][1]
            for _, y in pts[1:]:
                level_ = a * y + (1 - a) * level_
            return level_ + theta_term(pts, a, h)
        case "croston" | "croston_sba":
            a = params[0]
            ys = [y for _, y in pts]
            at = [(i, y) for i, y in enumerate(ys, 1) if round(y, 9) != 0]
            if not at:
                return None
            sizes, gaps = at[0][1], at[0][0]
            for (p0, _), (p1, y) in itertools.pairwise(at):
                sizes, gaps = a * y + (1 - a) * sizes, a * (p1 - p0) + (1 - a) * gaps
            return sizes / gaps * ((1 - a / 2) if method == "croston_sba" else 1)
        case "damped":
            if len(pts) < 2:
                return None
            a, b, phi = params
            ys = [y for _, y in pts]
            lv, tr = ys[1], ys[1] - ys[0]
            for y in ys[2:]:
                new = a * y + (1 - a) * (lv + phi * tr)
                lv, tr = new, b * (new - lv) + (1 - b) * phi * tr
            return lv + sum(phi ** i for i in range(1, h + 1)) * tr
    raise Refused(f"forecast method {method}")


def season_found(fitted: list, most: int) -> int:
    """The length m of the season in a series (every period before the first forecast, None where it has no value): of 1 (none)
    and 2 .. most, those the values from the first to the last hold three times, each place with a value, the one whose
    least squares (a slope and a level for each place) has the smallest corrected Schwarz criterion, on the share of the
    spread around the mean it leaves (rounded to 9 places)."""
    pts = [(x, y) for x, y in enumerate(fitted) if y is not None]
    n = len(pts)
    if n < 5:
        return 1
    mean, top = sum(y for _, y in pts) / n, max(abs(y) for _, y in pts)
    spread = sum((y - mean) ** 2 for _, y in pts)
    if spread <= n * (1e-9 * top) ** 2:
        return 1
    best = []
    for m in [1, *range(2, most + 1)]:
        places: dict[int, list] = {}
        for x, y in pts:
            places.setdefault(x % m, []).append((x, y - mean))
        if n - m - 3 <= 0 or len(places) < m or (m > 1 and 3 * m > pts[-1][0] - pts[0][0] + 1):
            continue
        near = [(x - sum(q for q, _ in p) / len(p), y - sum(q for _, q in p) / len(p)) for p in places.values() for x, y in p]
        xx, xy = sum(x * x for x, _ in near), sum(x * y for x, y in near)
        slope = xy / xx if xx else 0.0
        left = max(round(sum((y - slope * x) ** 2 for x, y in near) / spread, 9), 1e-9)
        best.append((round(n * math.log(left) + n * (m + 1) * math.log(n) / (n - m - 3), 9), m))
    return min(best)[1] if best else 1


def croston_run(fitted: list) -> tuple | None:
    """Croston's ratio with a factor of its own for the values other than 0 and for the periods between them, each the one
    of 0.10, 0.11, ..., 0.30 with the smallest sum of squared one-step errors: (ratio, factor, factor); None without a value."""
    at = [(i, y) for i, y in enumerate((y for y in fitted if y is not None), 1) if round(y, 9) != 0]
    if not at:
        return None
    def chosen(xs: list[float]) -> tuple[float, float]:
        runs = []
        for a in [i / 100 for i in range(10, 31)]:
            level, sse = xs[0], 0.0
            for x in xs[1:]:
                level, sse = a * x + (1 - a) * level, sse + (x - level) ** 2
            runs.append((sse, a, level))
        top = max(s for s, *_ in runs) or 1.0
        _, a, level = min(runs, key=lambda r: (round(r[0] / top, 9), r[1]))
        return level, a
    (size, a), (gap, b) = chosen([y for _, y in at]), chosen([float(q - p) for (p, _), (q, _) in itertools.pairwise([(0, 0.0), *at])])
    return size / gap, a, b


def theta_term(pts: list, alpha: float, h: int) -> float:
    """What the theta method adds to simple smoothing h periods ahead: half the slope of the least-squares line through
    the values at their places, times h - 1 + (1 - (1 - alpha)^n) / alpha (R's thetaf)."""
    n = len(pts)
    mx, my = sum(x for x, _ in pts) / n, sum(y for _, y in pts) / n
    slope = sum((x - mx) * (y - my) for x, y in pts) / sum((x - mx) ** 2 for x, _ in pts)
    return slope / 2 * (h - 1 + (1 - (1 - alpha) ** n) / alpha)


def theta_run(past: list, h: int, side: str, level: float) -> float | None:
    """The theta method from the smoothing run (factors chosen, or an interval: that of simple smoothing, moved)."""
    state, fitted = past[0][1], past[1][1]
    pts = [(x, y) for x, y in enumerate(fitted, 1) if y is not None]
    if state is None or len(pts) < 2:
        return None
    got = from_state("smooth", state, h, side, level)
    return None if got is None else got + theta_term(pts, state[-1][0], h)


def season_regression(pts: list, m: int, x0: int, side: str, level: float) -> float | None:
    """The least squares of y on the place and a dummy variable for each place in the season that has values (no
    intercept apart), solved by its normal equations; the interval of a new value t(n - p) s sqrt(1 + x0' (X'X)^-1 x0)."""
    phases = sorted({(x - 1) % m for x, _ in pts})
    if len(pts) < 2 or (x0 - 1) % m not in phases:
        return None
    row = lambda x: [float(x), *(1.0 if (x - 1) % m == ph else 0.0 for ph in phases)]
    X = [row(x) for x, _ in pts]
    k = len(X[0])
    xtx = [[sum(r[i] * r[j] for r in X) for j in range(k)] for i in range(k)]
    inv = invert(xtx)
    if inv is None:
        return None
    xty = [sum(r[i] * y for r, (_, y) in zip(X, pts)) for i in range(k)]
    beta = [sum(inv[i][j] * xty[j] for j in range(k)) for i in range(k)]
    u = row(x0)
    value = sum(b * v for b, v in zip(beta, u))
    if not side:
        return value
    df = len(pts) - k
    if df < 1:
        return None
    sse = sum((y - sum(b * v for b, v in zip(beta, r))) ** 2 for r, (_, y) in zip(X, pts))
    lev = sum(u[i] * inv[i][j] * u[j] for i in range(k) for j in range(k))
    half = student_t(1 - (1 - level) / 2, df) * math.sqrt(sse / df) * math.sqrt(1 + lev)
    return value - half if side == "_low" else value + half


def invert(a: list) -> list | None:
    """The inverse of a square matrix by Gauss-Jordan elimination with partial pivoting; None when it is singular."""
    n = len(a)
    m = [list(r) + [1.0 if i == j else 0.0 for j in range(n)] for i, r in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[piv][c]) < 1e-12:
            return None
        m[c], m[piv] = m[piv], m[c]
        d = m[c][c]
        m[c] = [v / d for v in m[c]]
        for r in range(n):
            if r != c and m[r][c]:
                f = m[r][c]
                m[r] = [v - f * w for v, w in zip(m[r], m[c])]
    return [r[n:] for r in m]


def student_t(p: float, df: int) -> float:
    """The quantile p of Student's t: its density integrated by Simpson's rule, inverted by bisection."""
    c = math.exp(math.lgamma((df + 1) / 2) - math.lgamma(df / 2)) / math.sqrt(df * math.pi)
    def cdf(t: float) -> float:
        n = 4000
        h = t / n
        return 0.5 + h / 3 * sum((1 if i in (0, n) else 4 if i % 2 else 2) * c * (1 + (i * h) ** 2 / df) ** (-(df + 1) / 2) for i in range(n + 1))
    lo, hi = 0.0, 200.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if cdf(mid) < p else (lo, mid)
    return (lo + hi) / 2

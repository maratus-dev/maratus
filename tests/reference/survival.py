"""Survival along steps of life: the chain of shares, its tail and the band of it (SEMANTICS section 5)."""
from __future__ import annotations

import math
import statistics
from typing import Any

from .vocabulary import GRAINS, Refused


def tail_factors(share: dict) -> dict:
    """The shares of each curve (other keys, step) with the steps past the last one with a share of its own given the
    tail's factor, as ChainLadder's tailfactor fits it: a least-squares line of ln(f - 1) over the step through the steps
    whose factor is above 1, read at the step past the last of those by as many steps as the row is past the last one
    with a factor; 1 when the last two factors multiply to at most 1.0001; none with fewer than two factors above 1, or
    when the 100 factors after the last one above 1 multiply to more than 2."""
    out = dict(share)
    for g in {g for g, _ in share}:
        steps = sorted(t for h, t in share if h == g)
        known = [t for t in steps if share[(g, t)] is not None]
        if not known:
            continue
        last = max(known)
        up = [t for t in known if round(share[(g, t)], 12) > 1]
        before = share.get((g, last - 1))
        fit: Any
        if before is not None and round(before * share[(g, last)], 9) <= 1.0001:
            fit = lambda t: 1.0
        elif len(up) < 2:
            fit = lambda t: None
        else:
            slope, icept = statistics.linear_regression(up, [math.log(share[(g, t)] - 1) for t in up])
            top = max(up)
            ahead = [icept + slope * (top + k) for k in range(1, 101)]
            if max(ahead) > 0 or round(sum(math.log1p(math.exp(x)) for x in ahead), 9) > 0.693147181:
                fit = lambda t: None
            else:
                fit = lambda t, a=icept, b=slope, m=top, l0=last: 1 + math.exp(a + b * (m + t - l0)) if a + b * (m + t - l0) <= 0 else None
        for t in steps:
            if t > last:
                out[(g, t)] = fit(t)
    return out


def tail_errors(share: dict, sigma: dict, shared: dict, before: dict) -> tuple[dict, dict]:
    """sigma^2 and Mack's parameter term (sigma^2 / (f^2 sum of x before)) of each curve's steps with those past the last step
    with a share given, as ChainLadder's log-linear fits give tail.sigma and tail.se: lines of ln(sigma) and of
    ln(sigma / sqrt(sum of x before)) over the step through the steps where the term is above 0, read where tail_factors
    reads its line; 0 where the last two factors multiply to at most 1.0001; none with fewer than two such steps. `before`:
    the sum of x before of each step."""
    sigma, shared, tail = dict(sigma), dict(shared), tail_factors(share)
    for g in {g for g, _ in share}:
        steps = sorted(t for h, t in share if h == g)
        known = [t for t in steps if share[(g, t)] is not None]
        if not known:
            continue
        last = max(known)
        up = [t for t in known if round(share[(g, t)], 12) > 1]
        pts = [t for t in known if (shared.get((g, t)) or 0) > 0 and round(math.sqrt(shared[(g, t)]), 12) > 0]
        prior = share.get((g, last - 1))
        ended = prior is not None and round(prior * share[(g, last)], 9) <= 1.0001
        logs = [[math.log(sigma[(g, t)]) / 2 for t in pts], [math.log(sigma[(g, t)] / before[(g, t)]) / 2 for t in pts]]
        lines = [statistics.linear_regression(pts, y) for y in logs] if len(pts) > 1 else None
        for t in steps:
            if t > last:
                f, at = tail[(g, t)], (max(up) + t - last if up else None)
                sg, se = (0.0, 0.0) if ended else (None, None) if lines is None or at is None else (math.exp(b * at + a) for b, a in lines)
                sigma[(g, t)] = None if sg is None else sg * sg
                shared[(g, t)] = None if se is None or not f else (se / f) ** 2
    return sigma, shared


class Survival:
    def chain_axes(self) -> tuple[int, int] | None:
        """(step, cohort): the positions in `by` of its finest step of life and its finest cohort key; None without either."""
        steps = self.untold([j for j, d in enumerate(self.by) if d in self.steps])
        step = next(iter(steps), None)
        cohorts = [j for j, d in enumerate(self.by) if d.startswith("cohort_") and d[7:] in GRAINS]
        cohort = next((j for j in cohorts if not any(i != j and self.told(i, j) and (i < j or not self.told(j, i)) for i in cohorts)), None)
        return None if step is None or cohort is None else (step, cohort)

    def chain(self, kind: str, values: list[Any], starts: list[Any] | None, whole: list[Any], keys: list[tuple], band: str | None = None,
              level: float = 0.95, tail: bool = False) -> list[Any]:
        """survival(x, n): at each step the share of x kept from the cohort's row before (n before its first row; x itself
        without n), summed over the rows of the step (same other keys) whose cohort has lived the cell, x complete, both
        known; the curve the product of the shares of the steps up to the row's (0 after a share of 0, empty after an
        unknown one). projected(x): x in a row lived; in a row of a cell not lived, x of the cohort's last row lived (with
        x known and complete) times the shares of the steps after it up to the row's. Total rows have none. `band` (low,
        high): survival's Greenwood band through log(-log), projected's estimate -+ z Mack's standard error. `tail`: the
        factors past the last step with one are the tail's (tail_factors). In total rows projected is the sum of the cells
        under them (answer_rows), not computed here."""
        if not self.by or self.total or (self.level and kind == "projected"):
            return [None] * len(keys)
        axes = self.chain_axes()
        if axes is None:
            if self.level:
                return [None] * len(keys)
            raise Refused(f"{kind} without a step of life and a cohort key in by")
        step, cohort = axes
        if len(self.untold([j for j, d in enumerate(self.by) if d in self.steps])) > 1:
            if self.level:
                return [None] * len(keys)
            raise Refused(f"{kind}: two steps of life that cut each other")
        apart = [p for p in range(len(self.by)) if p not in (step, cohort) and not self.told(cohort, p) and not self.told(step, p)]       # now: a total row, with fewer keys, asks later
        others = lambda k: tuple(k[p] for p in apart)
        known = [k not in self.estimates and whole[j] is True and values[j] is not None for j, k in enumerate(keys)]
        lines: dict[tuple, list[int]] = {}
        for j, k in enumerate(keys):
            lines.setdefault((others(k), k[cohort]), []).append(j)
        sums: dict[tuple, list[float]] = {}
        pairs: dict[tuple, list[tuple[float, float]]] = {}
        for rows in lines.values():
            rows.sort(key=lambda j: keys[j][step])
            for n, j in enumerate(rows):
                before = values[rows[n - 1]] if n else (None if kind == "projected" else (starts[j] if starts is not None else values[j]))
                s = sums.setdefault((others(keys[j]), keys[j][step]), [0.0, 0.0, 0])
                if known[j] and before is not None:
                    s[0], s[1], s[2] = s[0] + values[j], s[1] + before, s[2] + 1
                    pairs.setdefault((others(keys[j]), keys[j][step]), []).append((float(values[j]), float(before)))
        share = {g: (s[0] / s[1] if s[2] and s[1] != 0 else None) for g, s in sums.items()}
        if band is not None:
            out = self.band(kind, band, level, share, sums, pairs, values, known, keys, lines, step, cohort, others, tail)
            return out
        if tail:
            share = tail_factors(share)

        def product(o: tuple, lo: Any, hi: Any) -> Any:
            """The product of the shares of the steps in (lo, hi] of the other keys o: 0 after a 0, empty after an unknown."""
            fs = [f for (g, t), f in share.items() if g == o and (lo is None or t > lo) and t <= hi]
            if any(f == 0 for f in fs if f is not None):
                return 0.0
            if any(f is None for f in fs):
                return None
            return math.prod(fs)
        if kind == "survival":
            return [product(others(k), None, k[step]) for k in keys]
        out: list[Any] = []
        for j, k in enumerate(keys):
            if k not in self.estimates:
                out.append(None if values[j] is None else float(values[j]))
                continue
            lived = [i for i in lines[(others(k), k[cohort])] if known[i]]
            if not lived:
                out.append(None)
                continue
            a = max(lived, key=lambda i: keys[i][step])
            p = 0.0 if values[a] == 0 else product(others(k), keys[a][step], k[step])
            out.append(None if p is None else 0.0 if p == 0 else values[a] * p)
        self.record({"band": None, "level": level, "v": out, "keys": keys})
        return out

    def record(self, call: dict) -> None:
        """A projected call of the measure being evaluated, for the total rows (projected_totals)."""
        if self.measure is not None and not (self.total or self.level):
            self.calls.setdefault(self.measure, []).append(call)

    def band(self, kind: str, band: str, level: float, share: dict, sums: dict, pairs: dict, values: list[Any], known: list[bool],
             keys: list[tuple], lines: dict, step: int, cohort: int, others: Any, tail: bool = False) -> list[Any]:
        """A bound of the band of survival (Greenwood's variance, the sum of d / (n (n - d)) over the steps, n at risk, d
        lost, through log(-log): S ** exp(z sqrt(V) / -ln S)) or of projected (Mack's mean squared error of the
        chain-ladder: the estimate squared times the sum over the steps after the cohort's last lived one of sigma^2 / f^2
        (1 / C before + 1 / the sum of x before), sigma^2 the weighted squares of the cohorts' shares about f over the
        pairs less one, a step of one pair Mack's min(s1^2 / s2, s1, s2) of the two steps before)."""
        z = statistics.NormalDist().inv_cdf(1 - (1 - level) / 2) * (1 if band == "low" else -1)
        if kind == "survival":
            out: list[Any] = []
            for k in keys:
                fs = [(f, sums[(g, t)]) for (g, t), f in share.items() if g == others(k) and t <= k[step]]
                if any(f == 0 for f, _ in fs if f is not None):
                    out.append(0.0)
                elif any(f is None or f < 0 or f > 1 for f, _ in fs):
                    out.append(None)
                else:
                    s = math.prod(f for f, _ in fs)
                    v = sum((n - kept) / (n * kept) for _, (kept, n, _) in fs)
                    out.append(s if v <= 0 or s >= 1 else s ** math.exp(z * math.sqrt(v) / -math.log(s)))
            return out
        sigma: dict[tuple, Any] = {}
        for g in {g for g, _ in share}:
            steps = sorted(t for h, t in share if h == g)
            raw = {}
            for t in steps:
                ps, f = pairs.get((g, t), []), share[(g, t)]
                raw[t] = (sum((x - f * p) ** 2 / p for x, p in ps) / (len(ps) - 1)
                          if len(ps) > 1 and f is not None and all(p > 0 for _, p in ps) else None)
            for n, t in enumerate(steps):
                one = len(pairs.get((g, t), [])) == 1
                s1, s2 = (raw[steps[n - 1]] if n > 0 else None), (raw[steps[n - 2]] if n > 1 else None)
                sigma[(g, t)] = (raw[t] if not one else None if s1 is None or s2 is None
                                 else min(s1 * s1 / s2, s1, s2) if s2 > 0 else min(s1, s2))
        # Mack's parameter term of a step, shared by the cohorts estimated past it: sigma^2 / (f^2 sum of x before)
        shared = {g: (sigma[g] / share[g] ** 2 / sums[g][1] if sigma.get(g) is not None and share[g] and sums[g][1] else None) for g in share}
        if tail:
            sigma, shared = tail_errors(share, sigma, shared, {g: x[1] for g, x in sums.items()})
            share = tail_factors(share)
        out, vs, es, lasts = [], [], [], []      # the bound; for the total rows the estimate, its squared error, the last lived step
        for j, k in enumerate(keys):
            lived = [i for i in lines[(others(k), k[cohort])] if known[i]]
            if k not in self.estimates:
                out.append(None)
                vs.append(None if values[j] is None else float(values[j]))
                es.append(0.0)
                lasts.append(max((keys[i][step] for i in lived), default=None))
                continue
            if not lived:
                out.append(None)
                vs.append(None)
                es.append(None)
                lasts.append(None)
                continue
            a = max(lived, key=lambda i: keys[i][step])
            ts = sorted(t for g, t in share if g == others(k) and keys[a][step] < t <= k[step])
            fs = [share[(others(k), t)] for t in ts]
            lasts.append(keys[a][step])
            if not values[a] > 0 or any(f is None or f <= 0 or sigma[(others(k), t)] is None for f, t in zip(fs, ts)):
                out.append(None)
                vs.append(None if values[a] == 0 or any(f is None for f in fs) else values[a] * math.prod(fs) if not any(f == 0 for f in fs) else 0.0)
                es.append(None)
                continue
            c, mse = float(values[a]), 0.0
            for f, t in zip(fs, ts):
                mse += sigma[(others(k), t)] / f ** 2 / c + shared[(others(k), t)]
                c *= f
            out.append(c - z * math.sqrt(c * c * mse))
            vs.append(c)
            es.append(c * c * mse)
        self.record({"band": band, "level": level, "out": out, "v": vs, "e": es, "a": lasts, "keys": keys, "D": shared,
                     "step": step, "cohort": cohort, "others": others})
        return out

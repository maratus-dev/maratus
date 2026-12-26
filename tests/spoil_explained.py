"""The places of the engine's SQL that spoil.py never catches because nothing can change there, each kind with its reason (docs/design/spoiled-sql.md).

An entry: the module, a piece of the line of code that writes the node (so that it follows the code when lines move), what was done to it, the kind. A place
that is not here and is never caught is a hole of the tests' data or of their requests. Before an entry is added the reason is checked against the code: an
entry written to make the report short hides the very mistake the tool looks for."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Final

KINDS: Final = {
    "coarse": "a coarse cut of the rows read, before the exact condition that keeps or drops each of them again",
    "null": "a guard for an empty value that the condition beside it, a join by equality or the aggregate drops as well",
    "distinct": "rows that are different by construction (numbers written out, a period each, a mark of the branch): UNION ALL and UNION are the same",
    "covered": "rows or steps that another branch of the same statement adds in any case",
    "tie": "on the edge both branches give the same value (the distance is 0, the two ends are one)",
    "never equal": "the two sides are never equal: a hash of 64 bits, a period's first day against a day inside the period",
    "float": "a threshold of a computed float (a guard against overflow or noise): no data stand on it but by a last bit",
    "elsewhere": "it changes a note or a count beside the answer, not the answer's rows (tested where the notes are)",
    "duckdb": "written for another database: DuckDB's own function gives the same without it",
}

NULL = r"NULL|COALESCE|a term of (AND|OR) dropped|the one condition dropped"
ANY = r"."
UNION = r"UNION ALL to UNION"

EXPLAINED: Final[tuple[tuple[str, str, str, str], ...]] = (
    # --- the rows a fact is read from
    ("builder/facts.py", "out.append(t.compare(", ANY, "coarse"),
    ("builder/facts.py", "t.not_(t.is_null(t.col(f\"__dm_{g}\", tab))),", ANY, "coarse"),
    ("builder/facts.py", "t.compare(f.start(tab), \">=\", self.d.date_t(_start(g, dates[0]", ANY, "coarse"),
    ("builder/facts.py", "span[0] = t.paren(t.or_(span[0], *low))", ANY, "coarse"),
    ("builder/facts.py", "t.compare(d_.as_date_t(end()), \">=\", d_.date_t(held))", ANY, "coarse"),
    ("builder/facts.py", "t.compare(f.ordered(tab, str(f.time)), ", ANY, "coarse"),
    ("builder/facts.py", "t.is_null(hop_column(h.key, h.to))", ANY, "elsewhere"),
    ("builder/cohorts.py", "where=t.compare(t.piece(f.start(\"__a\")), \"<\", d.date_t(end)), distinct=True", ANY, "coarse"),
    ("builder/dormant.py", "where=t.and_(t.not_(t.is_null(t.fresh(e_col))),", ANY, "null"),
    ("builder/state_rows.py", "where=t.compare(t.col(\"n\", \"n\", quoted=False), \"<=\", d.days_t(", ANY, "coarse"),
    ("builder/state_rows.py", "where = t.or_(t.or_(t.is_null(t.col(\"__f\", \"__i\"", ANY, "coarse"),
    ("builder/window_ends.py", "joins=joins, where=t.compare(n, \"<=\", upto), distinct=True)", ANY, "coarse"),
    ("builder/lookups.py", "keep.append(t.in_query(t.col(f\"__d_{per}\"), among))", ANY, "coarse"),
    ("builder/funnels.py", "terms.append(t.paren(t.or_(*step_where, *(x_where if gaps else []))))", "a term of AND", "coarse"),
    # --- empty values
    ("builder/conditions.py", "out.append(t.not_(t.is_null(coh())))      # a window over cohort days", ANY, "null"),
    ("builder/conditions.py", "out.append(t.not_(t.is_null(own())))          # ... its own cohort, which a shift does not move", ANY, "null"),
    ("builder/lookups.py", "t.is_null(t.col(\"__k\", \"e\"", ANY, "null"),
    ("builder/lookups.py", "where=t.not_(t.is_null(t.col(by, \"s\")))", ANY, "null"),
    ("builder/lookups.py", "where=t.not_(t.is_null(t.piece(per.sql))), distinct=True)", ANY, "null"),
    ("builder/lookups.py", "keep: list[exp.Expr] = [t.not_(t.is_null(t.col(f\"__d_{per}\")))]", ANY, "null"),
    ("builder/funnels.py", "t.func(\"coalesce\", t.paren(fill(", "COALESCE", "null"),
    ("builder/funnels.py", "terms.append(t.not_(t.is_null(t.col(\"__date\"", ANY, "null"),
    ("builder/states.py", "where=t.not_(t.is_null(t.col(\"t\", quoted=False)))),", ANY, "null"),
    ("builder/state_running.py", "where=t.and_(held(), t.not_(t.is_null(eve()))))", ANY, "null"),
    ("builder/coverage.py", "where=t.not_(t.is_null(t.piece(f.start(f.table)))))", ANY, "null"),
    ("builder/cohorts.py", "*[t.not_(t.is_null(t.fresh(cols[j]))) for j in steps]", "a term of AND", "null"),
    ("builder/cohorts.py", "found = t.select(found_cols, rows.copy(), where=t.not_(t.is_null(t.col(k", ANY, "null"),
    ("builder/cohorts.py", "(t.or_(t.is_null(t.fresh(anchor)), t.compare(t.fresh(day), \"<\", t.fresh(anchor))), exp.Null())", ANY, "null"),
    ("statement_ctes.py", "where=t.not_(t.is_null(_c(ent.key))))", ANY, "null"),
    ("statement_inner.py", "where=t.not_(t.func(\"coalesce\", build_formula(f, cols), t.lit(False)))", "COALESCE", "null"),
    ("builder/sql.py", "t.compare(t.agg(\"count\", c), \">\", t.lit(1)), t.func(\"stddev_samp\"", ANY, "duckdb"),
    ("builder/watermarks.py", "t.func(\"least\", lit, t.func(\"coalesce\", mark, t.fresh(lit)))", "COALESCE", "duckdb"),
    ("builder/watermarks.py", "most_t(\"least\", [t.func(\"coalesce\", self.d.shift_t(m, -back", "COALESCE", "duckdb"),
    # --- branches of rows different by construction
    ("builder/arrivals.py", "t.alias(t.lit(0), \"__in\"", UNION, "distinct"),
    ("builder/sql.py", "t.union_all([t.select([t.alias(", UNION, "distinct"),
    ("builder/parts.py", "t.union_all([t.select([t.alias(node(x)", UNION, "distinct"),
    ("builder/state_rows.py", "rows = t.union_all([t.select([t.alias(t.lit(a), \"__la\"", UNION, "distinct"),
    ("builder/state_running.py", "t.subquery(t.union_all([changes, reads]), \"y\")", UNION, "distinct"),
    ("builder/window_ends.py", "t.subquery(t.union_all(firsts), \"f\"))", UNION, "distinct"),
    ("builder/window_ends.py", "rows = t.union_all([rows, t.select(none)])", UNION, "distinct"),
    ("calcs_smooth.py", "t.union_all([t.select([t.alias(t.lit(i), \"i\"", UNION, "distinct"),
    ("calcs_smooth.py", "t.union_all([opening, nxt])", UNION, "distinct"),
    ("calcs_spread.py", "t.union_all([", UNION, "distinct"),
    ("calcs_season.py", "t.union_all([t.select([_as(t.lit(m), \"m\")])", UNION, "distinct"),
    ("projected_totals.py", "ns = t.union_all([", UNION, "distinct"),
    ("compiler.py", "rows = t.union_all(parts) if one is None else one", UNION, "distinct"),
    # --- rows added in any case
    ("builder/cohorts.py", "t.table(g), where=t.not_(t.is_null(t.col(f\"k{j}\", quoted=False))))", ANY, "covered"),
    ("builder/cohorts.py", "t.subquery(self.d.sequence_t(upto), \"s\"))", "COALESCE", "covered"),
    ("builder/cohorts.py", "t.func(\"coalesce\", widest_scalar, t.lit(0))", "COALESCE", "covered"),
    ("builder/cohorts.py", "joins=[t.join(t.subquery(d.sequence_t(upto), \"s\"), how=\"CROSS\")]", "COALESCE", "covered"),
    ("builder/cohorts.py", "t.func(\"coalesce\", count, t.lit(-n))", "COALESCE", "covered"),
    ("builder/cohorts.py", "where=t.compare(t.col(\"n\", \"s\", quoted=False), \"<=\",", ANY, "covered"),
    ("builder/cohorts.py", "return self.d.values_upto_t(", "UNION ALL|the one condition", "distinct"),
    # --- the same on the edge
    ("builder/durations.py", "seconds = t.case([(t.or_(t.is_null(before()), t.compare(lo(), \">=\", before()))", ">=", "tie"),
    ("builder/durations.py", "(t.compare(hi(), \">\", before()), t.minus(hi(), before()))", "> to", "tie"),
    ("builder/durations.py", "(t.is_null(own), cap), (t.or_(t.is_null(t.fresh(cap)), t.compare(t.fresh(own), \"<\", t.fresh(cap))), t.fresh(own))", "< to", "tie"),
    ("builder/state_rows.py", "t.case([(t.compare(start(), \"<\", anchor()), t.lit(0))], since(", "< to", "tie"),
    ("calcs_shrunk.py", "t.case([(t.compare(r(), \"<\", t.lit(0)), t.lit(0)), (t.compare(r(), \">\", t.lit(1)), t.lit(1))], r())", "[<>] to", "tie"),
    ("builder/state_running.py", "return t.window(expr, partition=[_col(c, \"y\") for c in group],", "frame's end", "null"),
    ("builder/observed.py", "out.append(t.compare(t.fresh(k), \">\", d.date_t(span[0])))", "> to", "never equal"),
    ("builder/samples.py", "return t.compare(hashed, \"<\", t.lit(cut if own is None", "< to", "never equal"),
    # --- thresholds of computed floats
    ("builder/samples.py", "t.compare(prod(p2, t.lit(FLAT)), \"<=\", t.fresh(squares))", "<= to", "float"),
    ("builder/samples.py", "t.compare(prod(n, p2, p2, p2), \">=\", prod(t.lit(COCHRAN), big, p3, p3))", ">= to", "float"),
    ("calcs_simple.py", "t.compare(line, \"<=\", t.lit(MAX_LOG))", ANY, "float"),
    ("calcs_season.py", "flat = t.compare(_col(\"whole\"), \"<=\"", "<= to", "float"),
    ("calcs_auto.py", "t.compare(mae(), \"<\", t.times(_worst(), scale()))", "< to", "float"),
    ("survival_tail.py", "t.lit(-700)", "[<>]=? to", "float"),
    ("survival_tail.py", "t.lit(0.693147181)", "<= to", "float"),
    ("survival_tail.py", "t.lit(1.0001)", "<= to", "float"),
)


def why(place: str) -> str | None:
    """The kind of reason nothing can change at the place (its module, its function, its line of code, what is done there), or None."""
    code, done = place.rsplit(" | ", 1)
    module = code.split(" ", 1)[0]
    return next((kind for m, text, what, kind in EXPLAINED if m == module and text in code and re.search(what, done)), None)


def lost(package: Path) -> list[tuple[str, str]]:
    """The entries whose line of code is there no more: the code is read again, then the entry names the new line or goes."""
    return [(m, text) for m, text, _, _ in EXPLAINED if not any(text in line for line in (package / m).read_text(encoding="utf-8").splitlines())]

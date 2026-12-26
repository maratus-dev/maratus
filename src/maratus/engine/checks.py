"""The model and its numbers checked against the database: check, controls, examples, invariants, contracts."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .._version import __version__
from ..check import Report, check_model, rollup_notes
from ..compiler import compile_query
from ..contracts import Contracts, Source, run_contracts
from ..errors import QueryError
from ..features_saved import compile_body
from ..formula import fill_tables
from ..golden import examples, variants
from ..invariants import invariants
from ..reconcile import Outcome, Reconciliation, Target, chosen, outcomes, reconcile
from ..request import parse, values_only
from ..request_periods import asks_data
from .answers import Answers

if TYPE_CHECKING:
    from . import Engine


class Checks(Answers):
    """Checks of a model on a database."""

    def check(self, con: Any = None) -> Report:
        """The model against the real tables: columns it reads exist, expressions bind, keys are unique (problems);
        references without a row in the joined table (notes). Reads every fact once to count those. With rollups, the
        notes also say which of them the saved requests and controls read, and why the others are not read."""
        report = check_model(self.model, lambda sql: self._rows(sql, con, quiet=True), self._rel, self.dialect.finish, self.dialect)
        built = self.built(con)
        more = rollup_notes(self.model, lambda q: compile_body(self.model, q, self.tables, self.dialect, built or {},
                                                              self.profile.repeats() if self.profile is not None else None))
        return Report(report.problems, (*report.notes, *more))

    def reconcile(self, con: Any = None, only: str | Sequence[str] | None = None, reference: Engine | None = None) -> Reconciliation:
        """Run the model's controls: each request and its hand-written query on this database, rows compared.
        `only`: the controls whose name contains this text (or one of these texts). `reference`: a DuckDB engine (its
        connection and tables) the hand-written queries run on, in the DuckDB SQL they are written in, while the
        requests run here: the queries check the engine on PostgreSQL or ClickHouse without being translated."""
        if reference is None:
            controls = [c for c in self.model.controls.values() if chosen(c.name, only)]
            return reconcile(controls, lambda q: self.compile(q, con), lambda sql: self._rows(sql, con),
                             lambda c: self.dialect.finish(fill_tables(c.sql or "", self._rel)), variants=lambda q: variants(self._picked(q), q))
        return Reconciliation(tuple(o for _, o in reference.reconcile_on({self.dialect.name: (cast("Engine", self), con)}, only)))

    def reconcile_on(self, targets: dict[str, tuple[Engine, Any]], only: str | Sequence[str] | None = None) -> Iterator[tuple[str, Outcome]]:
        """The model's controls with this engine (DuckDB) as the reference: each hand-written query runs once here, and
        each request on every target, name -> (engine of that database, its connection); (name, outcome) as each is known."""
        if self.dialect.name != "duckdb":
            raise ValueError(f"the reference runs the controls' queries as they are written, in DuckDB's SQL, not on {self.dialect.name}")
        controls = [c for c in self.model.controls.values() if chosen(c.name, only)]
        return outcomes(controls, [e._target(name, c) for name, (e, c) in targets.items()], lambda sql: self._rows(sql),
                        lambda c: fill_tables(c.sql or "", self._rel), lambda q: variants(self._picked(q), q))

    def examples(self, con: Any = None, search: str | None = None, passed: dict[str, bool] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
        """Worked requests for an assistant: the controls whose rows the engine gives on this database (run now, or
        `passed`: their outcomes known already) and the saved requests whose compile empties no measure, each with its
        question, request and how it was checked; `search` keeps those that name the text. With notes (docs/design/nearest.md)."""
        if passed is None:
            passed = {o.name: o.ok for o in self.reconcile(con).outcomes}
        return examples(self.model, passed, lambda q: self.compile(q, con), search)

    def _target(self, name: str, con: Any) -> Target:
        """This engine on a connection, as a database controls run on."""
        return Target(name, lambda q: self.compile(q, con), lambda sql: self._rows(sql, con))

    def invariants(self, con: Any = None, request: dict[str, Any] | None = None, only: str | Sequence[str] | None = None,
                   measures: Sequence[str] | None = None, sample: int | None = None) -> Reconciliation:
        """Checks generated from the model, with no SQL written by hand: an additive measure's groups add up to its
        total, months to their days, a derived measure (with each modifier) to its formula over its measures asked on
        their own. `request`: keys added to every request (period, as_of, filters); `only`: the checks whose name
        contains this text (or one of these texts); `measures`: only these measures are checked; `sample`: "total =
        groups" by at most this many of the model's dimensions, spread over them. Each check is two requests on this database."""
        _one_day(request)
        on = self._picked(request)                # the values as computed: rounded ones do not add up
        return invariants(on, lambda q: self.compile(values_only(parse(on, q)), con), lambda sql: self._rows(sql, con), self.dialect.finish, request, only,
                          lambda model, q: compile_query(model, values_only(parse(model, q)), self.tables, self.dialect), measures, sample)

    def contracts(self, con: Any = None, request: dict[str, Any] | None = None,
                  previous: dict[str, Any] | str | Path | Sequence[dict[str, Any] | str | Path] | None = None,
                  only: str | Sequence[str] | None = None, measures: Sequence[str] | None = None, sample: int | None = None,
                  budget: float | None = None, today: dt.date | None = None, shown: int = 10, now: dt.datetime | None = None) -> Contracts:
        """The contracts of the model on this database (docs/design/contracts.md), for a run on a schedule: the keys of
        its tables are unique, references find their rows, no row is dated in the future, the days a previous run
        reported are unchanged, and the invariants hold; a fact's freshness (its `freshness`) and its volume of rows by
        day against thresholds learnt from the previous reports; each with a status (pass, warn, fail, error, skipped), its
        numbers and its time, and for a failure the measures and cells it changes, the rows behind them and a diagnosis.
        `request`: `period` (the days checked: the facts' rows dated in it, the invariants asked in it) and `as_of`.
        `previous`: the last run's report (`report.to_dict()`, or the path of its JSON; a path not there yet is a first
        run), or several (the newest compared, all of them the volumes' history). `only`: the contracts whose name contains this text (or one of these); `measures`: only these measures;
        `sample`: "total = groups" by at most this many dimensions; `budget`: seconds, after which the contracts not
        started are skipped; `today`: the day rows after which are in the future (today in the model's zone);
        `shown`: cells and rows kept per contract; `now`: the moment of the run (the age of the latest rows; now when
        absent). `report.ok` is False when one fails or cannot run."""
        _one_day(request)
        source = Source(self.model, self.tables, self.dialect, lambda sql: self._rows(sql, con), self.built(con))
        return run_contracts(source, request, previous, only, measures, sample, budget, today, shown, __version__, now)


def _one_day(request: dict[str, Any] | None) -> None:
    if asks_data(request):
        raise QueryError("as_of: data is the last day of the data each request reads, and the checks compare requests that read different facts: "
                         "give the date")

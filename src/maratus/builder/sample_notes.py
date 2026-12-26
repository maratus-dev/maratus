"""The notes of a sampled answer (SAMPLED, NOT_ESTIMATED): how the entities were drawn and how each measure was read."""
from __future__ import annotations

from ..model import Model, SampleKey, Whole
from ..notes import Note
from ..request import FEW
from ..resolve import Inst
from ..sample_spec import ALIKE, Sampling
from ..sketches import UNCUT
from .samples import COCHRAN, FEW_ENTITIES, has_interval, sample_kind, threshold


def whole_words(whole: Whole, stored: bool = False) -> str:
    """The entities a sample keeps whole, in words (`stored`: sized over every day, not the request's period)."""
    size = f"above the {whole.above_quantile * 100:g} % quantile of the entities' own" if whole.above_quantile is not None else f"above {whole.above_value:g}"
    return f"the entities whose {whole.measure} {'up to the day it is as of' if stored else 'in the period'} is {size}"


def sample_notes(model: Model, q_sample: float, named: list[tuple[str, list[Inst], bool, bool]], entity: str, noise: bool = False,
                 replicates: bool = False, sampling: Sampling = ALIKE, own: SampleKey | None = None) -> list[Note]:
    """The notes of a sampled answer: (measure as requested, its instances, whether it is one instance, whether it holds a
    calculation over the answer's rows) of each measure. With `intervals` (`noise`) the note NOISE says which measures
    have one, the sample's error in it; this one says only how each is estimated, and how is_few_sampled judges the
    delta method's intervals (`bootstrap`: the bootstrap's, not judged)."""
    whole_by = sampling.whole
    scaled: list[str] = []
    ranged: list[str] = []
    kept: list[str] = []
    calcs: list[str] = []
    whole: list[str] = []
    empty: list[str] = []
    for name, insts, one, calc in named:
        kinds = {sample_kind(model, i, whole_by is not None) for i in insts}
        if "none" in kinds:
            empty.append(name)
        elif kinds <= {"whole"}:
            if not any(i.measure.endswith(UNCUT) for i in insts):      # (else read in full from a sketch: the note APPROXIMATE)
                whole.append(name)
        elif one and kinds == {"scaled"}:
            (ranged if has_interval(model, insts[0]) else scaled).append(name)
        elif calc:
            calcs.append(name)
        else:
            kept.append(name)
    f, aim = q_sample, sampling.error
    size = f"{f * 100:g} % of the entities" if aim is None else "the entities, its fraction in the column sample_fraction"
    by = f"1 / {f:g}" if aim is None else "1 / sample_fraction"
    drawn = (f"those whose key's {'md5' if own is None else own.function + ' (the tables are stored by it: SAMPLE BY)'} falls in the first "
             f"{f'{f:g}' if aim is None else 'part'} ")
    parts = [(f"an estimate from a sample of {size} ({entity}: {drawn}"
              f"of its range, each with all of its rows; rows without an entity, or of one {entity} does not have, are left out)")]
    if aim is not None:
        parts.append(f"the fraction is the smallest of the usual ones that a pilot of {f * 100:g} % of the entities says keeps the 95 % interval of the sample's "
                     f"error within {aim * 100:g} % of the value in every row of the breakdown, 1 (every entity, exact) where the pilot holds too few "
                     f"entities of a row to say; the pilot is itself an estimate: the interval in the row is what was reached")
    if whole_by is not None:
        parts.append(f"{whole_words(whole_by, sampling.name is not None)}: all of them are read, each weighing 1, and only the others are scaled")
    if own is not None:
        parts.append("another sample of the entities than on a database that draws it by md5: the same request there gives another estimate")
    if noise:          # the intervals are those of `intervals` (the note NOISE), not the sample's own
        ranged, scaled = [], [*ranged, *scaled]
    if ranged:
        parts.append(f"{', '.join(ranged)}: scaled by {by}, with a 95 % interval from the entities' own totals (columns __low, __high)")
    if scaled and noise:
        parts.append(f"{', '.join(scaled)}: scaled by {by}")
    elif scaled:
        parts.append(f"{', '.join(scaled)}: scaled by {by}, no interval (a window, a state, a funnel's step or a nested measure: "
                     "`intervals: true` gives one)")
    if kept:
        parts.append(f"{', '.join(kept)}: " + ("read from the sample as it is, not scaled" if whole_by is None else
                     "from the sums and the counts so weighed (a minimum, a maximum: of the rows read)") + ("" if noise else ", no interval (an average, a ratio, a quantile, "
                     "a minimum or a maximum: `intervals: true` gives one to an average and a ratio)"))
    if calcs:
        parts.append(f"{', '.join(calcs)}: calculated over the answer's rows from the values of its measures as the sample gives them (scaled "
                     f"where they are sums or counts), no interval (the bounds of a forecast are its line's, without the sample's error)")
    if whole:
        parts.append(f"{', '.join(whole)}: read in full, exact (no entity to sample)")
    if noise and replicates:
        parts.append(f"{FEW}: empty (the bootstrap's intervals are its replicates' order statistics, not judged)")
    elif noise and threshold(f) is None:
        parts.append(f"{FEW}: false (every entity is read: the answer is exact)")
    elif noise:
        parts.append(f"{FEW}: true in a row where one of the measures with an interval by the delta method has fewer than {FEW_ENTITIES} sampled "
                     f"entities with a value in its cell, or fewer than {COCHRAN} g1^2 of them (Cochran's rule, g1 the skewness of their linearised "
                     f"values pooled over the answer's rows): its interval may hold the truth far less often than 95 %; empty where none is judged "
                     f"(one whose parts keep different keys, @total, is not)")
    elif not ranged:
        parts.append(f"{FEW}: empty (no measure has the sample's own interval)")
    elif threshold(f) is None:
        parts.append(f"{FEW}: false (every entity is read: the answer is exact)")
    else:
        parts.append(f"{FEW}: true in a row where one of {', '.join(ranged)} has fewer than {FEW_ENTITIES} sampled entities with a total other "
                     f"than 0 in its cell, or fewer than {COCHRAN} g1^2 of them (Cochran's rule, g1 the skewness of their totals pooled over the answer's rows): its interval "
                     f"may hold the truth far less often than 95 %")
    notes = [Note("SAMPLED", "; ".join(parts))]
    if empty:
        notes.append(Note("NOT_ESTIMATED", f"{', '.join(empty)}: empty, a sample of entities cannot estimate it (a distinct count of other values than "
                                           f"the entity, a count of groups of another dimension"
                                           + ("" if whole_by is None else "; with entities kept whole, whose rows weigh differently: a quantile, a standard "
                                              "deviation, a nested measure per a dimension other than a sum") + "): ask without `sample`"))
    return notes

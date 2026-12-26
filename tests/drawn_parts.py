"""A drawn test in parts: xdist runs the parts on several workers at once, so a part must be short, or the end of a run waits
for one test (22 Dec 2026: parts of 140-165 s; the last six minutes of a full run kept one core of eight busy)."""
import os

import hypothesis.core
from hypothesis import HealthCheck, example, given, seed, settings

PROFILES = {"quick": 20, "full": 150, "nightly": 2000}      # requests a test draws: quick while iterating, full before a merge, nightly
EXAMPLES = int(os.environ.get("DIFFTEST_EXAMPLES", PROFILES[os.environ.get("DIFFTEST", "full")]))
PART = 15                       # requests a part checks in the full profile: 15 requests take 5 to 80 s
CHECKS = [HealthCheck.too_slow, HealthCheck.function_scoped_fixture, HealthCheck.filter_too_much]


def parts(examples: int, cases: int = 0) -> int:
    """How many parts a test of so many drawn requests and written cases has: at least five, at most forty (the nightly
    profile draws thousands). The cases count: one test has 242 of them, run in the quick profile too."""
    wanted = int(os.environ.get("DIFFTEST_SHARDS", min(max(5, (examples + cases) // PART), 40)))
    return max(1, min(wanted, examples))


def run_part(run, name: str, strategy, cases: list, examples: int, shard: int, shards: int, *fixtures) -> None:
    """Part `shard` of `shards` of the test `name`: `run(*fixtures, req)` on its share of `examples` requests drawn from `strategy` and of the
    written `cases`, each checked by one part. With --hypothesis-seed every part has a seed of its own made from it."""
    # its own key in Hypothesis's database of failures: the key hashes the source of `run`, the same in every test and
    # part, so a failure one part found was replayed by all the others (until 10 Dec 2026); Hypothesis tells pytest's
    # parametrized cases apart by this attribute
    run.__qualname__ = f"{name}_{shard}"
    run._hypothesis_internal_add_digest = run.__qualname__.encode()
    check = given(req=strategy)(run)
    for req in reversed(cases[shard::shards]):
        check = example(req=req)(check)
    check = settings(max_examples=examples // shards + (shard < examples % shards), deadline=None, suppress_health_check=CHECKS)(check)
    if hypothesis.core.global_force_seed is not None:
        check = seed(f"{hypothesis.core.global_force_seed}/{shard}")(check)
    check(*fixtures)

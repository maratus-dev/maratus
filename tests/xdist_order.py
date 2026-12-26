"""The order of the tests of a run on several workers. xdist's worksteal cuts the list into as many equal pieces as there are
workers and lets an idle worker take the second half of the longest piece left; a worker never gives away its last two tests.
So the long tests are dealt over the pieces, each at the head of one: in one piece they stood in one worker's queue to the
end of the run (22 Dec 2026). Every worker orders its own list, so the order depends on nothing but the list."""

# Seconds of all the parts of a drawn test, or of a single long test, on DuckDB with 150 requests a test (22 Dec 2026)
SECONDS = {
    "test_engine_agrees_with_reference": 750, "test_windows_around_events_agree_with_reference": 440, "test_bridges_agree_with_reference": 410,
    "test_facts_with_a_watermark_agree_with_reference": 360, "test_min_group_agrees_with_reference": 355, "test_splits_agree_with_reference": 325,
    "test_counts_in_force_agree_with_reference": 320, "test_hours_agree_with_reference": 305, "test_a_spine_agrees_with_reference": 290,
    "test_trims_in_a_comparison_agree_with_reference": 290, "test_point_in_time_of_facts_with_a_watermark_agrees_with_reference": 290,
    "test_samples_agree_with_reference": 280, "test_point_in_time_agrees_with_reference": 250, "test_windows_agree_with_reference": 240,
    "test_approximate_counts_agree_within_their_error": 240, "test_defined_against_reference": 220,
    "test_nested_and_dimensions_from_measures_agree_with_reference": 210, "test_life_steps_agree_with_reference": 200, "test_snapshots_agree_with_reference": 185,
    "test_the_invariants_of_the_shop_model_hold_on_every_database": 80, "test_a_duplicated_key_in_a_dimension_table_breaks_total_equals_groups": 45,
    "test_drawn_requests_engine_old_and_new_agree": 45, "test_every_measure_of_the_model_is_read_or_named": 40,
}
DRAWN = 150                     # a drawn test that is not in the list


def dealt(tests: list[tuple[str, float]], workers: int) -> list[int]:
    """The places of the tests, given as (file, seconds; 0 for a short one), in the order to run them in: `workers` pieces, cut as xdist cuts them. A file's long
    tests stay in one piece while they are under half of a worker's share (its fixtures are made once), else each goes where the least is."""
    sizes = [(len(tests) + i) // workers for i in range(workers)]       # xdist: each next worker gets an equal part of the rest
    pieces: list[list[int]] = [[] for _ in sizes]
    loads = [0.0] * workers
    files: dict[str, list[int]] = {}
    for i, (file, seconds) in enumerate(tests):
        if seconds:
            files.setdefault(file, []).append(i)

    def load(places: list[int]) -> float:
        return sum(tests[i][1] for i in places)

    def put(places: list[int]) -> None:
        room = [w for w in range(workers) if len(pieces[w]) + len(places) <= sizes[w]]
        w = min(room, key=lambda w: (loads[w], w))
        pieces[w] += places
        loads[w] += load(places)

    half = load([i for places in files.values() for i in places]) / workers / 2
    whole = sorted((f for f in files.values() if load(f) <= half and len(f) <= min(sizes) // 2), key=load, reverse=True)
    for places in whole:
        put(places)
    alone = [i for f in files.values() if f not in whole for i in f]
    for i in sorted(alone, key=lambda i: -tests[i][1]):
        put([i])
    short = iter(i for i, (_, seconds) in enumerate(tests) if not seconds)
    return [i for piece, size in zip(pieces, sizes) for i in [*piece, *(next(short) for _ in range(size - len(piece)))]]


PLAIN = 0.35                    # seconds of a test that is not in the list


def part(tests: list[tuple[str, float]], number: int, of: int) -> list[int]:
    """The places of the tests of one part of the suite (`number` from 1 to `of`), each part a run on a machine of its own: every test is in one part. A file's short
    tests stay together (its fixtures are made once), a long test goes alone; the longest first, each to the part that has the least."""
    units: dict[tuple[str, int], list[int]] = {}
    for i, (file, seconds) in enumerate(tests):
        units.setdefault((file, i if seconds else -1), []).append(i)
    weights = {u: sum(tests[i][1] or PLAIN for i in places) for u, places in units.items()}
    loads, mine = [0.0] * of, []
    for u in sorted(units, key=lambda u: (-weights[u], u)):
        k = min(range(of), key=lambda k: (loads[k], k))
        loads[k] += weights[u]
        if k == number - 1:
            mine += units[u]
    return sorted(mine)

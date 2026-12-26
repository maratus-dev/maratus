"""The order of the tests on several workers (xdist_order.py): every test once, the long ones spread over the workers."""
from xdist_order import dealt, part


def test_the_long_tests_are_dealt_over_the_workers():
    # two workers, pieces of 5: file a (30 + 30 s) is over half of a share ((60 + 20 + 0) / 2 / 2 = 20), so its tests are dealt one by one; b stays whole
    tests = [("a", 30), ("a", 30), ("b", 10), ("b", 10), *[("c", 0)] * 6]
    assert dealt(tests, 2) == [2, 3, 1, 4, 5, 0, 6, 7, 8, 9]


def test_every_test_runs_once_whatever_their_number():
    for n in (3, 7, 20, 101):
        for workers in (2, 3, 8):
            tests = [(f"f{i % 4}", (i * 7) % 5) for i in range(n)]
            assert sorted(dealt(tests, workers)) == list(range(n)), (n, workers)


def test_the_parts_of_the_suite_hold_every_test_once():
    tests = [(f"f{i % 7}", (i * 11) % 5) for i in range(200)]
    for of in (1, 2, 4, 9):
        parts = [part(tests, n, of) for n in range(1, of + 1)]
        assert sorted(i for p in parts for i in p) == list(range(200)), of
    # a: three short tests that stay together (1.05 s); b: two long ones, one in each part
    assert [part([("a", 0), ("b", 9), ("a", 0), ("b", 8), ("a", 0)], n, 2) for n in (1, 2)] == [[1], [0, 2, 3, 4]]

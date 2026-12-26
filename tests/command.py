"""The command line for a test that starts it in a process of its own: `python tests/command.py features MODEL ...`.

The time budgets are widened as conftest.py widens them in the process of the tests: on a loaded machine the profile's one
second was spent before it read the keys, and the answer carried KEYS_NOT_CHECKED (21 Dec 2026).
"""
import sys

from maratus import data_profile, nearest
from maratus.__main__ import main

if __name__ == "__main__":
    data_profile.SECONDS = 120.0
    nearest.SECONDS = 60.0
    sys.exit(main())

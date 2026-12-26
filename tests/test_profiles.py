"""The differential tests' profiles: the nightly one draws more requests than the full profile does."""
from __future__ import annotations

from drawn_parts import PROFILES as DIFFERENTIAL
from test_metamorphic import PROFILES as METAMORPHIC


def test_nightly_draws_more_requests_than_full() -> None:
    for profiles in (DIFFERENTIAL, METAMORPHIC):
        assert profiles["nightly"] > profiles["full"]

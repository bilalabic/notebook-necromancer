"""Properties of the harness's own checkers.

These tests need no engine, but they belong to the reports plan: the checkers validate report
documents, so they run once that plan has landed (the harness skips every test until then).
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from . import invariants
from .conftest import E2EEnv
from .probes import skip_reason


@pytest.fixture(scope="module", autouse=True)
def _reports_landed(e2e_env: E2EEnv) -> None:
    reason = skip_reason(("reports",), e2e_env.conn)
    if reason:
        pytest.skip(reason)


VERDICTS = st.sampled_from(
    ["replicated", "partial", "not_replicated", "not_checked", "data_missing"]
)


@given(st.lists(VERDICTS))
def test_data_missing_flags_exactly_replicated_and_partial(verdicts: list[str]) -> None:
    """Covers necro-rules 6 and reports R9.3 for the checker the golden path uses."""
    problems = invariants.data_missing_violations("data_missing", verdicts)
    bad = {v for v in verdicts if v in ("replicated", "partial")}
    assert len(problems) == len(bad)
    assert invariants.data_missing_violations("working", verdicts) == []


@given(st.text(max_size=200), st.text(min_size=8, max_size=40))
def test_find_secrets_reports_location_never_text(text: str, secret: str) -> None:
    """Covers necro-rules 7: a hit is named by location only."""
    found = invariants.find_secrets({"somewhere": text + secret}, [secret])
    assert found
    assert all(secret not in message for message in found)


@given(st.lists(st.sampled_from(["link_check", "running", "verifying", "reported"]), max_size=6))
def test_stage_order_requires_a_subsequence(names: list[str]) -> None:
    """Covers scheduler-events R4: required stages must appear in order."""
    rows = [{"stage": n, "ended_at": 1, "outcome": "completed"} for n in names]
    required = ["link_check", "running", "reported"]
    it = iter(names)
    in_order = all(any(n == want for n in it) for want in required)
    assert (invariants.stage_violations(rows, required) == []) == in_order

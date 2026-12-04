"""Tests for the diagnosis report (synthetic data only)."""

from __future__ import annotations

from datetime import UTC, datetime

from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.repair.diagnosis import diagnosis_finding
from necromancer_worker.repair.types import (
    Attempt,
    FixKind,
    FixSource,
    FixStatus,
    LimitHit,
    Signature,
)

RUN = "run-1"
SIGNATURE = Signature("ModuleNotFoundError", "No module named 'alpha'", "alpha")


def _attempt(
    round_: int, source: FixSource, status: FixStatus | None, reason: str | None = None
) -> Attempt:
    return Attempt(
        run_id=RUN,
        round=round_,
        signature=SIGNATURE,
        package_version=None,
        source=source,
        recipe_id=None,
        fix_kind=FixKind.PACKAGE_VERSION,
        diff="secret-looking diff text",
        changed_lines=round_ + 1,
        bundle_key=f"runs/{RUN}/repair/{round_}.json",
        fix_status=status,
        reject_reason=reason,
        execution_id="e" if status is FixStatus.WORKS_IN_SANDBOX else None,
        refused_tool_calls=(),
        tokens=0,
        explanation="free model text",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_the_finding_names_the_limit_signature_cell_and_every_attempt() -> None:
    """Covers repair-loop R10.5."""
    attempts = [
        _attempt(1, FixSource.RECIPE, FixStatus.FAILED_IN_SANDBOX),
        _attempt(2, FixSource.RULE, FixStatus.WORKS_IN_SANDBOX),
        _attempt(3, FixSource.MODEL, FixStatus.REJECTED_SCIENTIFIC_CELL, "cell c2 changed"),
        _attempt(4, FixSource.MODEL, None, "diff too large"),
    ]
    finding = diagnosis_finding(RUN, LimitHit.ROUNDS, SIGNATURE, "c7", attempts, ())
    assert finding.run_id == RUN
    assert finding.finding_class == "plumbing"
    assert "limit of repair rounds" in finding.what_broke
    assert "c7" in finding.what_broke
    assert "ModuleNotFoundError" in finding.why and "No module named" in finding.why
    assert "4 attempt(s)" in finding.why
    lines = finding.excerpt.splitlines()
    assert len(lines) == 4
    assert "round 1: recipe package-version" in lines[0] and "failed_in_sandbox" in lines[0]
    assert "round 2: rule" in lines[1] and "works_in_sandbox" in lines[1]
    assert "round 3: model" in lines[2] and "rejected_scientific_cell (cell c2 changed)" in lines[2]
    assert "untried (diff too large)" in lines[3]
    assert finding.fix_status is None and finding.after is None


def test_each_limit_is_named() -> None:
    """Covers repair-loop R10.5."""
    expected = {
        LimitHit.ROUNDS: "repair rounds",
        LimitHit.ROUND_TOKENS: "token budget",
        LimitHit.TOTAL_TIME: "total repair time",
    }
    for limit, words in expected.items():
        finding = diagnosis_finding(RUN, limit, SIGNATURE, "c1", [], ())
        assert words in finding.what_broke and words in finding.why


def test_an_install_failure_has_no_cell_and_no_attempt_is_stated() -> None:
    """Covers repair-loop R10.5."""
    finding = diagnosis_finding(RUN, LimitHit.TOTAL_TIME, SIGNATURE, None, [], ())
    assert "the install step" in finding.what_broke
    assert finding.excerpt == "no attempt was made"
    assert "0 attempt(s)" in finding.why


def test_extra_lines_such_as_tied_author_path_candidates_are_listed() -> None:
    """Covers repair-loop R6.4, R10.5."""
    extra = ["candidate data/a/file.csv", "candidate data/b/file.csv"]
    finding = diagnosis_finding(RUN, LimitHit.ROUNDS, SIGNATURE, "c1", [], extra)
    assert finding.excerpt.splitlines()[-2:] == extra


def test_the_report_carries_no_diff_or_model_text() -> None:
    """Covers repair-loop R9.4, R10.5."""
    finding = diagnosis_finding(
        RUN, LimitHit.ROUNDS, SIGNATURE, "c1", [_attempt(1, FixSource.MODEL, None)], ()
    )
    text = " ".join([finding.what_broke, finding.why, finding.excerpt, finding.log_location])
    assert "secret-looking" not in text and "free model text" not in text


@given(
    st.lists(
        st.tuples(st.sampled_from(list(FixSource)), st.sampled_from([*FixStatus, None])),
        max_size=6,
    ),
    st.sampled_from(list(LimitHit)),
)
@settings(max_examples=40, deadline=None)
def test_a_fix_is_called_working_only_with_the_working_status(
    items: list[tuple[FixSource, FixStatus | None]], limit: LimitHit
) -> None:
    """Covers repair-loop R9.4."""
    attempts = [_attempt(i + 1, source, status) for i, (source, status) in enumerate(items)]
    finding = diagnosis_finding(RUN, limit, SIGNATURE, "c1", attempts, ())
    lines = finding.excerpt.splitlines() if attempts else []
    assert len(lines) == len(attempts)
    for line, attempt in zip(lines, attempts, strict=True):
        status = attempt.fix_status.value if attempt.fix_status else "untried"
        assert line.endswith(status)
        assert ("works_in_sandbox" in line) == (attempt.fix_status is FixStatus.WORKS_IN_SANDBOX)

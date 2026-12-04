"""Tests for the data and external-service rules. Covers repair-loop R6.3, R6.8, R12.1-R12.4.

All URLs, file names, hosts, addresses and sources are synthetic.
"""

from __future__ import annotations

import dataclasses
import logging
import string
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, StageContext
from necromancer_worker.repair.breakage import BreakageKind
from necromancer_worker.repair.ports import (
    ArtifactRef,
    LinkState,
    PredownloadOutcome,
    PredownloadStatus,
    RecoveryResult,
    RecoveryStatus,
)
from necromancer_worker.repair.rules_data import (
    COULD_NOT_CHECK_TEXT,
    DataAction,
    DataDecision,
    data_rules,
)
from necromancer_worker.repair.testing import FakeRecoveryChecker, FakeTrialRunner
from necromancer_worker.repair.types import FailingStep, OutcomeKind, ReasonCode

FUZZ = settings(max_examples=300, deadline=None)
RUN = "run-1"
PAPER = "paper-1"
NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)

STATES: tuple[LinkState, ...] = ("alive", "dead", "could_not_check")
RECOVERIES: tuple[RecoveryStatus | None, ...] = (
    None,
    "recovered",
    "not_found",
    "no_archive_source",
    "could_not_check",
)
PREDOWNLOADS: tuple[PredownloadStatus, ...] = ("downloaded", "not_available", "could_not_check")
DATA_KINDS = (BreakageKind.DEAD_DATA_LINK, BreakageKind.EXTERNAL_SERVICE)
OTHER_KINDS = tuple(kind for kind in BreakageKind if kind not in DATA_KINDS)

names = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=1, max_size=10)
hosts = names.map(lambda label: f"{label}.example.test")
addresses = names.map(lambda label: f"https://archive.example.test/{label}/copy.csv")
sources = st.none() | names.map(lambda label: f"source-{label}")


def _ctx() -> StageContext:
    return StageContext(
        run_id=RUN,
        paper_id=PAPER,
        job_id="job-1",
        stage="repairing",
        confidential=False,
        requested_level=1,
        settings=WorkerSettings(
            environment="test",
            log_level="INFO",
            cache_dir=Path(".cache/test"),
            http_timeout_s=10.0,
            db_statement_timeout_ms=1000,
            blob_stores={},
        ),
        clock=FakeClock(NOW),
        logger=logging.getLogger("test"),
        blobs={},
    )


def _step(url: str | None, error_type: str = "HTTPError") -> FailingStep:
    message = "request failed" if url is None else f"request failed (url: {url})"
    return FailingStep(
        kind="cell",
        cell_id="c1",
        error_type=error_type,
        message=message,
        traceback="",
        level=1,
    )


def _artifact(url: str, kind: str = "data") -> ArtifactRef:
    return ArtifactRef(artifact_id="art-1", paper_id=PAPER, url=url, kind=kind)


class Rig:
    """The rules wired to the fake recovery checker and the fake trial runner."""

    def __init__(
        self,
        url: str | None,
        result: RecoveryResult | Exception | None,
        *,
        predownload: PredownloadOutcome | None = None,
        known: bool = True,
        kind: str = "data",
    ) -> None:
        self.url = url
        self.recovery = FakeRecoveryChecker()
        self.trials = FakeTrialRunner(default_predownload=predownload)
        if url is not None and known:
            self.recovery.add_artifact(_artifact(url, kind))
            if result is not None:
                self.recovery.script("art-1", result)
        self.ctx = _ctx()

    def run(
        self,
        kind: BreakageKind = BreakageKind.DEAD_DATA_LINK,
        *,
        retry: bool = False,
        error_type: str = "HTTPError",
    ) -> DataDecision:
        return data_rules(
            kind,
            _step(self.url, error_type),
            self.ctx,
            self.recovery,
            self.trials,
            retry_after_could_not_check=retry,
        )


def _downloaded() -> PredownloadOutcome:
    return PredownloadOutcome(artifact_id="art-1", status="downloaded", data_path="data/x.csv")


def _outcome(status: PredownloadStatus) -> PredownloadOutcome:
    return PredownloadOutcome(
        artifact_id="art-1",
        status=status,
        data_path="data/x.csv" if status == "downloaded" else None,
    )


# ---------------------------------------------------------------- decision table (Hypothesis)


@FUZZ
@given(
    state=st.sampled_from(STATES),
    overall=st.sampled_from(RECOVERIES),
    lost=st.booleans(),
    address=st.none() | addresses,
    source=sources,
    predownload=st.sampled_from(PREDOWNLOADS),
    host=hosts,
    name=names,
    retry=st.booleans(),
)
def test_data_link_decision_table(
    state: LinkState,
    overall: RecoveryStatus | None,
    lost: bool,
    address: str | None,
    source: str | None,
    predownload: PredownloadStatus,
    host: str,
    name: str,
    retry: bool,
) -> None:
    """Covers repair-loop R12.1, R12.4, R6.3: data_missing only for dead with lost."""
    url = f"https://{host}/files/{name}.csv"
    result = RecoveryResult(
        state=state,
        overall_recovery=overall,
        lost=lost,
        address=address,
        source=source,
        recovery_ref="ref-1",
    )
    rig = Rig(url, result, predownload=_outcome(predownload))

    decision = rig.run(retry=retry)

    could_not_check = state == "could_not_check" or overall == "could_not_check"
    expect_missing = state == "dead" and lost and not could_not_check
    assert (decision.action is DataAction.DATA_MISSING) == expect_missing
    assert (decision.outcome is OutcomeKind.DATA_MISSING) == expect_missing
    if could_not_check:
        assert decision.action is DataAction.NETWORK_EXTERNAL
        assert decision.error_class is ErrorClass.NETWORK_EXTERNAL
        assert COULD_NOT_CHECK_TEXT in decision.message
        assert rig.trials.calls == ()
    if expect_missing:
        assert decision.reason_code is ReasonCode.DATA_UNAVAILABLE
        assert decision.finding is not None
        assert decision.finding.finding_class == "data_missing"
        assert decision.finding.data_file == f"{name}.csv"
        assert url in decision.finding.what_broke
        assert decision.finding.address is None
        assert rig.trials.calls == ()

    # the link check ran once, with force_fresh exactly when this is a retry (R10.5 of link-pulse)
    assert [(call.artifact.url, call.force_fresh) for call in rig.recovery.calls] == [(url, retry)]


@FUZZ
@given(
    state=st.sampled_from(STATES),
    overall=st.sampled_from(RECOVERIES),
    lost=st.booleans(),
    address=st.none() | addresses,
    source=sources,
    predownload=st.sampled_from(PREDOWNLOADS),
    kind=st.sampled_from(DATA_KINDS),
    name=names,
    host=hosts,
)
def test_no_rule_uses_a_data_source_other_than_the_recovered_original(
    state: LinkState,
    overall: RecoveryStatus | None,
    lost: bool,
    address: str | None,
    source: str | None,
    predownload: PredownloadStatus,
    kind: BreakageKind,
    name: str,
    host: str,
) -> None:
    """Covers repair-loop R12.2, R12.3: only a recovered copy of the original URL is ever named.

    Whatever link-pulse answers, a decision names an address only when the link is dead with a
    recovered copy and code-pulse pre-downloaded exactly that artifact; the address and source
    are link-pulse's, unchanged. Nothing else is requested from the trial runner and no decision
    carries an edit, a file or a data value.
    """
    url = f"https://{host}/files/{name}.csv"
    result = RecoveryResult(
        state=state,
        overall_recovery=overall,
        lost=lost,
        address=address,
        source=source,
        recovery_ref="ref-1",
    )
    rig = Rig(url, result, predownload=_outcome(predownload))

    decision = rig.run(kind)

    named = {
        value
        for value in (
            decision.address,
            decision.source,
            decision.finding.address if decision.finding else None,
            decision.finding.source if decision.finding else None,
            decision.finding.after if decision.finding else None,
        )
        if value is not None
    }
    recovered = (
        kind is BreakageKind.DEAD_DATA_LINK
        and state == "dead"
        and overall == "recovered"
        and not lost
        and address is not None
        and predownload == "downloaded"
    )
    if decision.action is DataAction.RETRY:
        assert recovered
        assert decision.address == address
        assert decision.source == source
        assert decision.finding is not None
        assert decision.finding.address == address
        assert decision.finding.source == source
        assert decision.finding.before == url
        assert decision.finding.after == address
        assert decision.finding.fix_status is None
        assert [call.method for call in rig.trials.calls] == ["request_predownload"]
        assert [call.artifact_id for call in rig.trials.calls] == ["art-1"]
    else:
        assert not recovered
        assert not named
        assert decision.address is None and decision.source is None
        assert all(call.method == "request_predownload" for call in rig.trials.calls)
        if state != "dead" or overall != "recovered":
            assert rig.trials.calls == ()
    # the decision has no field that could hold a fix, a file or data
    assert {field.name for field in dataclasses.fields(decision)} == {
        "action",
        "outcome",
        "reason_code",
        "error_class",
        "finding",
        "artifact_id",
        "address",
        "source",
        "message",
    }


@FUZZ
@given(
    state=st.sampled_from(STATES),
    overall=st.sampled_from(RECOVERIES),
    lost=st.booleans(),
    address=st.none() | addresses,
    host=hosts,
    known=st.booleans(),
)
def test_service_is_never_data_missing_and_never_pre_downloaded(
    state: LinkState,
    overall: RecoveryStatus | None,
    lost: bool,
    address: str | None,
    host: str,
    known: bool,
) -> None:
    """Covers repair-loop R6.8, R12.2: a dead service is unrepairable, never missing data."""
    url = f"https://{host}/api/v1/items"
    result = RecoveryResult(
        state=state, overall_recovery=overall, lost=lost, address=address, source=None
    )
    rig = Rig(url, result, known=known)
    if not known:
        # not one of the paper's artifacts: the rule checks the service host itself
        rig.recovery = FakeRecoveryChecker(default=result)

    decision = rig.run(BreakageKind.EXTERNAL_SERVICE, error_type="ConnectionError")

    assert decision.action is not DataAction.DATA_MISSING
    assert decision.action is not DataAction.RETRY
    assert rig.trials.calls == ()
    could_not_check = state == "could_not_check" or overall == "could_not_check"
    if could_not_check:
        assert decision.action is DataAction.NETWORK_EXTERNAL
        assert COULD_NOT_CHECK_TEXT in decision.message
    elif state == "dead":
        assert decision.action is DataAction.UNREPAIRABLE
        assert decision.outcome is OutcomeKind.UNREPAIRABLE
        assert decision.reason_code is ReasonCode.EXTERNAL_SERVICE_DISCONTINUED
        assert decision.finding is not None
        assert decision.finding.finding_class == "unrepairable"
        assert host in decision.finding.what_broke
        assert decision.finding.data_file is None
    else:
        assert decision.action is DataAction.NO_FIX
        assert decision.finding is not None
        assert "network" in decision.finding.why


# ---------------------------------------------------------------- single cases


def test_lost_data_names_the_file_and_where_recovery_was_searched() -> None:
    """Covers repair-loop R12.1: the finding names the file and the recovery that was tried."""
    url = "https://data.example.test/files/cohort%20table.csv"
    rig = Rig(
        url,
        RecoveryResult(state="dead", overall_recovery="not_found", lost=True, recovery_ref="ref-9"),
    )

    decision = rig.run()

    assert decision.action is DataAction.DATA_MISSING
    assert decision.outcome is OutcomeKind.DATA_MISSING
    assert decision.reason_code is ReasonCode.DATA_UNAVAILABLE
    finding = decision.finding
    assert finding is not None
    assert finding.data_file == "cohort table.csv"
    assert finding.finding_class == "data_missing"
    assert finding.priority == "high"
    assert "archive source" in finding.why
    assert "No data was created or substituted" in finding.why
    assert finding.log_location == "link check ref-9"
    assert rig.trials.calls == ()


def test_no_archive_source_is_lost_and_says_so() -> None:
    """Covers repair-loop R12.1: ``no_archive_source`` with lost is reported as lost."""
    rig = Rig(
        "https://data.example.test/a/table.csv",
        RecoveryResult(state="dead", overall_recovery="no_archive_source", lost=True),
    )

    decision = rig.run()

    assert decision.action is DataAction.DATA_MISSING
    assert decision.finding is not None
    assert "no archive source applies" in decision.finding.why


def test_recovered_copy_is_pre_downloaded_and_recorded_on_the_finding() -> None:
    """Covers repair-loop R6.3, R12.3: pre-download of the recorded address, then retry."""
    url = "https://data.example.test/a/table.csv"
    address = "https://archive.example.test/20200101/data.example.test/a/table.csv"
    rig = Rig(
        url,
        RecoveryResult(
            state="dead",
            overall_recovery="recovered",
            lost=False,
            address=address,
            source="source-a",
            recovery_ref="ref-2",
        ),
        predownload=_downloaded(),
    )

    decision = rig.run()

    assert decision.action is DataAction.RETRY
    assert decision.outcome is None and decision.error_class is None
    assert (decision.address, decision.source) == (address, "source-a")
    finding = decision.finding
    assert finding is not None
    assert finding.finding_class == "plumbing"
    assert (finding.address, finding.source) == (address, "source-a")
    assert (finding.before, finding.after) == (url, address)
    assert finding.data_file == "table.csv"
    assert finding.fix_status is None
    assert [(call.method, call.run_id, call.artifact_id) for call in rig.trials.calls] == [
        ("request_predownload", RUN, "art-1")
    ]


def test_recovered_without_an_address_is_not_retried() -> None:
    """Covers repair-loop R12.2: a recovered result with no address names nothing to fetch."""
    rig = Rig(
        "https://data.example.test/a/table.csv",
        RecoveryResult(state="dead", overall_recovery="recovered", lost=False, address=None),
        predownload=_downloaded(),
    )

    decision = rig.run()

    assert decision.action is DataAction.NO_FIX
    assert rig.trials.calls == ()
    assert decision.finding is not None


@pytest.mark.parametrize("status", ["not_available", "could_not_check"])
def test_failed_predownload_never_becomes_lost(status: PredownloadStatus) -> None:
    """Covers repair-loop R12.4: a pre-download that did not happen is not "lost"."""
    rig = Rig(
        "https://data.example.test/a/table.csv",
        RecoveryResult(
            state="dead", overall_recovery="recovered", lost=False, address="https://a.test/x.csv"
        ),
        predownload=_outcome(status),
    )

    decision = rig.run()

    assert decision.action is not DataAction.DATA_MISSING
    assert decision.action is not DataAction.RETRY
    if status == "could_not_check":
        assert decision.action is DataAction.NETWORK_EXTERNAL
        assert COULD_NOT_CHECK_TEXT in decision.message
    else:
        assert decision.action is DataAction.NO_FIX
        assert decision.finding is not None
        assert "https://a.test/x.csv" in decision.finding.why


def test_alive_link_says_the_data_needs_network() -> None:
    """Covers repair-loop R6.3: an alive link is a finding, not a fix and not lost data."""
    rig = Rig(
        "https://data.example.test/a/table.csv",
        RecoveryResult(state="alive", overall_recovery=None, lost=False),
    )

    decision = rig.run()

    assert decision.action is DataAction.NO_FIX
    assert decision.finding is not None
    assert "network access" in decision.finding.why
    assert rig.trials.calls == ()


def test_url_that_is_not_a_paper_artifact_is_not_checked_and_not_lost() -> None:
    """Covers repair-loop R12.1: no link check, so no "lost" claim."""
    rig = Rig("https://data.example.test/a/table.csv", None, known=False)

    decision = rig.run()

    assert decision.action is DataAction.NO_FIX
    assert decision.finding is not None
    assert "not one of the paper's published artifacts" in decision.finding.why
    assert rig.recovery.calls == []
    assert rig.trials.calls == ()


def test_error_without_a_url_checks_nothing() -> None:
    """Covers repair-loop R12.1: with no URL the rules ask nothing and claim nothing."""
    for kind in DATA_KINDS:
        rig = Rig(None, None)
        decision = rig.run(kind)
        assert decision.action is DataAction.NO_FIX
        assert decision.finding is not None
        assert rig.recovery.calls == []
        assert rig.trials.calls == ()


def test_data_url_is_picked_over_other_urls_in_the_error() -> None:
    """Covers repair-loop R6.3: the URL with a data extension is the one that is checked."""
    data_url = "https://data.example.test/a/table.csv"
    other = "https://docs.example.test/help"
    step = FailingStep(
        kind="cell",
        cell_id="c1",
        error_type="HTTPError",
        message=f"HTTP Error 404 for {other}",
        traceback=f"urlopen({data_url})",
        level=1,
    )
    recovery = FakeRecoveryChecker(
        default=RecoveryResult(state="alive", overall_recovery=None, lost=False)
    )
    recovery.add_artifact(_artifact(data_url))
    trials = FakeTrialRunner()

    decision = data_rules(BreakageKind.DEAD_DATA_LINK, step, _ctx(), recovery, trials)

    assert decision.action is DataAction.NO_FIX
    assert [call.artifact.url for call in recovery.calls] == [data_url]


def test_retry_after_could_not_check_forces_a_fresh_check() -> None:
    """Covers repair-loop R12.4: the retry after could_not_check bypasses cached answers."""
    url = "https://data.example.test/a/table.csv"
    result = RecoveryResult(state="could_not_check", overall_recovery=None, lost=False)
    first = Rig(url, result)
    second = Rig(url, result)

    first_decision = first.run(retry=False)
    second_decision = second.run(retry=True)

    assert first_decision.action is DataAction.NETWORK_EXTERNAL
    assert second_decision.action is DataAction.NETWORK_EXTERNAL
    assert [call.force_fresh for call in first.recovery.calls] == [False]
    assert [call.force_fresh for call in second.recovery.calls] == [True]


@pytest.mark.parametrize("kind", OTHER_KINDS)
def test_other_kinds_are_not_applicable_and_ask_nothing(kind: BreakageKind) -> None:
    """Covers repair-loop R6.3: the rules answer only for data links and services."""
    rig = Rig("https://data.example.test/a/table.csv", None)

    decision = rig.run(kind)

    assert decision == DataDecision(action=DataAction.NOT_APPLICABLE)
    assert rig.recovery.calls == []
    assert rig.trials.calls == ()


def test_outage_of_the_recovery_checker_is_not_swallowed() -> None:
    """Covers repair-loop R12.4: a checker failure propagates and never becomes a decision."""
    rig = Rig("https://data.example.test/a/table.csv", RuntimeError("checker down"))

    with pytest.raises(RuntimeError, match="checker down"):
        rig.run()


def test_decision_refuses_an_inconsistent_stage_result() -> None:
    """Covers repair-loop R12.1: data_missing needs its reason code and a finding."""
    with pytest.raises(ValueError, match="inconsistent"):
        DataDecision(action=DataAction.DATA_MISSING, outcome=OutcomeKind.DATA_MISSING)
    with pytest.raises(ValueError, match="inconsistent"):
        DataDecision(action=DataAction.RETRY, outcome=OutcomeKind.DATA_MISSING)
    with pytest.raises(ValueError, match="names the file"):
        DataDecision(
            action=DataAction.DATA_MISSING,
            outcome=OutcomeKind.DATA_MISSING,
            reason_code=ReasonCode.DATA_UNAVAILABLE,
        )

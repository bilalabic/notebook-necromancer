"""Tests for the pure report builder. Covers reports R1, R17, R18."""

from __future__ import annotations

import json
import string
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from necromancer_worker.reports.badge import BADGE_ISSUER
from necromancer_worker.reports.builder import (
    CHANGES_TEXT_PATH,
    BuiltReport,
    ReportBuildError,
    build_report,
    report_id_for,
    resurrection_spec_id_for,
)
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.diff import diff, finding_key
from necromancer_worker.reports.findings import to_mapping
from necromancer_worker.reports.labels import PUBLIC_LABELS
from necromancer_worker.reports.resurrection import NO_REPAIRS_TEXT
from necromancer_worker.reports.schema import validate_report
from necromancer_worker.reports.sections import FIRST_REPORT_TEXT
from necromancer_worker.reports.types import (
    CardStage,
    ClaimResultView,
    EnvironmentView,
    FindingCard,
    FixStatus,
    LinkState,
    LinkView,
    OverallStatus,
    PaperView,
    Priority,
    ReportInputs,
    RunOutcome,
    RunType,
    RunView,
    StoredReport,
)

RUN = str(uuid.UUID(int=11))
PAPER = str(uuid.UUID(int=12))
WHEN = datetime(2030, 1, 2, 3, 4, tzinfo=UTC)
LATER = datetime(2030, 2, 3, 4, 5, tzinfo=UTC)
SETTINGS = ReportsSettings()
TOKEN = "ghp_" + "aB3dE5gH7j" * 4


def _run(
    outcome: RunOutcome = RunOutcome.WORKING,
    *,
    run_type: RunType = RunType.CODE_PULSE,
    confidential: bool = False,
    achieved: int | None = 1,
    run_id: str = RUN,
    ended: datetime = WHEN,
) -> RunView:
    return RunView(
        id=run_id,
        paper_id=PAPER,
        type=run_type,
        confidential=confidential,
        requested_level=2,
        outcome=outcome,
        reason_code=None if outcome is RunOutcome.WORKING else "synthetic_reason",
        achieved_level=achieved,
        started_at=WHEN,
        ended_at=ended,
    )


def _card(
    what: str = "import fails",
    *,
    stage: CardStage = CardStage.REPAIRING,
    card_class: str = "plumbing",
    fix_status: FixStatus | None = None,
    why: str = "missing pin",
    url: str | None = None,
    run_id: str = RUN,
    evidence: str | None = None,
) -> FindingCard:
    return FindingCard(
        run_id=run_id,
        stage=stage,
        what_broke=what,
        why=why,
        card_class=cast(Any, card_class),
        priority=Priority.LOW,
        fix_status=fix_status,
        url=url,
        evidence_excerpt=evidence,
        log_location="logs/run/stage.log" if evidence is not None else None,
    )


def _claim(verdict: str = "replicated", text: str = "synthetic claim") -> ClaimResultView:
    return ClaimResultView(
        run_id=RUN,
        claim_id=str(uuid.uuid4()),
        claim=text,
        kind="numeric",
        verdict=verdict,
        reason="compared",
        confidence="measured",
        final_call="measurement",
        run_data_missing=False,
        table_figure="Table 1",
        paper_value=Decimal("1.5"),
        produced_value=Decimal("1.5"),
    )


def _inputs(
    run: RunView | None = None,
    *,
    findings: tuple[FindingCard, ...] = (),
    claims: tuple[ClaimResultView, ...] = (),
    links: tuple[LinkView, ...] = (),
    previous: StoredReport | None = None,
    texts: dict[str, str] | None = None,
) -> ReportInputs:
    return ReportInputs(
        run=run or _run(),
        paper=PaperView(
            id=PAPER,
            title="Synthetic paper",
            identifiers={"doi": "10.0000/synthetic"},
            publication_date=date(2020, 5, 6),
            publication_date_source="journal",
        ),
        links=links,
        findings=findings,
        environment=EnvironmentView(
            python_version="3.11.4",
            packages={"numpy": "1.26.0", "pandas": "2.1.0"},
            install_path="unpinned",
        ),
        claims=claims,
        previous=previous,
        texts=texts or {},
    )


def _stored(built: BuiltReport, run: RunView) -> StoredReport:
    return StoredReport(
        id=built.report_id,
        run_id=run.id,
        paper_id=run.paper_id,
        run_type=run.type,
        schema_version=1,
        report=built.report,
        confidential=run.confidential,
        checked_at=run.ended_at or WHEN,
    )


def _summary(built: BuiltReport) -> dict[str, Any]:
    return cast(dict[str, Any], built.report["summary"])


def test_same_inputs_give_the_same_document() -> None:
    """Covers reports R1.1: no clock, no randomness, no input mutation."""
    inputs = _inputs(
        findings=(_card("b"), _card("a", fix_status=FixStatus.WORKS)),
        claims=(_claim(text="x"), _claim(text="y")),
    )
    first = build_report(inputs, SETTINGS)
    second = build_report(inputs, SETTINGS)
    assert first == second
    assert json.dumps(first.report, sort_keys=True) == json.dumps(second.report, sort_keys=True)
    assert first.report_id == report_id_for(RUN)


def test_report_validates_for_every_outcome() -> None:
    """Covers reports R1.2: the builder returns only documents that pass the schema."""
    for outcome in RunOutcome:
        achieved = 0 if outcome is RunOutcome.DATA_MISSING else 2
        verdict = "data_missing" if outcome is RunOutcome.DATA_MISSING else "replicated"
        built = build_report(
            _inputs(_run(outcome, achieved=achieved), claims=(_claim(verdict),)), SETTINGS
        )
        validate_report(built.report)
        assert built.report["schema_version"] == 1
        assert built.report_id == report_id_for(RUN)


def test_report_holds_the_sections_of_a_code_run() -> None:
    """Covers reports R1.1, R2."""
    built = build_report(
        _inputs(
            findings=(_card(),),
            claims=(_claim(),),
            links=(LinkView("https://a.b/c", "code", LinkState.ALIVE),),
        ),
        SETTINGS,
    )
    assert {"run", "paper", "summary", "findings", "environment", "links"} <= set(built.report)
    assert "result_comparison" in built.report
    assert built.report["diff"] is not None
    assert cast(dict[str, Any], built.report["paper"])["doi"] == "10.0000/synthetic"
    assert _summary(built)["overall_status"] == "working"


def test_first_report_says_so_and_diff_marks_it() -> None:
    """Covers reports R2.4, R10."""
    built = build_report(_inputs(), SETTINGS)
    assert _summary(built)["changes_since_previous"] == FIRST_REPORT_TEXT
    assert built.change_set.first_report is True
    assert cast(dict[str, Any], built.report["diff"])["first_report"] is True


def test_change_set_equals_the_diff_against_the_previous_report() -> None:
    """Covers reports R10: the Summary text, the diff section and the change set agree."""
    old_run = _run(RunOutcome.UNREPAIRABLE, achieved=0, run_id=str(uuid.UUID(int=5)))
    old = build_report(
        _inputs(
            old_run,
            findings=(_card("old problem"),),
            claims=(_claim("not_replicated"),),
            links=(LinkView("https://a.b/c", "code", LinkState.DEAD),),
        ),
        SETTINGS,
    )
    new_run = _run(RunOutcome.WORKING, achieved=2, ended=LATER)
    new = build_report(
        _inputs(
            new_run,
            findings=(_card("new problem"),),
            claims=(_claim("replicated"),),
            links=(LinkView("https://a.b/c", "code", LinkState.ALIVE),),
            previous=_stored(old, old_run),
        ),
        SETTINGS,
    )
    expected = diff(old.report, new.report)
    assert new.change_set == expected
    assert cast(dict[str, Any], new.report["diff"]) == json.loads(json.dumps(expected.as_json()))
    assert expected.status == ("unrepairable", "working")
    assert expected.level == (0, 2)
    assert len(expected.findings_added) == 1
    assert len(expected.findings_resolved) == 1
    text = _summary(new)["changes_since_previous"]
    assert "unrepairable to working" in text
    assert "from 0 to 2" in text
    assert "1 finding added." in text
    assert "1 finding resolved." in text
    assert "1 link state changed." in text
    assert "1 claim verdict changed." in text


def test_unchanged_report_reads_as_no_change() -> None:
    """Covers reports R10, R2.4."""
    first = build_report(_inputs(), SETTINGS)
    second_run = _run(ended=LATER)
    second = build_report(_inputs(second_run, previous=_stored(first, _run())), SETTINGS)
    assert second.change_set.first_report is False
    assert _summary(second)["changes_since_previous"] == "No change since the previous report."


def test_confidential_report_has_no_badge_and_no_public_label() -> None:
    """Covers reports R17.1, R17.2."""
    run = _run(RunOutcome.REPAIRED, confidential=True, achieved=1)
    built = build_report(_inputs(run, findings=(_card(fix_status=FixStatus.WORKS),)), SETTINGS)
    summary = _summary(built)
    assert built.badge is None
    assert built.report["badge"] is None
    assert summary["public_label"] is None
    assert summary["overall_status"] == "repairable"
    assert summary["status_text"] == "repairable (synthetic_reason)"
    assert cast(dict[str, Any], built.report["run"])["confidential"] is True
    text = json.dumps(summary)
    assert not any(label in text for label in PUBLIC_LABELS.values())
    assert BADGE_ISSUER not in json.dumps(built.report)


def test_public_report_has_badge_data_and_label() -> None:
    """Covers reports R19.1, R19.2."""
    built = build_report(_inputs(_run(RunOutcome.REPAIRED)), SETTINGS)
    assert built.badge is not None
    assert built.badge.text == "Necromancer: Reproducible with a tested fix"
    assert built.badge.report_id == built.report_id
    assert cast(dict[str, Any], built.report["badge"])["issuer"] == BADGE_ISSUER
    assert _summary(built)["public_label"] == "Reproducible with a tested fix"


def test_link_pulse_report_has_summary_and_links_only() -> None:
    """Covers reports R1.5, R19: no badge and no resurrection spec for a link-pulse run."""
    run = _run(run_type=RunType.LINK_PULSE, achieved=None)
    built = build_report(
        _inputs(run, links=(LinkView("https://a.b/c", "code", LinkState.DEAD),)), SETTINGS
    )
    assert built.badge is None
    assert built.resurrection is None
    assert built.resurrection_spec_id is None
    assert built.report["resurrection_spec_id"] is None
    assert "environment" not in built.report
    assert "result_comparison" not in built.report
    assert "links" in built.report
    assert "code_pulse" in _summary(built)
    validate_report(built.report)


def test_link_pulse_without_outcome_builds_valid_honest_reports() -> None:
    """Covers reports R1.5, R17.2, R19.3: real link_pulse runs carry outcome=None."""
    link_run = RunView(
        id=RUN,
        paper_id=PAPER,
        type=RunType.LINK_PULSE,
        confidential=False,
        requested_level=0,
        outcome=None,
        reason_code=None,
        achieved_level=None,
        started_at=WHEN,
        ended_at=WHEN,
    )
    first = build_report(
        _inputs(link_run, links=(LinkView("https://a.b/c", "code", LinkState.ALIVE),)),
        SETTINGS,
    )
    validate_report(first.report)
    assert cast(dict[str, Any], first.report["run"])["outcome"] is None
    assert _summary(first)["overall_status"] is None
    assert _summary(first)["public_label"] == "Not checked yet"
    assert _summary(first)["level_label"] == "Not checked yet"
    assert first.badge is None
    assert first.resurrection is None
    assert "environment" not in first.report
    assert "result_comparison" not in first.report
    assert "Reproducible" not in json.dumps(first.report)

    # A second link_pulse report diffs cleanly against the first with no bogus status change.
    first_stored = StoredReport(
        id=first.report_id,
        run_id=link_run.id,
        paper_id=PAPER,
        run_type=RunType.LINK_PULSE,
        schema_version=1,
        report=first.report,
        confidential=False,
        checked_at=WHEN,
        overall_status=None,
        reason_code=None,
        public_label="Not checked yet",
        achieved_level=None,
    )
    second_run = replace(link_run, id=str(uuid.UUID(int=13)), ended_at=LATER)
    second = build_report(
        _inputs(
            second_run,
            links=(LinkView("https://a.b/c", "code", LinkState.DEAD),),
            previous=first_stored,
        ),
        SETTINGS,
    )
    validate_report(second.report)
    assert second.change_set.status is None
    assert second.change_set.level is None
    assert dict(second.change_set.links_changed) == {"https://a.b/c": ("alive", "dead")}
    assert "1 link state changed." in _summary(second)["changes_since_previous"]

    # Confidential link_pulse without outcome never leaks any public label.
    conf_run = replace(link_run, id=str(uuid.UUID(int=14)), confidential=True)
    conf = build_report(_inputs(conf_run), SETTINGS)
    validate_report(conf.report)
    assert conf.badge is None
    assert _summary(conf)["public_label"] is None
    assert _summary(conf)["status_text"] == "not_checked"
    assert not any(label in json.dumps(_summary(conf)) for label in PUBLIC_LABELS.values())

    # After a data_missing code_pulse, a link_pulse repeats data_missing without forbidden labels.
    dm_run = _run(RunOutcome.DATA_MISSING, achieved=0, run_id=str(uuid.UUID(int=15)))
    dm_built = build_report(_inputs(dm_run), SETTINGS)
    dm_stored = StoredReport(
        id=dm_built.report_id,
        run_id=dm_run.id,
        paper_id=PAPER,
        run_type=RunType.CODE_PULSE,
        schema_version=1,
        report=dm_built.report,
        confidential=False,
        checked_at=WHEN,
        overall_status=OverallStatus.DATA_MISSING,
        reason_code="synthetic_reason",
        public_label=PUBLIC_LABELS["data_missing"],
        achieved_level=0,
    )
    after_dm = build_report(_inputs(second_run, previous=dm_stored), SETTINGS)
    validate_report(after_dm.report)
    assert after_dm.badge is None
    assert _summary(after_dm)["overall_status"] == "data_missing"
    assert _summary(after_dm)["reason_code"] == "synthetic_reason"
    assert _summary(after_dm)["achieved_level"] == 0
    assert not any(label in json.dumps(after_dm.report) for label in FORBIDDEN_LABELS)


def test_resurrection_spec_id_is_in_the_json_and_documents_exist() -> None:
    """Covers reports R18.1, R18.4, R18.6."""
    built = build_report(_inputs(claims=(_claim(),)), SETTINGS)
    assert built.resurrection_spec_id == resurrection_spec_id_for(RUN)
    assert built.report["resurrection_spec_id"] == built.resurrection_spec_id
    assert built.resurrection_spec_id != built.report_id
    docs = built.resurrection
    assert docs is not None
    assert "synthetic claim" in docs.requirements
    assert "3.11.4" in docs.design
    assert NO_REPAIRS_TEXT in docs.tasks


def test_resurrection_tasks_list_only_sandbox_proven_fixes() -> None:
    """Covers reports R18.1: one entry per fix that worked in the sandbox."""
    built = build_report(
        _inputs(
            _run(RunOutcome.REPAIRED),
            findings=(
                _card("fixed import", fix_status=FixStatus.WORKS),
                _card("failed attempt", fix_status=FixStatus.FAILED),
            ),
        ),
        SETTINGS,
    )
    assert built.resurrection is not None
    assert "fixed import" in built.resurrection.tasks
    assert "failed attempt" not in built.resurrection.tasks


def test_findings_are_ordered_by_priority_and_flags_are_not_stored() -> None:
    """Covers reports R3.5, R3.6: blocks_run and lost_item set the priority, then vanish."""
    run = _run(RunOutcome.DATA_MISSING, achieved=0)
    cards = (
        _card("dead supplementary link", stage=CardStage.LINK_CHECK, url="https://a.b/s"),
        _card("fixed import", fix_status=FixStatus.WORKS),
        _card("Lost data item: train.csv", stage=CardStage.LINK_CHECK),
        _card("build error", stage=CardStage.REPORTED),
        _card("needs a person", stage=CardStage.VERIFYING, card_class="scientific"),
    )
    built = build_report(_inputs(run, findings=cards), SETTINGS)
    priorities = {c["what_broke"]: c["priority"] for c in built.findings}
    assert priorities == {
        "dead supplementary link": "low",
        "fixed import": "medium",
        "Lost data item: train.csv": "high",
        "build error": "high",
        "needs a person": "high",
    }
    order = [c["priority"] for c in built.findings]
    assert [str(p) for p in order] == sorted(map(str, order), key=["high", "medium", "low"].index)
    for card in (*built.findings, *cast(list[dict[str, Any]], built.report["findings"])):
        assert "blocks_run" not in card
        assert "lost_item" not in card


def test_working_run_has_no_blocking_card() -> None:
    """Covers reports R3.6: an error card of a working run does not block it."""
    built = build_report(_inputs(findings=(_card("noise"),)), SETTINGS)
    assert built.findings[0]["priority"] == "low"


def test_cards_in_the_json_are_the_returned_cards() -> None:
    """Covers reports R3.5."""
    built = build_report(_inputs(findings=(_card("a"), _card("b"))), SETTINGS)
    assert list(built.findings) == built.report["findings"]


def test_invalid_card_stops_the_report() -> None:
    """Covers reports R1.2, R3.3: an excerpt over the limit raises, nothing is returned."""
    excerpt = "\n".join(f"line {i}" for i in range(SETTINGS.evidence_max_lines + 1))
    with pytest.raises(ReportBuildError, match=r"evidence\.excerpt"):
        build_report(_inputs(findings=(_card(evidence=excerpt),)), SETTINGS)
    small = ReportsSettings(evidence_max_lines=SETTINGS.evidence_max_lines + 5)
    assert build_report(_inputs(findings=(_card(evidence=excerpt),)), small).findings


def test_works_text_on_an_unproven_card_stops_the_report() -> None:
    """Covers reports R4.2."""
    card = _card(why="tried in sandbox, works", fix_status=FixStatus.FAILED)
    with pytest.raises(ReportBuildError, match="works_in_sandbox"):
        build_report(_inputs(findings=(card,)), SETTINGS)


def test_run_without_outcome_or_times_is_refused() -> None:
    """Covers reports R1.1."""
    with pytest.raises(ValueError, match="outcome"):
        build_report(_inputs(replace(_run(), outcome=None)), SETTINGS)
    with pytest.raises(ValueError, match="time"):
        build_report(_inputs(replace(_run(), ended_at=None)), SETTINGS)


def test_secrets_are_masked_in_every_output() -> None:
    """Covers reports R12.1: report JSON, cards and resurrection documents hold no token."""
    built = build_report(
        _inputs(
            _run(RunOutcome.REPAIRED),
            findings=(
                _card(f"fails with {TOKEN}", why=f"uses {TOKEN}", fix_status=FixStatus.WORKS),
            ),
            claims=(_claim(text=f"claim {TOKEN}"),),
        ),
        SETTINGS,
    )
    assert TOKEN not in json.dumps(built.report)
    assert TOKEN not in json.dumps(built.findings)
    assert built.resurrection is not None
    assert TOKEN not in json.dumps(
        [built.resurrection.requirements, built.resurrection.design, built.resurrection.tasks]
    )


def test_text_overrides_replace_prose_only() -> None:
    """Covers reports R11.5: texts reach the Summary text and a card's why, nothing else."""
    card = _card("import fails")
    key = finding_key(to_mapping(card))
    built = build_report(
        _inputs(
            findings=(card,),
            texts={
                CHANGES_TEXT_PATH: "Nothing moved.",
                f"findings.{key}.why": "A package pin is missing.",
                "summary.overall_status": "data_missing",
            },
        ),
        SETTINGS,
    )
    assert _summary(built)["changes_since_previous"] == "Nothing moved."
    assert built.findings[0]["why"] == "A package pin is missing."
    assert _summary(built)["overall_status"] == "working"


def test_data_missing_report_reads_as_unavailable_not_replicated() -> None:
    """Covers reports R9.3: no forbidden label in the JSON or the resurrection documents."""
    run = _run(RunOutcome.DATA_MISSING, achieved=0)
    built = build_report(
        _inputs(run, claims=(_claim("data_missing"), _claim("not_checked", "other"))), SETTINGS
    )
    assert _summary(built)["public_label"] == "Code or data unavailable"
    assert built.badge is not None
    assert built.badge.text == "Necromancer: Code or data unavailable"
    _assert_not_replicated(built)


def test_data_missing_with_a_measured_verdict_is_refused() -> None:
    """Covers reports R9.3."""
    run = _run(RunOutcome.DATA_MISSING, achieved=0)
    with pytest.raises(ValueError, match="data_missing"):
        build_report(_inputs(run, claims=(_claim("replicated"),)), SETTINGS)


# --- property tests ----------------------------------------------------------------------------

FORBIDDEN_LABELS = (
    "Replicated on critical cells",
    "Fully replicated",
    "Reproducible",
    "Reproducible with a tested fix",
)
_DATA_MISSING_VERDICTS = ("data_missing", "not_checked")
_MEASURED = ("replicated", "partial", "not_replicated")
_SAFE = st.text(alphabet=string.ascii_letters + string.digits + " _-", max_size=24).filter(
    lambda s: (
        not any(w in s.lower() for w in ("replicat", "partial", "reproduc", "tried in"))
        and "ghp" not in s.lower()
    )
)
_NAME = _SAFE.filter(lambda s: bool(s.strip()))
_DECIMAL = st.none() | st.decimals(min_value=-1000, max_value=1000, places=3)
_RECOVERY = ("wayback", "zenodo", "figshare", "software_heritage")


def _strings(node: object) -> Iterator[str]:
    """Yield every string value (not key) of a JSON document."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def _assert_not_replicated(built: BuiltReport) -> None:
    """A data_missing report shows no replicated or partial claim, label or sentence."""
    report = built.report
    assert not any(label in json.dumps(report) for label in FORBIDDEN_LABELS)
    rows = cast(dict[str, Any], report["result_comparison"])["claims"]
    assert all(row["verdict"] in _DATA_MISSING_VERDICTS for row in rows)
    for section in ("summary", "findings", "environment", "links", "result_comparison", "run"):
        for text in _strings(report.get(section)):
            assert "replicated" not in text.lower()
            assert "partial" not in text.lower()
    if built.resurrection is not None:
        for text in (
            built.resurrection.requirements,
            built.resurrection.design,
            built.resurrection.tasks,
        ):
            assert not any(label in text for label in FORBIDDEN_LABELS)
            assert "replicated" not in text.lower()


@st.composite
def _claims(draw: st.DrawFn, outcome: RunOutcome) -> ClaimResultView:
    dm = outcome is RunOutcome.DATA_MISSING
    verdict = draw(
        st.sampled_from(_DATA_MISSING_VERDICTS if dm else (*_MEASURED, *_DATA_MISSING_VERDICTS))
    )
    return ClaimResultView(
        run_id=RUN,
        claim_id=str(draw(st.uuids())),
        claim=draw(_NAME),
        kind=draw(st.sampled_from(["numeric", "figure", "qualitative"])),
        verdict=verdict,
        reason="budget_exceeded"
        if verdict == "not_checked" and draw(st.booleans())
        else "compared",
        confidence="measured",
        final_call="measurement",
        run_data_missing=dm and draw(st.booleans()),
        table_figure=draw(st.none() | _NAME),
        paper_value=draw(_DECIMAL),
        produced_value=draw(_DECIMAL),
        tolerance=draw(_DECIMAL),
        partial_factor=draw(_DECIMAL),
    )


@st.composite
def _cards(draw: st.DrawFn) -> FindingCard:
    stage = draw(st.sampled_from(CardStage))
    scientific = draw(st.booleans())
    fix = None if stage is CardStage.REPORTED else draw(st.none() | st.sampled_from(FixStatus))
    return FindingCard(
        run_id=RUN,
        stage=stage,
        what_broke=draw(_NAME),
        why=draw(_SAFE),
        card_class="scientific" if scientific else "plumbing",
        priority=draw(st.sampled_from(Priority)),
        evidence_excerpt=draw(st.none() | _SAFE),
        log_location="logs/x.log",
        before_snippet=draw(st.none() | _SAFE),
        after_snippet=None if scientific else draw(st.none() | _SAFE),
        fix_status=fix,
        cell_id=draw(st.none() | _NAME),
        url=draw(st.none() | st.just("https://example.org/a")),
    )


@st.composite
def _links(draw: st.DrawFn) -> LinkView:
    state = draw(st.sampled_from(LinkState))
    path = draw(st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8))
    recovered = state is LinkState.RECOVERED
    outage = state is LinkState.COULD_NOT_CHECK
    return LinkView(
        url=f"https://example.org/{path}",
        kind=draw(st.sampled_from(["code", "data"])),
        state=state,
        recovered_url="https://web.archive.org/x" if recovered else None,
        recovery_source=draw(st.sampled_from(_RECOVERY)) if recovered else None,
        outage_service="svc" if outage else None,
        outage_at=WHEN if outage else None,
    )


@st.composite
def _inputs_strategy(draw: st.DrawFn, run_id: str = RUN) -> ReportInputs:
    outcome = draw(st.sampled_from(RunOutcome))
    run_type = draw(st.sampled_from(RunType))
    if outcome is RunOutcome.DATA_MISSING:
        achieved = draw(st.none() | st.integers(0, 1))
    else:
        achieved = draw(st.none() | st.integers(0, 3))
    run = _run(
        outcome,
        run_type=run_type,
        confidential=draw(st.booleans()),
        achieved=achieved,
        run_id=run_id,
    )
    environment = draw(
        st.none()
        | st.builds(
            EnvironmentView,
            python_version=st.none() | st.just("3.11.4"),
            packages=st.dictionaries(_NAME, st.just("1.0.0"), max_size=3),
            install_path=st.none() | st.sampled_from(["unpinned", "repaired"]),
        )
    )
    return ReportInputs(
        run=run,
        paper=PaperView(id=PAPER, title=draw(_NAME), publication_date_source=None),
        links=tuple(draw(st.lists(_links(), max_size=4))),
        findings=tuple(draw(st.lists(_cards(), max_size=4))),
        environment=environment,
        claims=tuple(draw(st.lists(_claims(outcome), max_size=4))),
        level0_missing=tuple(draw(st.lists(_NAME, max_size=2))),
        code_link_not_found=draw(st.booleans()),
    )


_PROPERTY = settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@_PROPERTY
@given(first=_inputs_strategy(), second=_inputs_strategy(run_id=str(uuid.UUID(int=99))))
def test_every_built_report_validates(first: ReportInputs, second: ReportInputs) -> None:
    """Covers reports R1.2: a built report, first or follow-up, always passes the schema."""
    one = build_report(first, SETTINGS)
    validate_report(one.report)
    follow_up = replace(second, previous=_stored(one, first.run))
    two = build_report(follow_up, SETTINGS)
    validate_report(two.report)
    assert two.change_set == diff(one.report, two.report)
    assert one.change_set.first_report is True
    for built, inputs in ((one, first), (two, second)):
        assert (built.badge is None) == (
            inputs.run.confidential or inputs.run.type is RunType.LINK_PULSE
        )
        assert (built.resurrection is None) == (inputs.run.type is RunType.LINK_PULSE)
        assert all("blocks_run" not in c and "lost_item" not in c for c in built.findings)
        assert build_report(inputs, SETTINGS) == built or inputs is second
        if inputs.run.confidential:
            assert _summary(built)["public_label"] is None


@_PROPERTY
@given(inputs=_inputs_strategy(), previous=_inputs_strategy(run_id=str(uuid.UUID(int=98))))
def test_no_data_missing_report_reads_as_replicated_or_partial(
    inputs: ReportInputs, previous: ReportInputs
) -> None:
    """Covers reports R9.3, R9.4: data missing never becomes replicated, partial or reproducible."""
    base = build_report(previous, SETTINGS)
    built = build_report(replace(inputs, previous=_stored(base, previous.run)), SETTINGS)
    if inputs.run.outcome is not RunOutcome.DATA_MISSING:
        return
    assert _summary(built)["overall_status"] == "data_missing"
    if inputs.run.type is not RunType.LINK_PULSE:
        _assert_not_replicated(built)
    else:
        assert not any(label in json.dumps(built.report) for label in FORBIDDEN_LABELS)
    assert built.badge is None or "Reproducible" not in built.badge.text


@_PROPERTY
@given(
    previous=_inputs_strategy(run_id=str(uuid.UUID(int=97))),
    links=st.lists(_links(), max_size=4),
    findings=st.lists(_cards(), max_size=4),
    confidential=st.booleans(),
    has_previous=st.booleans(),
)
def test_outcome_less_link_pulse_always_validates_and_never_emits_badge(
    previous: ReportInputs,
    links: list[LinkView],
    findings: list[FindingCard],
    confidential: bool,
    has_previous: bool,
) -> None:
    """Covers reports R1.2, R1.5, R17.2, R19.3: real link_pulse (outcome=None) always validates."""
    prev_stored: StoredReport | None = None
    effective_conf = confidential
    if has_previous:
        prev_built = build_report(previous, SETTINGS)
        prev_sum = _summary(prev_built)
        prev_status_raw = prev_sum.get("overall_status")
        prev_stored = StoredReport(
            id=prev_built.report_id,
            run_id=previous.run.id,
            paper_id=PAPER,
            run_type=previous.run.type,
            schema_version=1,
            report=prev_built.report,
            confidential=previous.run.confidential,
            checked_at=WHEN,
            overall_status=(
                None
                if previous.run.type is RunType.LINK_PULSE or not isinstance(prev_status_raw, str)
                else OverallStatus(prev_status_raw)
            ),
            reason_code=previous.run.reason_code,
            public_label=(
                None
                if previous.run.confidential or not isinstance(prev_sum.get("public_label"), str)
                else str(prev_sum["public_label"])
            ),
            achieved_level=previous.run.achieved_level,
        )
        effective_conf = confidential or previous.run.confidential

    lp_run = RunView(
        id=RUN,
        paper_id=PAPER,
        type=RunType.LINK_PULSE,
        confidential=effective_conf,
        requested_level=0,
        outcome=None,
        reason_code=None,
        achieved_level=None,
        started_at=LATER,
        ended_at=LATER,
    )
    built = build_report(
        ReportInputs(
            run=lp_run,
            paper=PaperView(id=PAPER, title="Synthetic paper", publication_date_source=None),
            links=tuple(links),
            findings=tuple(findings),
            environment=None,
            claims=(),
            previous=prev_stored,
        ),
        SETTINGS,
    )
    validate_report(built.report)
    assert built.badge is None
    assert built.report["badge"] is None
    assert built.resurrection is None
    assert cast(dict[str, Any], built.report["run"])["outcome"] is None
    if effective_conf:
        assert _summary(built)["public_label"] is None
        assert not any(label in json.dumps(_summary(built)) for label in PUBLIC_LABELS.values())
    if _summary(built)["overall_status"] == "data_missing":
        assert not any(label in json.dumps(built.report) for label in FORBIDDEN_LABELS)

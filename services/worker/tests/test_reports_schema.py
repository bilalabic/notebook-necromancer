"""Tests for report JSON Schema validation.

Covers reports R1.2, R4.2, R9.4.
"""

from uuid import uuid4

import pytest
from jsonschema import ValidationError

from necromancer_worker.reports.schema import validate_report


def test_complete_report_validates() -> None:
    """A complete synthetic report validates."""
    report = {
        "schema_version": 1,
        "run": {
            "id": str(uuid4()),
            "type": "code_pulse",
            "outcome": "working",
            "reason_code": "success",
            "requested_level": 1,
            "achieved_level": 1,
            "confidential": False,
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T10:30:00Z",
            "revision": "abc123",
        },
        "paper": {
            "id": str(uuid4()),
            "title": "Test Paper",
            "doi": "10.1234/test",
            "arxiv_id": "2401.12345",
            "publication_date": "2024-01-15",
            "publication_date_source": "journal",
        },
        "summary": {
            "overall_status": "working",
            "reason_code": None,
            "requested_level": 1,
            "achieved_level": 1,
            "level_label": "Code runs",
            "changes_since_previous": "First report",
            "repairable_note": None,
            "publication_date": "2024-01-15",
            "publication_date_source": "journal",
            "revision": "abc123",
            "revision_reason": "no_commit_before_publication",
        },
        "findings": [
            {
                "what_broke": "dependency install",
                "why": "package not found",
                "class": "plumbing",
                "priority": "high",
                "stage": "reported",
                "run_id": str(uuid4()),
                "evidence": {
                    "excerpt": "ERROR: Could not find package xyz",
                    "log_location": "logs/run-123/setup.log",
                },
            }
        ],
        "environment": {
            "python_version": "3.11.5",
            "packages": [
                {"name": "numpy", "version": "1.26.0"},
                {"name": "pandas", "version": "2.1.0"},
            ],
            "install_path": "pinned_to_publication_date",
            "note": None,
        },
        "links": {
            "checked": [
                {
                    "url": "https://example.com/data.csv",
                    "state": "alive",
                    "kind": "data",
                }
            ],
            "code_link_not_found": False,
        },
        "result_comparison": {
            "claims": [
                {
                    "claim": "Mean accuracy is 0.95",
                    "table_figure": "Table 1",
                    "verdict": "replicated",
                    "paper_value": 0.95,
                    "produced_value": 0.95,
                    "tolerance": 0.01,
                    "partial_factor": None,
                    "confidence_label": None,
                    "note": None,
                }
            ]
        },
        "diff": {
            "first_report": True,
            "findings_added": [],
            "findings_resolved": [],
            "links_changed": {},
            "claims_changed": {},
            "packages_changed": {},
        },
        "badge": {
            "text": "Necromancer: Reproducible",
            "level_label": "Code runs",
            "checked_at": "2026-12-01",
            "issuer": "Notebook Necromancer, Ilynt Labs",
            "criteria_path": "/badge/criteria",
        },
        "resurrection_spec_id": str(uuid4()),
    }

    # Should not raise
    validate_report(report)


def test_missing_required_section_fails() -> None:
    """Missing required sections fail validation."""
    # Missing summary
    incomplete = {
        "schema_version": 1,
        "run": {
            "id": str(uuid4()),
            "type": "code_pulse",
            "outcome": "working",
            "requested_level": 1,
            "achieved_level": 1,
            "confidential": False,
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T10:30:00Z",
        },
        "paper": {
            "id": str(uuid4()),
            "title": "Test Paper",
        },
        # summary missing
    }

    with pytest.raises(ValidationError):
        validate_report(incomplete)


def test_data_missing_with_replicated_verdict_fails() -> None:
    """data_missing status with a replicated verdict fails validation."""
    report = {
        "schema_version": 1,
        "run": {
            "id": str(uuid4()),
            "type": "code_pulse",
            "outcome": "data_missing",
            "reason_code": "code_not_found",
            "requested_level": 2,
            "achieved_level": 0,
            "confidential": False,
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T10:30:00Z",
        },
        "paper": {
            "id": str(uuid4()),
            "title": "Test Paper",
        },
        "summary": {
            "overall_status": "data_missing",
            "reason_code": "code_not_found",
            "requested_level": 2,
            "achieved_level": 0,
            "level_label": "Ready to run, missing: code",
            "changes_since_previous": "First report",
        },
        "findings": [],
        "result_comparison": {
            "claims": [
                {
                    "claim": "Mean accuracy is 0.95",
                    "verdict": "replicated",  # Forbidden with data_missing
                    "paper_value": 0.95,
                    "produced_value": 0.95,
                }
            ]
        },
        "diff": {
            "first_report": True,
            "findings_added": [],
            "findings_resolved": [],
            "links_changed": {},
            "claims_changed": {},
            "packages_changed": {},
        },
    }

    with pytest.raises(
        ValidationError, match="data_missing status cannot have verdict 'replicated'"
    ):
        validate_report(report)


def test_data_missing_with_partial_verdict_fails() -> None:
    """data_missing status with a partial verdict fails validation."""
    report = {
        "schema_version": 1,
        "run": {
            "id": str(uuid4()),
            "type": "code_pulse",
            "outcome": "data_missing",
            "reason_code": "data_archive_down",
            "requested_level": 2,
            "achieved_level": 0,
            "confidential": False,
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T10:30:00Z",
        },
        "paper": {
            "id": str(uuid4()),
            "title": "Test Paper",
        },
        "summary": {
            "overall_status": "data_missing",
            "reason_code": "data_archive_down",
            "requested_level": 2,
            "achieved_level": 0,
            "level_label": "Ready to run, missing: data",
            "changes_since_previous": "First report",
        },
        "findings": [],
        "result_comparison": {
            "claims": [
                {
                    "claim": "F1 score is 0.87",
                    "verdict": "partial",  # Forbidden with data_missing
                    "paper_value": 0.87,
                    "produced_value": 0.85,
                    "partial_factor": 0.5,
                }
            ]
        },
        "diff": {
            "first_report": True,
            "findings_added": [],
            "findings_resolved": [],
            "links_changed": {},
            "claims_changed": {},
            "packages_changed": {},
        },
    }

    with pytest.raises(ValidationError, match="data_missing status cannot have verdict 'partial'"):
        validate_report(report)


def test_working_text_on_non_working_fix_fails() -> None:
    """'tried in sandbox, works' text on a non-working fix fails validation."""
    report = {
        "schema_version": 1,
        "run": {
            "id": str(uuid4()),
            "type": "code_pulse",
            "outcome": "unrepairable",
            "reason_code": "sandbox_failed",
            "requested_level": 1,
            "achieved_level": 0,
            "confidential": False,
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T10:30:00Z",
        },
        "paper": {
            "id": str(uuid4()),
            "title": "Test Paper",
        },
        "summary": {
            "overall_status": "unrepairable",
            "reason_code": "sandbox_failed",
            "requested_level": 1,
            "achieved_level": 0,
            "level_label": "Ready to run",
            "changes_since_previous": "First report",
        },
        "findings": [
            {
                "what_broke": "package version conflict",
                # The text is present, but fix_status is not works_in_sandbox.
                "why": "tried in sandbox, works",
                "class": "plumbing",
                "priority": "medium",
                "stage": "repairing",
                "run_id": str(uuid4()),
                "fix_status": "failed_in_sandbox",  # Contradiction
            }
        ],
        "diff": {
            "first_report": True,
            "findings_added": [],
            "findings_resolved": [],
            "links_changed": {},
            "claims_changed": {},
            "packages_changed": {},
        },
    }

    with pytest.raises(
        ValidationError,
        match=r"finding 0:.*'tried in sandbox, works'.*fix_status is 'failed_in_sandbox'",
    ):
        validate_report(report)


def test_working_text_on_works_in_sandbox_passes() -> None:
    """'tried in sandbox, works' text on works_in_sandbox fix passes validation."""
    report = {
        "schema_version": 1,
        "run": {
            "id": str(uuid4()),
            "type": "code_pulse",
            "outcome": "repaired",
            "reason_code": None,
            "requested_level": 1,
            "achieved_level": 1,
            "confidential": False,
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T10:30:00Z",
        },
        "paper": {
            "id": str(uuid4()),
            "title": "Test Paper",
        },
        "summary": {
            "overall_status": "repairable",
            "reason_code": None,
            "requested_level": 1,
            "achieved_level": 1,
            "level_label": "Code runs",
            "changes_since_previous": "First report",
        },
        "findings": [
            {
                "what_broke": "package version conflict",
                "why": "tried in sandbox, works",  # Text correctly matches fix_status
                "class": "plumbing",
                "priority": "medium",
                "stage": "repairing",
                "run_id": str(uuid4()),
                "fix_status": "works_in_sandbox",  # Correct
            }
        ],
        "diff": {
            "first_report": True,
            "findings_added": [],
            "findings_resolved": [],
            "links_changed": {},
            "claims_changed": {},
            "packages_changed": {},
        },
    }

    # Should not raise
    validate_report(report)


def test_data_missing_with_forbidden_label_fails() -> None:
    """data_missing status with a forbidden label in the document fails validation."""
    report = {
        "schema_version": 1,
        "run": {
            "id": str(uuid4()),
            "type": "code_pulse",
            "outcome": "data_missing",
            "reason_code": "code_not_found",
            "requested_level": 2,
            "achieved_level": 0,
            "confidential": False,
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T10:30:00Z",
        },
        "paper": {
            "id": str(uuid4()),
            "title": "Test Paper",
        },
        "summary": {
            "overall_status": "data_missing",
            "reason_code": "code_not_found",
            "requested_level": 2,
            "achieved_level": 0,
            "level_label": "Fully replicated",  # Forbidden label
            "changes_since_previous": "First report",
        },
        "findings": [],
        "diff": {
            "first_report": True,
            "findings_added": [],
            "findings_resolved": [],
            "links_changed": {},
            "claims_changed": {},
            "packages_changed": {},
        },
    }

    with pytest.raises(
        ValidationError,
        match="data_missing status cannot contain label 'Fully replicated'",
    ):
        validate_report(report)


def _link_pulse_doc(
    *,
    outcome: str | None = None,
    overall_status: str | None = None,
    public_label: str | None = "Not checked yet",
    level_label: str = "Not checked yet",
    badge: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "run": {
            "id": str(uuid4()),
            "type": "link_pulse",
            "outcome": outcome,
            "reason_code": None,
            "requested_level": 0,
            "achieved_level": None,
            "confidential": False,
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T10:01:00Z",
        },
        "paper": {
            "id": str(uuid4()),
            "title": "Test Paper",
        },
        "summary": {
            "overall_status": overall_status,
            "public_label": public_label,
            "reason_code": None,
            "requested_level": 0,
            "achieved_level": None,
            "level_label": level_label,
            "changes_since_previous": "First report for this paper.",
        },
        "findings": [],
        "links": {"checked": [], "code_link_not_found": False},
        "badge": badge,
        "resurrection_spec_id": None,
    }


def test_link_pulse_without_outcome_validates_with_and_without_repeated_status() -> None:
    """Covers reports R1.2, R1.5: link_pulse allows null outcome and null or repeated status."""
    validate_report(_link_pulse_doc(outcome=None, overall_status=None))
    validate_report(
        _link_pulse_doc(
            outcome=None,
            overall_status="repairable",
            public_label="Reproducible with a tested fix",
            level_label="Code runs",
        )
    )


@pytest.mark.parametrize("run_type", ["code_pulse", "full_replication"])
def test_code_runs_still_require_non_null_outcome_and_overall_status(run_type: str) -> None:
    """Covers reports R1.2: null outcome or overall_status is rejected for code runs."""
    doc_null_outcome = _link_pulse_doc(
        outcome=None,
        overall_status="working",
        public_label="Reproducible",
        level_label="Code runs",
    )
    assert isinstance(doc_null_outcome["run"], dict)
    doc_null_outcome["run"]["type"] = run_type
    with pytest.raises(ValidationError):
        validate_report(doc_null_outcome)

    doc_null_status = _link_pulse_doc(outcome="working", overall_status=None)
    assert isinstance(doc_null_status["run"], dict)
    doc_null_status["run"]["type"] = run_type
    with pytest.raises(ValidationError):
        validate_report(doc_null_status)


def test_link_pulse_honesty_semantic_rules_reject_badge_and_fake_code_labels() -> None:
    """Covers reports R1.2, R19.3: link_pulse never carries a badge or unchecked code labels."""
    with pytest.raises(ValidationError, match="badge"):
        validate_report(
            _link_pulse_doc(
                badge={
                    "text": "Necromancer: Reproducible",
                    "level_label": "Code runs",
                    "checked_at": "2026-12-01",
                    "issuer": "Notebook Necromancer, Ilynt Labs",
                    "criteria_path": "/badge/criteria",
                }
            )
        )
    with pytest.raises(ValidationError, match="public_label"):
        validate_report(_link_pulse_doc(overall_status=None, public_label="Reproducible"))
    with pytest.raises(ValidationError, match="level_label"):
        validate_report(_link_pulse_doc(overall_status=None, level_label="Code runs"))

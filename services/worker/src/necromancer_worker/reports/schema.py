"""Report JSON Schema validation.

Covers reports R1.2, R4.2, R9.4.
"""

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

# Load the schema once at module level
_SCHEMA_PATH = Path(__file__).parent / "schema" / "report.schema.json"
with _SCHEMA_PATH.open() as f:
    _REPORT_SCHEMA = json.load(f)

_VALIDATOR = Draft202012Validator(_REPORT_SCHEMA)

# Forbidden labels that should never appear with data_missing status (R9.3)
_FORBIDDEN_LABELS_DATA_MISSING = frozenset(
    [
        "Replicated on critical cells",
        "Fully replicated",
        "Reproducible",
        "Reproducible with a tested fix",
    ]
)

# Level labels that claim code executed or replicated (forbidden for an unchecked link_pulse).
_CODE_EXECUTED_LEVEL_LABELS = frozenset(
    [
        "Code runs",
        "Replicated on critical cells",
        "Fully replicated",
    ]
)

# Status text that must only appear on works_in_sandbox fixes (R4.2)
_WORKS_IN_SANDBOX_TEXT = "tried in sandbox, works"


def validate_report(doc: dict[str, Any]) -> None:
    """Validate a report document against the JSON Schema and semantic rules.

    Args:
        doc: Report document to validate

    Raises:
        ValidationError: If validation fails
    """
    # First validate against JSON Schema
    _VALIDATOR.validate(doc)

    # Semantic checks that JSON Schema cannot express cleanly
    errors: list[str] = []

    run = doc.get("run", {})
    run_type = run.get("type") if isinstance(run, dict) else None

    # R9.4: data_missing status cannot have replicated/partial verdicts
    summary = doc.get("summary", {})
    overall_status = summary.get("overall_status")

    # Honesty invariant (R1.5, R19.3): a link_pulse never carries a badge and, when no code check
    # has run yet (overall_status is None), never claims code ran or is reproducible.
    if run_type == "link_pulse":
        if doc.get("badge") is not None:
            errors.append("link_pulse report cannot carry badge data")
        if overall_status is None:
            public_label_val = summary.get("public_label")
            if public_label_val is not None and public_label_val != "Not checked yet":
                errors.append(
                    "link_pulse report without overall_status cannot carry "
                    f"public_label '{public_label_val}'"
                )
            level_label_val = summary.get("level_label")
            if level_label_val in _CODE_EXECUTED_LEVEL_LABELS:
                errors.append(
                    "link_pulse report without overall_status cannot carry "
                    f"level_label '{level_label_val}'"
                )

    if overall_status == "data_missing":
        # Check for forbidden verdicts in result_comparison
        result_comparison = doc.get("result_comparison", {})
        claims = result_comparison.get("claims", [])

        for claim in claims:
            verdict = claim.get("verdict")
            if verdict in ("replicated", "partial"):
                errors.append(
                    f"data_missing status cannot have verdict '{verdict}' "
                    f"in claim '{claim.get('claim', '')}'"
                )

        # Check for forbidden labels anywhere in the document
        doc_str = json.dumps(doc)
        for label in _FORBIDDEN_LABELS_DATA_MISSING:
            if label in doc_str:
                errors.append(f"data_missing status cannot contain label '{label}'")

    # R4.2: "tried in sandbox, works" text only on works_in_sandbox fixes
    findings = doc.get("findings", [])
    for idx, finding in enumerate(findings):
        fix_status = finding.get("fix_status")
        why = finding.get("why", "")
        after_snippet = finding.get("after_snippet", "") or ""

        has_working_text = (
            _WORKS_IN_SANDBOX_TEXT in why.lower() or _WORKS_IN_SANDBOX_TEXT in after_snippet.lower()
        )

        if has_working_text and fix_status != "works_in_sandbox":
            errors.append(
                f"finding {idx}: '{_WORKS_IN_SANDBOX_TEXT}' text appears but "
                f"fix_status is '{fix_status}' (must be 'works_in_sandbox')"
            )

    if errors:
        raise ValidationError("\n".join(errors))

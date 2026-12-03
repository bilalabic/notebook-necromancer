"""Payload validation for submission intake.

Covers scheduler-events R16.3, R16.6.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = ["IntakePayload", "PayloadValidationError", "validate_payload"]


@dataclass(frozen=True)
class IntakePayload:
    """Validated submission intake payload.

    R16.3: Required fields are submission_id, title, submission_date, editor_account,
    and at least one of manuscript, code_links, or code_files.
    """

    submission_id: str
    title: str
    submission_date: str
    editor_account: str
    manuscript: str | None
    code_links: list[str]
    code_files: list[str]


class PayloadValidationError(Exception):
    """Payload validation failed.

    Attributes:
        field: The missing or invalid field name (R16.3).
    """

    def __init__(self, field: str) -> None:
        super().__init__(f"Missing or invalid field: {field}")
        self.field = field


def validate_payload(data: dict[str, Any]) -> IntakePayload:
    """Validate submission intake payload.

    Args:
        data: The parsed JSON payload.

    Returns:
        Validated IntakePayload.

    Raises:
        PayloadValidationError: If a required field is missing or invalid (R16.3).

    Covers scheduler-events R16.3.
    """
    # Required metadata fields (R16.3)
    try:
        submission_id = str(data["submission_id"])
        if not submission_id:
            raise PayloadValidationError("submission_id")
    except (KeyError, TypeError) as e:
        raise PayloadValidationError("submission_id") from e

    try:
        title = str(data["title"])
        if not title:
            raise PayloadValidationError("title")
    except (KeyError, TypeError) as e:
        raise PayloadValidationError("title") from e

    try:
        submission_date = str(data["submission_date"])
        if not submission_date:
            raise PayloadValidationError("submission_date")
    except (KeyError, TypeError) as e:
        raise PayloadValidationError("submission_date") from e

    try:
        editor_account = str(data["editor_account"])
        if not editor_account:
            raise PayloadValidationError("editor_account")
    except (KeyError, TypeError) as e:
        raise PayloadValidationError("editor_account") from e

    # At least one artifact required (R16.3: manuscript OR code link OR code file)
    manuscript = data.get("manuscript")
    if manuscript is not None:
        manuscript = str(manuscript) if manuscript else None

    code_links_raw = data.get("code_links", [])
    if not isinstance(code_links_raw, list):
        code_links_raw = []
    code_links = [str(link) for link in code_links_raw if link]

    code_files_raw = data.get("code_files", [])
    if not isinstance(code_files_raw, list):
        code_files_raw = []
    code_files = [str(file) for file in code_files_raw if file]

    # R16.3: at least one of manuscript, code_links, or code_files
    if not manuscript and not code_links and not code_files:
        raise PayloadValidationError("manuscript_or_code")

    return IntakePayload(
        submission_id=submission_id,
        title=title,
        submission_date=submission_date,
        editor_account=editor_account,
        manuscript=manuscript,
        code_links=code_links,
        code_files=code_files,
    )

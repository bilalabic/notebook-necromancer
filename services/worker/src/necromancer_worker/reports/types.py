"""Enums of the reports package. Covers reports R2, R3, R13, R15, R16."""

from __future__ import annotations

from enum import StrEnum


class OverallStatus(StrEnum):
    """Overall status held in the report Summary (R2.1)."""

    WORKING = "working"
    REPAIRABLE = "repairable"
    UNREPAIRABLE = "unrepairable"
    DATA_MISSING = "data_missing"


class RunOutcome(StrEnum):
    """Final run outcome written by scheduler-events."""

    WORKING = "working"
    REPAIRED = "repaired"
    UNREPAIRABLE = "unrepairable"
    DATA_MISSING = "data_missing"


class FixStatus(StrEnum):
    """Status of a fix record written by repair-loop."""

    WORKS = "works_in_sandbox"
    FAILED = "failed_in_sandbox"
    REJECTED_SCIENTIFIC = "rejected_scientific_cell"
    REJECTED_CONSTANT = "rejected_target_constant"


class CardStage(StrEnum):
    """Run stage that wrote a finding card."""

    LINK_CHECK = "link_check"
    REPAIRING = "repairing"
    VERIFYING = "verifying"
    REPORTED = "reported"


class Priority(StrEnum):
    """Finding card priority."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Channel(StrEnum):
    """Notification channel."""

    SLACK = "slack"
    TELEGRAM = "telegram"
    DISCORD = "discord"


class OutboxStatus(StrEnum):
    """Lifecycle state of a notification outbox row."""

    PENDING = "pending"
    DELIVERING = "delivering"
    DELIVERED = "delivered"
    FAILED = "failed"


class NoticeKind(StrEnum):
    """Kind of notification."""

    CHANGE = "change"
    CHECK_FAILED = "check_failed"


class PdfState(StrEnum):
    """Rendering state of a report PDF."""

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"

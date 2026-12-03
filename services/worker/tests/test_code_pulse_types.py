"""Tests for the shared code_pulse types."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest

from necromancer_worker.code_pulse import types as t


def test_enum_values_match_contract() -> None:
    """Covers code-pulse R9.6, R1.10 and R14.3."""
    assert [m.value for m in t.InstallPath] == [
        "pinned_to_publication_date",
        "unpinned",
        "repaired",
    ]
    assert [m.value for m in t.RevisionSource] == [
        "publication_date",
        "earliest_commit",
        "current",
    ]
    assert [m.value for m in t.CellStatus] == ["ok", "error", "timeout", "not_run"]
    assert [m.value for m in t.ReasonCode] == ["code_unavailable", "data_unavailable"]
    assert [m.value for m in t.RevisionRole] == ["primary", "current_version"]


def test_dataclasses_are_frozen() -> None:
    """Covers code-pulse R9.6 and R14.3."""
    commit = t.Commit(sha="abc", committed_at=datetime(2020, 1, 1, tzinfo=UTC))
    with pytest.raises(dataclasses.FrozenInstanceError):
        commit.sha = "def"  # type: ignore[misc]
    record = t.CellRecord("c1", t.CellStatus.OK, 0.1, None, None, None, None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        record.status = t.CellStatus.ERROR  # type: ignore[misc]
    classes: tuple[type, ...] = (
        t.Commit,
        t.RevisionChoice,
        t.LinkResult,
        t.Artifact,
        t.PaperInfo,
        t.Cell,
        t.CellRecord,
        t.ExecutionResult,
        t.EnvironmentRecord,
        t.CodeRun,
    )
    for cls in classes:
        assert vars(cls)["__dataclass_params__"].frozen
        assert hasattr(cls, "__slots__")

"""Tests for cell and ``.py`` unit labeling with the small model."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.logging import clear_secrets
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import StageContext
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.ports import ProviderResult
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.testing import (
    FakeProvider,
    MemoryModelCallStore,
    MemoryTokenCounterStore,
)
from necromancer_worker.model.types import (
    KeyProject,
    KeyUnavailable,
    ModelError,
    Purpose,
    QuotaExceeded,
    QuotaState,
    Tier,
)
from necromancer_worker.repair.labeling import (
    LABEL_SCHEMA,
    NO_MODEL,
    label_cells,
    label_units,
    parse_label,
)
from necromancer_worker.repair.testing import MemoryRepairStore
from necromancer_worker.repair.types import CellLabel, CellLabelRow, RepairCell
from necromancer_worker.repair.units import source_hash, split

RUN = "run-1"
NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)
PUBLIC_KEY = "synthetic-public-key-value"
PRIVATE_KEY = "synthetic-private-key-value"
ENV = {
    "OPENAI_MODEL_REPAIR": "fake-large",
    "OPENAI_MODEL_EXTRACT": "fake-small",
    "MODEL_PROVIDER": "fake",
    "OPENAI_API_KEY_PUBLIC": PUBLIC_KEY,
    "OPENAI_API_KEY_PRIVATE": PRIVATE_KEY,
}
OUTPUT_TEXT = "OUTPUT-MARKER-4f1c"


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    clear_secrets()
    yield
    clear_secrets()


def _answer(label: str) -> ProviderResult:
    return ProviderResult(
        text=json.dumps({"label": label}), tool_calls=(), input_tokens=30, output_tokens=5
    )


def _text(text: str) -> ProviderResult:
    return ProviderResult(text=text, tool_calls=(), input_tokens=30, output_tokens=5)


def _ctx(*, confidential: bool = False) -> StageContext:
    return StageContext(
        run_id=RUN,
        paper_id="paper-1",
        job_id="job-1",
        stage="repairing",
        confidential=confidential,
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


class Rig:
    """Labeling wired to a fake provider, the real adapter and the in-memory store."""

    def __init__(self, script: Sequence[ProviderResult | Exception] = ()) -> None:
        self.provider = FakeProvider(
            script,
            key_projects={PUBLIC_KEY: KeyProject.PUBLIC, PRIVATE_KEY: KeyProject.PRIVATE},
            default=_answer("scientific"),
        )
        self.calls = MemoryModelCallStore()
        self.adapter = ModelAdapter(
            ModelSettings.from_env(ENV),
            {"fake": self.provider},
            self.calls,
            MemoryTokenCounterStore(),
            FakeClock(NOW),
            ENV,
        )
        self.store = MemoryRepairStore()

    def prompts(self) -> list[str]:
        """The full text of every message of every request the provider received."""
        return [
            "\n".join(part.text for m in c.request.messages for part in m.parts)  # type: ignore[union-attr]
            for c in self.provider.calls
        ]


def _cells(*sources: str) -> list[RepairCell]:
    return [
        RepairCell(cell_id=f"cell-{i}", notebook_path="nb.ipynb", index=i, source=source)
        for i, source in enumerate(sources)
    ]


def test_every_cell_is_labeled_and_stored_with_hash_and_model_id() -> None:
    """Covers repair-loop R3.1, R3.4."""
    rig = Rig([_answer("plumbing"), _answer("scientific"), _answer("plumbing")])
    cells = _cells("!pip install pkg", "result = fit(data)", "path = '/tmp/x'")
    labels = label_cells(RUN, cells, rig.store, rig.adapter, _ctx())
    assert labels == {
        "cell-0": CellLabel.PLUMBING,
        "cell-1": CellLabel.SCIENTIFIC,
        "cell-2": CellLabel.PLUMBING,
    }
    stored = rig.store.labels(RUN)
    assert set(stored) == {"cell-0", "cell-1", "cell-2"}
    for cell in cells:
        row = stored[cell.cell_id]
        assert row.source_hash == source_hash(cell.source)
        assert row.model_id == "fake-small"
        assert row.labeled_at == NOW
        assert row.label is labels[cell.cell_id]
    assert len(rig.provider.calls) == 3


def test_the_request_is_a_small_model_labeling_call_with_a_json_schema() -> None:
    """Covers repair-loop R3.2."""
    rig = Rig([_answer("plumbing")])
    label_cells(RUN, _cells("import os"), rig.store, rig.adapter, _ctx())
    (call,) = rig.provider.calls
    assert call.request.purpose is Purpose.CELL_LABELING
    assert call.request.tier is Tier.SMALL
    assert call.model_id == "fake-small"
    assert call.request.run_id == RUN
    assert call.request.job_id == "job-1"
    assert call.request.json_schema == LABEL_SCHEMA
    assert call.request.tools == ()
    (row,) = rig.calls.rows
    assert row.purpose is Purpose.CELL_LABELING
    assert row.tier is Tier.SMALL


@pytest.mark.parametrize("confidential", [False, True])
def test_the_request_carries_the_run_confidential_flag(confidential: bool) -> None:
    """Covers repair-loop R3.2."""
    rig = Rig([_answer("plumbing")])
    label_cells(RUN, _cells("x = 1"), rig.store, rig.adapter, _ctx(confidential=confidential))
    (call,) = rig.provider.calls
    assert call.request.confidential is confidential
    expected = KeyProject.PRIVATE if confidential else KeyProject.PUBLIC
    assert call.key_project is expected


def test_the_prompt_has_the_source_and_position_and_no_output_text() -> None:
    """Covers repair-loop R3.2."""
    rig = Rig([_answer("plumbing"), _answer("scientific")])
    # Outputs live outside RepairCell; they must not reach a prompt however a caller holds them.
    outputs = {"cell-0": OUTPUT_TEXT, "cell-1": f"{OUTPUT_TEXT} traceback"}
    cells = _cells("data = load()", "score = evaluate(data)")
    label_cells(RUN, cells, rig.store, rig.adapter, _ctx())
    prompts = rig.prompts()
    assert len(prompts) == 2
    for prompt, cell in zip(prompts, cells, strict=True):
        assert cell.source in prompt
        assert f"cell {cell.index}" in prompt
        assert not any(text in prompt for text in outputs.values())
    (row_text,) = {r.prompt_text is not None for r in rig.calls.rows}
    assert row_text is True
    assert all(OUTPUT_TEXT not in (r.prompt_text or "") for r in rig.calls.rows)


def test_a_prompt_holds_only_labels_position_and_source() -> None:
    """Covers repair-loop R3.2."""
    rig = Rig([_answer("plumbing")])
    cell = RepairCell(
        cell_id="c", notebook_path="secret/notebook-name.ipynb", index=7, source="a = 1"
    )
    label_cells(RUN, [cell], rig.store, rig.adapter, _ctx())
    (call,) = rig.provider.calls
    system, user = call.request.messages
    assert system.role == "system"
    assert user.role == "user"
    (part,) = user.parts
    assert part.text == "Position: cell 7\nSource:\na = 1"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "failure",
    [
        ModelError("provider failed"),
        KeyUnavailable("no key"),
        QuotaExceeded(QuotaState(Tier.SMALL, KeyProject.PUBLIC, 10, 10, NOW)),
    ],
)
def test_a_failed_call_labels_the_cell_scientific(failure: Exception) -> None:
    """Covers repair-loop R3.3."""
    rig = Rig([failure])
    labels = label_cells(RUN, _cells("import os"), rig.store, rig.adapter, _ctx())
    assert labels == {"cell-0": CellLabel.SCIENTIFIC}
    row = rig.store.labels(RUN)["cell-0"]
    assert row.label is CellLabel.SCIENTIFIC
    assert row.model_id == NO_MODEL


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        '"plumbing"',
        "null",
        "{}",
        '{"label": "other"}',
        '{"label": ""}',
        '{"label": 1}',
        '{"label": null}',
        '{"label": ["plumbing"]}',
        '{"label": "Plumbing"}',
        '{"other": "plumbing"}',
    ],
)
def test_an_invalid_answer_labels_the_cell_scientific(text: str) -> None:
    """Covers repair-loop R3.3."""
    rig = Rig([_text(text)])
    labels = label_cells(RUN, _cells("import os"), rig.store, rig.adapter, _ctx())
    assert labels == {"cell-0": CellLabel.SCIENTIFIC}
    assert rig.store.labels(RUN)["cell-0"].label is CellLabel.SCIENTIFIC


def test_one_failure_does_not_stop_the_other_cells() -> None:
    """Covers repair-loop R3.1, R3.3."""
    rig = Rig([ModelError("boom"), _answer("plumbing")])
    labels = label_cells(RUN, _cells("a = 1", "b = 2"), rig.store, rig.adapter, _ctx())
    assert labels == {"cell-0": CellLabel.SCIENTIFIC, "cell-1": CellLabel.PLUMBING}


def test_parse_label_accepts_exactly_the_two_labels() -> None:
    """Covers repair-loop R3.3."""
    assert parse_label('{"label": "plumbing"}') is CellLabel.PLUMBING
    assert parse_label('{"label": "scientific"}') is CellLabel.SCIENTIFIC
    assert parse_label('{"label": "plumbing", "note": "x"}') is CellLabel.PLUMBING
    assert parse_label('{"label": "plumbing "}') is None


def test_a_stored_label_for_the_same_source_is_reused_without_a_call() -> None:
    """Covers repair-loop R3.5."""
    rig = Rig([_answer("plumbing")])
    cells = _cells("import os")
    first = label_cells(RUN, cells, rig.store, rig.adapter, _ctx())
    second = label_cells(RUN, cells, rig.store, rig.adapter, _ctx())
    assert first == second == {"cell-0": CellLabel.PLUMBING}
    assert len(rig.provider.calls) == 1


def test_a_changed_source_is_labeled_again() -> None:
    """Covers repair-loop R3.5."""
    rig = Rig([_answer("plumbing"), _answer("scientific")])
    label_cells(RUN, _cells("path = 'a'"), rig.store, rig.adapter, _ctx())
    changed = label_cells(
        RUN, _cells("path = 'a'\nresult = fit(path)"), rig.store, rig.adapter, _ctx()
    )
    assert changed == {"cell-0": CellLabel.SCIENTIFIC}
    assert len(rig.provider.calls) == 2
    row = rig.store.labels(RUN)["cell-0"]
    assert row.source_hash == source_hash("path = 'a'\nresult = fit(path)")


def test_only_the_changed_cells_are_labeled_again() -> None:
    """Covers repair-loop R3.5."""
    rig = Rig([_answer("plumbing"), _answer("scientific")])
    label_cells(RUN, _cells("a = 1", "b = 2"), rig.store, rig.adapter, _ctx())
    label_cells(RUN, _cells("a = 1", "b = 3"), rig.store, rig.adapter, _ctx())
    assert len(rig.provider.calls) == 3
    assert "b = 3" in rig.prompts()[2]


def test_a_label_stored_for_another_source_is_never_trusted() -> None:
    """Covers repair-loop R3.5."""
    rig = Rig([_answer("scientific")])
    rig.store.put_label(
        RUN,
        CellLabelRow("cell-0", source_hash("old"), CellLabel.PLUMBING, "fake-small", NOW),
    )
    labels = label_cells(RUN, _cells("new"), rig.store, rig.adapter, _ctx())
    assert labels == {"cell-0": CellLabel.SCIENTIFIC}
    assert len(rig.provider.calls) == 1


def test_labels_of_another_run_are_not_used() -> None:
    """Covers repair-loop R3.1."""
    rig = Rig([_answer("scientific")])
    rig.store.put_label(
        "other-run",
        CellLabelRow("cell-0", source_hash("x = 1"), CellLabel.PLUMBING, "fake-small", NOW),
    )
    labels = label_cells(RUN, _cells("x = 1"), rig.store, rig.adapter, _ctx())
    assert labels == {"cell-0": CellLabel.SCIENTIFIC}


PY_SOURCE = (
    "import os\n"
    "from pathlib import Path\n"
    "LIMIT = 3\n"
    "def load(path):\n    return Path(path).read_text()\n"
    "class Fit:\n    def run(self):\n        return 1\n"
)


def test_import_units_are_plumbing_without_a_call() -> None:
    """Covers repair-loop R8.7."""
    rig = Rig()
    labels = label_units(
        RUN, "mod.py", "import os\nfrom pathlib import Path\n", rig.store, rig.adapter, _ctx()
    )
    assert list(labels.values()) == [CellLabel.PLUMBING, CellLabel.PLUMBING]
    assert rig.provider.calls == ()
    for row in rig.store.labels(RUN).values():
        assert row.label is CellLabel.PLUMBING
        assert row.model_id == NO_MODEL


def test_other_units_are_labeled_with_the_model_and_stored_under_the_unit_id() -> None:
    """Covers repair-loop R3.1, R3.4, R8.7."""
    rig = Rig([_answer("scientific"), _answer("plumbing"), _answer("scientific")])
    labels = label_units(RUN, "mod.py", PY_SOURCE, rig.store, rig.adapter, _ctx())
    units = split("mod.py", PY_SOURCE)
    assert list(labels) == [u.unit_id for u in units]
    assert labels["mod.py::import:0"] is CellLabel.PLUMBING
    assert labels["mod.py::import:1"] is CellLabel.PLUMBING
    assert labels["mod.py::statements:0"] is CellLabel.SCIENTIFIC
    assert labels["mod.py::function:load"] is CellLabel.PLUMBING
    assert labels["mod.py::class:Fit"] is CellLabel.SCIENTIFIC
    assert len(rig.provider.calls) == 3
    stored = rig.store.labels(RUN)
    for unit in units:
        assert stored[unit.unit_id].source_hash == unit.source_hash
    assert stored["mod.py::function:load"].model_id == "fake-small"
    prompts = rig.prompts()
    assert "LIMIT = 3" in prompts[0]
    assert "def load(path):" in prompts[1]
    assert all("import os" not in prompt.split("Source:")[1] for prompt in prompts)


def test_unit_labeling_uses_the_same_request_shape_as_cells() -> None:
    """Covers repair-loop R3.2, R8.7."""
    rig = Rig([_answer("plumbing")])
    label_units(
        RUN, "mod.py", "def f():\n    return 1\n", rig.store, rig.adapter, _ctx(confidential=True)
    )
    (call,) = rig.provider.calls
    assert call.request.purpose is Purpose.CELL_LABELING
    assert call.request.tier is Tier.SMALL
    assert call.request.confidential is True
    assert call.request.json_schema == LABEL_SCHEMA
    assert call.key_project is KeyProject.PRIVATE


def test_a_failed_unit_call_labels_the_unit_scientific() -> None:
    """Covers repair-loop R3.3, R8.7."""
    rig = Rig([ModelError("boom"), _text("nonsense")])
    labels = label_units(
        RUN,
        "mod.py",
        "def a():\n    pass\n\n\ndef b():\n    pass\n",
        rig.store,
        rig.adapter,
        _ctx(),
    )
    assert labels == {
        "mod.py::function:a": CellLabel.SCIENTIFIC,
        "mod.py::function:b": CellLabel.SCIENTIFIC,
    }


def test_a_changed_unit_is_labeled_again_and_the_others_are_not() -> None:
    """Covers repair-loop R3.5, R8.7."""
    rig = Rig([_answer("plumbing"), _answer("plumbing"), _answer("scientific")])
    before = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
    after = "def a():\n    return 1\n\n\ndef b():\n    return 3\n"
    label_units(RUN, "mod.py", before, rig.store, rig.adapter, _ctx())
    again = label_units(RUN, "mod.py", after, rig.store, rig.adapter, _ctx())
    assert len(rig.provider.calls) == 3
    assert "return 3" in rig.prompts()[2]
    assert again["mod.py::function:a"] is CellLabel.PLUMBING
    assert again["mod.py::function:b"] is CellLabel.SCIENTIFIC
    unchanged = label_units(RUN, "mod.py", after, rig.store, rig.adapter, _ctx())
    assert unchanged == again
    assert len(rig.provider.calls) == 3


def test_a_file_that_does_not_parse_gets_no_labels_and_no_call() -> None:
    """Covers repair-loop R8.6, R8.7."""
    rig = Rig()
    labels = label_units(RUN, "mod.py", "def broken(:\n", rig.store, rig.adapter, _ctx())
    assert labels == {}
    assert rig.provider.calls == ()
    assert rig.store.labels(RUN) == {}


def test_labeling_never_changes_its_inputs() -> None:
    """Covers repair-loop R3.1."""
    rig = Rig([_answer("plumbing")])
    cells = _cells("import os")
    snapshot = list(cells)
    label_cells(RUN, cells, rig.store, rig.adapter, _ctx())
    assert cells == snapshot

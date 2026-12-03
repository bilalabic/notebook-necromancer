"""In-memory fakes of every verifier port, importable by other specs' tests.

Covers verifier R5, R12, R15. Each fake satisfies its Protocol from ``verifier.ports``. The
in-memory store mirrors the check constraints and the delete path of the migration, so a test
cannot store a row the database would refuse.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellView,
    CleanupCounts,
    ExecutionView,
    FixView,
    LocatorImmutable,
    ModelRefused,
    ModelReply,
    ModelTier,
    NotConfidential,
    Prompt,
    RejectedClaim,
    StoredPaperText,
    VerifierPurpose,
)
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimMapping,
    ClaimResult,
    CriticalCellsRecord,
    Verdict,
)

_EXTRACTION_STATUSES = frozenset({"extracted", "no_claims_extracted", "paper_text_unavailable"})


def model_reply(
    data: JsonValue,
    *,
    model_id: str = "fake-model",
    input_tokens: int = 1,
    output_tokens: int = 1,
) -> ModelReply:
    """Build a scripted reply with small default token counts."""
    return ModelReply(
        data=data, model_id=model_id, input_tokens=input_tokens, output_tokens=output_tokens
    )


@dataclass(frozen=True, slots=True)
class ModelCall:
    """One recorded call to ``FakeModel``."""

    purpose: VerifierPurpose
    tier: ModelTier
    job_id: str
    run_id: str
    confidential: bool
    image_count: int
    prompt: Prompt


class FakeModel:
    """A ``ModelPort`` with scripted replies per purpose.

    Replies are consumed in order. A call whose purpose has no reply left is recorded and then
    raises ``AssertionError``, so a test that expects no model call fails loudly.
    """

    def __init__(self) -> None:
        self._script: dict[str, deque[ModelReply | ModelRefused]] = {}
        self.calls: list[ModelCall] = []

    def script(self, purpose: VerifierPurpose, *replies: ModelReply | ModelRefused) -> FakeModel:
        """Queue replies for ``purpose``; returns self for chaining."""
        self._script.setdefault(purpose, deque()).extend(replies)
        return self

    def calls_for(self, purpose: VerifierPurpose) -> list[ModelCall]:
        """Recorded calls with the given purpose."""
        return [call for call in self.calls if call.purpose == purpose]

    def __call__(
        self,
        ctx: StageContext,
        purpose: VerifierPurpose,
        schema: Mapping[str, JsonValue],
        prompt: Prompt,
        *,
        tier: ModelTier = "extract",
    ) -> ModelReply | ModelRefused:
        self.calls.append(
            ModelCall(
                purpose=purpose,
                tier=tier,
                job_id=ctx.job_id,
                run_id=ctx.run_id,
                confidential=ctx.confidential,
                image_count=len(prompt.images),
                prompt=prompt,
            )
        )
        queue = self._script.get(purpose)
        if not queue:
            raise AssertionError(f"unscripted model call for purpose {purpose!r}")
        return queue.popleft()


class FakePaperTexts:
    """``PaperTextSource`` over a dict keyed by paper id."""

    def __init__(self, texts: Mapping[str, StoredPaperText] | None = None) -> None:
        self.texts: dict[str, StoredPaperText] = dict(texts or {})
        self.calls: list[str] = []

    def stored_text(self, paper_id: str) -> StoredPaperText | None:
        self.calls.append(paper_id)
        return self.texts.get(paper_id)


class FakeCells:
    """``CellSource`` over a dict keyed by run id."""

    def __init__(self, cells: Mapping[str, Sequence[CellView]] | None = None) -> None:
        self.by_run: dict[str, tuple[CellView, ...]] = {
            run_id: tuple(items) for run_id, items in (cells or {}).items()
        }

    def cells(self, run_id: str) -> Sequence[CellView]:
        return self.by_run.get(run_id, ())


class FakeRunOutputs:
    """``RunOutputSource`` with executions per run, outputs per key and figures per file.

    ``output_reads`` records every output key read, in order.
    """

    def __init__(
        self,
        executions: Mapping[str, Sequence[ExecutionView]] | None = None,
        outputs: Mapping[str, CellOutput] | None = None,
        figures: Mapping[tuple[str, str], bytes] | None = None,
    ) -> None:
        self.executions: dict[str, tuple[ExecutionView, ...]] = {
            run_id: tuple(items) for run_id, items in (executions or {}).items()
        }
        self.outputs: dict[str, CellOutput] = dict(outputs or {})
        self.figures: dict[tuple[str, str], bytes] = dict(figures or {})
        self.output_reads: list[str] = []

    def level_executions(self, run_id: str) -> Sequence[ExecutionView]:
        return self.executions.get(run_id, ())

    def cell_output(self, output_key: str) -> CellOutput:
        """Return the stored output; an unknown key raises ``KeyError``."""
        self.output_reads.append(output_key)
        return self.outputs[output_key]

    def figure_bytes(self, execution_id: str, file_name: str) -> bytes | None:
        return self.figures.get((execution_id, file_name))


class FakeRunFacts:
    """``RunFacts`` configured per run with ``set_run``.

    An unknown run has no achieved level, requested level 1, no data-missing outcome and no
    exceeded budget.
    """

    def __init__(self) -> None:
        self._achieved: dict[str, int | None] = {}
        self._requested: dict[str, int] = {}
        self._data_missing: set[str] = set()
        self._budget_exceeded: set[str] = set()

    def set_run(
        self,
        run_id: str,
        *,
        achieved_level: int | None = None,
        requested_level: int = 1,
        data_missing: bool = False,
        level2_budget_exceeded: bool = False,
    ) -> FakeRunFacts:
        """Set every fact of one run; returns self for chaining."""
        self._achieved[run_id] = achieved_level
        self._requested[run_id] = requested_level
        self._data_missing.discard(run_id)
        self._budget_exceeded.discard(run_id)
        if data_missing:
            self._data_missing.add(run_id)
        if level2_budget_exceeded:
            self._budget_exceeded.add(run_id)
        return self

    def achieved_level(self, run_id: str) -> int | None:
        return self._achieved.get(run_id)

    def requested_level(self, run_id: str) -> int:
        return self._requested.get(run_id, 1)

    def has_data_missing_outcome(self, run_id: str) -> bool:
        return run_id in self._data_missing

    def level2_budget_exceeded(self, run_id: str) -> bool:
        return run_id in self._budget_exceeded


class FakeFixes:
    """``FixSource`` holding working fixes per run.

    ``rejected`` records the id of every ``mark_rejected_target_constant`` call. A rejected fix
    no longer counts as working, as ``fix_status`` changes in the real table, and is listed by
    ``rejected_fixes`` for its run.
    """

    def __init__(self, fixes: Mapping[str, Sequence[FixView]] | None = None) -> None:
        self.by_run: dict[str, tuple[FixView, ...]] = {
            run_id: tuple(items) for run_id, items in (fixes or {}).items()
        }
        self.rejected: list[str] = []

    def working_fixes(self, run_id: str) -> Sequence[FixView]:
        return tuple(fix for fix in self.by_run.get(run_id, ()) if fix.fix_id not in self.rejected)

    def rejected_fixes(self, run_id: str) -> Sequence[str]:
        return tuple(
            fix.fix_id for fix in self.by_run.get(run_id, ()) if fix.fix_id in self.rejected
        )

    def mark_rejected_target_constant(self, fix_id: str) -> None:
        self.rejected.append(fix_id)


class FakeFindings:
    """``FindingSink`` that records ``(run_id, card)`` pairs."""

    def __init__(self) -> None:
        self.findings: list[tuple[str, Mapping[str, JsonValue]]] = []

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        self.findings.append((run_id, dict(card)))


@dataclass(frozen=True, slots=True)
class ExtractionRecord:
    """One stored extraction: status and rejected candidates of one text hash."""

    text_hash: str
    paper_id: str
    status: str
    rejected: tuple[RejectedClaim, ...]


class InMemoryVerifierStore:
    """``VerifierStore`` in memory with the migration's constraints.

    - ``save_claims`` ignores a second save for a text hash that already has an extraction row
      and refuses numeric claims without a value or its text.
    - ``save_mappings`` upserts by ``(run_id, claim_id)`` but refuses to change the cell or
      locator once ``mark_locator_read`` was called.
    - ``write_critical_cells`` refuses a second record for a run (returns False) and an empty
      record without a reason.
    - ``insert_results`` ignores a duplicate ``(run_id, claim_id)`` and refuses a row that
      combines a data-missing run with ``replicated`` or ``partial`` (necro-rules rule 6).
    - ``delete_confidential`` deletes the paper's claims and extractions and the run's results,
      mappings and critical cells. When ``confidential_runs`` is given, any other run raises
      ``NotConfidential``. Mappings of other runs that point at a deleted claim go too, as the
      foreign key cascades.
    """

    def __init__(self, *, confidential_runs: Collection[str] | None = None) -> None:
        self._confidential_runs = None if confidential_runs is None else set(confidential_runs)
        self._claims: dict[str, Claim] = {}
        self._extractions: dict[str, ExtractionRecord] = {}
        self._mappings: dict[tuple[str, str], ClaimMapping] = {}
        self._read: set[tuple[str, str]] = set()
        self._critical: dict[str, CriticalCellsRecord] = {}
        self._results: dict[tuple[str, str], ClaimResult] = {}

    # claims and extractions

    def claims_for_hash(self, text_hash: str) -> Sequence[Claim]:
        return tuple(c for c in self._claims.values() if c.text_hash == text_hash)

    def extraction_status(self, text_hash: str) -> str | None:
        record = self._extractions.get(text_hash)
        return None if record is None else record.status

    def extraction(self, text_hash: str) -> ExtractionRecord | None:
        """The stored extraction record, for tests."""
        return self._extractions.get(text_hash)

    def save_claims(
        self,
        paper_id: str,
        text_hash: str,
        claims: Sequence[Claim],
        rejected: Sequence[RejectedClaim],
        status: str,
    ) -> None:
        if status not in _EXTRACTION_STATUSES:
            raise ValueError(f"unknown extraction status {status!r}")
        for claim in claims:
            if claim.paper_id != paper_id or claim.text_hash != text_hash:
                raise ValueError("claim does not belong to the saved paper and text hash")
            if claim.kind is ClaimKind.NUMERIC and (
                claim.value is None or claim.value_text is None
            ):
                raise ValueError("a numeric claim needs a value and its text")
        if text_hash in self._extractions:
            return
        self._extractions[text_hash] = ExtractionRecord(
            text_hash=text_hash, paper_id=paper_id, status=status, rejected=tuple(rejected)
        )
        for claim in claims:
            self._claims.setdefault(claim.claim_id, claim)

    def claims_for_paper(self, paper_id: str) -> Sequence[Claim]:
        return tuple(c for c in self._claims.values() if c.paper_id == paper_id)

    # mappings

    def save_mappings(self, mappings: Sequence[ClaimMapping]) -> None:
        for mapping in mappings:
            key = (mapping.run_id, mapping.claim_id)
            old = self._mappings.get(key)
            if (
                old is not None
                and key in self._read
                and (old.cell_id != mapping.cell_id or old.locator != mapping.locator)
            ):
                raise LocatorImmutable("cell and locator are fixed once the locator was read")
            self._mappings[key] = mapping

    def mappings(self, run_id: str) -> Sequence[ClaimMapping]:
        return tuple(m for (rid, _), m in self._mappings.items() if rid == run_id)

    def mark_locator_read(self, run_id: str, claim_id: str) -> None:
        if (run_id, claim_id) in self._mappings:
            self._read.add((run_id, claim_id))

    def locator_was_read(self, run_id: str, claim_id: str) -> bool:
        """Whether ``mark_locator_read`` was called for the mapping, for tests."""
        return (run_id, claim_id) in self._read

    # critical cells

    def write_critical_cells(self, record: CriticalCellsRecord) -> bool:
        if not record.cell_ids and record.reason is None:
            raise ValueError("a critical-cells record needs cell ids or a reason")
        if record.run_id in self._critical:
            return False
        self._critical[record.run_id] = record
        return True

    def critical_cells(self, run_id: str) -> CriticalCellsRecord | None:
        return self._critical.get(run_id)

    # results

    def insert_results(self, results: Sequence[ClaimResult]) -> int:
        for result in results:
            if result.run_data_missing and result.verdict in (Verdict.REPLICATED, Verdict.PARTIAL):
                raise ValueError("a data-missing run cannot have a replicated or partial verdict")
            if result.verdict is Verdict.DATA_MISSING and not result.run_data_missing:
                raise ValueError("a data_missing verdict needs run_data_missing")
        inserted = 0
        for result in results:
            key = (result.run_id, result.claim_id)
            if key not in self._results:
                self._results[key] = result
                inserted += 1
        return inserted

    def results(self, run_id: str) -> Sequence[ClaimResult]:
        return tuple(r for (rid, _), r in self._results.items() if rid == run_id)

    # confidential cleanup

    def delete_confidential(self, run_id: str, paper_id: str) -> CleanupCounts:
        if self._confidential_runs is not None and run_id not in self._confidential_runs:
            raise NotConfidential(run_id)
        run_results = [key for key in self._results if key[0] == run_id]
        for key in run_results:
            del self._results[key]
        run_mappings = [key for key in self._mappings if key[0] == run_id]
        for key in run_mappings:
            del self._mappings[key]
            self._read.discard(key)
        run_critical = 1 if self._critical.pop(run_id, None) is not None else 0
        paper_claims = {cid for cid, c in self._claims.items() if c.paper_id == paper_id}
        for cid in paper_claims:
            del self._claims[cid]
        for key in [key for key in self._mappings if key[1] in paper_claims]:
            del self._mappings[key]
            self._read.discard(key)
        paper_hashes = [h for h, e in self._extractions.items() if e.paper_id == paper_id]
        for text_hash in paper_hashes:
            del self._extractions[text_hash]
        return CleanupCounts(
            claims=len(paper_claims),
            extractions=len(paper_hashes),
            claim_results=len(run_results),
            claim_mappings=len(run_mappings),
            critical_cells=run_critical,
        )

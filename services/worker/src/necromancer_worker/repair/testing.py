"""In-memory fakes of the repair ports, for tests. Covers repair-loop R4.1, R9.1, R12.1, R13.12.

No fake here talks to a network, a database or a sandbox. Scripted fakes consume or look up
synthetic values given by the test; a call with nothing scripted fails with ``AssertionError``
so that a test never passes by accident.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from necromancer_worker.core.clock import Clock, FakeClock
from necromancer_worker.core.http import Unavailable
from necromancer_worker.core.ids import stable_key
from necromancer_worker.core.stage import StageContext
from necromancer_worker.repair.ports import (
    ArtifactRef,
    CellOutcome,
    FindingSinkMissing,
    PredownloadOutcome,
    RecoveryResult,
    Release,
    RepairFinding,
    RepairRunRow,
    TrialResult,
)
from necromancer_worker.repair.types import (
    Attempt,
    CellLabelRow,
    EnvironmentInfo,
    FailingStep,
    FixBundle,
    FixStatus,
    LearningState,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RecipeUse,
    RepairCell,
    RepairOutcome,
    RunClosure,
    Signature,
)

_STATUS_ORDER: Mapping[RecipeStatus, int] = {
    RecipeStatus.LIBRARY: 0,
    RecipeStatus.CANDIDATE: 1,
    RecipeStatus.PROPOSED: 2,
}


def bundle_key(bundle: FixBundle) -> str:
    """Return a digest of a bundle's content: files, dependencies and cell order.

    Two bundles with equal content have the same key, whatever their file order.
    """
    payload = json.dumps(
        {
            "files": {path: bundle.files[path] for path in sorted(bundle.files)},
            "dependencies": list(bundle.dependencies),
            "cell_order": None if bundle.cell_order is None else list(bundle.cell_order),
        },
        sort_keys=True,
    )
    return stable_key("bundle", payload)


class FakeCellSource:
    """``CellSource`` that serves cells, failing step and environment set by the test."""

    def __init__(self) -> None:
        self._cells: dict[str, tuple[RepairCell, ...]] = {}
        self._failing: dict[str, FailingStep] = {}
        self._environments: dict[str, EnvironmentInfo] = {}
        self.calls: list[tuple[str, str]] = []

    def add_run(
        self,
        run_id: str,
        cells: Iterable[RepairCell],
        failing: FailingStep,
        environment: EnvironmentInfo,
    ) -> None:
        """Set the data served for ``run_id``."""
        self._cells[run_id] = tuple(cells)
        self._failing[run_id] = failing
        self._environments[run_id] = environment

    def cells(self, run_id: str) -> Sequence[RepairCell]:
        """Return the run's cells."""
        self.calls.append(("cells", run_id))
        return self._cells[run_id]

    def failing(self, run_id: str) -> FailingStep:
        """Return the run's failing step."""
        self.calls.append(("failing", run_id))
        return self._failing[run_id]

    def environment(self, run_id: str) -> EnvironmentInfo:
        """Return the run's environment."""
        self.calls.append(("environment", run_id))
        return self._environments[run_id]


@dataclass(frozen=True, slots=True)
class TrialCall:
    """One call a ``FakeTrialRunner`` received."""

    method: str
    run_id: str
    bundle: FixBundle | None = None
    cell_id: str | None = None
    artifact_id: str | None = None


class FakeTrialRunner:
    """``TrialRunner`` that returns scripted results looked up by bundle content.

    ``script_trial`` maps a bundle to a ``TrialResult`` (or an exception to raise);
    ``script_cell`` maps a bundle and a cell ID to a ``CellOutcome``; ``script_predownload``
    maps an artifact ID to a ``PredownloadOutcome``. A bundle with nothing scripted gets the
    default for that method, or fails with ``AssertionError`` when there is none. Every call is
    recorded in ``calls``.
    """

    def __init__(
        self,
        *,
        default_trial: TrialResult | Exception | None = None,
        default_cell: CellOutcome | Exception | None = None,
        default_predownload: PredownloadOutcome | Exception | None = None,
    ) -> None:
        self._trials: dict[str, TrialResult | Exception] = {}
        self._cells: dict[tuple[str, str], CellOutcome | Exception] = {}
        self._predownloads: dict[str, PredownloadOutcome | Exception] = {}
        self._default_trial = default_trial
        self._default_cell = default_cell
        self._default_predownload = default_predownload
        self._calls: list[TrialCall] = []
        self._lock = threading.Lock()

    @property
    def calls(self) -> tuple[TrialCall, ...]:
        """Every call received so far, in order."""
        with self._lock:
            return tuple(self._calls)

    def script_trial(self, bundle: FixBundle, result: TrialResult | Exception) -> None:
        """Return ``result`` whenever ``try_fix`` gets a bundle with this content."""
        self._trials[bundle_key(bundle)] = result

    def script_cell(self, bundle: FixBundle, cell_id: str, result: CellOutcome | Exception) -> None:
        """Return ``result`` whenever ``run_cell`` gets this bundle content and cell."""
        self._cells[(bundle_key(bundle), cell_id)] = result

    def script_predownload(self, artifact_id: str, result: PredownloadOutcome | Exception) -> None:
        """Return ``result`` whenever ``request_predownload`` gets this artifact."""
        self._predownloads[artifact_id] = result

    def try_fix(self, run_id: str, fix: FixBundle) -> TrialResult:
        """Record the call and return the result scripted for the bundle."""
        self._record(TrialCall("try_fix", run_id, bundle=fix))
        entry = self._trials.get(bundle_key(fix), self._default_trial)
        return _deliver(entry, "try_fix")

    def run_cell(self, run_id: str, fix: FixBundle, cell_id: str) -> CellOutcome:
        """Record the call and return the result scripted for the bundle and cell."""
        self._record(TrialCall("run_cell", run_id, bundle=fix, cell_id=cell_id))
        entry = self._cells.get((bundle_key(fix), cell_id), self._default_cell)
        return _deliver(entry, "run_cell")

    def request_predownload(self, run_id: str, artifact_id: str) -> PredownloadOutcome:
        """Record the call and return the result scripted for the artifact."""
        self._record(TrialCall("request_predownload", run_id, artifact_id=artifact_id))
        entry = self._predownloads.get(artifact_id, self._default_predownload)
        return _deliver(entry, "request_predownload")

    def _record(self, call: TrialCall) -> None:
        with self._lock:
            self._calls.append(call)


def _deliver[T](entry: T | Exception | None, what: str) -> T:
    if entry is None:
        raise AssertionError(f"nothing scripted for {what}")
    if isinstance(entry, Exception):
        raise entry
    return entry


@dataclass(frozen=True, slots=True)
class RecoveryCall:
    """One ``check_and_recover`` call a ``FakeRecoveryChecker`` received."""

    artifact: ArtifactRef
    run_id: str
    force_fresh: bool


class FakeRecoveryChecker:
    """``RecoveryChecker`` with results scripted per artifact ID; records ``force_fresh``."""

    def __init__(self, *, default: RecoveryResult | Exception | None = None) -> None:
        self._results: dict[str, RecoveryResult | Exception] = {}
        self._artifacts: dict[tuple[str, str], ArtifactRef] = {}
        self._default = default
        self.calls: list[RecoveryCall] = []

    def script(self, artifact_id: str, result: RecoveryResult | Exception) -> None:
        """Return ``result`` whenever the artifact with this ID is checked."""
        self._results[artifact_id] = result

    def add_artifact(self, artifact: ArtifactRef) -> None:
        """Make ``artifact_for_url`` find ``artifact`` by its paper and URL."""
        self._artifacts[(artifact.paper_id, artifact.url)] = artifact

    def check_and_recover(
        self, artifact: ArtifactRef, run_id: str, *, force_fresh: bool = False
    ) -> RecoveryResult:
        """Record the call and return the result scripted for the artifact."""
        self.calls.append(RecoveryCall(artifact, run_id, force_fresh))
        entry = self._results.get(artifact.artifact_id, self._default)
        return _deliver(entry, "check_and_recover")

    def artifact_for_url(self, paper_id: str, url: str) -> ArtifactRef | None:
        """Return the added artifact for the paper and URL, or ``None``."""
        return self._artifacts.get((paper_id, url))


class FakeImportMap:
    """``ImportMap`` backed by a dict from module name to package name."""

    def __init__(self, table: Mapping[str, str] | None = None) -> None:
        self._table = dict(table or {})

    def package_for(self, module: str) -> str | None:
        """Return the package for ``module``, or ``None``."""
        return self._table.get(module)


class FakePackageVersions:
    """``PackageVersions`` with releases or an ``Unavailable`` set per package name."""

    def __init__(self, table: Mapping[str, Sequence[Release] | Unavailable] | None = None) -> None:
        self._table: dict[str, Sequence[Release] | Unavailable] = dict(table or {})
        self.requests: list[str] = []

    def set(self, name: str, releases: Sequence[Release] | Unavailable) -> None:
        """Set what ``releases(name)`` returns."""
        self._table[name] = releases

    def releases(self, name: str) -> Sequence[Release] | Unavailable:
        """Return the scripted releases; an unknown package has none."""
        self.requests.append(name)
        return self._table.get(name, ())


class FakeFindingSink:
    """``FindingSink`` that keeps findings; ``missing=True`` models an empty registry slot."""

    def __init__(self, *, missing: bool = False) -> None:
        self.missing = missing
        self.findings: list[RepairFinding] = []

    def write(self, finding: RepairFinding) -> None:
        """Store the finding, or raise ``FindingSinkMissing`` when ``missing`` is set."""
        if self.missing:
            raise FindingSinkMissing("no finding sink is registered")
        self.findings.append(finding)


class MemoryRecipeStore:
    """``RecipeStore`` that keeps recipes in a dict.

    ``lookup`` orders library, candidate, proposed and keeps insertion order inside a status.
    A row's ``origin`` is fixed at insert (R13.12): ``upsert_shipped`` refuses an ID that a
    learned recipe holds, and no method writes ``origin`` on an existing row. The engine never
    sets the status ``library`` (R13.4): ``create_candidate`` takes only learned candidates and
    ``set_status`` refuses ``library``.
    """

    def __init__(self) -> None:
        self._recipes: dict[str, Recipe] = {}
        self._uses: dict[tuple[str, str], RecipeUse] = {}
        self._lock = threading.Lock()

    @property
    def uses(self) -> tuple[RecipeUse, ...]:
        """Every stored use, in insertion order."""
        with self._lock:
            return tuple(self._uses.values())

    def upsert_shipped(self, recipes: Sequence[Recipe]) -> None:
        """Insert shipped recipes or update the ones already stored.

        An update keeps the stored ``verified_count``. Raises ``ValueError`` for a recipe whose
        origin is not ``shipped``, whose status is not ``library``, or whose ID belongs to a
        learned recipe; nothing is stored then.
        """
        for recipe in recipes:
            if recipe.origin is not RecipeOrigin.SHIPPED:
                raise ValueError("only shipped recipes are upserted")
            if recipe.status is not RecipeStatus.LIBRARY:
                raise ValueError("a shipped recipe has the status library")
        with self._lock:
            for recipe in recipes:
                existing = self._recipes.get(recipe.id)
                if existing is not None and existing.origin is not RecipeOrigin.SHIPPED:
                    raise ValueError(f"recipe {recipe.id} belongs to a learned recipe")
            for recipe in recipes:
                existing = self._recipes.get(recipe.id)
                count = existing.verified_count if existing is not None else recipe.verified_count
                self._recipes[recipe.id] = replace(recipe, verified_count=count)

    def lookup(self, signature: Signature) -> Sequence[Recipe]:
        """Return recipes with this signature: library, then candidate, then proposed."""
        with self._lock:
            found = [r for r in self._recipes.values() if r.signature == signature]
        return sorted(found, key=lambda r: _STATUS_ORDER[r.status])

    def get(self, recipe_id: str) -> Recipe | None:
        """Return one recipe or ``None``."""
        with self._lock:
            return self._recipes.get(recipe_id)

    def create_candidate(self, recipe: Recipe) -> None:
        """Store a new learned candidate; ``ValueError`` for anything else or a known ID."""
        if recipe.status is not RecipeStatus.CANDIDATE:
            raise ValueError("create_candidate takes a recipe with status candidate")
        if recipe.origin is not RecipeOrigin.LEARNED:
            raise ValueError("create_candidate takes a learned recipe")
        with self._lock:
            if recipe.id in self._recipes:
                raise ValueError(f"recipe {recipe.id} already exists")
            self._recipes[recipe.id] = recipe

    def record_use(self, use: RecipeUse) -> None:
        """Store one use per (recipe, run); a counted use raises ``verified_count`` once."""
        key = (use.recipe_id, use.run_id)
        with self._lock:
            recipe = self._recipes.get(use.recipe_id)
            if recipe is None:
                raise KeyError(use.recipe_id)
            previous = self._uses.get(key)
            was_counted = previous is not None and previous.counted
            self._uses[key] = use
            if use.counted and not was_counted:
                self._recipes[use.recipe_id] = replace(
                    recipe, verified_count=recipe.verified_count + 1
                )

    def count_verified(self, recipe_id: str, run_id: str, paper_id: str) -> int:
        """Return the distinct papers with a counted working use of the recipe.

        The use of ``run_id`` counts for ``paper_id`` when it is recorded as working.
        """
        with self._lock:
            papers = {
                use.paper_id
                for use in self._uses.values()
                if use.recipe_id == recipe_id
                and use.counted
                and use.result is FixStatus.WORKS_IN_SANDBOX
            }
            current = self._uses.get((recipe_id, run_id))
            if current is not None and current.result is FixStatus.WORKS_IN_SANDBOX:
                papers.add(paper_id)
        return len(papers)

    def set_status(self, recipe_id: str, status: RecipeStatus) -> None:
        """Set a status; ``ValueError`` for ``library``, ``KeyError`` for an unknown ID."""
        if status is RecipeStatus.LIBRARY:
            raise ValueError("the engine never sets the status library")
        with self._lock:
            recipe = self._recipes[recipe_id]
            if recipe.origin is RecipeOrigin.SHIPPED:
                raise ValueError("a shipped recipe keeps its status")
            self._recipes[recipe_id] = replace(recipe, status=status)

    def proposed(self) -> Sequence[Recipe]:
        """Return the recipes with status ``proposed``."""
        with self._lock:
            return [r for r in self._recipes.values() if r.status is RecipeStatus.PROPOSED]


class MemoryRepairStore:
    """``RepairStore`` that keeps labels, attempts and run rows in memory.

    ``add_attempt`` and ``set_fix_status`` reject ``works_in_sandbox`` without an execution ID
    with ``ValueError``, like the table's check (R9.3).
    """

    def __init__(self, clock: Clock | None = None) -> None:
        self._clock: Clock = clock or FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
        self._labels: dict[str, dict[str, CellLabelRow]] = {}
        self._attempts: list[Attempt] = []
        self._runs: dict[str, RepairRunRow] = {}
        self._learning: dict[str, LearningState] = {}
        self._lock = threading.Lock()

    def labels(self, run_id: str) -> Mapping[str, CellLabelRow]:
        """Return a copy of the run's labels by cell or unit ID."""
        with self._lock:
            return dict(self._labels.get(run_id, {}))

    def put_label(self, run_id: str, row: CellLabelRow) -> None:
        """Store or replace the label of ``row.cell_id``."""
        with self._lock:
            self._labels.setdefault(run_id, {})[row.cell_id] = row

    def add_attempt(self, attempt: Attempt) -> str:
        """Store the attempt and return its new ID."""
        if attempt.fix_status is FixStatus.WORKS_IN_SANDBOX and not attempt.execution_id:
            raise ValueError("works_in_sandbox needs a sandbox execution ID")
        with self._lock:
            attempt_id = f"attempt-{len(self._attempts) + 1}"
            self._attempts.append(replace(attempt, id=attempt_id))
            return attempt_id

    def set_fix_status(
        self,
        attempt_id: str,
        status: FixStatus,
        *,
        execution_id: str | None,
        reason: str | None,
    ) -> None:
        """Set status, execution ID and reason; ``works_in_sandbox`` needs an execution ID."""
        if status is FixStatus.WORKS_IN_SANDBOX and not execution_id:
            raise ValueError("works_in_sandbox needs a sandbox execution ID")
        with self._lock:
            for index, attempt in enumerate(self._attempts):
                if attempt.id == attempt_id:
                    self._attempts[index] = replace(
                        attempt, fix_status=status, execution_id=execution_id, reject_reason=reason
                    )
                    return
        raise KeyError(attempt_id)

    def attempts(self, run_id: str) -> Sequence[Attempt]:
        """Return the run's attempts in insertion order."""
        with self._lock:
            return [a for a in self._attempts if a.run_id == run_id]

    def start_run(self, run_id: str, started_at: datetime) -> RepairRunRow:
        """Create the run row, or return the existing one."""
        with self._lock:
            row = self._runs.get(run_id)
            if row is None:
                row = RepairRunRow(run_id=run_id, started_at=started_at)
                self._runs[run_id] = row
            return row

    def finish_run(self, run_id: str, outcome: RepairOutcome) -> None:
        """Record the outcome and the end time; ``KeyError`` for an unknown run."""
        with self._lock:
            row = self._runs[run_id]
            self._runs[run_id] = replace(row, ended_at=self._clock.now(), outcome=outcome)

    def run_row(self, run_id: str) -> RepairRunRow | None:
        """Return the run row or ``None`` (a test helper)."""
        with self._lock:
            return self._runs.get(run_id)

    def learning_state(self, run_id: str) -> LearningState | None:
        """Return the run's learning state or ``None``."""
        with self._lock:
            return self._learning.get(run_id)

    def set_learning_state(self, run_id: str, state: LearningState) -> None:
        """Record the run's learning state."""
        with self._lock:
            self._learning[run_id] = state

    def delete_run_records(self, run_id: str) -> int:
        """Delete the run's attempts, labels and run row; return how many rows went."""
        with self._lock:
            kept = [a for a in self._attempts if a.run_id != run_id]
            count = len(self._attempts) - len(kept)
            self._attempts = kept
            count += len(self._labels.pop(run_id, {}))
            if self._runs.pop(run_id, None) is not None:
                count += 1
            return count


class FakeJobVerdicts:
    """``JobVerdicts`` that returns the closure set for ``ctx.run_id``.

    A run with no closure and no default raises ``KeyError``, like the production class that
    raises on a missing payload key.
    """

    def __init__(
        self,
        closures: Mapping[str, RunClosure] | None = None,
        *,
        default: RunClosure | None = None,
    ) -> None:
        self._closures = dict(closures or {})
        self._default = default
        self.contexts: list[StageContext] = []

    def set(self, closure: RunClosure) -> None:
        """Return ``closure`` for the context whose run ID is ``closure.run_id``."""
        self._closures[closure.run_id] = closure

    def run_closure(self, ctx: StageContext) -> RunClosure:
        """Record the context and return its closure."""
        self.contexts.append(ctx)
        closure = self._closures.get(ctx.run_id, self._default)
        if closure is None:
            raise KeyError(ctx.run_id)
        return closure

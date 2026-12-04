"""The repair loop. Covers repair-loop R1.3, R1.4, R4.3-R4.5, R7.1, R8.3, R10.1, R10.3, R10.4,
R12.5, R18.5, R18.8.

``run_loop`` works through one failing step at a time. Before anything else it defers the repair
when the large-model quota of the job's key project is at 90% (R18.5). It then labels the cells and
runs rounds. A round builds the signature of the current error and tries, in this order: matching
recipes (library, candidate, proposed; environment-only fixes first), environment rules, code
rules, the data rules, and finally the repair agent. Every proposal, whatever its source, goes
through ``trial.try_proposal_outcome``: the single gate (necro-rules 3), the size limit and the
sandbox trial through the ``TrialRunner`` port (necro-rules 5). The loop never touches a number
from the paper (necro-rules 2) and reads nothing but the typed values of the repair ports
(necro-rules 4): a cell source, a masked error, the environment and the stored labels.

How a round ends:

* a trial that completes the requested level ends the repair as ``repaired`` / ``fix_tested``;
* a fix that works while the notebook fails at a later cell starts the next round with that error
  (R1.3); the accepted fixes stay in the working copy and in every later trial;
* a lost-data decision ends the loop at once as ``data_missing`` / ``data_unavailable``; no later
  round, recipe, rule or model fix runs (R12.5, necro-rules 6);
* a discontinued service ends it as ``unrepairable`` / ``external_service_discontinued``;
* the round limit, the total time and the per-round token budget end it as ``limits_reached`` with
  a diagnosis finding (R10);
* once the large-model quota is at 90% (or the agent met the 100% refusal), the round in progress
  finishes and no new round starts (R18.8);
* when nothing new is left to try, a rejection by cell protection or the literal guard means the
  only way forward is a scientific change: ``scientific_change_needed``; a failing install step
  means ``environment_not_installable``; anything else is ``limits_reached`` with a diagnosis
  that says no further fix could be tried.

Every finding of the repair is written to the injected ``FindingSink`` here: the working fixes
(presented as working only with the status ``works_in_sandbox``), the rejected scientific
proposals with their before/after snippet, the data decisions and the diagnosis.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from necromancer_worker.core.blobstore import BlobStore
from necromancer_worker.core.logging import get_logger
from necromancer_worker.core.stage import ErrorClass, StageContext
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.types import KeyUnavailable, ModelError, Tier
from necromancer_worker.repair.agent import AgentStop, RoundState, run_agent_round
from necromancer_worker.repair.breakage import BreakageKind, classify
from necromancer_worker.repair.diagnosis import diagnosis_finding
from necromancer_worker.repair.labeling import label_cells, label_units
from necromancer_worker.repair.ports import (
    CellOutcome,
    CellSource,
    FindingSink,
    ImportMap,
    PackageVersions,
    PredownloadOutcome,
    RecipeStore,
    RecoveryChecker,
    RepairFinding,
    RepairStore,
    TrialResult,
    TrialRunner,
)
from necromancer_worker.repair.recipes import matches, order
from necromancer_worker.repair.rewrite import apply_line, apply_pattern
from necromancer_worker.repair.rules_code import DEFAULT_DATA_DIR, code_rules
from necromancer_worker.repair.rules_data import DataAction, DataDecision, data_rules
from necromancer_worker.repair.rules_env import DEFAULT_DEPENDENCY_FILE, env_rules
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.signature import build_signature
from necromancer_worker.repair.tools import DEPENDENCY_FILES
from necromancer_worker.repair.trial import TrialContext, fix_finding, try_proposal_outcome
from necromancer_worker.repair.types import (
    Attempt,
    CellLabelRow,
    Edit,
    EnvironmentInfo,
    FailingStep,
    FixBundle,
    FixKind,
    FixProposal,
    FixSource,
    FixStatus,
    LimitHit,
    OutcomeKind,
    ReasonCode,
    Recipe,
    RecipeUse,
    RepairCell,
    RepairOutcome,
    Signature,
)
from necromancer_worker.repair.working_copy import WorkingCopy

_LOG = get_logger(__name__)

# The share of the daily large-model quota at which no new repair or round starts (R18.5, R18.8).
QUOTA_DEFER_FRACTION: Final[float] = 0.9
# The blob store the fix bundles go to; the repair process configures only this one (R15.2).
BLOB_STORE: Final[str] = "main"

_SNIPPET_LIMIT: Final[int] = 1500
_ENVIRONMENT_KINDS: Final[frozenset[FixKind]] = frozenset(
    {FixKind.MISSING_DEPENDENCY, FixKind.PACKAGE_VERSION}
)
# The fix kind an agent proposal gets for each breakage type that has no fix kind of its own.
_FIX_KIND: Final[Mapping[BreakageKind, FixKind]] = {
    BreakageKind.PACKAGE_VERSION: FixKind.PACKAGE_VERSION,
    BreakageKind.MISSING_DEPENDENCY: FixKind.MISSING_DEPENDENCY,
    BreakageKind.DEAD_DATA_LINK: FixKind.DEAD_DATA_LINK,
    BreakageKind.AUTHOR_PATH: FixKind.AUTHOR_PATH,
    BreakageKind.PLATFORM_LOCK_IN: FixKind.PLATFORM_LOCK_IN,
    BreakageKind.CELL_ORDER: FixKind.CELL_ORDER,
    BreakageKind.HARDWARE: FixKind.HARDWARE_FALLBACK,
    BreakageKind.INSTALL: FixKind.MISSING_DEPENDENCY,
}
_DEFAULT_FIX_KIND: Final[FixKind] = FixKind.PACKAGE_VERSION


@dataclass(frozen=True)
class RepairDeps:
    """Everything the loop needs besides the stage context: ports, settings and run facts.

    ``files`` are the text files of the working copy (``.py`` files, dependency files) and
    ``data_files`` the pre-downloaded data files relative to ``data_dir``; both default to none.
    ``retry_after_could_not_check`` is true when this stage is a retry after a ``could_not_check``
    (the link check then bypasses its cache). ``working_copy_root`` is the directory of the
    author's code, used by the signature to skip its frames.
    """

    cells: CellSource
    store: RepairStore
    recipes: RecipeStore
    trials: TrialRunner
    recovery: RecoveryChecker
    imports: ImportMap
    versions: PackageVersions
    findings: FindingSink
    adapter: ModelAdapter
    settings: RepairSettings
    files: Mapping[str, str] = field(default_factory=dict)
    data_files: Sequence[str] = ()
    data_dir: str = DEFAULT_DATA_DIR
    working_copy_root: str | None = None
    retry_after_could_not_check: bool = False


class _CumulativeTrials:
    """A ``TrialRunner`` that adds the fixes accepted in earlier rounds to every bundle.

    The working copy's bundle describes the changes of one round. A later round runs against the
    original run, so without the earlier fixes it would fail at the first error again.
    """

    def __init__(self, inner: TrialRunner) -> None:
        self._inner = inner
        self._accepted = FixBundle()

    def _merged(self, bundle: FixBundle) -> FixBundle:
        accepted = self._accepted
        return FixBundle(
            files={**accepted.files, **bundle.files},
            dependencies=bundle.dependencies or accepted.dependencies,
            cell_order=bundle.cell_order or accepted.cell_order,
        )

    def commit(self, bundle: FixBundle) -> None:
        """Keep a bundle that worked for every later trial."""
        self._accepted = self._merged(bundle)

    def try_fix(self, run_id: str, fix: FixBundle) -> TrialResult:
        return self._inner.try_fix(run_id, self._merged(fix))

    def run_cell(self, run_id: str, fix: FixBundle, cell_id: str) -> CellOutcome:
        return self._inner.run_cell(run_id, self._merged(fix), cell_id)

    def request_predownload(self, run_id: str, artifact_id: str) -> PredownloadOutcome:
        return self._inner.request_predownload(run_id, artifact_id)


@dataclass(frozen=True, slots=True)
class _Tried:
    """What trying one proposal means for the round.

    ``outcome`` ends the loop; ``advanced`` says a fix worked and the notebook fails somewhere
    else (``next_step``); ``skipped`` says the proposal was tried before and nothing ran.
    """

    outcome: RepairOutcome | None = None
    advanced: bool = False
    skipped: bool = False
    next_step: FailingStep | None = None

    @property
    def stops(self) -> bool:
        return self.outcome is not None or self.advanced


def _short(text: str) -> str:
    return text if len(text) <= _SNIPPET_LIMIT else text[: _SNIPPET_LIMIT - 3] + "..."


def _snippet(proposal: FixProposal) -> tuple[str | None, str | None]:
    """The before and after text of a rejected proposal's first edit, or its new cell order."""
    if proposal.edits:
        first = proposal.edits[0]
        return _short(first.old), _short(first.new)
    if proposal.cell_order is not None:
        return None, _short("cell order: " + ", ".join(proposal.cell_order))
    return None, None


def _key(proposal: FixProposal, wc: WorkingCopy) -> tuple[object, ...]:
    """What makes two proposals the same fix; an agent proposal is identified by its diff."""
    return (
        proposal.source,
        proposal.recipe_id,
        proposal.edits,
        proposal.dependencies,
        proposal.dependency_file,
        proposal.cell_order,
        wc.diff() if proposal.source is FixSource.MODEL else None,
    )


def _dependency_lines(text: str) -> tuple[str, ...]:
    stripped = (line.strip() for line in text.split("\n"))
    return tuple(line for line in stripped if line and not line.startswith("#"))


class _Loop:
    """State of one run of the loop. One instance per ``run_loop`` call."""

    def __init__(self, ctx: StageContext, deps: RepairDeps, blobs: BlobStore) -> None:
        self.ctx = ctx
        self.deps = deps
        self.blobs = blobs
        self.run_id = ctx.run_id
        self.trials = _CumulativeTrials(deps.trials)
        self.started = ctx.clock.monotonic()
        self.rounds_used = 0
        self.working_ids: list[str] = []
        self.worked_recipes: set[str] = set()
        self.quota_crossed = False
        # State of the error being repaired; reset when a fix works and a new error follows.
        self.tried: set[tuple[object, ...]] = set()
        self.rejected = 0
        self.ties: list[str] = []
        self.written: list[RepairFinding] = []
        # State of the round in progress.
        self.progress = False
        self.agent_stop: AgentStop | None = None
        self.context: TrialContext | None = None
        self.kind = BreakageKind.UNKNOWN
        # Set by ``start``.
        self.step: FailingStep
        self.wc: WorkingCopy
        self._environment: EnvironmentInfo

    # -- outcomes ----------------------------------------------------------------------------

    def _outcome(
        self,
        kind: OutcomeKind,
        reason: ReasonCode | None = None,
        *,
        limit: LimitHit | None = None,
        error_class: ErrorClass | None = None,
    ) -> RepairOutcome:
        return RepairOutcome(
            kind,
            reason,
            rounds_used=self.rounds_used,
            limit_hit=limit,
            error_class=error_class,
            fix_attempt_ids=tuple(self.working_ids),
        )

    def _failed(self, error_class: ErrorClass) -> RepairOutcome:
        return self._outcome(OutcomeKind.FAILED, error_class=error_class)

    def _elapsed(self) -> float:
        return self.ctx.clock.monotonic() - self.started

    def _out_of_time(self) -> bool:
        return self._elapsed() >= self.deps.settings.total_time_s

    # -- findings ----------------------------------------------------------------------------

    def _write(self, finding: RepairFinding) -> None:
        if finding not in self.written:
            self.written.append(finding)
            self.deps.findings.write(finding)

    def _signature(self) -> tuple[Signature, str | None]:
        return build_signature(self.step, self._environment, self.deps.working_copy_root)

    def _scientific(
        self,
        sig: Signature,
        reason: str,
        before: str | None,
        after: str | None,
        location: str,
    ) -> None:
        self.rejected += 1
        self._write(
            RepairFinding(
                run_id=self.run_id,
                finding_class="scientific",
                priority="high",
                what_broke=f"{sig.exception}: {sig.message}",
                why=(
                    f"A fix for this error would change scientific code, so it was not applied "
                    f"({reason}). This needs the author's attention."
                ),
                excerpt=reason,
                log_location=location,
                before=before,
                after=after,
                fix_status=FixStatus.REJECTED_SCIENTIFIC_CELL,
            )
        )

    def _stopped(self, limit: LimitHit | None, text: str) -> RepairOutcome:
        """End the repair because a limit was hit or nothing is left to try; write the diagnosis."""
        sig, _ = self._signature()
        attempts = self.deps.store.attempts(self.run_id)
        extra = tuple(f"candidate file (path tie): {path}" for path in self.ties)
        base = diagnosis_finding(
            self.run_id, limit or LimitHit.ROUNDS, sig, self.step.cell_id, attempts, extra
        )
        if limit is None:
            where = f"cell {self.step.cell_id}" if self.step.cell_id else "the install step"
            base = replace(
                base,
                what_broke=f"Repair stopped: {text}; {where} still fails.",
                why=(
                    f"The repair ended because {text}, after {len(attempts)} attempt(s). The last "
                    f"error at {where} was {sig.exception}: {sig.message} "
                    f"(package {sig.package})."
                ),
            )
        self._write(base)
        if self.step.kind == "install":
            return self._outcome(OutcomeKind.UNREPAIRABLE, ReasonCode.ENVIRONMENT_NOT_INSTALLABLE)
        return self._outcome(OutcomeKind.UNREPAIRABLE, ReasonCode.LIMITS_REACHED, limit=limit)

    def _exhausted(self) -> RepairOutcome:
        """Nothing new can be tried for the current error."""
        if self.step.kind == "install":
            return self._stopped(
                None, "the install never succeeded and no further fix could be tried"
            )
        if self.rejected:
            return self._outcome(OutcomeKind.UNREPAIRABLE, ReasonCode.SCIENTIFIC_CHANGE_NEEDED)
        return self._stopped(None, "no further fix could be tried")

    # -- the run -----------------------------------------------------------------------------

    def start(self) -> RepairOutcome | None:
        """Defer at 90% quota; read the run; label the cells. ``None`` means go on."""
        adapter = self.deps.adapter
        quota = adapter.quota_state(Tier.LARGE, self.ctx.confidential)
        if quota.fraction >= QUOTA_DEFER_FRACTION:
            return RepairOutcome(OutcomeKind.DEFERRED, not_before=adapter.next_day_boundary())
        cells = self.deps.cells.cells(self.run_id)
        self.step = self.deps.cells.failing(self.run_id)
        self._environment = self.deps.cells.environment(self.run_id)
        label_cells(self.run_id, cells, self.deps.store, adapter, self.ctx)
        self.wc = WorkingCopy(cells, self.deps.files)
        return None

    def run(self) -> RepairOutcome:
        early = self.start()
        if early is not None:
            return early
        while True:
            outcome = self._before_round()
            if outcome is None:
                outcome = self._round()
            if outcome is not None:
                return outcome

    def _before_round(self) -> RepairOutcome | None:
        if self.rounds_used >= self.deps.settings.max_rounds:
            return self._stopped(LimitHit.ROUNDS, "the limit of repair rounds was reached")
        if self._out_of_time():
            return self._stopped(LimitHit.TOTAL_TIME, "the total repair time was reached")
        if self.quota_crossed:
            return self._stopped(None, "the daily model quota is at 90%, so no new round starts")
        return None

    def _check_quota(self) -> None:
        state = self.deps.adapter.quota_state(Tier.LARGE, self.ctx.confidential)
        if state.fraction >= QUOTA_DEFER_FRACTION:
            self.quota_crossed = True

    # -- one round ---------------------------------------------------------------------------

    def _round(self) -> RepairOutcome | None:
        deps = self.deps
        self.rounds_used += 1
        self.wc.begin_round()
        self.progress = False
        self.agent_stop = None
        sig, version = self._signature()
        self.kind = classify(self.step, sig, self.wc.cells)
        self.context = TrialContext(
            round=self.rounds_used,
            signature=sig,
            package_version=version,
            environment=self._environment,
            blobs=self.blobs,
            clock=self.ctx.clock,
            working_copy_root=deps.working_copy_root,
        )

        for proposal in self._recipe_proposals(sig, version):
            tried = self._try(proposal)
            if tried.stops:
                return self._settle(tried)

        tried = self._rules()
        if tried.stops:
            return self._settle(tried)

        tried = self._agent()
        if tried.stops:
            return self._settle(tried)

        if self.agent_stop is AgentStop.ROUND_TOKENS:
            return self._stopped(
                LimitHit.ROUND_TOKENS, "the token budget of one repair round was reached"
            )
        if self.agent_stop is AgentStop.QUOTA:
            self.quota_crossed = True
        else:
            self._check_quota()
        if self.quota_crossed:
            return self._stopped(None, "the daily model quota is at 90%, so no new round starts")
        if not self.progress:
            return self._exhausted()
        return None

    def _settle(self, tried: _Tried) -> RepairOutcome | None:
        """End of the round after a proposal ended it: a terminal outcome or the next round."""
        if tried.outcome is not None:
            return tried.outcome
        if tried.next_step is None:
            return self._stopped(None, "the sandbox reported no new error and no completed run")
        self.step = tried.next_step
        self.tried = set()
        self.rejected = 0
        self.ties = []
        label_cells(self.run_id, self.wc.cells, self.deps.store, self.deps.adapter, self.ctx)
        self._check_quota()
        return None

    def _rules(self) -> _Tried:
        """Environment rules, code rules, then the data rules; the first that ends the round."""
        deps = self.deps
        step = self.step
        env_found = env_rules(
            self.kind, step, self._environment, deps.versions, deps.imports, self.wc
        )
        if env_found.error_class is not None:
            return _Tried(outcome=self._failed(env_found.error_class))
        for proposal in env_found:
            tried = self._try(proposal)
            if tried.skipped:
                continue
            if tried.stops:
                return tried
            break  # one version pin per round: the rounds bound the search (R6.1)
        found = code_rules(
            self.kind,
            step,
            self.wc,
            deps.data_files,
            labels=deps.store.labels(self.run_id),
            data_dir=deps.data_dir,
        )
        self.ties = list(found.candidates)
        for proposal in found.proposals:
            tried = self._try(proposal)
            if tried.stops:
                return tried
        decision = data_rules(
            self.kind,
            step,
            self.ctx,
            deps.recovery,
            self.trials,
            retry_after_could_not_check=deps.retry_after_could_not_check,
        )
        return self._data(decision)

    def _data(self, decision: DataDecision) -> _Tried:
        """Act on a data decision; a lost-data decision ends the loop at once (R12.5)."""
        if decision.action is DataAction.NETWORK_EXTERNAL and decision.error_class is not None:
            return _Tried(outcome=self._failed(decision.error_class))
        if decision.finding is not None:
            self._write(decision.finding)
        if decision.action is DataAction.DATA_MISSING:
            missing = self._outcome(OutcomeKind.DATA_MISSING, ReasonCode.DATA_UNAVAILABLE)
            return _Tried(outcome=missing)
        if decision.action is DataAction.UNREPAIRABLE:
            discontinued = self._outcome(
                OutcomeKind.UNREPAIRABLE, ReasonCode.EXTERNAL_SERVICE_DISCONTINUED
            )
            return _Tried(outcome=discontinued)
        if decision.action is DataAction.RETRY:
            retry = FixProposal(
                source=FixSource.RULE,
                kind=FixKind.DEAD_DATA_LINK,
                description="run again with the recovered copy of the data",
                explanation=decision.message,
            )
            return self._try(retry)
        return _Tried()

    # -- proposals ---------------------------------------------------------------------------

    def _recipe_proposals(self, sig: Signature, version: str | None) -> list[FixProposal]:
        found = [r for r in self.deps.recipes.lookup(sig) if matches(r, sig, version)]
        proposals: list[FixProposal] = []
        for recipe in order(found):
            proposals.extend(self._apply_recipe(recipe))
        return proposals

    def _apply_recipe(self, recipe: Recipe) -> list[FixProposal]:
        wc = self.wc
        before, after = recipe.before, recipe.after
        if recipe.kind in _ENVIRONMENT_KINDS:
            file = wc.dependency_file or next(
                (name for name in sorted(DEPENDENCY_FILES) if name in wc.files),
                DEFAULT_DEPENDENCY_FILE,
            )
            text = wc.files.get(file, "")
            if before is None:
                if not after or after in _dependency_lines(text):
                    return []
                changed: str | None = text.rstrip("\n") + ("\n" if text else "") + after + "\n"
            elif after is None:
                return []
            else:
                changed = apply_line(text, before, after)
            if changed is None:
                return []
            return [
                FixProposal(
                    source=FixSource.RECIPE,
                    kind=recipe.kind,
                    description=recipe.description,
                    dependencies=_dependency_lines(changed),
                    dependency_file=file,
                    recipe_id=recipe.id,
                )
            ]
        if before is None or after is None:
            return []
        targets = self._targets()
        edits: list[Edit] = []
        for path, cell_id, source in targets:
            new = apply_pattern(source, before, after)
            if new is not None and new != source:
                edits.append(Edit(path=path, old=source, new=new, cell_id=cell_id))
        groups: list[tuple[Edit, ...]] = [(edit,) for edit in edits]
        if len(edits) > 1:
            groups.append(tuple(edits))
        return [
            FixProposal(
                source=FixSource.RECIPE,
                kind=recipe.kind,
                description=recipe.description,
                edits=group,
                recipe_id=recipe.id,
            )
            for group in groups
        ]

    def _targets(self) -> list[tuple[str, str | None, str]]:
        """Every cell and ``.py`` file, the failing cell first: (path, cell ID, source)."""
        found: list[tuple[str, str | None, str]] = [
            (cell.notebook_path, cell.cell_id, cell.source) for cell in self.wc.cells
        ]
        found.extend(
            (path, None, text)
            for path, text in sorted(self.wc.files.items())
            if path.endswith(".py")
        )
        failing = [t for t in found if self.step.cell_id and t[1] == self.step.cell_id]
        return [*failing, *(t for t in found if t not in failing)]

    def _label_files(self, proposal: FixProposal) -> None:
        """Label the units of every ``.py`` file a proposal edits before it is checked (R3.1)."""
        for edit in proposal.edits:
            text = self.wc.files.get(edit.path)
            if edit.cell_id is None and text is not None and edit.path.endswith(".py"):
                label_units(
                    self.run_id, edit.path, text, self.deps.store, self.deps.adapter, self.ctx
                )

    def _try(self, proposal: FixProposal) -> _Tried:
        """Gate, trial and record one proposal; see ``trial.try_proposal_outcome``."""
        context = self.context
        if context is None:
            raise RuntimeError("a proposal is tried inside a round")
        key = _key(proposal, self.wc)
        if key in self.tried:
            self.wc.rollback()
            return _Tried(skipped=True)
        self.tried.add(key)
        if self._out_of_time():
            self.wc.rollback()
            return _Tried(
                outcome=self._stopped(LimitHit.TOTAL_TIME, "the total repair time was reached")
            )
        self.progress = True
        self._label_files(proposal)
        store = self.deps.store
        outcome = try_proposal_outcome(
            self.run_id,
            proposal,
            self.wc,
            store.labels(self.run_id),
            self.trials,
            store,
            self.deps.settings,
            context=context,
        )
        if outcome.error_class is not None:
            self.wc.rollback()
            return _Tried(outcome=self._failed(outcome.error_class))
        attempt = outcome.attempt
        status = attempt.fix_status
        self._record_use(proposal, status)
        if status is FixStatus.REJECTED_SCIENTIFIC_CELL:
            before, after = _snippet(proposal)
            self._scientific(
                context.signature,
                attempt.reject_reason or "rejected",
                before,
                after,
                f"repair attempt {attempt.id}",
            )
        result = outcome.result
        if status is not FixStatus.WORKS_IN_SANDBOX or result is None or attempt.id is None:
            self.wc.rollback()
            return _Tried()
        return self._worked(attempt, result)

    def _worked(self, attempt: Attempt, result: TrialResult) -> _Tried:
        if attempt.id is None:
            raise RuntimeError("a stored attempt has an ID")
        self.working_ids.append(attempt.id)
        self._write(fix_finding(self.run_id, attempt, log_location=f"repair attempt {attempt.id}"))
        if result.completed:
            return _Tried(outcome=self._outcome(OutcomeKind.REPAIRED, ReasonCode.FIX_TESTED))
        self.trials.commit(self.wc.bundle())
        return _Tried(advanced=True, next_step=result.failing)

    def _record_use(self, proposal: FixProposal, status: FixStatus | None) -> None:
        """Write the ``recipe_uses`` row of a recipe fix that was tried (R4.4)."""
        recipe_id = proposal.recipe_id
        if proposal.source is not FixSource.RECIPE or recipe_id is None:
            return
        if status is FixStatus.WORKS_IN_SANDBOX:
            use = RecipeUse(recipe_id, self.run_id, self.ctx.paper_id, FixStatus.WORKS_IN_SANDBOX)
            self.worked_recipes.add(recipe_id)
        elif status is FixStatus.FAILED_IN_SANDBOX and recipe_id not in self.worked_recipes:
            use = RecipeUse(recipe_id, self.run_id, self.ctx.paper_id, FixStatus.FAILED_IN_SANDBOX)
        else:
            return
        self.deps.recipes.record_use(use)

    # -- the repair agent --------------------------------------------------------------------

    def _agent(self) -> _Tried:
        deps = self.deps
        if self._out_of_time():
            return _Tried(
                outcome=self._stopped(LimitHit.TOTAL_TIME, "the total repair time was reached")
            )
        store = deps.store
        failing = next((c for c in self.wc.cells if c.cell_id == self.step.cell_id), None)
        earlier: list[RepairCell] = (
            []
            if failing is None
            else [
                c
                for c in self.wc.cells
                if c.notebook_path == failing.notebook_path and c.index < failing.index
            ]
        )

        def relabel(path: str, source: str) -> Mapping[str, CellLabelRow]:
            label_units(self.run_id, path, source, store, deps.adapter, self.ctx)
            return store.labels(self.run_id)

        state = RoundState(
            wc=self.wc,
            step=self.step,
            deps=tuple(c.cell_id for c in earlier),
            labels=store.labels(self.run_id),
            env=self._environment,
            attempts=store.attempts(self.run_id),
            trials=self.trials,
            kind=_FIX_KIND.get(self.kind, _DEFAULT_FIX_KIND),
            label_units=relabel,
            data_files=deps.data_files,
            data_dir=deps.data_dir,
        )
        result = run_agent_round(
            self.ctx, deps.adapter, state, deps.settings.round_token_budget,
            deps.settings.max_agent_turns,
        )  # fmt: skip
        self.agent_stop = result.stop
        sig, _ = self._signature()
        for rejected in result.rejected_edits:
            self._scientific(
                sig,
                rejected.reason or "rejected",
                _short(rejected.edit.old),
                _short(rejected.edit.new),
                f"repair agent round {self.rounds_used}",
            )
        if result.proposal is None:
            self.wc.rollback()
            return _Tried()
        return self._try(result.proposal)


def run_loop(ctx: StageContext, deps: RepairDeps) -> RepairOutcome:
    """Repair the failing step of the run and return how the repair ended.

    Returns ``deferred`` before any work when the large-model quota of the job's key project is
    at 90% (R18.5). A key that is not available gives ``failed`` / ``infrastructure`` and a model
    provider failure ``failed`` / ``network_external``; a trial or recovery outage gives the class
    of the outage. Findings go to ``deps.findings``; ``FindingSinkMissing`` is not handled here.
    """
    blobs = ctx.blobs.get(BLOB_STORE)
    if blobs is None:
        _LOG.error("the repair process has no blob store %s", BLOB_STORE)
        return RepairOutcome(OutcomeKind.FAILED, error_class=ErrorClass.INFRASTRUCTURE)
    loop = _Loop(ctx, deps, blobs)
    try:
        return loop.run()
    except KeyUnavailable:
        _LOG.error("the model key of this job is not available")
        return loop._failed(ErrorClass.INFRASTRUCTURE)
    except ModelError:
        _LOG.error("the model provider failed")
        return loop._failed(ErrorClass.NETWORK_EXTERNAL)


__all__ = ["BLOB_STORE", "QUOTA_DEFER_FRACTION", "RepairDeps", "run_loop"]

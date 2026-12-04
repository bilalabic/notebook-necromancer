"""Fetch the code snapshot at the right revision (code-pulse R1.1-R1.9, R1.14).

Only ports, types, revision and notebook_links are used. The stage layer passes the run
identity and a working directory in `SnapshotContext`; storage of the tree in the blob store
is a hook (`Ports.archive_snapshot`) so this module stays free of infrastructure imports.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from necromancer_worker.code_pulse.notebook_links import map_notebook_url
from necromancer_worker.code_pulse.notebooks import has_runnable_notebook
from necromancer_worker.code_pulse.ports import (
    CodePulseStore,
    CodeSource,
    FetchedCode,
    LinkChecker,
    PaperStore,
)
from necromancer_worker.code_pulse.revision import choose_revision
from necromancer_worker.code_pulse.types import (
    Artifact,
    LinkResult,
    PaperInfo,
    ReasonCode,
    RevisionChoice,
    RevisionSource,
)

log = logging.getLogger(__name__)

INTAKE_PREFIX = "necro-intake://"
MISSING_CODE_LABEL = "missing: code link"
ERROR_NETWORK = "network_external"
ERROR_INFRASTRUCTURE = "infrastructure"
MAX_CODE_CANDIDATES = 5


class SnapshotNetworkError(Exception):
    """Raised by a code adapter for a network or external-service failure."""


class AddressKind(StrEnum):
    """What the link state says about fetching."""

    FETCH = "fetch"
    MISSING = "missing"
    CHECK_FAILED = "check_failed"


@dataclass(frozen=True, slots=True)
class AddressDecision:
    """Where to fetch from, or why not."""

    kind: AddressKind
    address: str | None
    recovery_source: str | None = None
    recovered: bool = False


class SnapshotStatus(StrEnum):
    """Result class of `fetch_snapshot`."""

    FETCHED = "fetched"
    DATA_MISSING = "data_missing"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class SnapshotContext:
    """Run identity and a writable working directory for the snapshot."""

    run_id: str
    paper_id: str
    work_dir: Path


@dataclass(frozen=True, slots=True)
class Ports:
    """Ports used by `fetch_snapshot`. `archive_snapshot(run_id, root)` stores the tree."""

    papers: PaperStore
    source: CodeSource
    checker: LinkChecker
    store: CodePulseStore
    archive_snapshot: Callable[[str, Path], None] | None = None


@dataclass(frozen=True, slots=True)
class SnapshotOutcome:
    """What the stage needs from the snapshot step."""

    status: SnapshotStatus
    root: Path | None = None
    revision: RevisionChoice | None = None
    address: str | None = None
    recovered: bool = False
    recovery_source: str | None = None
    notebook_path: str | None = None
    level0_label: str | None = None
    reason_code: ReasonCode | None = None
    error_class: str | None = None
    finding: Mapping[str, str] | None = None
    snapshot_id: str | None = None
    artifact_id: str | None = None


@dataclass(frozen=True, slots=True)
class _FetchedCandidate:
    artifact: Artifact
    decision: AddressDecision
    address: str
    notebook_path: str | None
    root: Path
    revision: RevisionChoice
    snapshot_id: str | None
    work_dir: Path


def decide_code_address(link: LinkResult | None, paper: PaperInfo) -> AddressDecision:
    """Map a link state to a fetch decision. `could_not_check` never means missing."""
    if link is None:
        if paper.code_link_not_found:
            return AddressDecision(AddressKind.MISSING, None)
        return AddressDecision(AddressKind.CHECK_FAILED, None)
    if link.state == "alive":
        return AddressDecision(AddressKind.FETCH, link.address)
    if link.state == "recovered":
        return AddressDecision(
            AddressKind.FETCH, link.address, recovery_source=link.recovery_source, recovered=True
        )
    if link.state == "dead":
        if link.overall_recovery == "could_not_check":
            return AddressDecision(AddressKind.CHECK_FAILED, None)
        if link.lost:
            return AddressDecision(AddressKind.MISSING, None)
    return AddressDecision(AddressKind.CHECK_FAILED, None)


def _candidate_sort_key(artifact: Artifact) -> tuple[int, int, int, str, str]:
    """Deterministic priority key for code and notebook artifacts.

    Direct intake uploads come first, then ``code`` before ``notebook``, then
    repository sources before archive-only ``zenodo`` records, with normalized URL
    tie-breaking so rows written in the same transaction do not depend on random IDs.
    """
    intake = 0 if artifact.url.startswith(INTAKE_PREFIX) else 1
    kind = 0 if artifact.kind == "code" else 1
    source = 1 if artifact.source.lower() == "zenodo" else 0
    return (intake, kind, source, artifact.url.strip().rstrip("/").lower(), artifact.artifact_id)


def code_candidates(artifacts: Sequence[Artifact]) -> tuple[Artifact, ...]:
    """Return candidate code/notebook artifacts in deterministic priority order."""
    eligible = [artifact for artifact in artifacts if artifact.kind in ("code", "notebook")]
    eligible.sort(key=_candidate_sort_key)
    return tuple(eligible[:MAX_CODE_CANDIDATES])


def _missing(original: str | None, paper_id: str) -> SnapshotOutcome:
    finding: dict[str, str] = {"kind": "code_missing", "paper_id": paper_id}
    if original is not None:
        finding["original_address"] = original
    return SnapshotOutcome(
        status=SnapshotStatus.DATA_MISSING,
        address=original,
        level0_label=MISSING_CODE_LABEL,
        reason_code=ReasonCode.CODE_UNAVAILABLE,
        finding=finding,
    )


def _failed(error_class: str, address: str | None = None) -> SnapshotOutcome:
    return SnapshotOutcome(status=SnapshotStatus.FAILED, error_class=error_class, address=address)


def fetch_snapshot(
    ctx: SnapshotContext, ports: Ports, *, retry_after_outage: bool = False
) -> SnapshotOutcome:
    """Decide the address from the link state, fetch, choose and check out the revision."""
    paper = ports.papers.paper(ctx.paper_id)
    artifacts = tuple(ports.papers.artifacts(ctx.paper_id))
    candidates = code_candidates(artifacts)
    if not candidates:
        outcome = _missing(None, ctx.paper_id)
        _record_missing(ctx, ports)
        return outcome

    if len(candidates) == 1:
        single = _try_candidate(
            ctx, ports, candidates[0], paper, ctx.work_dir, retry_after_outage=retry_after_outage
        )
        if isinstance(single, SnapshotOutcome):
            if single.status is SnapshotStatus.DATA_MISSING:
                _record_missing(ctx, ports)
            return single
        return _finalize_candidate(ctx, ports, single)

    first_fetched: _FetchedCandidate | None = None
    first_missing_url: str | None = None
    first_failure: SnapshotOutcome | None = None
    for idx, artifact in enumerate(candidates):
        cand_dir = ctx.work_dir / f"cand-{idx}"
        result = _try_candidate(
            ctx, ports, artifact, paper, cand_dir, retry_after_outage=retry_after_outage
        )
        if isinstance(result, SnapshotOutcome):
            if result.status is SnapshotStatus.DATA_MISSING:
                if first_missing_url is None:
                    first_missing_url = artifact.url
            elif first_failure is None and not (
                first_fetched is not None
                and artifact.source.lower() == "zenodo"
                and result.error_class == ERROR_NETWORK
            ):
                first_failure = result
            shutil.rmtree(cand_dir, ignore_errors=True)
            continue
        if has_runnable_notebook(result.root, artifacts):
            if first_fetched is not None:
                shutil.rmtree(first_fetched.work_dir, ignore_errors=True)
            return _finalize_candidate(ctx, ports, result)
        log.info(
            "code candidate %s has no runnable Python notebook; checking next",
            artifact.artifact_id,
        )
        if first_fetched is None:
            first_fetched = result
        else:
            shutil.rmtree(cand_dir, ignore_errors=True)

    if first_failure is not None:
        if first_fetched is not None:
            shutil.rmtree(first_fetched.work_dir, ignore_errors=True)
        return first_failure
    if first_fetched is not None:
        return _finalize_candidate(ctx, ports, first_fetched)
    _record_missing(ctx, ports)
    return _missing(first_missing_url, ctx.paper_id)


def _record_missing(ctx: SnapshotContext, ports: Ports) -> None:
    ports.store.update_code_run(
        ctx.run_id,
        level0_label=MISSING_CODE_LABEL,
        reason_code=ReasonCode.CODE_UNAVAILABLE,
    )


def _try_candidate(
    ctx: SnapshotContext,
    ports: Ports,
    artifact: Artifact,
    paper: PaperInfo,
    work_dir: Path,
    *,
    retry_after_outage: bool,
) -> _FetchedCandidate | SnapshotOutcome:
    intake = artifact.url.startswith(INTAKE_PREFIX)
    decision: AddressDecision
    if intake:
        decision = AddressDecision(AddressKind.FETCH, artifact.url)
    else:
        try:
            link = ports.checker.check_and_recover(
                artifact, ctx.run_id, force_fresh=retry_after_outage
            )
        except (SnapshotNetworkError, ConnectionError, TimeoutError):
            return _failed(ERROR_NETWORK, artifact.url)
        decision = decide_code_address(link, paper)
    if decision.kind is AddressKind.CHECK_FAILED:
        return _failed(ERROR_NETWORK, artifact.url)
    if decision.kind is AddressKind.MISSING or decision.address is None:
        return _missing(artifact.url, ctx.paper_id)

    address = decision.address
    notebook_path: str | None = None
    if artifact.kind == "notebook" and not decision.recovered and not intake:
        ref = map_notebook_url(address)
        if ref is not None:
            address = f"https://github.com/{ref.owner.lower()}/{ref.repo}"
            notebook_path = ref.path
    return _checkout_candidate(ports, artifact, decision, address, notebook_path, paper, work_dir)


def _checkout_candidate(
    ports: Ports,
    artifact: Artifact,
    decision: AddressDecision,
    address: str,
    notebook_path: str | None,
    paper: PaperInfo,
    work_dir: Path,
) -> _FetchedCandidate | SnapshotOutcome:
    try:
        fetched: FetchedCode = ports.source.fetch(artifact, address, work_dir / "fetch")
    except (SnapshotNetworkError, ConnectionError, TimeoutError):
        return _failed(ERROR_NETWORK, address)
    except OSError:
        log.exception("snapshot fetch failed on local infrastructure")
        return _failed(ERROR_INFRASTRUCTURE, address)

    if paper.publication_date is None or not fetched.commits:
        reason = "no_publication_date" if fetched.commits else "no_commits"
        choice = RevisionChoice(None, None, RevisionSource.CURRENT, reason)
    else:
        choice = choose_revision(fetched.commits, paper.publication_date)
    try:
        root = fetched.root
        if choice.sha is not None:
            root = ports.source.checkout(fetched, choice.sha, work_dir / "checkout")
    except (SnapshotNetworkError, ConnectionError, TimeoutError):
        return _failed(ERROR_NETWORK, address)
    except OSError:
        log.exception("snapshot checkout failed on local infrastructure")
        return _failed(ERROR_INFRASTRUCTURE, address)

    snapshot_id = choice.sha or fetched.notebook_version or fetched.default_head
    return _FetchedCandidate(
        artifact=artifact,
        decision=decision,
        address=address,
        notebook_path=notebook_path,
        root=root,
        revision=choice,
        snapshot_id=snapshot_id,
        work_dir=work_dir,
    )


def _finalize_candidate(
    ctx: SnapshotContext, ports: Ports, candidate: _FetchedCandidate
) -> SnapshotOutcome:
    try:
        if ports.archive_snapshot is not None:
            ports.archive_snapshot(ctx.run_id, candidate.root)
    except (SnapshotNetworkError, ConnectionError, TimeoutError):
        return _failed(ERROR_NETWORK, candidate.address)
    except OSError:
        log.exception("snapshot archive failed on local infrastructure")
        return _failed(ERROR_INFRASTRUCTURE, candidate.address)

    ports.store.update_code_run(
        ctx.run_id, snapshot_id=candidate.snapshot_id, revision=candidate.revision
    )
    return SnapshotOutcome(
        status=SnapshotStatus.FETCHED,
        root=candidate.root,
        revision=candidate.revision,
        address=candidate.address,
        recovered=candidate.decision.recovered,
        recovery_source=candidate.decision.recovery_source,
        notebook_path=candidate.notebook_path,
        snapshot_id=candidate.snapshot_id,
        artifact_id=candidate.artifact.artifact_id,
    )

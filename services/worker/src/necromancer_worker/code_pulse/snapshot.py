"""Fetch the code snapshot at the right revision (code-pulse R1.1-R1.9, R1.14).

Only ports, types, revision and notebook_links are used. The stage layer passes the run
identity and a working directory in `SnapshotContext`; storage of the tree in the blob store
is a hook (`Ports.archive_snapshot`) so this module stays free of infrastructure imports.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from necromancer_worker.code_pulse.notebook_links import map_notebook_url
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


def _pick_artifact(artifacts: tuple[Artifact, ...]) -> Artifact | None:
    for kind in ("code", "notebook"):
        for artifact in artifacts:
            if artifact.kind == kind:
                return artifact
    return None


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
    artifact = _pick_artifact(tuple(ports.papers.artifacts(ctx.paper_id)))
    if artifact is None:
        outcome = _missing(None, ctx.paper_id)
        _record_missing(ctx, ports)
        return outcome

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
        _record_missing(ctx, ports)
        return _missing(artifact.url, ctx.paper_id)

    address = decision.address
    notebook_path: str | None = None
    if artifact.kind == "notebook" and not decision.recovered and not intake:
        ref = map_notebook_url(address)
        if ref is not None:
            address = f"https://github.com/{ref.owner.lower()}/{ref.repo}"
            notebook_path = ref.path
    return _fetch(ctx, ports, artifact, decision, address, notebook_path, paper)


def _record_missing(ctx: SnapshotContext, ports: Ports) -> None:
    ports.store.update_code_run(
        ctx.run_id,
        level0_label=MISSING_CODE_LABEL,
        reason_code=ReasonCode.CODE_UNAVAILABLE,
    )


def _fetch(
    ctx: SnapshotContext,
    ports: Ports,
    artifact: Artifact,
    decision: AddressDecision,
    address: str,
    notebook_path: str | None,
    paper: PaperInfo,
) -> SnapshotOutcome:
    try:
        fetched: FetchedCode = ports.source.fetch(artifact, address, ctx.work_dir / "fetch")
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
            root = ports.source.checkout(fetched, choice.sha, ctx.work_dir / "checkout")
        if ports.archive_snapshot is not None:
            ports.archive_snapshot(ctx.run_id, root)
    except (SnapshotNetworkError, ConnectionError, TimeoutError):
        return _failed(ERROR_NETWORK, address)
    except OSError:
        log.exception("snapshot checkout or archive failed on local infrastructure")
        return _failed(ERROR_INFRASTRUCTURE, address)

    snapshot_id = choice.sha or fetched.notebook_version or fetched.default_head
    ports.store.update_code_run(ctx.run_id, snapshot_id=snapshot_id, revision=choice)
    return SnapshotOutcome(
        status=SnapshotStatus.FETCHED,
        root=root,
        revision=choice,
        address=address,
        recovered=decision.recovered,
        recovery_source=decision.recovery_source,
        notebook_path=notebook_path,
        snapshot_id=snapshot_id,
    )

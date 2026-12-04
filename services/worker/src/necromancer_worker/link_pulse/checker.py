"""The one check-and-recover function of link-pulse.

Covers link-pulse R1.3, R6.3, R6.6, R10.1, R10.3, R10.5 and R10.6. ``check_and_recover`` is used
by the ``link_check`` stage and, through ``LinkPulseChecker``, by code-pulse and repair-loop, so a
link is judged the same way wherever it was found.

Steps (design.md "The library function"):

1. The run's stored row for the artifact comes back unchanged when it is lost (even with
   ``force_fresh``) and, without ``force_fresh``, when it exists at all. Otherwise a row of the
   same run with the same normalized URL is copied to this artifact without a request (R1.3).
2. Probe: a GitHub repository goes through the GitHub lookup, a DOI through ``LinkProbe`` at
   ``doi.org``, everything else through ``LinkProbe``; a malformed URL is ``could_not_check`` /
   ``invalid_url`` and sends nothing.
3. A ``dead`` link is recovered (``recover``); no other state reaches it (R6.3). ``lost`` is true
   only for a dead link of a known kind whose recovery says ``not_found`` for every applicable
   source or ``no_archive_source`` because no source applies to that kind (R6.6). An artifact
   kind the checker does not know is never searched and never lost: missing evidence is not
   evidence of loss (necro-rules 1 and 6).
4. The reference state and transition come from this artifact's earlier runs.
5. The row is stored (``replace`` only on ``force_fresh``) and its card goes to the finding sink
   with the row ID. The sink is resolved before any request is sent, so a missing sink fails
   the call before it writes a row whose card could then never be delivered.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final, Protocol
from urllib.parse import urlsplit

from necromancer_worker.core.clock import Clock
from necromancer_worker.link_pulse.applicability import (
    applicable_sources,
    is_lost,
    overall_status,
)
from necromancer_worker.link_pulse.findings import FindingSink, card_for
from necromancer_worker.link_pulse.history import reference_state, transition
from necromancer_worker.link_pulse.recovery import ArchiveSources, recover
from necromancer_worker.link_pulse.special import doi_url, is_github_repo
from necromancer_worker.link_pulse.store import (
    LinkCheckStore,
    LostRowImmutable,
    StoredCheck,
)
from necromancer_worker.link_pulse.types import (
    CheckResult,
    LinkArtifact,
    LinkState,
    OverallRecovery,
    ProbeResult,
    RecoveryResult,
    Transition,
)

logger = logging.getLogger(__name__)

KNOWN_KINDS: Final[frozenset[str]] = frozenset({"code", "data", "supplementary", "notebook"})
INVALID_URL: Final = "invalid_url"
UNKNOWN_KIND_NOTE: Final = "artifact_kind_not_searched"
INTAKE_URL_PREFIX: Final = "necro-intake://"
INTAKE_UPLOAD: Final = "intake_upload"


def is_intake_url(url: str) -> bool:
    """True for uploaded journal-intake code artifacts (not a public network link)."""
    return url.strip().lower().startswith(INTAKE_URL_PREFIX)


def _intake_alive(artifact: LinkArtifact, checked_at: datetime) -> CheckResult:
    """Synthetic alive result for an uploaded ``necro-intake://`` artifact (no probe/row/card)."""
    return CheckResult(
        state=LinkState.ALIVE,
        reason=INTAKE_UPLOAD,
        hops=(),
        final_url=artifact.url.strip(),
        per_source={},
        overall=None,
        unavailable_sources=(),
        lost=False,
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
        evidence={},
        rejected_candidates=(),
        reference_state=None,
        transition=Transition.FIRST_CHECK,
        checked_at=checked_at,
        duration_ms=0,
    )


class FindingSinkMissing(Exception):
    """No finding sink is registered; cards are never dropped silently (design "Library")."""


class Prober(Protocol):
    """Probes one URL over HTTP; ``LinkProbe`` implements it."""

    def probe(self, url: str) -> ProbeResult:
        """Return the hop chain and its classification."""
        ...


@dataclass(frozen=True)
class CheckerDeps:
    """Everything ``check_and_recover`` needs, injected so tests run on fakes.

    ``github`` classifies a GitHub repository URL (``special.github_state`` bound to its HTTP
    client and token). ``finding_sink`` is called at check time because reports registers the
    sink after link-pulse is wired; it returns ``None`` while none is registered.
    """

    probe: Prober
    github: Callable[[str], ProbeResult]
    sources: ArchiveSources
    store: LinkCheckStore
    finding_sink: Callable[[], FindingSink | None]
    clock: Clock


def _valid_url(url: str) -> bool:
    """True for an ``http`` or ``https`` URL with a host and a readable port."""
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)


def _probe(artifact: LinkArtifact, deps: CheckerDeps) -> ProbeResult:
    """Step 2: probe the artifact's URL by the rule that applies to it (R2.6, R2.7)."""
    url = artifact.url.strip()
    if is_github_repo(url):
        return deps.github(url)
    doi = doi_url(url)
    if doi is not None:
        return deps.probe.probe(doi)
    if not _valid_url(url):
        logger.warning("link check artifact=%s has a malformed url", artifact.artifact_id)
        return ProbeResult(
            hops=(), state=LinkState.COULD_NOT_CHECK, reason=INVALID_URL, final_url=None
        )
    return deps.probe.probe(url)


def _unsearched(note: str) -> RecoveryResult:
    """A recovery that asked nothing and so concludes nothing: ``could_not_check``, not lost."""
    return RecoveryResult(
        per_source={},
        overall=OverallRecovery.COULD_NOT_CHECK,
        unavailable_sources=(),
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
        evidence={"recovery": note},
    )


def _is_lost(artifact: LinkArtifact, state: LinkState, recovery: RecoveryResult | None) -> bool:
    """``lost`` (R6.6), recomputed from the evidence rather than trusted from the recovery.

    It needs a dead link, a kind the checker knows and an overall status that is exactly what
    the per-source statuses of the applicable sources give, so a partial search is never lost.
    """
    if state is not LinkState.DEAD or recovery is None or artifact.kind not in KNOWN_KINDS:
        return False
    overall = overall_status(applicable_sources(artifact), recovery.per_source)
    return overall is recovery.overall and is_lost(state, overall)


def _stored_result(deps: CheckerDeps, run_id: str, artifact_id: str) -> CheckResult:
    """The row a concurrent writer or a lost-row refusal left in place."""
    stored = deps.store.row(run_id, artifact_id)
    if stored is None:  # pragma: no cover - the store refused a row it then cannot return
        raise LostRowImmutable(f"row of artifact {artifact_id} in run {run_id} is missing")
    return stored.result


def _persist(
    artifact: LinkArtifact,
    run_id: str,
    result: CheckResult,
    deps: CheckerDeps,
    sink: FindingSink,
    *,
    force_fresh: bool,
) -> CheckResult:
    """Step 5: store the row, then hand its card to the sink with the row ID."""
    try:
        stored: StoredCheck = deps.store.put(run_id, artifact, result, replace=force_fresh)
    except LostRowImmutable:
        # A lost row appeared between step 1 and now: it is returned unchanged (R10.6).
        return _stored_result(deps, run_id, artifact.artifact_id)
    card = card_for(artifact, stored.result, stored.row_id, run_id)
    if card is not None:
        sink.add_finding(run_id, card)
    return stored.result


def check_and_recover(
    artifact: LinkArtifact,
    run_id: str,
    deps: CheckerDeps,
    *,
    force_fresh: bool = False,
) -> CheckResult:
    """Check one artifact, recover it when dead, store the row and send its card (R10.1).

    Uploaded submission artifacts (``necro-intake://``) are not public links; they return
    ``alive`` at their own address without any network call, stored row or finding card.
    Raises ``FindingSinkMissing`` when a check has to be done and no sink is registered.
    """
    if is_intake_url(artifact.url):
        return _intake_alive(artifact, deps.clock.now())

    existing = deps.store.row(run_id, artifact.artifact_id)
    if existing is not None and (existing.result.lost or not force_fresh):
        return existing.result

    sink = deps.finding_sink()
    if sink is None:
        raise FindingSinkMissing("no finding sink is registered")

    if not force_fresh:
        shared = deps.store.row_by_url(run_id, artifact.normalized_url)
        if shared is not None:
            reference = reference_state(deps.store.previous_states(artifact.artifact_id, run_id))
            copied = replace(
                shared.result,
                reference_state=reference,
                transition=transition(reference, shared.result.state),
            )
            return _persist(artifact, run_id, copied, deps, sink, force_fresh=False)

    started = deps.clock.monotonic()
    checked_at = deps.clock.now()
    probed = _probe(artifact, deps)

    recovery: RecoveryResult | None = None
    if probed.state is LinkState.DEAD:
        if artifact.kind in KNOWN_KINDS:
            recovery = recover(artifact, deps.sources, checked_at, fresh=force_fresh)
        else:
            logger.warning(
                "link check artifact=%s has unknown kind %r; no recovery search",
                artifact.artifact_id,
                artifact.kind,
            )
            recovery = _unsearched(UNKNOWN_KIND_NOTE)

    state = probed.state
    if (
        recovery is not None
        and recovery.overall is OverallRecovery.FOUND
        and recovery.new_address is not None
    ):
        state = LinkState.RECOVERED

    reference = reference_state(deps.store.previous_states(artifact.artifact_id, run_id))
    duration_ms = max(0, round((deps.clock.monotonic() - started) * 1000))
    result = CheckResult(
        state=state,
        reason=probed.reason,
        hops=probed.hops,
        final_url=probed.final_url,
        per_source=dict(recovery.per_source) if recovery else {},
        overall=recovery.overall if recovery else None,
        unavailable_sources=recovery.unavailable_sources if recovery else (),
        lost=_is_lost(artifact, state, recovery),
        new_address=recovery.new_address if recovery else None,
        recovery_source=recovery.recovery_source if recovery else None,
        recovery_ref=recovery.recovery_ref if recovery else None,
        evidence=dict(recovery.evidence) if recovery else {},
        rejected_candidates=recovery.rejected_candidates if recovery else (),
        reference_state=reference,
        transition=transition(reference, state),
        checked_at=checked_at,
        duration_ms=duration_ms,
    )
    return _persist(artifact, run_id, result, deps, sink, force_fresh=force_fresh)

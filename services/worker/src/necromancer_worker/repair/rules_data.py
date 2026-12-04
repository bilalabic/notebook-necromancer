"""Data and external-service rules. Covers repair-loop R6.3, R6.8, R12.1-R12.4.

Two breakage kinds are handled here: a dead data link and an external service that cannot be
reached. The rules never change code and never touch data. They return a ``DataDecision`` and no
``FixProposal``, so no edit can come out of them (R12.2). Recovered data reaches the sandbox only
through code-pulse's pre-download of the address that link-pulse recorded for the original URL
(R6.3); this module never downloads, never writes ``artifacts`` and never names a data source of
its own. A "similar" dataset, an archive search of its own or a generated file cannot occur here:
a retry is decided only for a link that is ``dead`` with a ``recovered`` copy at a recorded
address that code-pulse then pre-downloaded.

Decision table (the first matching row wins; ``could_not_check`` is checked before everything):

====================================  =====================================================
link-pulse says                        decision
====================================  =====================================================
state or any recovery source is       ``network_external`` and "could not be checked"
``could_not_check``                    (R12.4); never ``data_missing``
data link ``dead`` and ``lost``        ``data_missing`` / ``data_unavailable`` and a finding
                                       that names the file (R12.1)
data link ``dead`` and ``recovered``  pre-download, then retry; the finding records the new
                                       address and its source (R12.3)
service ``dead``                       ``unrepairable`` / ``external_service_discontinued``
                                       and a finding that names the service (R6.8)
``alive``                              no fix; a finding says that the link or service
                                       answers and the run needs network access
anything else                          no fix; a finding says what was and was not found
====================================  =====================================================

``data_missing`` is decided only for a ``dead`` data link whose ``lost`` flag is true: link-pulse
sets that flag when every applicable source answered ``not_found`` or ``no_archive_source``. A
missing answer, an outage, a link that is not one of the paper's artifacts and an inconsistent
result all fall to "no fix" or ``network_external``, never to ``data_missing`` (necro-rules 1, 6).

Error text is data from a paper's repository; it is only matched with regular expressions.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import unquote, urlsplit

from necromancer_worker.core.ids import stable_key
from necromancer_worker.core.stage import ErrorClass, StageContext
from necromancer_worker.repair.breakage import BreakageKind, _has_data_extension, _urls
from necromancer_worker.repair.ports import (
    ArtifactRef,
    FindingClass,
    FindingPriority,
    PredownloadOutcome,
    RecoveryChecker,
    RecoveryResult,
    RepairFinding,
    TrialRunner,
)
from necromancer_worker.repair.types import FailingStep, OutcomeKind, ReasonCode

COULD_NOT_CHECK_TEXT = "could not be checked"
SERVICE_ARTIFACT_KIND = "service"
_EXCERPT_LIMIT = 400
_UNKNOWN_FILE = "(unnamed data file)"


class DataAction(StrEnum):
    """What the caller does with a ``DataDecision``."""

    NOT_APPLICABLE = "not_applicable"
    """The breakage kind is not handled here; try the next rule."""
    RETRY = "retry"
    """Recovered data is pre-downloaded; run the sandbox again."""
    DATA_MISSING = "data_missing"
    """The data is lost; the stage ends as ``data_missing`` at once (R12.5)."""
    UNREPAIRABLE = "unrepairable"
    """The external service is discontinued; the stage ends as ``unrepairable``."""
    NETWORK_EXTERNAL = "network_external"
    """Something could not be checked; the stage fails with ``network_external``."""
    NO_FIX = "no_fix"
    """No data fix exists here; the loop goes on with other sources. The finding says why."""


@dataclass(frozen=True, slots=True)
class DataDecision:
    """The decision of ``data_rules``.

    ``outcome``, ``reason_code`` and ``error_class`` are the stage result the decision implies
    for ``data_missing``, ``unrepairable`` and ``network_external``. ``finding`` is the finding to
    write; it is ``None`` for ``not_applicable`` and ``network_external``. ``address`` and
    ``source`` are the recovered address and its source (also on the finding). ``message`` is a
    short factual text, "could not be checked" for ``network_external``.
    """

    action: DataAction
    outcome: OutcomeKind | None = None
    reason_code: ReasonCode | None = None
    error_class: ErrorClass | None = None
    finding: RepairFinding | None = None
    artifact_id: str | None = None
    address: str | None = None
    source: str | None = None
    message: str = ""

    def __post_init__(self) -> None:
        expected = _EXPECTED_RESULT[self.action]
        if (self.outcome, self.reason_code, self.error_class) != expected:
            raise ValueError(f"inconsistent data decision for {self.action.value}")
        if self.action is DataAction.DATA_MISSING and self.finding is None:
            raise ValueError("a data_missing decision needs a finding that names the file")


_EXPECTED_RESULT: dict[
    DataAction, tuple[OutcomeKind | None, ReasonCode | None, ErrorClass | None]
] = {
    DataAction.NOT_APPLICABLE: (None, None, None),
    DataAction.RETRY: (None, None, None),
    DataAction.NO_FIX: (None, None, None),
    DataAction.DATA_MISSING: (OutcomeKind.DATA_MISSING, ReasonCode.DATA_UNAVAILABLE, None),
    DataAction.UNREPAIRABLE: (
        OutcomeKind.UNREPAIRABLE,
        ReasonCode.EXTERNAL_SERVICE_DISCONTINUED,
        None,
    ),
    DataAction.NETWORK_EXTERNAL: (None, None, ErrorClass.NETWORK_EXTERNAL),
}


# ---------------------------------------------------------------- what the error names


def _error_urls(step: FailingStep) -> list[str]:
    return [*_urls(step.message), *_urls(step.traceback)]


def _data_url(step: FailingStep) -> str | None:
    """The URL of the failed data read: the first with a data file extension, else the first."""
    found = _error_urls(step)
    for url in found:
        if _has_data_extension(url):
            return url
    return found[0] if found else None


def _service_url(step: FailingStep) -> str | None:
    found = _error_urls(step)
    return found[0] if found else None


def _file_name(url: str) -> str:
    """The file a data URL names: its last path segment, else the host."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return _UNKNOWN_FILE
    name = unquote(parts.path).rsplit("/", 1)[-1].strip()
    return name or parts.hostname or _UNKNOWN_FILE


def _service_name(url: str) -> str:
    """The service a URL names: its host."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        host = None
    return host or url


# ---------------------------------------------------------------- findings


def _excerpt(step: FailingStep) -> str:
    text = f"{step.error_type}: {step.message}".strip()
    return text if len(text) <= _EXCERPT_LIMIT else text[: _EXCERPT_LIMIT - 3] + "..."


def _log_location(step: FailingStep, result: RecoveryResult | None) -> str:
    if result is not None and result.recovery_ref:
        return f"link check {result.recovery_ref}"
    return f"cell {step.cell_id}" if step.cell_id else "install step"


def _finding(
    ctx: StageContext,
    step: FailingStep,
    result: RecoveryResult | None,
    *,
    finding_class: FindingClass,
    priority: FindingPriority,
    what_broke: str,
    why: str,
    before: str | None = None,
    after: str | None = None,
    data_file: str | None = None,
    address: str | None = None,
    source: str | None = None,
) -> RepairFinding:
    return RepairFinding(
        run_id=ctx.run_id,
        finding_class=finding_class,
        priority=priority,
        what_broke=what_broke,
        why=why,
        excerpt=_excerpt(step),
        log_location=_log_location(step, result),
        before=before,
        after=after,
        data_file=data_file,
        address=address,
        source=source,
    )


def _searched(result: RecoveryResult) -> str:
    """Where recovery was searched, as far as link-pulse's result tells (R12.1)."""
    if result.overall_recovery == "no_archive_source":
        return "no archive source applies to this link"
    if result.overall_recovery == "not_found":
        return "every archive source that applies to this link, and none had a copy"
    return "no archive search result is recorded"


# ---------------------------------------------------------------- decisions


def _could_not_check(artifact: ArtifactRef | None, what: str) -> DataDecision:
    return DataDecision(
        action=DataAction.NETWORK_EXTERNAL,
        error_class=ErrorClass.NETWORK_EXTERNAL,
        artifact_id=artifact.artifact_id if artifact is not None else None,
        message=f"{what} {COULD_NOT_CHECK_TEXT}",
    )


def _no_fix(
    ctx: StageContext,
    step: FailingStep,
    result: RecoveryResult | None,
    artifact: ArtifactRef | None,
    *,
    what_broke: str,
    why: str,
    priority: FindingPriority = "low",
) -> DataDecision:
    return DataDecision(
        action=DataAction.NO_FIX,
        finding=_finding(
            ctx,
            step,
            result,
            finding_class="plumbing",
            priority=priority,
            what_broke=what_broke,
            why=why,
        ),
        artifact_id=artifact.artifact_id if artifact is not None else None,
        message=why,
    )


def _is_could_not_check(result: RecoveryResult) -> bool:
    return result.state == "could_not_check" or result.overall_recovery == "could_not_check"


def _dead_data_link(
    ctx: StageContext,
    step: FailingStep,
    recovery: RecoveryChecker,
    trials: TrialRunner,
    force_fresh: bool,
) -> DataDecision:
    url = _data_url(step)
    if url is None:
        return _no_fix(
            ctx,
            step,
            None,
            None,
            what_broke="A data read failed, and the error names no URL.",
            why="No link was checked because the error text names no URL.",
        )
    name = _file_name(url)
    artifact = recovery.artifact_for_url(ctx.paper_id, url)
    if artifact is None:
        return _no_fix(
            ctx,
            step,
            None,
            None,
            what_broke=f"The data file {name} could not be read from {url}.",
            why=(
                "The URL is not one of the paper's published artifacts, so no link check or "
                "recovery search was made. The file is not reported as lost."
            ),
        )
    result = recovery.check_and_recover(artifact, ctx.run_id, force_fresh=force_fresh)
    if _is_could_not_check(result):
        return _could_not_check(artifact, f"The data link of {name}")
    if result.state == "alive":
        return _no_fix(
            ctx,
            step,
            result,
            artifact,
            what_broke=f"The data file {name} could not be read from {url}.",
            why=(
                "The link answers now, so the data is not lost; the run read it without network "
                "access or the host failed briefly. The data needs network access."
            ),
        )
    if result.state == "dead" and result.lost:
        return DataDecision(
            action=DataAction.DATA_MISSING,
            outcome=OutcomeKind.DATA_MISSING,
            reason_code=ReasonCode.DATA_UNAVAILABLE,
            finding=_finding(
                ctx,
                step,
                result,
                finding_class="data_missing",
                priority="high",
                what_broke=f"The data file {name} is gone: {url} is dead.",
                why=(
                    f"The link is dead and no copy was found. Recovery searched: "
                    f"{_searched(result)}. No data was created or substituted."
                ),
                data_file=name,
            ),
            artifact_id=artifact.artifact_id,
            message=f"data file {name} is lost",
        )
    if result.state == "dead" and result.overall_recovery == "recovered" and result.address:
        return _retry_with_recovered(ctx, step, trials, artifact, result, url, name)
    return _no_fix(
        ctx,
        step,
        result,
        artifact,
        what_broke=f"The data file {name} could not be read from {url}.",
        why=(
            "The link check did not end in a recovered copy and did not declare the file "
            "lost, so nothing was changed and the file is not reported as lost."
        ),
        priority="medium",
    )


def _retry_with_recovered(
    ctx: StageContext,
    step: FailingStep,
    trials: TrialRunner,
    artifact: ArtifactRef,
    result: RecoveryResult,
    url: str,
    name: str,
) -> DataDecision:
    """Ask code-pulse to pre-download the recorded address of the original data (R6.3)."""
    address = result.address
    if address is None:  # guarded by the caller; keeps the type narrow
        raise ValueError("a recovered result needs an address")
    outcome: PredownloadOutcome = trials.request_predownload(ctx.run_id, artifact.artifact_id)
    if outcome.status == "could_not_check":
        return _could_not_check(artifact, f"The recovered copy of {name}")
    if outcome.status == "not_available":
        return _no_fix(
            ctx,
            step,
            result,
            artifact,
            what_broke=f"The data file {name} could not be read from {url}.",
            why=(
                f"A recovered copy was recorded at {address}, but the pre-download of it was not "
                "available, so the run was not retried. The file is not reported as lost."
            ),
            priority="medium",
        )
    source = result.source
    where = f" ({source})" if source else ""
    return DataDecision(
        action=DataAction.RETRY,
        finding=_finding(
            ctx,
            step,
            result,
            finding_class="plumbing",
            priority="medium",
            what_broke=f"The data file {name} is no longer served at {url}.",
            why=(
                f"The original file was recovered at {address}{where} and pre-downloaded for "
                "the next run."
            ),
            before=url,
            after=address,
            data_file=name,
            address=address,
            source=source,
        ),
        artifact_id=artifact.artifact_id,
        address=address,
        source=source,
        message=f"recovered copy of {name} pre-downloaded",
    )


def _external_service(
    ctx: StageContext,
    step: FailingStep,
    recovery: RecoveryChecker,
    force_fresh: bool,
) -> DataDecision:
    url = _service_url(step)
    if url is None:
        return _no_fix(
            ctx,
            step,
            None,
            None,
            what_broke="A call to an external service failed, and the error names no URL.",
            why="The service was not checked because the error text names no URL.",
        )
    service = _service_name(url)
    artifact = recovery.artifact_for_url(ctx.paper_id, url) or ArtifactRef(
        artifact_id=stable_key(SERVICE_ARTIFACT_KIND, ctx.paper_id, service),
        paper_id=ctx.paper_id,
        url=url,
        kind=SERVICE_ARTIFACT_KIND,
    )
    result = recovery.check_and_recover(artifact, ctx.run_id, force_fresh=force_fresh)
    if _is_could_not_check(result):
        return _could_not_check(artifact, f"The service {service}")
    if result.state == "dead":
        return DataDecision(
            action=DataAction.UNREPAIRABLE,
            outcome=OutcomeKind.UNREPAIRABLE,
            reason_code=ReasonCode.EXTERNAL_SERVICE_DISCONTINUED,
            finding=_finding(
                ctx,
                step,
                result,
                finding_class="unrepairable",
                priority="medium",
                what_broke=f"The external service {service} no longer answers.",
                why=(
                    f"The service at {url} is dead, so a notebook step that calls it cannot "
                    "run. No data was created or substituted."
                ),
            ),
            artifact_id=artifact.artifact_id,
            message=f"service {service} is discontinued",
        )
    return _no_fix(
        ctx,
        step,
        result,
        artifact,
        what_broke=f"A call to the external service {service} failed.",
        why=(
            f"The service at {url} answers now. The notebook needs network access to reach it, "
            "and the sandbox runs without it."
        ),
    )


def data_rules(
    kind: BreakageKind,
    step: FailingStep,
    ctx: StageContext,
    recovery: RecoveryChecker,
    trials: TrialRunner,
    *,
    retry_after_could_not_check: bool = False,
) -> DataDecision:
    """Decide what to do about a dead data link or an unreachable service (R6.3, R6.8, R12).

    ``retry_after_could_not_check`` is true when this stage is a retry after an earlier
    ``could_not_check``: the link check then runs with ``force_fresh`` so that cached answers are
    bypassed. Other kinds give ``not_applicable``. The function writes nothing: not a file, not an
    artifact, not a finding; the caller stores the finding of the decision.
    """
    if kind is BreakageKind.DEAD_DATA_LINK:
        return _dead_data_link(ctx, step, recovery, trials, retry_after_could_not_check)
    if kind is BreakageKind.EXTERNAL_SERVICE:
        return _external_service(ctx, step, recovery, retry_after_could_not_check)
    return DataDecision(action=DataAction.NOT_APPLICABLE)

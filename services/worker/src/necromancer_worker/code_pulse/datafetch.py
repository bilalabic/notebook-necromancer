"""Network-on data pre-download in the worker (code-pulse R11.1, R11.2, R11.4-R11.9, R16.6).

Runs only in the worker step that has network access and executes no snapshot code. Files are
stored by SHA-256 under ``necro_data/<run_id>/files/<sha256>`` with a ``manifest.json`` that
maps each original URL to its file, size and hash. A missing file stays missing: nothing is
generated, imputed or substituted.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from necromancer_worker.code_pulse.ports import LinkChecker
from necromancer_worker.code_pulse.snapshot import ERROR_NETWORK, SnapshotNetworkError
from necromancer_worker.code_pulse.types import Artifact, LinkResult, ReasonCode
from necromancer_worker.core.blobstore import BlobStore  # type: ignore[import-not-found, unused-ignore]
from necromancer_worker.core.http import HttpClient, Unavailable  # type: ignore[import-not-found, unused-ignore]

log = logging.getLogger(__name__)

DATA_KIND = "data"
BUDGET_DOWNLOAD = "budget_exceeded:download"
MANIFEST_NAME = "manifest.json"
_CHECK_ERRORS = (SnapshotNetworkError, ConnectionError, TimeoutError)


class RunContext(Protocol):
    """The part of the stage context this module needs."""

    @property
    def run_id(self) -> str: ...


class DataStatus(StrEnum):
    """Result class of a pre-download."""

    DOWNLOADED = "downloaded"
    DATA_MISSING = "data_missing"
    FAILED = "failed"
    BUDGET_EXCEEDED = "budget_exceeded"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class DownloadedFile:
    """One stored file. `url` is the address the notebook asks for."""

    artifact_id: str
    url: str
    fetched_from: str
    key: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class DataOutcome:
    """What the stage needs from the pre-download step."""

    status: DataStatus
    files: tuple[DownloadedFile, ...] = ()
    manifest_key: str | None = None
    missing: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    error_class: str | None = None
    reason_code: ReasonCode | None = None
    stopped_by: str | None = None
    findings: tuple[Mapping[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class _Target:
    artifact: Artifact
    fetch_url: str


def data_prefix(run_id: str) -> str:
    """Blob prefix of a run's pre-downloaded data."""
    return f"necro_data/{run_id}"


def file_key(run_id: str, sha256: str) -> str:
    """Blob key of a file, named by its content hash."""
    return f"{data_prefix(run_id)}/files/{sha256}"


def manifest_key(run_id: str) -> str:
    """Blob key of the run's manifest."""
    return f"{data_prefix(run_id)}/{MANIFEST_NAME}"


def _is_http(url: str) -> bool:
    return url.lower().startswith(("http://", "https://"))


def _failed(failed: Sequence[str], skipped: Sequence[str] = ()) -> DataOutcome:
    return DataOutcome(
        status=DataStatus.FAILED,
        failed=tuple(failed),
        skipped=tuple(skipped),
        error_class=ERROR_NETWORK,
    )


def _classify(link: LinkResult) -> str:
    """Return 'fetch', 'lost' or 'unchecked'. `could_not_check` is never 'lost'."""
    if link.state in ("alive", "recovered"):
        return "fetch"
    if link.state == "dead":
        if link.overall_recovery == "could_not_check":
            return "unchecked"
        if link.lost:
            return "lost"
    return "unchecked"


def _fetch_address(link: LinkResult, artifact: Artifact) -> str:
    return link.address or artifact.url


def _download(
    ctx: RunContext,
    targets: Sequence[_Target],
    http: HttpClient,
    blob: BlobStore,
    budget_bytes: int | None,
    skipped: Sequence[str],
) -> tuple[list[DownloadedFile], DataOutcome | None]:
    """Download each target. Return the stored files and a stop outcome, if any."""
    stored: list[DownloadedFile] = []
    used = 0
    for target in targets:
        artifact = target.artifact
        response = http.get(target.fetch_url)
        if isinstance(response, Unavailable):
            log.warning(
                "data download unavailable artifact=%s kind=%s",
                artifact.artifact_id,
                response.kind,
            )
            return stored, _failed([artifact.artifact_id], skipped)
        if not 200 <= response.status_code < 300:
            log.warning(
                "data download refused artifact=%s status=%d",
                artifact.artifact_id,
                response.status_code,
            )
            return stored, _failed([artifact.artifact_id], skipped)
        remaining = None if budget_bytes is None else budget_bytes - used
        declared = response.headers.get("Content-Length")
        if (
            remaining is not None
            and declared is not None
            and declared.strip().isdigit()
            and int(declared) > remaining
        ):
            return stored, _over_budget(stored, skipped)
        data = response.content
        if remaining is not None and len(data) > remaining:
            return stored, _over_budget(stored, skipped)
        digest = hashlib.sha256(data).hexdigest()
        key = file_key(ctx.run_id, digest)
        blob.put(key, data)
        used += len(data)
        stored.append(
            DownloadedFile(
                artifact_id=artifact.artifact_id,
                url=artifact.url,
                fetched_from=target.fetch_url,
                key=key,
                size=len(data),
                sha256=digest,
            )
        )
        log.info("data file stored artifact=%s size=%d", artifact.artifact_id, len(data))
    return stored, None


def _over_budget(stored: Sequence[DownloadedFile], skipped: Sequence[str]) -> DataOutcome:
    return DataOutcome(
        status=DataStatus.BUDGET_EXCEEDED,
        files=tuple(stored),
        skipped=tuple(skipped),
        stopped_by=BUDGET_DOWNLOAD,
    )


def _write_manifest(
    ctx: RunContext, blob: BlobStore, files: Sequence[DownloadedFile], *, merge: bool
) -> str:
    key = manifest_key(ctx.run_id)
    entries: dict[str, dict[str, object]] = {}
    if merge and blob.exists(key):
        try:
            old = json.loads(blob.get(key))
            for item in old.get("files", []):
                entries[str(item["url"])] = dict(item)
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("existing data manifest unreadable; rewriting it")
    for f in files:
        entries[f.url] = {"url": f.url, "file": f.key, "size": f.size, "sha256": f.sha256}
    body = json.dumps({"files": [entries[u] for u in sorted(entries)]}, sort_keys=True)
    blob.put(key, body.encode("utf-8"), content_type="application/json")
    return key


def predownload(
    ctx: RunContext,
    artifacts: Sequence[Artifact],
    checker: LinkChecker,
    http: HttpClient,
    blob: BlobStore,
    budget_bytes: int | None,
    retry_after_outage: bool = False,
) -> DataOutcome:
    """Check every data artifact, then download from the alive or recovered address.

    A lost artifact ends in `data_missing` / `data_unavailable`. `could_not_check` anywhere,
    or a failed download, ends in `network_external` and wins over `data_missing`, so the
    retry sees the full picture. `retry_after_outage` forces a fresh link check.
    """
    targets: list[_Target] = []
    lost: list[Artifact] = []
    unchecked: list[str] = []
    skipped: list[str] = []
    seen: set[str] = set()
    for artifact in artifacts:
        if artifact.kind != DATA_KIND or artifact.url in seen:
            continue
        seen.add(artifact.url)
        if not _is_http(artifact.url):
            skipped.append(artifact.artifact_id)
            continue
        try:
            link = checker.check_and_recover(artifact, ctx.run_id, force_fresh=retry_after_outage)
        except _CHECK_ERRORS:
            unchecked.append(artifact.artifact_id)
            continue
        verdict = _classify(link)
        if verdict == "fetch":
            address = _fetch_address(link, artifact)
            if _is_http(address):
                targets.append(_Target(artifact, address))
            else:
                skipped.append(artifact.artifact_id)
        elif verdict == "lost":
            lost.append(artifact)
        else:
            unchecked.append(artifact.artifact_id)

    if unchecked:
        return _failed(unchecked, skipped)
    if lost:
        return DataOutcome(
            status=DataStatus.DATA_MISSING,
            missing=tuple(a.artifact_id for a in lost),
            skipped=tuple(skipped),
            reason_code=ReasonCode.DATA_UNAVAILABLE,
            findings=tuple(
                {
                    "kind": "data_missing",
                    "artifact_id": a.artifact_id,
                    "original_address": a.url,
                }
                for a in lost
            ),
        )

    stored, stop = _download(ctx, targets, http, blob, budget_bytes, skipped)
    if stop is not None:
        return stop
    key = _write_manifest(ctx, blob, stored, merge=False)
    return DataOutcome(
        status=DataStatus.DOWNLOADED,
        files=tuple(stored),
        manifest_key=key,
        skipped=tuple(skipped),
    )


def request_predownload_for(
    ctx: RunContext,
    artifact: Artifact,
    address: str,
    checker: LinkChecker,
    http: HttpClient,
    blob: BlobStore,
    budget_bytes: int | None,
) -> DataOutcome:
    """Download a recovered address for the repairer (R11.8).

    Only an address that link-pulse recorded as `recovered` for this artifact is fetched.
    Anything else is rejected without touching the network. The file is added to the run's
    manifest under the artifact's original URL.
    """
    latest = checker.latest(artifact)
    if (
        latest is None
        or latest.state != "recovered"
        or latest.address != address
        or not _is_http(address)
    ):
        log.info("predownload request rejected artifact=%s", artifact.artifact_id)
        return DataOutcome(status=DataStatus.REJECTED, failed=(artifact.artifact_id,))
    stored, stop = _download(ctx, [_Target(artifact, address)], http, blob, budget_bytes, ())
    if stop is not None:
        return stop
    key = _write_manifest(ctx, blob, stored, merge=True)
    return DataOutcome(status=DataStatus.DOWNLOADED, files=tuple(stored), manifest_key=key)


__all__ = [
    "BUDGET_DOWNLOAD",
    "DataOutcome",
    "DataStatus",
    "DownloadedFile",
    "RunContext",
    "data_prefix",
    "file_key",
    "manifest_key",
    "predownload",
    "request_predownload_for",
]

"""Data URLs found in code become artifacts of the paper and are link-checked."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit, urlunsplit

from necromancer_worker.code_pulse.ports import LinkChecker, PaperStore
from necromancer_worker.code_pulse.static_scan import ScanResult
from necromancer_worker.code_pulse.types import Artifact, LinkResult

logger = logging.getLogger(__name__)


def normalize_url(url: str) -> str:
    """Lowercase the scheme and host and drop the fragment."""
    parts = urlsplit(url.strip())
    netloc = parts.netloc
    if netloc:
        userinfo, sep, hostport = netloc.rpartition("@")
        netloc = f"{userinfo}{sep}{hostport.lower()}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, parts.query, ""))


def register_code_urls(
    paper_id: str,
    run_id: str,
    scan: ScanResult,
    store: PaperStore,
    checker: LinkChecker,
) -> list[LinkResult]:
    """Add new code-found data URLs once, then check every one of them."""
    known: dict[str, Artifact] = {normalize_url(a.url): a for a in store.artifacts(paper_id)}
    results: list[LinkResult] = []
    seen: set[str] = set()
    for raw in scan.data_urls:
        url = normalize_url(raw)
        if not url or url in seen:
            continue
        seen.add(url)
        artifact = known.get(url)
        if artifact is None:
            artifact = store.add_code_data_url(paper_id, url)
            known[url] = artifact
            logger.info("registered code data url for paper %s", paper_id)
        results.append(checker.check_and_recover(artifact, run_id))
    return results

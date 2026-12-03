"""Resolve notebook inputs (Kaggle, Drive-hosted Colab, GitHub) into papers and artifacts.

Covers resolver R12.1 to R12.7. A notebook-only paper has no DOI or arXiv ID: the normalized
notebook URL is its identity, and its reference date is the date of the fetched notebook
version (Kaggle, Drive Colab) or of the newest commit touching the path (GitHub).
"""

from __future__ import annotations

import json
import logging
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from necromancer_worker.resolver.adapters.colab import ColabAdapter, ColabError
from necromancer_worker.resolver.adapters.git import GitAdapter
from necromancer_worker.resolver.adapters.kaggle import KaggleAdapter, KaggleError, KaggleNotebook
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.inputs import NotebookInput
from necromancer_worker.resolver.models import (
    REVISION_SOURCE_CURRENT,
    ArtifactKind,
    ArtifactRecord,
    ArtifactSource,
    DatePrecision,
    DiscoveryStep,
    PaperIdentity,
    PaperRecord,
    PublicationDateSource,
    ResolutionResult,
)
from necromancer_worker.resolver.paper import PaperOutcome
from necromancer_worker.resolver.sources import NotFound, SourceUnavailable

logger = logging.getLogger(__name__)

_NOTEBOOK_NAME = "notebook.ipynb"


@dataclass(frozen=True)
class NotebookAdapters:
    """The three adapters a notebook input can need."""

    git: GitAdapter
    kaggle: KaggleAdapter
    colab: ColabAdapter


@dataclass(frozen=True)
class _Fetched:
    """A fetched notebook version, ready to be stored."""

    title: str
    day: date
    date_source: PublicationDateSource
    artifacts: tuple[ArtifactRecord, ...]


def normalize_notebook_url(url: str, *, lowercase: bool = False) -> str:
    """Drop query, fragment and trailing slash; lowercase scheme and host (and path if asked)."""
    text = url.strip()
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    path = parts.path.rstrip("/")
    if lowercase:
        path = path.lower()
    return f"{parts.scheme.lower()}://{(parts.netloc or '').lower()}{path}"


def _title_from_file(path: Path, fallback: str) -> str:
    """Title from notebook metadata (``title`` or Colab ``name``), else the file name."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback
    meta = loaded.get("metadata") if isinstance(loaded, dict) else None
    if isinstance(meta, dict):
        title = meta.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
        colab = meta.get("colab")
        if isinstance(colab, dict):
            name = colab.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip().removesuffix(".ipynb")
    return fallback


def _kaggle_ref(url: str) -> str:
    parts = [p for p in urlsplit(normalize_notebook_url(url)).path.split("/") if p]
    return "/".join(parts[1:3])  # kaggle.com/code/<owner>/<slug>


def _kaggle_title(nb: KaggleNotebook, fallback: str) -> str:
    meta = nb.path.parent / "kernel-metadata.json"
    try:
        loaded = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        loaded = None
    if isinstance(loaded, dict):
        title = loaded.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
    return _title_from_file(nb.path, fallback)


def _data_artifact(url: str) -> ArtifactRecord:
    return ArtifactRecord(
        kind=ArtifactKind.DATA,
        source=ArtifactSource.KAGGLE,
        url=url,
        normalized_url=normalize_notebook_url(url, lowercase=True),
        discovery_step=DiscoveryStep.KAGGLE_METADATA,
    )


def _fetch_kaggle(
    nb: NotebookInput, deps: ResolverDeps, adapters: NotebookAdapters, work: Path
) -> _Fetched | ResolutionResult | SourceUnavailable:
    ref = _kaggle_ref(nb.url)
    if ref.count("/") != 1:
        return ResolutionResult.UNSUPPORTED_INPUT
    try:
        pulled = adapters.kaggle.notebook(ref, work / "kaggle")
    except KaggleError as exc:
        logger.info("kaggle notebook not available: %s", exc.code)
        if exc.code == "not_accessible":
            return ResolutionResult.NOT_ACCESSIBLE
        return SourceUnavailable("kaggle", exc.code)
    if isinstance(pulled, SourceUnavailable):
        return pulled
    url = normalize_notebook_url(nb.url, lowercase=True)
    notebook = ArtifactRecord(
        kind=ArtifactKind.NOTEBOOK,
        source=ArtifactSource.KAGGLE,
        url=url,
        normalized_url=url,
        discovery_step=DiscoveryStep.NOTEBOOK_INPUT,
        revision_source=REVISION_SOURCE_CURRENT,
    )
    data = [_data_artifact(f"https://www.kaggle.com/datasets/{s}") for s in pulled.dataset_sources]
    data += [
        _data_artifact(f"https://www.kaggle.com/competitions/{s}")
        for s in pulled.competition_sources
    ]
    return _Fetched(
        title=_kaggle_title(pulled, ref.rsplit("/", 1)[-1]),
        day=deps.clock.now().date(),
        date_source=PublicationDateSource.NOTEBOOK_VERSION,
        artifacts=(notebook, *data),
    )


def _fetch_colab(
    nb: NotebookInput, deps: ResolverDeps, adapters: NotebookAdapters, work: Path
) -> _Fetched | ResolutionResult | SourceUnavailable:
    try:
        got = adapters.colab.notebook(nb.url, work / _NOTEBOOK_NAME)
    except ColabError as exc:
        logger.info("colab notebook not available: %s", exc.code)
        if exc.code == "not_accessible":
            return ResolutionResult.NOT_ACCESSIBLE
        return ResolutionResult.UNSUPPORTED_INPUT
    if isinstance(got, SourceUnavailable):
        return got
    url = normalize_notebook_url(nb.url)
    notebook = ArtifactRecord(
        kind=ArtifactKind.NOTEBOOK,
        source=ArtifactSource.COLAB,
        url=url,
        normalized_url=url,
        discovery_step=DiscoveryStep.NOTEBOOK_INPUT,
        revision_source=REVISION_SOURCE_CURRENT,
    )
    return _Fetched(
        title=_title_from_file(got, "Colab notebook"),
        day=deps.clock.now().date(),
        date_source=PublicationDateSource.NOTEBOOK_VERSION,
        artifacts=(notebook,),
    )


def _fetch_github(
    nb: NotebookInput, adapters: NotebookAdapters, work: Path
) -> _Fetched | ResolutionResult | SourceUnavailable:
    if nb.repo_url is None or nb.ref is None or nb.path is None:
        return ResolutionResult.UNSUPPORTED_INPUT
    got = adapters.git.notebook_at(nb.repo_url, nb.ref, nb.path, work / "repo")
    if isinstance(got, SourceUnavailable):
        return got
    if isinstance(got, NotFound):
        return ResolutionResult.NOT_ACCESSIBLE
    # revision_source stays empty: code-pulse records the revision in engine.code_runs.
    notebook = ArtifactRecord(
        kind=ArtifactKind.NOTEBOOK,
        source=ArtifactSource.GITHUB,
        url=nb.repo_url,
        normalized_url=nb.url,
        discovery_step=DiscoveryStep.NOTEBOOK_INPUT,
        repo_path=got.path,
        ref=nb.ref,
    )
    code = ArtifactRecord(
        kind=ArtifactKind.CODE,
        source=ArtifactSource.GITHUB,
        url=nb.repo_url,
        normalized_url=nb.repo_url,
        discovery_step=DiscoveryStep.NOTEBOOK_INPUT,
    )
    return _Fetched(
        title=_title_from_file(got.content_path, Path(got.path).stem),
        day=got.committed_at.date(),
        date_source=PublicationDateSource.NOTEBOOK_COMMIT,
        artifacts=(notebook, code),
    )


def _identity_url(nb: NotebookInput) -> str:
    if nb.source is ArtifactSource.GITHUB:
        return nb.url
    return normalize_notebook_url(nb.url, lowercase=nb.source is ArtifactSource.KAGGLE)


def resolve_notebook(
    target_id: UUID | None,
    nb: NotebookInput,
    deps: ResolverDeps,
    adapters: NotebookAdapters,
) -> PaperOutcome:
    """Resolve a notebook input into one paper row and its artifacts (R12.1 to R12.7).

    Nothing is stored when the notebook cannot be fetched. ``target_id`` links the paper to its
    target when given. A repeated call keeps one paper and one set of artifacts.
    """
    with tempfile.TemporaryDirectory(prefix="necro-notebook-") as tmp:
        work = Path(tmp)
        if nb.source is ArtifactSource.KAGGLE:
            fetched = _fetch_kaggle(nb, deps, adapters, work)
        elif nb.source is ArtifactSource.COLAB:
            fetched = _fetch_colab(nb, deps, adapters, work)
        elif nb.source is ArtifactSource.GITHUB:
            fetched = _fetch_github(nb, adapters, work)
        else:
            fetched = ResolutionResult.UNSUPPORTED_INPUT
    if isinstance(fetched, SourceUnavailable):
        return PaperOutcome(None, ResolutionResult.SOURCE_UNAVAILABLE, (fetched.service,))
    if isinstance(fetched, ResolutionResult):
        return PaperOutcome(None, fetched)

    paper = PaperRecord(
        identity=PaperIdentity(
            doi=None,
            arxiv_id=None,
            openalex_id=None,
            notebook_url=_identity_url(nb),
            submission_id=None,
        ),
        title=fetched.title,
        publication_date=fetched.day,
        publication_date_precision=DatePrecision.DAY,
        publication_date_source=fetched.date_source,
        first_arxiv_version_date=None,
        confidential=False,
    )
    store = deps.store
    paper_id = store.upsert_paper(paper)
    store.add_artifacts(paper_id, fetched.artifacts)
    if target_id is not None:
        store.link_target(target_id, [paper_id])
    return PaperOutcome(paper_id, ResolutionResult.RESOLVED)

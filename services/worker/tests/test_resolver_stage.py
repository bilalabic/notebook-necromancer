"""Tests for the resolver stage functions, with fakes. Data is synthetic."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageResult
from necromancer_worker.resolver import stage as stage_module
from necromancer_worker.resolver.adapters.kaggle import KaggleError
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    FakeCrossref,
    FakeDataCite,
    FakeOpenAlex,
    FakeRor,
    InMemoryResolverStore,
    InMemoryTargetReader,
    not_configured_sources,
)
from necromancer_worker.resolver.models import PaperIdentity, PaperRecord
from necromancer_worker.resolver.sources import (
    OpenAlexWork,
    RorOrganization,
    SourceUnavailable,
)
from necromancer_worker.resolver.stage import ResolverStages, make_stage_functions
from necromancer_worker.resolver.targets import TargetRef

DOI = "10.1234/t.1"
ROR = "0parent00"
MANUSCRIPT_KEY = "intake/manuscript-1"


def _work(doi: str) -> OpenAlexWork:
    return OpenAlexWork(
        doi=doi,
        arxiv_id=None,
        openalex_id=None,
        title=f"Synthetic paper {doi}",
        publication_date=None,
        publication_date_precision=None,
        is_journal_date=False,
        authorships=(),
    )


def _org(n: int) -> RorOrganization:
    return RorOrganization(ror_id=f"https://ror.org/0org{n:05d}", name=f"Unit {n}")


def _setup(
    *,
    openalex: FakeOpenAlex | None = None,
    ror: FakeRor | None = None,
) -> tuple[ResolverStages, InMemoryResolverStore, InMemoryTargetReader]:
    store = InMemoryResolverStore()
    reader = InMemoryTargetReader()
    blobs = MemoryBlobStore()
    blobs.put(MANUSCRIPT_KEY, b"synthetic manuscript text")
    sources = replace(
        not_configured_sources(),
        openalex=openalex or FakeOpenAlex(works={DOI: _work(DOI)}),
        crossref=FakeCrossref(),
        datacite=FakeDataCite(),
        ror=ror or FakeRor(),
    )
    deps = ResolverDeps(
        sources=sources,
        store=store,
        paper_text_store=blobs,
        settings=ResolverSettings(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        target_reader=reader,
    )
    return make_stage_functions(deps), store, reader


def _ctx(
    *,
    paper_id: str = "",
    target_id: str | None = None,
    payload: dict[str, JsonValue] | None = None,
    job_id: str | None = None,
) -> StageContext:
    return StageContext(
        run_id=str(uuid4()),
        paper_id=paper_id,
        job_id=job_id or str(uuid4()),
        stage="resolving",
        confidential=False,
        requested_level=1,
        settings=WorkerSettings(
            environment="test",
            log_level="INFO",
            cache_dir=Path(".cache/test"),
            http_timeout_s=10.0,
            db_statement_timeout_ms=1000,
            blob_stores={},
        ),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        logger=logging.getLogger("test"),
        blobs={},
        target_id=target_id,
        payload=payload or {},
    )


def _submission_payload(**kw: JsonValue) -> dict[str, JsonValue]:
    base: dict[str, JsonValue] = {
        "submission_id": "SUB-0001",
        "title": "Synthetic submission",
        "submission_date": "2026-03-04",
        "intake_id": "intake-1",
        "code_links": ["https://github.com/example-org/example-repo"],
        "data_links": [],
        "code_files": [],
        "manuscript_key": MANUSCRIPT_KEY,
    }
    base.update(kw)
    return base


def _counts(store: InMemoryResolverStore) -> tuple[int, int, int, int]:
    return (
        len(store.papers),
        sum(len(v) for v in store.authorships.values()),
        sum(len(v) for v in store.artifacts.values()),
        len(store.texts),
    )


def _assert_invalid(result: StageResult) -> None:
    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.CODE
    assert result.reason_code == "invalid_job_input"


def test_resolving_refreshes_existing_paper_and_resume_keeps_counts() -> None:
    """Covers resolver R3.5: a resumed run_resolving on the same paper changes no row count."""
    stages, store, reader = _setup()
    target = TargetRef(uuid4(), "paper", DOI)
    reader.targets[target.target_id] = target
    stages.run_resolve_target(_ctx(target_id=str(target.target_id)))
    (paper_id,) = store.papers
    ctx = _ctx(paper_id=str(paper_id))
    before = _counts(store)
    done = stages.run_resolving(ctx)
    assert done.outcome == "done"
    assert done.reason_code == "resolved"
    assert done.details["paper_id"] == str(paper_id)
    again = stages.run_resolving(ctx)
    assert again.outcome == "done"
    assert _counts(store) == before


def test_resolving_queued_paper_updates_in_place_on_concept_doi_mismatch() -> None:
    """Covers resolver R3.3, R3.5: run_resolving updates queued paper_id without duplicates."""
    version_doi = "10.5281/zenodo.9000002"
    concept_doi = "10.5281/zenodo.9000001"
    work = OpenAlexWork(
        doi=concept_doi,
        arxiv_id=None,
        openalex_id="https://openalex.org/W9001",
        title="Synthetic Versioned Paper",
        publication_date=None,
        publication_date_precision=None,
        is_journal_date=False,
        authorships=(),
    )
    stages, store, _ = _setup(openalex=FakeOpenAlex(works={version_doi: work}))
    queued_id = store.upsert_paper(
        PaperRecord(
            identity=PaperIdentity(
                doi=version_doi,
                arxiv_id=None,
                openalex_id=None,
                notebook_url=None,
                submission_id=None,
            ),
            title="",
            publication_date=None,
            publication_date_precision=None,
            publication_date_source=None,
            first_arxiv_version_date=None,
            confidential=False,
        )
    )
    result = stages.run_resolving(_ctx(paper_id=str(queued_id)))
    assert result.outcome == "done"
    assert result.reason_code == "resolved"
    assert result.details["paper_id"] == str(queued_id)
    assert list(store.papers) == [queued_id]
    stored = store.papers[queued_id]
    assert stored.identity.doi == version_doi
    assert stored.identity.openalex_id == "https://openalex.org/W9001"
    assert stored.title == "Synthetic Versioned Paper"


def test_resolving_bad_or_unknown_paper_id_is_invalid_job_input() -> None:
    """Covers resolver R17.4: a missing, malformed or unknown paper ID is invalid_job_input."""
    stages, _, _ = _setup()
    _assert_invalid(stages.run_resolving(_ctx()))
    _assert_invalid(stages.run_resolving(_ctx(paper_id="not-a-uuid")))
    _assert_invalid(stages.run_resolving(_ctx(paper_id=str(uuid4()))))


def test_resolving_source_unavailable_is_network_external() -> None:
    """Covers resolver R17.2: an outage while refreshing a paper names the service."""
    stages, store, reader = _setup()
    target = TargetRef(uuid4(), "paper", DOI)
    reader.targets[target.target_id] = target
    stages.run_resolve_target(_ctx(target_id=str(target.target_id)))
    (paper_id,) = store.papers
    down = FakeOpenAlex(works={DOI: SourceUnavailable("openalex", "timeout")})
    stages_down = make_stage_functions(
        ResolverDeps(
            sources=replace(
                not_configured_sources(),
                openalex=down,
                crossref=FakeCrossref(),
                datacite=FakeDataCite(),
            ),
            store=store,
            paper_text_store=MemoryBlobStore(),
            settings=ResolverSettings(),
            clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        )
    )
    result = stages_down.run_resolving(_ctx(paper_id=str(paper_id)))
    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.NETWORK_EXTERNAL
    assert result.details["service"] == "openalex"


def test_submission_payload_goes_to_resolve_submission_with_paper_id() -> None:
    """Covers resolver R11.1: a submission payload creates the paper and returns its ID."""
    stages, store, _ = _setup()
    result = stages.run_resolving(_ctx(payload=_submission_payload()))
    assert result.outcome == "done"
    assert result.reason_code == "resolved"
    paper_id = UUID(str(result.details["paper_id"]))
    assert store.papers[paper_id].confidential is True
    assert store.papers[paper_id].identity.submission_id == "SUB-0001"
    before = _counts(store)
    again = stages.run_resolving(_ctx(payload=_submission_payload()))
    assert again.details["paper_id"] == str(paper_id)
    assert _counts(store) == before


@pytest.mark.parametrize(
    "bad",
    [
        {"submission_date": "not-a-date"},
        {"title": ""},
        {"submission_id": None},
        {"code_links": "https://example.org"},
        {"data_links": [1]},
        {"manuscript_key": 5},
    ],
)
def test_malformed_submission_payload_is_invalid_job_input(bad: dict[str, JsonValue]) -> None:
    """Covers resolver R17.4: a malformed submission payload is invalid_job_input."""
    stages, store, _ = _setup()
    _assert_invalid(stages.run_resolving(_ctx(payload=_submission_payload(**bad))))
    assert store.papers == {}


def test_resolve_target_done_maps_result_to_reason_code() -> None:
    """Covers resolver R17.2: a resolved target is done with the result as reason_code."""
    stages, _, reader = _setup()
    target = TargetRef(uuid4(), "paper", DOI)
    reader.targets[target.target_id] = target
    result = stages.run_resolve_target(_ctx(target_id=str(target.target_id)))
    assert result.outcome == "done"
    assert result.error_class is None
    assert result.reason_code == "resolved"
    assert result.details["paper_count"] == 1


def test_resolve_target_failure_results_are_done() -> None:
    """Covers resolver R17.2: not-found results are done, with the result as reason_code."""
    stages, _, reader = _setup()
    target = TargetRef(uuid4(), "paper", "10.1234/t.missing")
    reader.targets[target.target_id] = target
    result = stages.run_resolve_target(_ctx(target_id=str(target.target_id)))
    assert result.outcome == "done"
    assert result.error_class is None
    assert result.reason_code == "paper_not_found"


def test_resolve_target_source_unavailable_is_network_external() -> None:
    """Covers resolver R17.2: an outage is network_external and names the service."""
    down = FakeOpenAlex(works={DOI: SourceUnavailable("openalex", "timeout")})
    stages, _, reader = _setup(openalex=down)
    target = TargetRef(uuid4(), "paper", DOI)
    reader.targets[target.target_id] = target
    result = stages.run_resolve_target(_ctx(target_id=str(target.target_id)))
    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.NETWORK_EXTERNAL
    assert result.reason_code == "source_unavailable"
    assert result.details["service"] == "openalex"


def test_resolve_target_kaggle_credentials_missing_is_infrastructure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers resolver R17.2: missing Kaggle credentials are an infrastructure failure."""
    stages, _, reader = _setup()
    target = TargetRef(uuid4(), "notebook", "https://www.kaggle.com/code/example/synthetic")
    reader.targets[target.target_id] = target

    def boom(*args: object, **kwargs: object) -> None:
        raise KaggleError("kaggle_credentials_missing")

    monkeypatch.setattr(stage_module, "resolve_target", boom)
    result = stages.run_resolve_target(_ctx(target_id=str(target.target_id)))
    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.reason_code == "kaggle_credentials_missing"


def test_resolve_target_missing_input_is_invalid_job_input() -> None:
    """Covers resolver R17.4: no target_id, a bad one or an unknown one is invalid_job_input."""
    stages, _, _ = _setup()
    _assert_invalid(stages.run_resolve_target(_ctx(target_id=None)))
    _assert_invalid(stages.run_resolve_target(_ctx(target_id="nope")))
    _assert_invalid(stages.run_resolve_target(_ctx(target_id=str(uuid4()))))


def test_institution_search_writes_candidates_keyed_by_job_id() -> None:
    """Covers resolver R16.6: search results are keyed by the job ID."""
    parent = RorOrganization(f"https://ror.org/{ROR}", "Parent", children=(_org(1),))
    ror = FakeRor(organizations={ROR: parent})
    stages, store, _ = _setup(ror=ror)
    job = uuid4()
    result = stages.run_institution_search(_ctx(job_id=str(job), payload={"ror_id": ROR}))
    assert result.outcome == "done"
    assert result.reason_code == "resolved"
    assert [c.ror_id for c in store.institution_candidates[job]] == [_org(1).ror_id]


def test_institution_search_by_name_with_no_match() -> None:
    """Covers resolver R16.6: a name search with no answer is done, institution_not_found."""
    ror = FakeRor(searches={"synthetic": []})
    stages, store, _ = _setup(ror=ror)
    job = uuid4()
    result = stages.run_institution_search(_ctx(job_id=str(job), payload={"name": "synthetic"}))
    assert result.outcome == "done"
    assert result.reason_code == "institution_not_found"
    assert job not in store.institution_candidates


def test_institution_search_outage_is_network_external() -> None:
    """Covers resolver R17.2: a ROR outage is network_external naming ror."""
    ror = FakeRor(searches={"x": SourceUnavailable("ror", "timeout")})
    stages, store, _ = _setup(ror=ror)
    result = stages.run_institution_search(_ctx(payload={"name": "x"}))
    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.NETWORK_EXTERNAL
    assert result.reason_code == "source_unavailable"
    assert result.details["service"] == "ror"
    assert store.institution_candidates == {}


@pytest.mark.parametrize("payload", [{}, {"ror_id": "!!"}, {"name": "  "}, {"ror_id": 5}])
def test_institution_search_malformed_payload_is_invalid_job_input(
    payload: dict[str, JsonValue],
) -> None:
    """Covers resolver R17.4: a missing or malformed search payload is invalid_job_input."""
    stages, _, _ = _setup()
    _assert_invalid(stages.run_institution_search(_ctx(payload=payload)))

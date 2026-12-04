"""Tests for snapshot fetch decisions and fetching, using the in-memory fakes."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from necromancer_worker.code_pulse.snapshot import (
    MAX_CODE_CANDIDATES,
    MISSING_CODE_LABEL,
    AddressKind,
    Ports,
    SnapshotContext,
    SnapshotNetworkError,
    SnapshotStatus,
    code_candidates,
    decide_code_address,
    fetch_snapshot,
)
from necromancer_worker.code_pulse.testing import (
    FakeCodePulseStore,
    FakeCodeSource,
    FakeLinkChecker,
    FakePaperStore,
    FakeRepo,
)
from necromancer_worker.code_pulse.types import (
    Artifact,
    Commit,
    LinkResult,
    PaperInfo,
    ReasonCode,
    RevisionSource,
)

REPO = "https://example.org/lab/project"
PUB = date(2020, 6, 1)


def _paper(not_found: bool = False, pub: date | None = PUB) -> PaperInfo:
    return PaperInfo("p1", pub, "journal", not_found)


def _art(kind: str = "code", url: str = REPO) -> Artifact:
    return Artifact("a1", "p1", kind, url, "resolver")


def _link(state: str, **kw: object) -> LinkResult:
    base: dict[str, object] = {
        "state": state,
        "overall_recovery": None,
        "lost": False,
        "address": REPO,
        "recovery_source": None,
        "recovery_ref": None,
    }
    base.update(kw)
    return LinkResult(**base)  # type: ignore[arg-type]


def _commit(sha: str, y: int, m: int = 1) -> Commit:
    return Commit(sha, datetime(y, m, 1, tzinfo=UTC))


def _setup(
    tmp_path: Path,
    link: LinkResult | None,
    *,
    artifact: Artifact | None = None,
    paper: PaperInfo | None = None,
    repos: dict[str, FakeRepo] | None = None,
) -> tuple[SnapshotContext, Ports, FakeCodeSource, FakeLinkChecker, FakeCodePulseStore]:
    art = artifact if artifact is not None else _art()
    papers = FakePaperStore({"p1": paper or _paper()}, {"p1": [art]})
    default_repo = FakeRepo(
        files={"a.ipynb": "{}"},
        commits=(_commit("new", 2021), _commit("old", 2019)),
        default_head="new",
    )
    source = FakeCodeSource(repos if repos is not None else {REPO: default_repo})
    checker = FakeLinkChecker({art.artifact_id: link} if link else None)
    store = FakeCodePulseStore()
    ports = Ports(papers, source, checker, store)
    return SnapshotContext("r1", "p1", tmp_path), ports, source, checker, store


def test_alive_fetches_original_and_records_revision(tmp_path: Path) -> None:
    """Covers code-pulse R1.1, R1.5, R1.10."""
    ctx, ports, source, _, store = _setup(tmp_path, _link("alive"))
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.status is SnapshotStatus.FETCHED
    assert source.fetch_calls == [("a1", REPO)]
    assert source.checkout_calls == ["old"]
    assert out.revision is not None
    assert out.revision.sha == "old"
    assert out.revision.source is RevisionSource.PUBLICATION_DATE
    run = store.code_run("r1")
    assert out.snapshot_id == "old"
    assert run.snapshot_id == "old"
    assert run.revision == out.revision
    assert out.revision.committed_at == datetime(2019, 1, 1, tzinfo=UTC)


def test_recovered_fetches_recovered_address_and_records_source(tmp_path: Path) -> None:
    """Covers code-pulse R1.2."""
    swh = "https://archive.example.org/swh/abc"
    link = _link("recovered", address=swh, recovery_source="software_heritage")
    repos = {swh: FakeRepo(files={"a.ipynb": "{}"}, commits=(_commit("c1", 2019),))}
    ctx, ports, source, _, _ = _setup(tmp_path, link, repos=repos)
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.status is SnapshotStatus.FETCHED
    assert source.fetch_calls == [("a1", swh)]
    assert out.address == swh
    assert out.recovered is True
    assert out.recovery_source == "software_heritage"


def test_dead_and_lost_is_data_missing(tmp_path: Path) -> None:
    """Covers code-pulse R1.3."""
    link = _link("dead", lost=True, overall_recovery="not_found")
    ctx, ports, source, _, store = _setup(tmp_path, link)
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.status is SnapshotStatus.DATA_MISSING
    assert out.level0_label == MISSING_CODE_LABEL
    assert out.reason_code is ReasonCode.CODE_UNAVAILABLE
    assert out.finding is not None
    assert out.finding["original_address"] == REPO
    assert source.fetch_calls == []
    assert store.code_run("r1").reason_code is ReasonCode.CODE_UNAVAILABLE


@pytest.mark.parametrize(
    "link",
    [
        _link("could_not_check"),
        _link("dead", lost=False, overall_recovery="could_not_check"),
        _link("dead", lost=True, overall_recovery="could_not_check"),
    ],
)
def test_could_not_check_is_network_external_never_data_missing(
    tmp_path: Path, link: LinkResult
) -> None:
    """Covers code-pulse R1.4."""
    ctx, ports, source, _, _ = _setup(tmp_path, link)
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.status is SnapshotStatus.FAILED
    assert out.error_class == "network_external"
    assert out.reason_code is None
    assert source.fetch_calls == []
    assert decide_code_address(link, _paper()).kind is AddressKind.CHECK_FAILED


def test_network_error_during_fetch_is_network_external(tmp_path: Path) -> None:
    """Covers code-pulse R1.4."""
    ctx, ports, source, _, _ = _setup(tmp_path, _link("alive"))

    def boom(*_: object) -> None:
        raise SnapshotNetworkError("down")

    source.fetch = boom  # type: ignore[method-assign,assignment]
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.error_class == "network_external"
    assert out.status is SnapshotStatus.FAILED


def test_code_link_not_found_without_notebook_is_data_missing(tmp_path: Path) -> None:
    """Covers code-pulse R1.7."""
    ctx, _base, source, checker, store = _setup(tmp_path, None, paper=_paper(not_found=True))
    papers = FakePaperStore({"p1": _paper(not_found=True)}, {"p1": []})
    ports = Ports(papers, source, checker, store)
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.status is SnapshotStatus.DATA_MISSING
    assert out.level0_label == MISSING_CODE_LABEL
    assert out.reason_code is ReasonCode.CODE_UNAVAILABLE
    assert source.fetch_calls == []
    assert checker.calls == []


def test_notebook_artifact_is_the_code_source(tmp_path: Path) -> None:
    """Covers code-pulse R1.8: no missing-code result when a notebook artifact exists."""
    url = "https://www.kaggle.com/code/someone/synthetic-notebook"
    art = _art("notebook", url)
    repos = {url: FakeRepo(files={"n.ipynb": "{}"}, notebook_version="v7")}
    ctx, ports, source, _, store = _setup(
        tmp_path,
        _link("alive", address=url),
        artifact=art,
        paper=_paper(not_found=True),
        repos=repos,
    )
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.status is SnapshotStatus.FETCHED
    assert source.fetch_calls == [("a1", url)]
    assert out.revision is not None
    assert out.revision.source is RevisionSource.CURRENT
    assert out.revision.sha is None
    assert source.checkout_calls == []
    assert out.snapshot_id == "v7"
    assert store.code_run("r1").snapshot_id == "v7"


def test_github_notebook_maps_to_repo_and_path(tmp_path: Path) -> None:
    """Covers code-pulse R1.8, R1.13."""
    url = "https://github.com/Lab/Project/blob/main/nb/run.ipynb"
    repo_url = "https://github.com/lab/project"
    repos = {repo_url: FakeRepo(files={"nb/run.ipynb": "{}"}, commits=(_commit("c1", 2019),))}
    ctx, ports, source, _, _ = _setup(
        tmp_path, _link("alive", address=url), artifact=_art("notebook", url), repos=repos
    )
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.status is SnapshotStatus.FETCHED
    assert source.fetch_calls == [("a1", repo_url)]
    assert out.notebook_path == "nb/run.ipynb"


def test_retry_after_outage_forces_fresh_check_and_changes_outcome(tmp_path: Path) -> None:
    """Covers code-pulse R1.9."""
    ctx, ports, _, checker, _ = _setup(tmp_path, _link("dead", overall_recovery="could_not_check"))
    first = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert first.error_class == "network_external"
    checker.results["a1"] = _link("alive")
    second = fetch_snapshot(ctx, ports, retry_after_outage=True)
    assert second.status is SnapshotStatus.FETCHED
    assert [c[2] for c in checker.calls] == [False, True]


def test_no_commit_before_publication_uses_earliest(tmp_path: Path) -> None:
    """Covers code-pulse R1.11."""
    repo = FakeRepo(files={"a": "x"}, commits=(_commit("l2", 2022), _commit("l1", 2021)))
    ctx, ports, source, _, _ = _setup(tmp_path, _link("alive"), repos={REPO: repo})
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.revision is not None
    assert out.revision.source is RevisionSource.EARLIEST_COMMIT
    assert out.revision.reason == "no_commit_before_publication"
    assert source.checkout_calls == ["l1"]


def test_intake_code_gets_no_link_check(tmp_path: Path) -> None:
    """Covers code-pulse R1.1: uploaded submission code is fetched as-is."""
    url = "necro-intake://submission/abc"
    repos = {url: FakeRepo(files={"a.ipynb": "{}"}, commits=(_commit("c1", 2019),))}
    ctx, ports, source, checker, _ = _setup(tmp_path, None, artifact=_art("code", url), repos=repos)
    out = fetch_snapshot(ctx, ports, retry_after_outage=False)
    assert out.status is SnapshotStatus.FETCHED
    assert checker.calls == []
    assert source.fetch_calls == [("a1", url)]
    assert decide_code_address(_link("alive", address=url), _paper()).address == url


def test_infrastructure_error_has_no_outcome(tmp_path: Path) -> None:
    """Covers code-pulse R1.14."""
    ctx, ports, _, _, _ = _setup(tmp_path, _link("alive"))

    def broken(run_id: str, root: Path) -> None:
        raise OSError("object store unavailable")

    bad = Ports(ports.papers, ports.source, ports.checker, ports.store, broken)
    out = fetch_snapshot(ctx, bad, retry_after_outage=False)
    assert out.status is SnapshotStatus.FAILED
    assert out.error_class == "infrastructure"
    assert out.reason_code is None


def test_fetch_only_reads_the_source(tmp_path: Path) -> None:
    """Covers code-pulse R1.6: the code source port records only fetch and checkout calls."""
    ctx, ports, source, _, _ = _setup(tmp_path, _link("alive"))
    fetch_snapshot(ctx, ports, retry_after_outage=False)
    public = {n for n in dir(source) if not n.startswith("_") and callable(getattr(source, n))}
    assert public == {"fetch", "checkout"}
    assert len(source.fetch_calls) == 1


def test_code_candidates_orders_deterministically_and_caps() -> None:
    """Covers code-pulse R1.1, R1.8: candidate order does not depend on database UUID order."""
    intake = Artifact("u9", "p1", "code", "necro-intake://sub/code", "other")
    repo_b = Artifact("u1", "p1", "code", "https://github.com/org/repo-b", "github")
    repo_a = Artifact("u8", "p1", "code", "https://github.com/org/repo-a", "github")
    zenodo = Artifact("u0", "p1", "code", "https://zenodo.org/records/42", "zenodo")
    nb = Artifact("u2", "p1", "notebook", "https://www.kaggle.com/code/u/nb", "kaggle")
    data = Artifact("u3", "p1", "data", "https://data.example.org/d.csv", "other")

    ordered_1 = code_candidates([data, zenodo, nb, repo_b, repo_a, intake])
    ordered_2 = code_candidates([repo_a, nb, intake, data, repo_b, zenodo])
    assert ordered_1 == ordered_2 == (intake, repo_a, repo_b, zenodo, nb)

    many = [
        Artifact(f"id-{i}", "p1", "code", f"https://github.com/org/r{i}", "github")
        for i in range(MAX_CODE_CANDIDATES + 3)
    ]
    assert len(code_candidates(many)) == MAX_CODE_CANDIDATES


def test_multi_repo_falls_back_when_first_repo_has_no_runnable_notebook(tmp_path: Path) -> None:
    """Covers code-pulse R1.1, R2.3: skips repos with no Python notebook to find a runnable one."""
    first_url = "https://github.com/lab/alpha-companion"
    second_url = "https://github.com/lab/beta-analysis"
    first = Artifact("a-first", "p1", "code", first_url, "github")
    second = Artifact("a-second", "p1", "code", second_url, "github")
    r_nb = '{"nbformat": 4, "metadata": {"kernelspec": {"language": "R"}}, "cells": []}'
    py_nb = '{"nbformat": 4, "metadata": {"kernelspec": {"language": "python"}}, "cells": []}'
    papers = FakePaperStore({"p1": _paper()}, {"p1": [second, first]})
    source = FakeCodeSource(
        {
            first_url: FakeRepo(files={"README.md": "docs", "stats.ipynb": r_nb}),
            second_url: FakeRepo(
                files={"notebooks/main.ipynb": py_nb},
                commits=(_commit("s2", 2019),),
                default_head="s2",
            ),
        }
    )
    checker = FakeLinkChecker(
        {
            "a-first": _link("alive", address=first_url),
            "a-second": _link("alive", address=second_url),
        }
    )
    archived: list[tuple[str, Path]] = []
    store = FakeCodePulseStore()
    ports = Ports(papers, source, checker, store, lambda rid, root: archived.append((rid, root)))

    out = fetch_snapshot(SnapshotContext("r1", "p1", tmp_path), ports)
    assert out.status is SnapshotStatus.FETCHED
    assert out.address == second_url
    assert out.artifact_id == "a-second"
    assert out.snapshot_id == "s2"
    assert out.root is not None and (out.root / "notebooks" / "main.ipynb").is_file()
    assert source.fetch_calls == [("a-first", first_url), ("a-second", second_url)]
    assert len(archived) == 1 and archived[0][1] == out.root
    assert store.code_run("r1").snapshot_id == "s2"


def test_multi_repo_falls_back_when_first_repo_is_dead_and_lost(tmp_path: Path) -> None:
    """Covers code-pulse R1.3: a dead secondary repo does not hide an alive runnable repo."""
    dead_url = "https://github.com/lab/alpha-gone"
    alive_url = "https://github.com/lab/beta-live"
    dead_art = Artifact("a-dead", "p1", "code", dead_url, "github")
    alive_art = Artifact("a-live", "p1", "code", alive_url, "github")
    papers = FakePaperStore({"p1": _paper()}, {"p1": [dead_art, alive_art]})
    source = FakeCodeSource(
        {alive_url: FakeRepo(files={"run.ipynb": "{}"}, commits=(_commit("c1", 2019),))}
    )
    checker = FakeLinkChecker(
        {
            "a-dead": _link("dead", lost=True, overall_recovery="not_found", address=dead_url),
            "a-live": _link("alive", address=alive_url),
        }
    )
    store = FakeCodePulseStore()
    out = fetch_snapshot(
        SnapshotContext("r1", "p1", tmp_path), Ports(papers, source, checker, store)
    )
    assert out.status is SnapshotStatus.FETCHED
    assert out.address == alive_url
    assert out.artifact_id == "a-live"
    assert source.fetch_calls == [("a-live", alive_url)]


def test_multi_repo_returns_first_fetched_when_none_have_runnable_notebooks(tmp_path: Path) -> None:
    """Covers code-pulse R1.1, R2.3: keeps the primary fetched tree when all lack notebooks."""
    url1 = "https://github.com/lab/alpha-docs"
    url2 = "https://github.com/lab/beta-docs"
    art1 = Artifact("a1", "p1", "code", url1, "github")
    art2 = Artifact("a2", "p1", "code", url2, "github")
    papers = FakePaperStore({"p1": _paper()}, {"p1": [art2, art1]})
    source = FakeCodeSource(
        {
            url1: FakeRepo(files={"README.md": "1"}, commits=(_commit("c1", 2019),)),
            url2: FakeRepo(files={"README.md": "2"}, commits=(_commit("c2", 2019),)),
        }
    )
    checker = FakeLinkChecker(
        {"a1": _link("alive", address=url1), "a2": _link("alive", address=url2)}
    )
    store = FakeCodePulseStore()
    out = fetch_snapshot(
        SnapshotContext("r1", "p1", tmp_path), Ports(papers, source, checker, store)
    )
    assert out.status is SnapshotStatus.FETCHED
    assert out.address == url1
    assert out.artifact_id == "a1"
    assert out.snapshot_id == "c1"


def test_multi_repo_preserves_network_outage_over_empty_or_missing_candidate(
    tmp_path: Path,
) -> None:
    """Covers code-pulse R1.4: could_not_check on an uninspected repo stays retryable."""
    url1 = "https://github.com/lab/alpha-empty"
    url2 = "https://github.com/lab/beta-outage"
    art1 = Artifact("a1", "p1", "code", url1, "github")
    art2 = Artifact("a2", "p1", "code", url2, "github")
    papers = FakePaperStore({"p1": _paper()}, {"p1": [art1, art2]})
    source = FakeCodeSource({url1: FakeRepo(files={"README.md": "empty"})})
    checker = FakeLinkChecker(
        {
            "a1": _link("alive", address=url1),
            "a2": _link("dead", overall_recovery="could_not_check", address=url2),
        }
    )
    store = FakeCodePulseStore()
    out = fetch_snapshot(
        SnapshotContext("r1", "p1", tmp_path), Ports(papers, source, checker, store)
    )
    assert out.status is SnapshotStatus.FAILED
    assert out.error_class == "network_external"

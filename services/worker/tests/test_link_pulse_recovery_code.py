"""Tests for the recovery search of dead code and notebook links.

Covers link-pulse R5.1, R5.2, R5.3, R5.4, R5.5 and R5.6.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from necromancer_worker.link_pulse.applicability import is_lost
from necromancer_worker.link_pulse.fakes import (
    FakeFigshare,
    FakeSoftwareHeritage,
    FakeWayback,
    FakeZenodo,
)
from necromancer_worker.link_pulse.recovery import (
    ArchiveSources,
    code_host_repository,
    colab_github_file_url,
    recover,
)
from necromancer_worker.link_pulse.sources import (
    ArchiveLookup,
    ArchiveUnavailable,
    Found,
    SwhOriginHit,
    SwhPathHit,
    WaybackHit,
)
from necromancer_worker.link_pulse.types import (
    LinkArtifact,
    LinkState,
    OverallRecovery,
    SourceName,
    SourceStatus,
)

S = SourceName.SOFTWARE_HERITAGE
W = SourceName.WAYBACK
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
VISIT = datetime(2025, 5, 6, 7, 8, 9, tzinfo=UTC)
STAMP = "20200601123456"
REPO = "https://github.com/own/repo"
SNAPSHOT = "swh:1:snp:" + "ab" * 20
CONTENT = "swh:1:cnt:" + "cd" * 20
RAW = "https://swh.example/api/1/content/sha1_git:" + "cd" * 20 + "/raw/"
NOTEBOOK_URL = "https://github.com/own/repo/blob/main/notebooks/run.ipynb"
COLAB_GITHUB = "https://colab.research.google.com/github/own/repo/blob/main/notebooks/run.ipynb"
COLAB_DRIVE = "https://colab.research.google.com/drive/1AbCdEfG"
KAGGLE = "https://kaggle.example/code/someone/a-notebook"
OTHER_HOST_CODE = "https://git.example.org/own/repo"


def _artifact(kind: str, url: str, source: str = "other") -> LinkArtifact:
    return LinkArtifact(
        artifact_id="a1",
        paper_id="p1",
        kind=kind,
        source=source,
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi="10.0000/synthetic.paper",
        paper_arxiv_id=None,
        publication_date=None,
        file_name=None,
        checksum=None,
    )


def _origin_hit() -> ArchiveLookup[SwhOriginHit]:
    return Found(SwhOriginHit(origin_url=REPO, snapshot_swhid=SNAPSHOT, visit_date=VISIT))


def _path_hit() -> ArchiveLookup[SwhPathHit]:
    return Found(SwhPathHit(raw_url=RAW, content_swhid=CONTENT, snapshot_swhid=SNAPSHOT))


def _raw_url(timestamp: str, url: str) -> str:
    return f"https://wayback.example/web/{timestamp}id_/{url}"


class _Rig:
    def __init__(
        self, *, swh: FakeSoftwareHeritage | None = None, wayback: FakeWayback | None = None
    ) -> None:
        self.wayback = wayback or FakeWayback()
        self.zenodo = FakeZenodo()
        self.figshare = FakeFigshare()
        self.swh = swh or FakeSoftwareHeritage()
        self.sources = ArchiveSources(
            self.wayback, self.zenodo, self.figshare, self.swh, wayback_raw_url=_raw_url
        )

    def total_calls(self) -> int:
        return (
            len(self.wayback.calls)
            + len(self.zenodo.calls)
            + len(self.figshare.calls)
            + len(self.swh.origin_calls)
            + len(self.swh.path_calls)
        )


def test_code_origin_with_a_visit_is_recovered_from_software_heritage() -> None:
    """Covers link-pulse R5.1, R5.2 and R5.3: origin URL, latest snapshot SWHID and visit date."""
    rig = _Rig(swh=FakeSoftwareHeritage(origins={REPO: _origin_hit()}))
    result = recover(_artifact("code", REPO, "github"), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.FOUND
    assert result.recovery_source is S
    assert result.new_address == REPO
    assert result.recovery_ref == SNAPSHOT
    assert result.evidence["snapshot_swhid"] == SNAPSHOT
    assert result.evidence["origin_url"] == REPO
    assert result.evidence["visit_date"] == VISIT.isoformat()
    assert result.per_source == {S: SourceStatus.FOUND}
    assert [c.url for c in rig.swh.origin_calls] == [REPO]
    assert rig.swh.path_calls == []
    assert rig.wayback.calls == []


def test_code_origin_not_found_is_dead_and_lost() -> None:
    """Covers link-pulse R5.1: an unknown origin is not_found, so a dead link is lost."""
    rig = _Rig()
    result = recover(_artifact("code", REPO, "github"), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.NOT_FOUND
    assert result.per_source == {S: SourceStatus.NOT_FOUND}
    assert result.new_address is None and result.recovery_ref is None
    assert is_lost(LinkState.DEAD, result.overall)


def test_code_origin_outage_is_could_not_check_never_lost() -> None:
    """Covers link-pulse R5.1: an outage is could_not_check, so the link is not lost."""
    rig = _Rig(
        swh=FakeSoftwareHeritage(default_origin=ArchiveUnavailable(S, "http_503")),
    )
    result = recover(_artifact("code", REPO, "github"), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.COULD_NOT_CHECK
    assert result.unavailable_sources == (S,)
    assert result.evidence["unavailable"] == {"software_heritage": "http_503"}
    assert not is_lost(LinkState.DEAD, result.overall)


def test_code_link_to_a_file_page_is_looked_up_by_its_repository() -> None:
    """Covers link-pulse R5.1: a page URL inside the repository maps to the repository origin."""
    rig = _Rig(swh=FakeSoftwareHeritage(origins={REPO: _origin_hit()}))
    page = f"{REPO}/tree/main/src"
    result = recover(_artifact("code", page, "github"), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.FOUND
    assert [c.url for c in rig.swh.origin_calls] == [REPO]


def test_code_link_without_a_repository_is_could_not_check() -> None:
    """Covers link-pulse R5.1: no repository in the URL means no lookup and never not_found."""
    rig = _Rig()
    result = recover(
        _artifact("code", "https://github.com/own", "github"), rig.sources, NOW, fresh=False
    )
    assert result.overall is OverallRecovery.COULD_NOT_CHECK
    assert result.per_source == {S: SourceStatus.COULD_NOT_CHECK}
    assert rig.total_calls() == 0


def test_fresh_reaches_the_origin_lookup() -> None:
    """Covers link-pulse R5.1: the fresh flag reaches Software Heritage."""
    rig = _Rig(swh=FakeSoftwareHeritage(origins={REPO: _origin_hit()}))
    recover(_artifact("code", REPO, "github"), rig.sources, NOW, fresh=True)
    assert [c.fresh for c in rig.swh.origin_calls] == [True]


def test_code_not_on_a_code_host_goes_to_wayback_by_exact_url() -> None:
    """Covers link-pulse R5.6: a 2xx snapshot of the exact URL counts as a match per R4.2."""
    hit: ArchiveLookup[WaybackHit] = Found(
        WaybackHit(timestamp=STAMP, original_url=OTHER_HOST_CODE, status=200)
    )
    rig = _Rig(wayback=FakeWayback({OTHER_HOST_CODE: hit}))
    result = recover(_artifact("code", OTHER_HOST_CODE), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.FOUND
    assert result.recovery_source is W
    assert result.new_address == f"https://wayback.example/web/{STAMP}id_/{OTHER_HOST_CODE}"
    assert result.recovery_ref == STAMP
    assert result.per_source == {W: SourceStatus.FOUND}
    assert [c.url for c in rig.wayback.calls] == [OTHER_HOST_CODE]
    assert rig.swh.origin_calls == [] and rig.swh.path_calls == []


def test_code_not_on_a_code_host_without_snapshot_is_not_found() -> None:
    """Covers link-pulse R5.6: a missing snapshot, or one that is not 2xx, is not_found."""
    redirect: ArchiveLookup[WaybackHit] = Found(
        WaybackHit(timestamp=STAMP, original_url=OTHER_HOST_CODE, status=302)
    )
    for answer in (None, redirect):
        wayback = FakeWayback({OTHER_HOST_CODE: answer}) if answer else FakeWayback()
        rig = _Rig(wayback=wayback)
        result = recover(_artifact("code", OTHER_HOST_CODE), rig.sources, NOW, fresh=False)
        assert result.overall is OverallRecovery.NOT_FOUND
        assert result.per_source == {W: SourceStatus.NOT_FOUND}


def test_github_notebook_path_in_a_snapshot_is_recovered() -> None:
    """Covers link-pulse R5.4: raw-content URL, content SWHID and the snapshot SWHID in evidence."""
    rig = _Rig(
        swh=FakeSoftwareHeritage(paths={(REPO, "notebooks/run.ipynb"): _path_hit()}),
    )
    result = recover(_artifact("notebook", NOTEBOOK_URL, "github"), rig.sources, NOW, fresh=True)
    assert result.overall is OverallRecovery.FOUND
    assert result.recovery_source is S
    assert result.new_address == RAW
    assert result.recovery_ref == CONTENT
    assert result.evidence["snapshot_swhid"] == SNAPSHOT
    assert [(c.origin_url, c.path, c.fresh) for c in rig.swh.path_calls] == [
        (REPO, "notebooks/run.ipynb", True)
    ]
    assert rig.swh.origin_calls == []


def test_github_notebook_path_absent_is_not_found() -> None:
    """Covers link-pulse R5.4: a path that is not in the archived snapshot is not a match."""
    rig = _Rig()
    result = recover(_artifact("notebook", NOTEBOOK_URL, "github"), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.NOT_FOUND
    assert result.per_source == {S: SourceStatus.NOT_FOUND}
    assert result.new_address is None
    assert is_lost(LinkState.DEAD, result.overall)


def test_github_notebook_without_a_file_path_is_could_not_check() -> None:
    """Covers link-pulse R5.4: with no path to look up the link is never reported lost."""
    rig = _Rig()
    result = recover(_artifact("notebook", REPO, "github"), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.COULD_NOT_CHECK
    assert rig.total_calls() == 0


def test_colab_notebook_pointing_to_github_uses_the_github_path() -> None:
    """Covers link-pulse R5.4: a Colab notebook of a GitHub file is looked up like the file."""
    rig = _Rig(
        swh=FakeSoftwareHeritage(paths={(REPO, "notebooks/run.ipynb"): _path_hit()}),
    )
    result = recover(_artifact("notebook", COLAB_GITHUB, "colab"), rig.sources, NOW, fresh=False)
    assert result.overall is OverallRecovery.FOUND
    assert result.new_address == RAW
    assert result.recovery_ref == CONTENT
    assert [(c.origin_url, c.path) for c in rig.swh.path_calls] == [(REPO, "notebooks/run.ipynb")]


@pytest.mark.parametrize(
    ("url", "source"),
    [(KAGGLE, "kaggle"), (COLAB_DRIVE, "colab"), (f"{KAGGLE}?scrollTo=x", "kaggle")],
)
def test_kaggle_and_drive_notebooks_search_no_archive(url: str, source: str) -> None:
    """Covers link-pulse R5.5: no request to any archive, overall no_archive_source, lost."""
    rig = _Rig()
    result = recover(_artifact("notebook", url, source), rig.sources, NOW, fresh=True)
    assert result.overall is OverallRecovery.NO_ARCHIVE_SOURCE
    assert result.per_source == {}
    assert result.unavailable_sources == ()
    assert result.new_address is None and result.recovery_source is None
    assert rig.total_calls() == 0
    assert is_lost(LinkState.DEAD, result.overall)


def test_colab_github_file_url_parser() -> None:
    """Covers link-pulse R5.4: the Colab-to-GitHub URL mapping and what it refuses."""
    assert colab_github_file_url(COLAB_GITHUB) == NOTEBOOK_URL
    assert colab_github_file_url(f"{COLAB_GITHUB}?authuser=1#scrollTo=abc&line=2") == NOTEBOOK_URL
    assert colab_github_file_url(COLAB_DRIVE) is None
    assert colab_github_file_url("https://colab.research.google.com/github/own/repo") is None
    assert (
        colab_github_file_url("https://colab.research.google.com/github/own/repo/tree/main/x")
        is None
    )
    assert colab_github_file_url(NOTEBOOK_URL) is None
    assert colab_github_file_url("not a url") is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (REPO, REPO),
        (f"{REPO}/", REPO),
        (f"{REPO}.git", REPO),
        (f"{REPO}/issues/3", REPO),
        ("https://raw.githubusercontent.com/own/repo/main/a/b.py", REPO),
        ("https://gitlab.com/grp/sub/repo", "https://gitlab.com/grp/sub/repo"),
        ("https://gitlab.com/grp/sub/repo/-/tree/main", "https://gitlab.com/grp/sub/repo"),
        ("https://bitbucket.org/own/repo/src/main/x", "https://bitbucket.org/own/repo"),
        ("https://github.com/own", None),
        ("https://github.com/", None),
        (OTHER_HOST_CODE, None),
        ("http://[bad", None),
    ],
)
def test_code_host_repository(url: str, expected: str | None) -> None:
    """Covers link-pulse R5.1: the repository origin a code link maps to, or none."""
    assert code_host_repository(url) == expected

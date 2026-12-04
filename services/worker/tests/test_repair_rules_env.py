"""Tests for the environment-only rules. Covers repair-loop R6.1, R6.2, R7.1, R7.5.

All packages, modules, versions and dates are synthetic.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.http import Unavailable
from necromancer_worker.core.stage import ErrorClass
from necromancer_worker.repair.breakage import BreakageKind
from necromancer_worker.repair.ports import Release
from necromancer_worker.repair.rules_env import env_rules
from necromancer_worker.repair.testing import FakeImportMap, FakePackageVersions
from necromancer_worker.repair.types import (
    EnvironmentInfo,
    FailingStep,
    FixKind,
    FixProposal,
    FixSource,
    RepairCell,
)
from necromancer_worker.repair.working_copy import WorkingCopy

FUZZ = settings(max_examples=200, deadline=None)
CUTOFF = date(2021, 6, 15)
NOTEBOOK = "paper/analysis.ipynb"
PACKAGE = "widgetlib"


def make_env(packages: dict[str, str] | None = None) -> EnvironmentInfo:
    return EnvironmentInfo(
        python_versions=("3.12",),
        platform="linux",
        install_path="uv",
        packages=packages or {},
        install_log_excerpt="",
        cutoff=CUTOFF,
    )


def make_step(error_type: str, message: str, traceback: str = "") -> FailingStep:
    return FailingStep(
        kind="cell",
        cell_id="c1",
        error_type=error_type,
        message=message,
        traceback=traceback,
        level=1,
    )


def make_wc(files: dict[str, str] | None = None) -> WorkingCopy:
    cells = [RepairCell(cell_id="c1", notebook_path=NOTEBOOK, index=0, source="x = 1\n")]
    return WorkingCopy(cells, files or {})


def uploaded(offset_days: int) -> datetime:
    """An upload time ``offset_days`` after the cutoff day (negative: before)."""
    day = datetime(CUTOFF.year, CUTOFF.month, CUTOFF.day, 12, 0, tzinfo=UTC)
    return day + timedelta(days=offset_days)


def make_releases(offsets: dict[str, int]) -> list[Release]:
    return [Release(version, uploaded(offset)) for version, offset in offsets.items()]


def version_error(module: str = PACKAGE) -> FailingStep:
    return make_step("AttributeError", f"module '{module}' has no attribute 'old_api'")


def only_dependency_changed(proposal: FixProposal) -> bool:
    """A rule proposal changes the dependency list only (R6.1, R7.1)."""
    return (
        proposal.source is FixSource.RULE
        and proposal.edits == ()
        and proposal.cell_order is None
        and proposal.dependencies is not None
        and proposal.dependency_file is not None
        and proposal.recipe_id is None
        and proposal.refused_tool_calls == ()
    )


# ---------------------------------------------------------------- missing dependency


def test_missing_module_adds_the_mapped_package() -> None:
    """Covers repair-loop R6.2, R7.5: the package comes from the import map."""
    step = make_step("ModuleNotFoundError", "No module named 'gadgetmod'")
    imports = FakeImportMap({"gadgetmod": "gadget-package"})
    proposals = env_rules(
        BreakageKind.MISSING_DEPENDENCY,
        step,
        make_env(),
        FakePackageVersions(),
        imports,
        make_wc({"requirements.txt": "numlib==1.0\n# note\n\nplotlib\n"}),
    )
    assert len(proposals) == 1
    proposal = proposals[0]
    assert proposal.kind is FixKind.MISSING_DEPENDENCY
    assert proposal.dependencies == ("numlib==1.0", "plotlib", "gadget-package")
    assert proposal.dependency_file == "requirements.txt"
    assert only_dependency_changed(proposal)
    assert proposals.error_class is None


def test_dotted_module_uses_the_longest_mapped_parent() -> None:
    """Covers repair-loop R6.2: ``a.b.c`` is looked up as ``a.b.c``, ``a.b``, then ``a``."""
    step = make_step("ModuleNotFoundError", "No module named 'gadgetmod.sub.leaf'")
    imports = FakeImportMap({"gadgetmod": "top-package", "gadgetmod.sub": "sub-package"})
    proposals = env_rules(
        BreakageKind.MISSING_DEPENDENCY,
        step,
        make_env(),
        FakePackageVersions(),
        imports,
        make_wc(),
    )
    assert [p.dependencies for p in proposals] == [("sub-package",)]
    assert proposals[0].dependency_file == "requirements.txt"


def test_missing_module_with_unknown_package_gives_no_proposal() -> None:
    """Covers repair-loop R6.2: no guess when the import map has no package."""
    step = make_step("ModuleNotFoundError", "No module named 'gadgetmod'")
    proposals = env_rules(
        BreakageKind.MISSING_DEPENDENCY,
        step,
        make_env(),
        FakePackageVersions(),
        FakeImportMap(),
        make_wc(),
    )
    assert list(proposals) == []
    assert proposals.error_class is None


def test_missing_module_already_listed_gives_no_proposal() -> None:
    """Covers repair-loop R6.2: a package that is in the list is not added twice."""
    step = make_step("ModuleNotFoundError", "No module named 'gadgetmod'")
    proposals = env_rules(
        BreakageKind.MISSING_DEPENDENCY,
        step,
        make_env(),
        FakePackageVersions(),
        FakeImportMap({"gadgetmod": "Gadget_Package"}),
        make_wc({"requirements.txt": "gadget-package>=1\n"}),
    )
    assert list(proposals) == []


def test_missing_dependency_uses_the_working_copy_dependency_file() -> None:
    """Covers repair-loop R6.2: a dependency file already chosen in the working copy is kept."""
    wc = make_wc({"deps/base.txt": "numlib==1.0\n"})
    wc.set_dependencies("numlib==1.0\n", "deps/base.txt")
    step = make_step("ModuleNotFoundError", "No module named 'gadgetmod'")
    proposals = env_rules(
        BreakageKind.MISSING_DEPENDENCY,
        step,
        make_env(),
        FakePackageVersions(),
        FakeImportMap({"gadgetmod": "gadget-package"}),
        wc,
    )
    assert proposals[0].dependency_file == "deps/base.txt"
    assert proposals[0].dependencies == ("numlib==1.0", "gadget-package")


def test_missing_dependency_does_not_ask_the_package_index() -> None:
    """Covers repair-loop R6.2: the install step resolves the new package under the cutoff."""
    versions = FakePackageVersions()
    env_rules(
        BreakageKind.MISSING_DEPENDENCY,
        make_step("ModuleNotFoundError", "No module named 'gadgetmod'"),
        make_env(),
        versions,
        FakeImportMap({"gadgetmod": "gadget-package"}),
        make_wc(),
    )
    assert versions.requests == []


# ---------------------------------------------------------------- package version


def test_pins_in_cutoff_first_newest_first_then_later_oldest_first() -> None:
    """Covers repair-loop R6.1: an in-cutoff release comes before any later one."""
    releases = make_releases(
        {"1.0": -400, "1.1": -200, "1.2": -10, "2.0": 30, "2.1": 90, "3.0": 400}
    )
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error(),
        make_env(),
        FakePackageVersions({PACKAGE: releases}),
        FakeImportMap({PACKAGE: PACKAGE}),
        make_wc({"requirements.txt": "numlib==1.0\n"}),
    )
    assert [p.dependencies for p in proposals] == [
        ("numlib==1.0", f"{PACKAGE}=={version}")
        for version in ("1.2", "1.1", "1.0", "2.0", "2.1", "3.0")
    ]
    assert all(p.kind is FixKind.PACKAGE_VERSION for p in proposals)
    assert all(only_dependency_changed(p) for p in proposals)


def test_release_uploaded_on_the_cutoff_day_is_in_cutoff() -> None:
    """Covers repair-loop R6.1: the cutoff day itself is not later than the cutoff."""
    releases = [
        Release("1.0", datetime(2021, 6, 15, 23, 59, tzinfo=UTC)),
        Release("2.0", datetime(2021, 6, 16, 0, 0, tzinfo=UTC)),
    ]
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error(),
        make_env(),
        FakePackageVersions({PACKAGE: releases}),
        FakeImportMap({PACKAGE: PACKAGE}),
        make_wc(),
    )
    assert [p.dependencies for p in proposals] == [(f"{PACKAGE}==1.0",), (f"{PACKAGE}==2.0",)]


def test_pin_replaces_the_existing_requirement_of_the_package() -> None:
    """Covers repair-loop R6.1: one line per package; other requirements are kept in place."""
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error(),
        make_env(),
        FakePackageVersions({PACKAGE: make_releases({"1.0": -50})}),
        FakeImportMap({PACKAGE: PACKAGE}),
        make_wc(
            {"requirements.txt": f"numlib==1.0\n{PACKAGE}>=2\n--index-url https://x.example\n"}
        ),
    )
    assert [p.dependencies for p in proposals] == [
        ("numlib==1.0", f"{PACKAGE}==1.0", "--index-url https://x.example")
    ]


def test_installed_version_and_pre_releases_are_not_proposed() -> None:
    """Covers repair-loop R6.1: pinning the installed version changes nothing."""
    releases = make_releases(
        {"1.0": -300, "1.1": -200, "1.2rc1": -150, "1.2.dev3": -140, "1.2": -100, "1.2.post1": 20}
    )
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error(),
        make_env({"Widgetlib": "1.2"}),
        FakePackageVersions({PACKAGE: releases}),
        FakeImportMap({PACKAGE: PACKAGE}),
        make_wc(),
    )
    assert [p.dependencies for p in proposals] == [
        (f"{PACKAGE}==1.1",),
        (f"{PACKAGE}==1.0",),
        (f"{PACKAGE}==1.2.post1",),
    ]


def test_package_comes_from_the_import_map_not_the_module_name() -> None:
    """Covers repair-loop R6.1: the module ``widgetmod`` is provided by ``widget-dist``."""
    versions = FakePackageVersions({"widget-dist": make_releases({"1.0": -5})})
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error("widgetmod.sub"),
        make_env(),
        versions,
        FakeImportMap({"widgetmod": "widget-dist"}),
        make_wc(),
    )
    assert versions.requests == ["widget-dist"]
    assert [p.dependencies for p in proposals] == [("widget-dist==1.0",)]


def test_package_error_named_by_a_failed_import() -> None:
    """Covers repair-loop R6.1: ``cannot import name`` names the package module."""
    step = make_step("ImportError", "cannot import name 'old_api' from 'widgetlib.core'")
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        step,
        make_env(),
        FakePackageVersions({PACKAGE: make_releases({"1.0": -5})}),
        FakeImportMap({PACKAGE: PACKAGE}),
        make_wc(),
    )
    assert [p.dependencies for p in proposals] == [(f"{PACKAGE}==1.0",)]


def test_package_error_named_by_the_traceback() -> None:
    """Covers repair-loop R6.1: without a module in the message, the innermost package frame."""
    traceback = (
        "Traceback (most recent call last):\n"
        '  File "/opt/venv/lib/python3.12/site-packages/widgetlib/core.py", line 9, in run\n'
        "    helper()\n"
    )
    step = make_step("TypeError", "run() got an unexpected keyword argument 'old'", traceback)
    versions = FakePackageVersions({PACKAGE: make_releases({"1.0": -5})})
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        step,
        make_env(),
        versions,
        FakeImportMap(),
        make_wc(),
    )
    assert versions.requests == [PACKAGE]
    assert [p.dependencies for p in proposals] == [(f"{PACKAGE}==1.0",)]


def test_unavailable_index_gives_no_proposals_and_network_external() -> None:
    """Covers repair-loop R6.1: an outage is not "no fix exists"."""
    outage = Unavailable(
        url="https://index.example/widgetlib", kind="timeout", attempts=3, last_status=None
    )
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error(),
        make_env(),
        FakePackageVersions({PACKAGE: outage}),
        FakeImportMap({PACKAGE: PACKAGE}),
        make_wc(),
    )
    assert list(proposals) == []
    assert proposals.error_class is ErrorClass.NETWORK_EXTERNAL


def test_unknown_package_without_releases_gives_no_proposals() -> None:
    """Covers repair-loop R6.1: an index answer with no release is not an outage."""
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error(),
        make_env(),
        FakePackageVersions(),
        FakeImportMap(),
        make_wc(),
    )
    assert list(proposals) == []
    assert proposals.error_class is None


def test_other_kinds_give_no_proposals() -> None:
    """Covers repair-loop R6.1, R6.2: the environment rules handle two kinds only."""
    versions = FakePackageVersions({PACKAGE: make_releases({"1.0": -5})})
    for kind in BreakageKind:
        if kind in (BreakageKind.MISSING_DEPENDENCY, BreakageKind.PACKAGE_VERSION):
            continue
        proposals = env_rules(
            kind,
            version_error(),
            make_env(),
            versions,
            FakeImportMap({PACKAGE: PACKAGE}),
            make_wc(),
        )
        assert list(proposals) == []
        assert proposals.error_class is None
    assert versions.requests == []


def test_rules_leave_the_working_copy_unchanged() -> None:
    """Covers repair-loop R7.1: proposing is not applying."""
    wc = make_wc({"requirements.txt": "numlib==1.0\n"})
    env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error(),
        make_env(),
        FakePackageVersions({PACKAGE: make_releases({"1.0": -5})}),
        FakeImportMap({PACKAGE: PACKAGE}),
        wc,
    )
    assert wc.diff() == ""
    assert wc.dependency_file is None


# ---------------------------------------------------------------- property


@FUZZ
@given(
    offsets=st.lists(
        st.integers(min_value=-3000, max_value=3000), min_size=0, max_size=25, unique=True
    ),
    pinned=st.booleans(),
)
def test_pin_order_never_puts_a_later_release_before_an_in_cutoff_one(
    offsets: list[int], pinned: bool
) -> None:
    """Covers repair-loop R6.1, R7.5: in-cutoff newest first, then later oldest first."""
    versions = {f"1.{index}.0": offset for index, offset in enumerate(offsets)}
    base = f"{PACKAGE}==0.1\nnumlib==1.0\n" if pinned else "numlib==1.0\n"
    proposals = env_rules(
        BreakageKind.PACKAGE_VERSION,
        version_error(),
        make_env(),
        FakePackageVersions({PACKAGE: make_releases(versions)}),
        FakeImportMap({PACKAGE: PACKAGE}),
        make_wc({"requirements.txt": base}),
    )
    within = sorted((v for v, o in versions.items() if o <= 0), key=lambda v: -versions[v])
    after = sorted((v for v, o in versions.items() if o > 0), key=lambda v: versions[v])
    expected = [*within, *after]
    got = [p.description.rsplit(" ", 1)[-1] for p in proposals]
    assert got == expected
    assert all(only_dependency_changed(p) for p in proposals)
    for proposal in proposals:
        assert proposal.dependencies is not None
        assert "numlib==1.0" in proposal.dependencies
        assert sum(1 for line in proposal.dependencies if line.startswith(PACKAGE)) == 1

"""Tests for import-derived dependencies and the data tables (code-pulse R6)."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from packaging.utils import canonicalize_name

from necromancer_worker.code_pulse.deps_imports import (
    cutoff_for_imports,
    derive_from_imports,
    load_import_map,
    load_stdlib,
)
from necromancer_worker.code_pulse.deps_requirements import ParsedDeps
from necromancer_worker.code_pulse.static_scan import ScanResult

_MODULE = st.from_regex(r"[a-z][a-z0-9_]{0,5}[a-z0-9]", fullmatch=True)
_PACKAGE = st.from_regex(r"[a-z][a-z0-9\-]{0,5}[a-z0-9]", fullmatch=True)
_DATES = st.dates(min_value=date(2000, 1, 1), max_value=date(2030, 12, 31))


def _scan(imports: list[str], pip_lines: tuple[str, ...] = ()) -> ScanResult:
    return ScanResult(
        imports=frozenset(imports),
        data_urls=(),
        file_paths=(),
        pip_lines=pip_lines,
        cells=(),
        unparsable=(),
    )


def _names(
    imports: list[str], local: set[str], stdlib: frozenset[str], mapping: dict[str, str]
) -> tuple[set[str], ParsedDeps]:
    deps = derive_from_imports(_scan(imports), local, stdlib, mapping)
    return {canonicalize_name(r.name) for r in deps.requirements}, deps


@given(
    imports=st.lists(_MODULE, max_size=12),
    local=st.sets(_MODULE, max_size=4),
    stdlib=st.frozensets(_MODULE, max_size=4),
    mapping=st.dictionaries(_MODULE, _PACKAGE, max_size=6),
    seed=st.integers(min_value=0, max_value=1000),
)
def test_derived_set_equals_formula(
    imports: list[str],
    local: set[str],
    stdlib: frozenset[str],
    mapping: dict[str, str],
    seed: int,
) -> None:
    """Covers code-pulse R6.1, R6.2, R6.3: mapped imports minus stdlib minus local modules."""
    expected = {
        canonicalize_name(mapping.get(name) or name)
        for name in imports
        if name not in stdlib and name not in local
    }
    got, deps = _names(imports, local, stdlib, mapping)
    assert got == expected
    assert deps.missing == ()
    shuffled = imports + imports
    random.Random(seed).shuffle(shuffled)
    got_again, deps_again = _names(shuffled, local, stdlib, mapping)
    assert got_again == expected
    assert deps_again == deps


def test_pip_lines_are_added() -> None:
    """Covers code-pulse R6.4: packages named by pip lines join the derived list."""
    scan = _scan(
        ["alpha"],
        (
            "%pip install -q beta==1.2 gamma>=2",
            "!pip install --index-url https://example.invalid/simple delta && echo done",
            "!python -m pip install -r reqs.txt epsilon",
        ),
    )
    deps = derive_from_imports(scan, set(), frozenset(), {})
    got = {canonicalize_name(r.name): str(r.specifier) for r in deps.requirements}
    assert got == {
        "alpha": "",
        "beta": "==1.2",
        "gamma": ">=2",
        "delta": "",
        "epsilon": "",
    }


def test_pip_line_overrides_unpinned_import() -> None:
    """Covers code-pulse R6.4: the more specific pip line wins for the same package."""
    scan = _scan(["alpha"], ("%pip install alpha==1.0",))
    deps = derive_from_imports(scan, set(), frozenset(), {})
    assert [str(r) for r in deps.requirements] == ["alpha==1.0"]


def test_unusable_names_are_recorded() -> None:
    """Covers code-pulse R6.1: a name that is no valid package is reported, not dropped."""
    scan = _scan(["good", "_bad_"], ("%pip install git+https://example.invalid/x.git",))
    deps = derive_from_imports(scan, set(), frozenset(), {})
    assert [r.name for r in deps.requirements] == ["good"]
    assert set(deps.missing) == {"_bad_", "git+https://example.invalid/x.git"}


def test_import_table_has_required_entries() -> None:
    """Covers code-pulse R6.6: the table holds the five required entries."""
    table = load_import_map()
    assert table["sklearn"] == "scikit-learn"
    assert table["cv2"] == "opencv-python"
    assert table["PIL"] == "Pillow"
    assert table["yaml"] == "PyYAML"
    assert table["bs4"] == "beautifulsoup4"
    assert all(isinstance(k, str) and isinstance(v, str) and v for k, v in table.items())


def test_import_map_is_a_copy() -> None:
    """Covers code-pulse R6.6: callers cannot change the shared table."""
    load_import_map()["sklearn"] = "other"
    assert load_import_map()["sklearn"] == "scikit-learn"


def test_stdlib_lists_per_minor() -> None:
    """Covers code-pulse R6.2: stdlib names depend on the chosen Python minor."""
    for minor in ("3.7", "3.8", "3.9", "3.10", "3.11", "3.12"):
        names = load_stdlib(minor)
        assert {"os", "sys", "json", "re"} <= names
        assert "numpy" not in names
    assert "macpath" in load_stdlib("3.7")
    assert "macpath" not in load_stdlib("3.8")
    assert "zoneinfo" not in load_stdlib("3.8")
    assert "zoneinfo" in load_stdlib("3.9")
    assert "tomllib" not in load_stdlib("3.10")
    assert "tomllib" in load_stdlib("3.11")
    assert "distutils" in load_stdlib("3.11")
    assert "distutils" not in load_stdlib("3.12")
    assert load_stdlib("3.9.4") == load_stdlib("3.9")


def test_stdlib_unknown_minor_is_refused() -> None:
    """Covers code-pulse R6.2: an unsupported version raises instead of guessing."""
    for bad in ("3.6", "3.13", "x.y", "3"):
        with pytest.raises(ValueError):
            load_stdlib(bad)


@given(pub=_DATES, commit=_DATES)
def test_cutoff_is_the_earlier_date(pub: date, commit: date) -> None:
    """Covers code-pulse R6.5: the cutoff is the earlier of publication and commit date."""
    result = cutoff_for_imports(pub, commit)
    assert result == min(pub, commit)
    assert result <= pub


def test_cutoff_without_commit_date() -> None:
    """Covers code-pulse R6.5: with no commit date the publication date is the cutoff."""
    pub = date(2020, 5, 1)
    assert cutoff_for_imports(pub, None) == pub
    assert cutoff_for_imports(pub, pub + timedelta(days=3)) == pub

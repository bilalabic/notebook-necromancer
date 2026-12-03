"""Tests for the level-0 label."""

from __future__ import annotations

from necromancer_worker.code_pulse.level0 import level0_label
from necromancer_worker.code_pulse.static_scan import ScanResult
from necromancer_worker.code_pulse.types import LinkResult


def _scan(
    imports: frozenset[str] = frozenset(),
    urls: tuple[str, ...] = (),
    paths: tuple[str, ...] = (),
) -> ScanResult:
    return ScanResult(
        imports=imports,
        data_urls=urls,
        file_paths=paths,
        pip_lines=(),
        cells=(),
        unparsable=(),
    )


def _link(state: str) -> LinkResult:
    return LinkResult(state, None, False, "https://example.org/x", None, None)


def test_ready_when_nothing_missing() -> None:
    """Covers code-pulse R3.3, R3.5."""
    scan = _scan(frozenset({"numpy"}), ("https://example.org/a.csv",), ("a.csv",))
    out = level0_label(
        scan,
        {"numpy": True},
        {"https://example.org/a.csv": _link("alive")},
        {"a.csv"},
        1.5,
    )
    assert out.label == "Ready to run"
    assert out.achieved is True
    assert out.duration_s == 1.5


def test_missing_groups_in_order_and_sorted() -> None:
    """Covers code-pulse R3.4."""
    scan = _scan(
        frozenset({"zpkg", "apkg", "ok"}),
        ("https://example.org/b.csv", "https://example.org/a.csv"),
        ("y.csv", "x.csv", "have.csv"),
    )
    links = {
        "https://example.org/a.csv": _link("dead"),
        "https://example.org/b.csv": _link("dead"),
    }
    out = level0_label(scan, {"zpkg": False, "apkg": False, "ok": True}, links, {"have.csv"}, 0.2)
    assert out.label == (
        "missing: packages: apkg, zpkg; "
        "data links: https://example.org/a.csv, https://example.org/b.csv; "
        "files: x.csv, y.csv"
    )
    assert out.achieved is False
    assert out.duration_s == 0.2


def test_only_files_group() -> None:
    """Covers code-pulse R3.4, R3.5."""
    out = level0_label(_scan(paths=("m.csv",)), {}, {}, set())
    assert out.label == "missing: files: m.csv"
    assert out.achieved is False


def test_could_not_check_link_is_not_missing() -> None:
    """Covers code-pulse R3.3."""
    scan = _scan(urls=("https://example.org/a.csv",))
    out = level0_label(scan, {}, {"https://example.org/a.csv": _link("could_not_check")}, set())
    assert out.label == "Ready to run"

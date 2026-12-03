"""Tests for the requirements.txt parser and printer."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st
from packaging.requirements import Requirement

from necromancer_worker.code_pulse.deps_requirements import (
    ParsedDeps,
    format_requirements,
    parse_requirements,
)

_names = st.from_regex(r"[a-z][a-z0-9]{0,8}(-[a-z0-9]{1,5}){0,2}", fullmatch=True)
_versions = st.from_regex(r"[0-9]{1,2}\.[0-9]{1,2}(\.[0-9]{1,2})?", fullmatch=True)
_ops = st.sampled_from(["==", ">=", "<=", "~=", "!=", "<", ">"])
_extras = st.sampled_from(["", "[extra]", "[a,b]"])
_markers = st.sampled_from(["", '; python_version < "3.9"', '; sys_platform == "linux"'])


@st.composite
def _lines(draw: st.DrawFn) -> str:
    name = draw(_names)
    extras = draw(_extras)
    spec = draw(st.one_of(st.just(""), st.builds(lambda o, v: f"{o}{v}", _ops, _versions)))
    marker = draw(_markers)
    return f"{name}{extras}{spec}{marker}"


def _no_include(_: str) -> str | None:
    return None


@given(st.lists(_lines(), max_size=8))
def test_parse_format_roundtrip(lines: list[str]) -> None:
    """Covers code-pulse R5.2 and R5.6: printing then re-parsing is stable."""
    text = "# header\n\n" + "\n".join(f"{line}  # note" for line in lines) + "\n"
    parsed = parse_requirements(text, include=_no_include)
    assert parsed.missing == ()
    again = parse_requirements(format_requirements(parsed), include=_no_include)
    assert again == parsed
    assert {str(r) for r in parsed.requirements} == {str(Requirement(line)) for line in lines}


@given(st.lists(_lines(), max_size=6))
def test_order_is_deterministic(lines: list[str]) -> None:
    """Covers code-pulse R5.6: result does not depend on input order."""
    a = parse_requirements("\n".join(lines), include=_no_include)
    b = parse_requirements("\n".join(reversed(lines)), include=_no_include)
    assert a == b


def test_invalid_local_and_vcs_lines_are_missing() -> None:
    """Covers code-pulse R5.5: unusable lines become missing."""
    text = "\n".join(
        [
            "good==1.0",
            "!!not valid!!",
            "./local/pkg",
            "git+https://example.invalid/x/y.git#egg=y",
            "pkg @ git+https://example.invalid/x/pkg.git",
            "-e ./editable",
            "-r gone.txt",
        ]
    )
    parsed = parse_requirements(text, include=_no_include)
    assert [str(r) for r in parsed.requirements] == ["good==1.0"]
    assert len(parsed.missing) == 6


def test_includes_are_followed_and_cycles_stop() -> None:
    """Covers code-pulse R5.2: -r includes are read through the callback."""
    files = {"a.txt": "alpha==1.0\n-r b.txt\n", "b.txt": "beta>=2.0\n-r a.txt\n"}
    parsed = parse_requirements("-r a.txt\n", include=files.get)
    assert [str(r) for r in parsed.requirements] == ["alpha==1.0", "beta>=2.0"]
    assert parsed.missing == ("-r a.txt",)


def test_continuation_and_empty() -> None:
    """Covers code-pulse R5.2: continuations join and empty input is empty."""
    parsed = parse_requirements("pkg==1.0 \\\n  ; python_version >= '3.8'\n", include=_no_include)
    assert len(parsed.requirements) == 1
    assert parse_requirements("", include=_no_include) == ParsedDeps()

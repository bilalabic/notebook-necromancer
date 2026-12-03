"""Tests for the numeric-literal and operator guard (synthetic code only)."""

from __future__ import annotations

import keyword
from collections.abc import Sequence

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.repair.guard import REASON, check_literals, strip_magics
from necromancer_worker.repair.types import FixStatus

PY = "tools.py"
NB = "analysis.ipynb"

ARITHMETIC = ["+", "-", "*", "/", "//", "%", "**", "@", "<<", ">>", "&", "|", "^"]
COMPARISON = ["<", ">", "<=", ">=", "==", "!="]
OPERATORS = ARITHMETIC + COMPARISON

NAMES = st.from_regex(r"[a-z][a-z0-9_]{0,6}", fullmatch=True).filter(
    lambda name: not keyword.iskeyword(name)
)
NUMBERS = st.one_of(
    st.integers(min_value=0, max_value=10**6).map(str),
    st.floats(min_value=0, max_value=1000, allow_nan=False, allow_infinity=False).map(repr),
)
MODULES = st.sampled_from(["os", "sys", "json", "pathlib", "alpha", "beta.gamma"])
DEVICES = st.sampled_from(["cpu", "cuda", "cuda:0", "cuda:3", "mps"])
PATH_WORDS = st.from_regex(r"[a-z]{1,6}(/[a-z]{1,6}){0,3}\.csv", fullmatch=True)


def _rejected(path: str, before: str, after: str) -> bool:
    result = check_literals(path, before, after)
    return (
        not result.accepted
        and result.status is FixStatus.REJECTED_SCIENTIFIC_CELL
        and result.reason == REASON
    )


def _accepted(path: str, before: str, after: str) -> bool:
    result = check_literals(path, before, after)
    return result.accepted and result.status is None and result.reason is None


def _assignments(names: Sequence[str], values: Sequence[str]) -> list[str]:
    return [
        f"{name}_{i} = {value}" for i, (name, value) in enumerate(zip(names, values, strict=True))
    ]


def _code(lines: Sequence[str]) -> str:
    return "\n".join(lines) + "\n"


@st.composite
def _numeric_bodies(draw: st.DrawFn) -> tuple[list[str], list[str]]:
    """Return (names, values) for a synthetic body with at least one numeric assignment."""
    size = draw(st.integers(min_value=1, max_value=6))
    names = draw(st.lists(NAMES, min_size=size, max_size=size))
    values = draw(st.lists(NUMBERS, min_size=size, max_size=size))
    return names, values


# -- numeric literals: Hypothesis ----------------------------------------------------------------


@given(_numeric_bodies(), st.data(), st.sampled_from([PY, NB]))
def test_a_changed_numeric_literal_is_rejected(
    body: tuple[list[str], list[str]], data: st.DataObject, path: str
) -> None:
    """Covers repair-loop R8.2."""
    names, values = body
    index = data.draw(st.integers(min_value=0, max_value=len(values) - 1))
    replacement = data.draw(NUMBERS.filter(lambda text: text != values[index]))
    changed = [*values[:index], replacement, *values[index + 1 :]]
    assert _rejected(path, _code(_assignments(names, values)), _code(_assignments(names, changed)))


@given(_numeric_bodies(), st.data())
def test_a_removed_numeric_literal_is_rejected(
    body: tuple[list[str], list[str]], data: st.DataObject
) -> None:
    """Covers repair-loop R8.2."""
    names, values = body
    index = data.draw(st.integers(min_value=0, max_value=len(values) - 1))
    lines = _assignments(names, values)
    fewer = [*lines[:index], *lines[index + 1 :]]
    assert _rejected(PY, _code(lines), _code(fewer))
    assert _rejected(PY, _code(lines), _code([*lines[:index], f"{names[index]}_{index} = None"]))


@given(_numeric_bodies(), NAMES, NUMBERS, st.data())
def test_an_added_numeric_literal_is_rejected(
    body: tuple[list[str], list[str]], name: str, value: str, data: st.DataObject
) -> None:
    """Covers repair-loop R8.2."""
    names, values = body
    lines = _assignments(names, values)
    index = data.draw(st.integers(min_value=0, max_value=len(lines)))
    more = [*lines[:index], f"extra_{name} = {value}", *lines[index:]]
    assert _rejected(PY, _code(lines), _code(more))
    assert _rejected(PY, _code(lines), _code([*lines, f"time_{name}({value})"]))


@given(NAMES, NAMES, NAMES, st.sampled_from(OPERATORS), st.sampled_from(OPERATORS))
def test_a_changed_operator_is_rejected(
    result: str, left: str, right: str, old: str, new: str
) -> None:
    """Covers repair-loop R8.2."""
    if old == new:
        return
    before = f"{result} = {left} {old} {right}\n"
    after = f"{result} = {left} {new} {right}\n"
    assert _rejected(PY, before, after)
    assert _rejected(NB, before, after)


@given(NAMES, NAMES, NAMES, st.sampled_from(OPERATORS))
def test_an_added_or_removed_operator_is_rejected(
    result: str, left: str, right: str, operator: str
) -> None:
    """Covers repair-loop R8.2."""
    plain = f"{result} = {left}\n"
    with_operator = f"{result} = {left} {operator} {right}\n"
    assert _rejected(PY, plain, with_operator)
    assert _rejected(PY, with_operator, plain)


@given(NAMES, NAMES, st.sampled_from(["+=", "-=", "*=", "/=", "//=", "%=", "**="]))
def test_an_augmented_assignment_change_is_rejected(target: str, other: str, operator: str) -> None:
    """Covers repair-loop R8.2."""
    assert _rejected(PY, f"{target} = {other}\n", f"{target} {operator} {other}\n")


@given(NAMES, NAMES, st.sampled_from(OPERATORS))
def test_a_change_in_a_continuation_line_is_rejected(left: str, right: str, operator: str) -> None:
    """Covers repair-loop R8.2: a leading ``%`` inside brackets is modulo, not a magic."""
    before = f"value = (\n    {left}\n    % {right}\n)\n"
    after = f"value = (\n    {left}\n    {operator} {right}\n)\n"
    if operator == "%":
        assert _accepted(NB, before, after)
    else:
        assert _rejected(NB, before, after)


# -- exempt changes: Hypothesis ------------------------------------------------------------------


@given(_numeric_bodies(), MODULES, MODULES, st.sampled_from([PY, NB]))
def test_import_lines_may_change(
    body: tuple[list[str], list[str]], first: str, second: str, path: str
) -> None:
    """Covers repair-loop R8.2."""
    names, values = body
    lines = _assignments(names, values)
    before = _code([f"import {first}", *lines])
    after = _code(
        [f"import {second}", f"from {first} import *", f"from {second} import x as y", *lines]
    )
    assert _accepted(path, before, after)
    assert _accepted(path, after, before)


@given(_numeric_bodies(), PATH_WORDS, PATH_WORDS)
def test_path_strings_may_change(
    body: tuple[list[str], list[str]], old_path: str, new_path: str
) -> None:
    """Covers repair-loop R8.2."""
    names, values = body
    lines = _assignments(names, values)
    before = _code([*lines, f'frame = load("{old_path}")'])
    after = _code([*lines, f"frame = load('{new_path}')"])
    assert _accepted(PY, before, after)
    with_join = _code([*lines, f'frame = load(Path(root) / "{new_path}")'])
    without_join = _code([*lines, "frame = load(Path(root))"])
    assert _accepted(PY, without_join, with_join)


@given(_numeric_bodies(), DEVICES, DEVICES)
def test_device_strings_may_change(
    body: tuple[list[str], list[str]], old_device: str, new_device: str
) -> None:
    """Covers repair-loop R8.2."""
    names, values = body
    lines = _assignments(names, values)
    before = _code([*lines, f'model = model.to("{old_device}")'])
    after = _code([*lines, f'model = model.to("{new_device}")'])
    assert _accepted(PY, before, after)
    assert _accepted(NB, before, after)


@given(_numeric_bodies(), st.text(alphabet="abc xyz.,", max_size=20), st.integers(0, 4))
def test_comments_and_layout_may_change(
    body: tuple[list[str], list[str]], comment: str, blank_lines: int
) -> None:
    """Covers repair-loop R8.2."""
    names, values = body
    lines = _assignments(names, values)
    before = _code(lines)
    after = (
        _code([f"# {comment}", *[f"{line}  # {comment}" for line in lines]]) + "\n" * blank_lines
    )
    assert _accepted(PY, before, after)
    spaced = _code([line.replace(" = ", "=") for line in lines])
    assert _accepted(PY, before, spaced)


@given(
    st.sampled_from(
        ["requirements.txt", "environment.yml", "pyproject.toml", "deps/requirements-dev.txt"]
    ),
    NAMES,
    NUMBERS,
    NUMBERS,
)
def test_dependency_files_may_change(path: str, package: str, old: str, new: str) -> None:
    """Covers repair-loop R8.2."""
    assert _accepted(path, f"{package}=={old}\n", f"{package}=={new}\nextra>=1.0\n")
    assert _accepted(f"repo\\{path}", f"{package}=={old}\n", f"{package}<={new}\n")


@given(NUMBERS, NUMBERS, NAMES)
def test_magic_lines_may_change_but_not_the_code_around_them(
    old: str, new: str, package: str
) -> None:
    """Covers repair-loop R8.2."""
    if old == new:
        return
    before = f"%pip install {package}=={old}\n!pip install {package}>={old}\nx = 1\n"
    after = f"%pip install {package}=={new}\n!pip install {package}<={new}\nx = 1\n"
    assert _accepted(NB, before, after)
    assert _rejected(NB, before, after.replace("x = 1", f"x = 1 + {new}"))


@given(_numeric_bodies())
def test_identical_code_is_accepted(body: tuple[list[str], list[str]]) -> None:
    """Covers repair-loop R8.2."""
    names, values = body
    code = _code(_assignments(names, values))
    assert _accepted(PY, code, code)


# -- examples ------------------------------------------------------------------------------------


def test_a_changed_parameter_inside_a_call_is_rejected() -> None:
    """Covers repair-loop R8.2."""
    assert _rejected(PY, "model.fit(data, epochs=10)\n", "model.fit(data, epochs=20)\n")
    assert _rejected(PY, "model.fit(data, epochs=10)\n", "model.fit(data)\n")
    assert _rejected(PY, "x = -1\n", "x = 1\n")


def test_equal_numbers_in_a_different_layout_are_accepted() -> None:
    """Covers repair-loop R8.2."""
    assert _accepted(PY, "y = a*2+b\n", "y = a * 2 + b\n")
    assert _accepted(PY, "y = (a * 2\n     + b)\n", "y = a * 2 + b\n")


def test_a_number_hidden_behind_a_semicolon_is_not_exempted_by_an_import() -> None:
    """Covers repair-loop R8.2."""
    assert _rejected(PY, "import os; x = 1\n", "import os; x = 2\n")
    assert _rejected(PY, "x = 1; import os\n", "x = 2; import os\n")
    assert _accepted(PY, "import os; x = 1\n", "import sys; x = 1\n")


def test_numbers_inside_f_string_braces_count_but_the_text_does_not() -> None:
    """Covers repair-loop R8.2."""
    assert _accepted(PY, 'p = f"data/{name}.csv"\n', 'p = f"input/{name}.txt"\n')
    assert _rejected(PY, 'p = f"data/{i + 1}.csv"\n', 'p = f"data/{i + 2}.csv"\n')
    assert _accepted(PY, 'p = f"{x:.2f}"\n', 'p = f"{x:.3f}"\n')


def test_a_division_between_names_is_not_a_path_join() -> None:
    """Covers repair-loop R8.2."""
    assert _rejected(PY, "r = a / b\n", "r = a * b\n")
    assert _accepted(PY, "p = root\n", 'p = root / "data"\n')
    assert _accepted(PY, 'p = "data" / root\n', "p = root\n")


def test_a_decorator_is_not_an_operator() -> None:
    """Covers repair-loop R8.2."""
    assert _accepted(PY, "def f():\n    return a\n", "@cache\ndef f():\n    return a\n")
    assert _rejected(PY, "m = a @ b\n", "m = a * b\n")


def test_text_that_cannot_be_tokenized_is_rejected() -> None:
    """Covers repair-loop R8.2: fail closed."""
    broken = "x = (1 +\n"
    result = check_literals(PY, "x = 1\n", broken)
    assert not result.accepted
    assert result.status is FixStatus.REJECTED_SCIENTIFIC_CELL
    assert result.reason and result.reason != REASON
    assert not check_literals(PY, broken, "x = 1\n").accepted
    assert check_literals(PY, broken, broken).accepted


def test_a_changed_number_in_a_config_file_is_rejected() -> None:
    """Covers repair-loop R8.2: only the dependency files are exempt."""
    assert _rejected("config.yaml", "learning_rate: 0.01\n", "learning_rate: 0.1\n")


def test_strip_magics_blanks_magic_lines_only_at_statement_start() -> None:
    """Covers repair-loop R8.2."""
    text = (
        "%matplotlib inline\n"
        "!pip install a \\\n"
        "  b\n"
        "files = !ls\n"
        "x = (a\n"
        "     % b)\n"
        's = """\n'
        "!not a magic\n"
        '"""\n'
        "y = x\n"
    )
    stripped = strip_magics(text)
    assert "matplotlib" not in stripped
    assert "pip" not in stripped
    assert "ls" not in stripped.replace("files", "")
    assert "% b)" in stripped
    assert "!not a magic" in stripped
    assert stripped.rstrip().endswith("y = x")

"""Tests for the recipe rewrite (libcst patterns and dependency line replacement)."""

from __future__ import annotations

import keyword

import libcst as cst
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.repair.rewrite import apply_line, apply_pattern

APPEND = "$a.append($b)"
CONCAT = "pd.concat([$a, $b])"

# Names are used as bare expressions in generated sources, so they must be valid identifiers
# (never a Python keyword such as ``try``): source that does not parse is "not matching" (R4.7).
_names = st.from_regex(r"[a-z][a-z0-9_]{0,8}", fullmatch=True).filter(
    lambda s: s not in {"pd", "df"} and not keyword.iskeyword(s) and not s.startswith("_")
)


def _parses(code: str) -> bool:
    try:
        cst.parse_module(code)
    except cst.ParserSyntaxError:
        return False
    return True


def test_rewrites_only_the_call_and_keeps_other_lines() -> None:
    """Covers repair-loop R4.7."""
    source = (
        "import pandas as pd\n"
        "\n"
        "# build the frame\n"
        "df  =  pd.DataFrame( )   # keep this spacing\n"
        "extra = pd.DataFrame()\n"
        "df = df.append(extra)  # merge\n"
        "print( df )\n"
    )
    result = apply_pattern(source, APPEND, CONCAT)
    assert result == source.replace("df.append(extra)", "pd.concat([df, extra])")
    assert _parses(result)


def test_no_match_returns_none() -> None:
    """Covers repair-loop R4.7."""
    assert apply_pattern("x = 1\nprint(x)\n", APPEND, CONCAT) is None
    assert apply_pattern("x = 1\n", "$a.append($b)", "pd.concat([$a])") is None


def test_unparseable_source_or_pattern_is_not_a_match() -> None:
    """Covers repair-loop R4.7."""
    assert apply_pattern("def broken(:\n", APPEND, CONCAT) is None
    assert apply_pattern("%matplotlib inline\nx.append(1)\n", APPEND, CONCAT) is None
    assert apply_pattern("x.append(1)\n", "$a.append(", CONCAT) is None
    assert apply_pattern("x.append(1)\n", APPEND, "pd.concat([$a, $c])") is None
    assert apply_pattern("x.append(1)\n", "$a", "$a") is None


def test_same_metavariable_must_bind_equal_code() -> None:
    """Covers repair-loop R4.7."""
    assert apply_pattern("y = p + q\n", "$a + $a", "2 * $a") is None
    assert apply_pattern("y = p + p\n", "$a + $a", "2 * $a") == "y = 2 * p\n"
    assert apply_pattern("y = f(1) + f( 1 )\n", "$a + $a", "2 * $a") == "y = 2 * f(1)\n"


def test_every_match_is_rewritten_including_nested_ones() -> None:
    """Covers repair-loop R4.7."""
    result = apply_pattern("a = f(f(1))\nb = f(2)\n", "f($x)", "g($x)")
    assert result == "a = g(g(1))\nb = g(2)\n"


def test_replacement_keeps_the_meaning_of_the_surroundings() -> None:
    """Covers repair-loop R4.7."""
    assert apply_pattern("y = c * add(p, q)\n", "add($a, $b)", "$a + $b") == "y = c * (p + q)\n"
    assert apply_pattern("y = add(p, q)\n", "add($a, $b)", "$a + $b") == "y = p + q\n"
    assert apply_pattern("y = wrap(p + q).real\n", "wrap($a)", "$a") == "y = (p + q).real\n"
    assert apply_pattern("y = (add(p, q))\n", "add($a, $b)", "$a + $b") == "y = (p + q)\n"
    assert apply_pattern("f(add(p, q))\n", "add($a, $b)", "$a, $b") == "f((p, q))\n"


def test_statement_pattern_replaces_whole_lines_and_keeps_comments() -> None:
    """Covers repair-loop R4.7."""
    source = (
        "import os\n"
        "# mount first\n"
        "drive.mount('/content/drive')  # colab only\n"
        "run()\n"
        "if ready:\n"
        "    drive.mount(path)\n"
    )
    result = apply_pattern(source, "drive.mount($x)", "pass")
    assert result == ("import os\n# mount first\npass  # colab only\nrun()\nif ready:\n    pass\n")


def test_statement_pattern_can_delete_and_never_leaves_an_empty_block() -> None:
    """Covers repair-loop R4.7."""
    source = (
        "from google.colab import drive\nif ready:\n    from google.colab import drive\nrun()\n"
    )
    result = apply_pattern(source, "from google.colab import drive", "")
    assert result == "if ready:\n    pass\nrun()\n"
    assert result is not None and _parses(result)


def test_statement_pattern_with_several_lines_and_a_compound_statement() -> None:
    """Covers repair-loop R4.7."""
    source = (
        "a = 1\nopen_it(p)\nclose_it(p)\nb = 2\nfor i in items:\n    open_it(i)\n    close_it(i)\n"
    )
    result = apply_pattern(source, "open_it($x)\nclose_it($x)", "with ctx($x):\n    pass")
    assert result == (
        "a = 1\nwith ctx(p):\n    pass\nb = 2\nfor i in items:\n    with ctx(i):\n        pass\n"
    )
    loop = apply_pattern(source, "for $v in $s:\n    open_it($v)\n    close_it($v)", "use($s)")
    assert loop == "a = 1\nopen_it(p)\nclose_it(p)\nb = 2\nuse(items)\n"


def test_string_metavariable_swaps_a_path_prefix() -> None:
    """Covers repair-loop R4.7."""
    source = "p = open('/kaggle/input/set/a.csv')  # data\nq = open('/other/a.csv')\n"
    result = apply_pattern(source, "'/kaggle/input/$rest'", "'data/$rest'")
    assert result == "p = open('data/set/a.csv')  # data\nq = open('/other/a.csv')\n"
    wrapped = apply_pattern(source, "'/kaggle/input/$rest'", "str(DATA / '$rest')")
    assert wrapped == "p = open(str(DATA / 'set/a.csv'))  # data\nq = open('/other/a.csv')\n"


def test_string_metavariable_cannot_be_used_as_code() -> None:
    """Covers repair-loop R4.7."""
    assert apply_pattern("p = '/in/a'\n", "'/in/$rest'", "$rest") is None


def test_source_is_never_mutated_and_result_parses() -> None:
    """Covers repair-loop R4.7."""
    source = "x = df.append(y)\n"
    before = str(source)
    result = apply_pattern(source, APPEND, CONCAT)
    assert source == before
    assert result is not None and _parses(result)


def test_apply_line_replaces_exact_lines_only() -> None:
    """Covers repair-loop R4.7."""
    text = "numpy==1.0\r\npandas==1.0\r\npandas==1.0.1\r\n# pandas==1.0\r\npandas==1.0"
    result = apply_line(text, "pandas==1.0", "pandas==2.0")
    assert result == "numpy==1.0\r\npandas==2.0\r\npandas==1.0.1\r\n# pandas==1.0\r\npandas==2.0"
    assert apply_line("a\nb\n", "c", "d") is None
    assert apply_line("a\nb\n", "b", "") == "a\n"
    assert apply_line("a\nb\n", "a\nb", "c") is None
    assert apply_line("a\n", "", "b") is None


@given(
    before_lines=st.lists(_names, max_size=4),
    after_lines=st.lists(_names, max_size=4),
    target=_names,
    argument=_names,
)
def test_property_only_the_target_line_changes(
    before_lines: list[str], after_lines: list[str], target: str, argument: str
) -> None:
    """Covers repair-loop R4.7."""
    above = [f"{n}_v = {n}  # note {i}" for i, n in enumerate(before_lines)]
    below = [f"{n}_w  =  [ {n} ]   # tail {i}" for i, n in enumerate(after_lines)]
    line = f"{target}_r = {target}_t.append({argument})  # target"
    source = "\n".join([*above, line, *below]) + "\n"
    result = apply_pattern(source, APPEND, CONCAT)
    expected_line = f"{target}_r = pd.concat([{target}_t, {argument}])  # target"
    assert result == "\n".join([*above, expected_line, *below]) + "\n"
    assert apply_pattern(result, APPEND, CONCAT) is None


@given(lines=st.lists(_names, max_size=6))
def test_property_without_a_match_nothing_is_returned(lines: list[str]) -> None:
    """Covers repair-loop R4.7."""
    source = "".join(f"{n} = call({n})\n" for n in lines)
    assert apply_pattern(source, APPEND, CONCAT) is None


@given(
    old=_names,
    new=_names,
    others=st.lists(_names, max_size=5),
)
def test_property_apply_line_touches_only_matching_lines(
    old: str, new: str, others: list[str]
) -> None:
    """Covers repair-loop R4.7."""
    keep = [f"{n}_keep==1" for n in others]
    text = "\n".join([*keep, f"{old}==1", *keep]) + "\n"
    result = apply_line(text, f"{old}==1", f"{new}==2")
    assert result == "\n".join([*keep, f"{new}==2", *keep]) + "\n"
    assert apply_line(text, f"{old}==9", "x") is None

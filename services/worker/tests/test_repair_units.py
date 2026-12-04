"""Tests for splitting a ``.py`` file into top-level units."""

from __future__ import annotations

import pytest

from necromancer_worker.core.ids import content_hash
from necromancer_worker.repair.units import source_hash, split

PATH = "pkg/mod.py"


def _kinds(source: str) -> list[str]:
    return [unit.kind for unit in split(PATH, source)]


def _ids(source: str) -> list[str]:
    return [unit.unit_id for unit in split(PATH, source)]


def test_each_import_statement_is_its_own_unit() -> None:
    """Covers repair-loop R8.7."""
    source = "import os\nimport sys as system\nfrom pathlib import Path\nfrom . import sibling\n"
    units = split(PATH, source)
    assert [u.kind for u in units] == ["import"] * 4
    assert [u.unit_id for u in units] == [f"{PATH}::import:{n}" for n in range(4)]
    assert units[1].source == "import sys as system\n"


def test_functions_and_classes_are_named_units() -> None:
    """Covers repair-loop R8.7."""
    source = (
        "def first(a):\n    return a\n\n\n"
        "async def second():\n    pass\n\n\n"
        "class Model:\n    def method(self):\n        return 1\n"
    )
    units = split(PATH, source)
    assert [u.kind for u in units] == ["function", "function", "class"]
    assert [u.unit_id for u in units] == [
        f"{PATH}::function:first",
        f"{PATH}::function:second",
        f"{PATH}::class:Model",
    ]
    assert "def method(self):" in units[2].source
    assert all(u.path == PATH for u in units)


def test_consecutive_other_statements_form_one_run() -> None:
    """Covers repair-loop R8.7."""
    source = "x = 1\ny = x + 1\n\nif y:\n    z = 2\nfor i in range(3):\n    print(i)\n"
    units = split(PATH, source)
    assert [u.kind for u in units] == ["statements"]
    assert units[0].unit_id == f"{PATH}::statements:0"
    assert units[0].source == source


def test_runs_are_separated_by_imports_functions_and_classes() -> None:
    """Covers repair-loop R8.7."""
    source = (
        "import os\n"
        "a = 1\n"
        "b = 2\n"
        "def f():\n    pass\n"
        "c = 3\n"
        "class K:\n    pass\n"
        "d = 4\n"
        "from sys import path\n"
        "e = 5\n"
    )
    assert _kinds(source) == [
        "import",
        "statements",
        "function",
        "statements",
        "class",
        "statements",
        "import",
        "statements",
    ]
    assert _ids(source) == [
        f"{PATH}::import:0",
        f"{PATH}::statements:0",
        f"{PATH}::function:f",
        f"{PATH}::statements:1",
        f"{PATH}::class:K",
        f"{PATH}::statements:2",
        f"{PATH}::import:1",
        f"{PATH}::statements:3",
    ]


def test_decorators_belong_to_the_function_or_class() -> None:
    """Covers repair-loop R8.7."""
    source = (
        "import functools\n\n"
        "@functools.cache\n@staticmethod\ndef cached():\n    return 1\n\n"
        "@functools.total_ordering\nclass Box:\n    pass\n"
    )
    units = split(PATH, source)
    assert [u.kind for u in units] == ["import", "function", "class"]
    assert units[1].source.lstrip().startswith("@functools.cache")
    assert "@staticmethod" in units[1].source
    assert "def cached" in units[1].source
    assert units[2].source.lstrip().startswith("@functools.total_ordering")


def test_comments_stay_with_the_statement_after_them() -> None:
    """Covers repair-loop R8.7."""
    source = (
        "value = 1  # trailing note\n\n"
        "# explains the function\ndef f():\n    # inside\n    return value\n\n"
        "# explains the class\nclass K:\n    pass\n"
    )
    units = split(PATH, source)
    assert [u.kind for u in units] == ["statements", "function", "class"]
    assert "# trailing note" in units[0].source
    assert "# explains the function" in units[1].source
    assert "# inside" in units[1].source
    assert "# explains the class" in units[2].source
    assert "".join(u.source for u in units) == source


def test_an_import_mixed_with_other_code_is_not_an_import_unit() -> None:
    """Covers repair-loop R8.7."""
    units = split(PATH, "import os; secret = 1\nimport sys\n")
    assert [u.kind for u in units] == ["statements", "import"]


def test_imports_inside_a_compound_statement_are_not_import_units() -> None:
    """Covers repair-loop R8.7."""
    source = "try:\n    import fast\nexcept ImportError:\n    import slow as fast\n"
    assert _kinds(source) == ["statements"]


def test_repeated_names_get_distinct_ids() -> None:
    """Covers repair-loop R8.7."""
    source = "def f():\n    return 1\n\n\ndef f():\n    return 2\n\n\nclass f:\n    pass\n"
    units = split(PATH, source)
    ids = [u.unit_id for u in units]
    assert len(set(ids)) == 3
    assert ids[0] == f"{PATH}::function:f"
    assert ids[2] == f"{PATH}::class:f"


def test_ids_of_untouched_units_do_not_change_when_another_unit_changes() -> None:
    """Covers repair-loop R3.5, R8.7."""
    before = split(PATH, "def a():\n    return 1\n\n\ndef b():\n    return 2\n")
    after = split(PATH, "def a():\n    return 1\n\n\ndef b():\n    return 3\n")
    assert before[0].unit_id == after[0].unit_id
    assert before[0].source_hash == after[0].source_hash
    assert before[1].unit_id == after[1].unit_id
    assert before[1].source_hash != after[1].source_hash


def test_source_hash_is_the_content_hash_of_the_source() -> None:
    """Covers repair-loop R3.4, R3.5."""
    (unit,) = split(PATH, "def f():\n    return 1\n")
    assert unit.source_hash == content_hash(unit.source.encode("utf-8"))
    assert unit.source_hash == source_hash(unit.source)


def test_empty_and_comment_only_files_have_no_units() -> None:
    """Covers repair-loop R8.7."""
    assert split(PATH, "") == ()
    assert split(PATH, "# only a comment\n\n") == ()


def test_a_file_that_does_not_parse_raises_value_error() -> None:
    """Covers repair-loop R8.7."""
    with pytest.raises(ValueError, match="cannot parse"):
        split(PATH, "def broken(:\n    pass\n")


def test_unit_sources_cover_the_file_in_order() -> None:
    """Covers repair-loop R8.7."""
    source = "import os\nx = 1\n\n\ndef f():\n    return x\n\n\ny = f()\n"
    assert "".join(u.source for u in split(PATH, source)) == source

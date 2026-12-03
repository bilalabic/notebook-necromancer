"""Tests for dependency file discovery and parsers."""

from __future__ import annotations

from pathlib import Path

from necromancer_worker.code_pulse.deps_files import (
    find_dependency_file,
    parse_environment_yml,
    parse_pyproject,
)


def _names(deps: object) -> list[str]:
    return [str(r) for r in deps.requirements]  # type: ignore[attr-defined]


def test_nearest_first(tmp_path: Path) -> None:
    """Covers code-pulse R5.1."""
    nb = tmp_path / "a" / "b"
    nb.mkdir(parents=True)
    (tmp_path / "requirements.txt").write_text("x\n")
    (tmp_path / "a" / "pyproject.toml").write_text("")
    found = find_dependency_file(tmp_path, nb)
    assert found is not None
    assert found.kind == "pyproject"
    assert found.path == (tmp_path / "a" / "pyproject.toml").resolve()


def test_file_order_in_one_directory(tmp_path: Path) -> None:
    """Covers code-pulse R5.1."""
    for name in ("pyproject.toml", "environment.yml", "requirements.txt"):
        (tmp_path / name).write_text("")
    found = find_dependency_file(tmp_path, tmp_path)
    assert found is not None and found.kind == "requirements"
    (tmp_path / "requirements.txt").unlink()
    found = find_dependency_file(tmp_path, tmp_path)
    assert found is not None and found.kind == "environment"


def test_none_found(tmp_path: Path) -> None:
    """Covers code-pulse R5.1."""
    assert find_dependency_file(tmp_path, tmp_path) is None


def test_environment_yml_maps_and_records_missing() -> None:
    """Covers code-pulse R5.3, R5.6."""
    text = (
        "name: demo\n"
        "dependencies:\n"
        "  - python=3.8\n"
        "  - pip\n"
        "  - scikit-learn=1.0\n"
        "  - defaults::mystery-lib\n"
        "  - pip:\n"
        "    - requests==2.25.0\n"
        "    - git+https://example.org/x.git\n"
    )
    deps = parse_environment_yml(text, {"scikit-learn": "scikit-learn"})
    assert _names(deps) == ["requests==2.25.0", "scikit-learn==1.0.*"]
    assert deps.missing == ("git+https://example.org/x.git", "mystery-lib")


def test_environment_yml_deterministic_and_invalid() -> None:
    """Covers code-pulse R5.3, R5.6."""
    text = "dependencies:\n  - pip:\n    - b\n    - a\n"
    assert parse_environment_yml(text, {}) == parse_environment_yml(text, {})
    assert _names(parse_environment_yml(text, {})) == ["a", "b"]
    assert parse_environment_yml("::: [", {}).missing


def test_pyproject_pep621_and_poetry() -> None:
    """Covers code-pulse R5.4, R5.6."""
    text = (
        '[project]\ndependencies = ["numpy>=1.20", "pandas"]\n'
        "[tool.poetry.dependencies]\n"
        'python = "^3.8"\n'
        'scipy = "^1.7"\n'
        'local = {path = "../x"}\n'
        'tqdm = {version = "4.60.0"}\n'
    )
    deps = parse_pyproject(text)
    assert _names(deps) == ["numpy>=1.20", "pandas", "scipy>=1.7", "tqdm==4.60.0"]
    assert deps.missing == ("local",)
    assert parse_pyproject(text) == deps


def test_pyproject_invalid_toml() -> None:
    """Covers code-pulse R5.4."""
    assert parse_pyproject("[[[").missing == ("pyproject.toml",)

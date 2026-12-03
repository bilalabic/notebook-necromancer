"""Tests for the time machine (code-pulse R8)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.code_pulse.testing import FakePackageIndex
from necromancer_worker.code_pulse.timemachine import (
    Pin,
    compile_command,
    cutoff_date,
    install_command,
    lock_hash,
    parse_lock,
    venv_command,
    verify_cutoff,
)
from necromancer_worker.code_pulse.types import PaperInfo, RevisionChoice, RevisionSource

_dates = st.dates(min_value=date(2010, 1, 1), max_value=date(2030, 12, 31))
_names = st.sampled_from(["alpha", "beta", "gamma", "delta"])


def _paper(pub: date | None) -> PaperInfo:
    return PaperInfo("p1", pub, "synthetic" if pub else None, False)


def _revision(at: datetime | None) -> RevisionChoice:
    return RevisionChoice(None, at, RevisionSource.EARLIEST_COMMIT, None)


def _moment(day: date, seconds: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(seconds=seconds)


@given(pub=_dates, commit=_dates)
def test_cutoff_never_exceeds_publication_date(pub: date, commit: date) -> None:
    """Covers code-pulse R8.4."""
    cutoff = cutoff_date(_paper(pub), _revision(_moment(commit)), False)
    assert cutoff <= pub


def test_cutoff_falls_back_to_commit_date() -> None:
    """Covers code-pulse R8.4."""
    cutoff = cutoff_date(_paper(None), _revision(_moment(date(2020, 5, 6))), True)
    assert cutoff == date(2020, 5, 6)


@given(
    cutoff=_dates,
    histories=st.dictionaries(
        _names,
        st.dictionaries(
            st.sampled_from(["1.0", "2.0", "3.0"]),
            st.integers(min_value=-4000, max_value=4000).map(lambda d: d),
            min_size=1,
        ),
        min_size=1,
    ),
)
def test_accepted_lock_has_no_newer_upload(
    cutoff: date, histories: dict[str, dict[str, int]]
) -> None:
    """Covers code-pulse R8.2."""
    base = _moment(cutoff)
    releases = {
        name: {v: base + timedelta(days=offset, hours=12) for v, offset in versions.items()}
        for name, versions in histories.items()
    }
    index = FakePackageIndex(releases)
    pins = [Pin(name, v) for name, versions in histories.items() for v in versions]
    result = verify_cutoff(pins, cutoff, index)
    end = base + timedelta(hours=23, minutes=59, seconds=59)
    if result.ok:
        assert all(releases[p.name][p.version] <= end for p in pins)
    else:
        assert result.failing_pin is not None
        failing = result.failing_pin
        assert releases[failing.name][failing.version] > end


def test_newer_only_requirement_fails_with_name() -> None:
    """Covers code-pulse R8.3."""
    cutoff = date(2020, 1, 1)
    index = FakePackageIndex(
        {
            "old": {"1.0": _moment(date(2019, 1, 1))},
            "fresh": {"9.0": _moment(date(2021, 1, 1))},
        }
    )
    result = verify_cutoff([Pin("old", "1.0"), Pin("fresh", "9.0")], cutoff, index)
    assert not result.ok
    assert result.failing_pin == Pin("fresh", "9.0")
    assert result.reason is not None and "fresh" in result.reason
    assert result.error_class == "environment"


def test_upload_on_cutoff_day_is_accepted() -> None:
    """Covers code-pulse R8.2."""
    cutoff = date(2020, 1, 1)
    index = FakePackageIndex({"a": {"1": _moment(cutoff, 23 * 3600)}})
    assert verify_cutoff([Pin("a", "1")], cutoff, index).ok


def test_unavailable_index_is_network_external() -> None:
    """Covers code-pulse R8.3."""
    index = FakePackageIndex(unavailable=True)
    result = verify_cutoff([Pin("a", "1")], date(2020, 1, 1), index)
    assert not result.ok
    assert result.error_class == "network_external"


@given(cutoff=_dates)
def test_commands_contain_exclude_newer(cutoff: date) -> None:
    """Covers code-pulse R8.1."""
    stamp = f"{cutoff.isoformat()}T23:59:59Z"
    compile_args = compile_command(cutoff, "3.9", "req.txt", "https://index.invalid/simple")
    install_args = install_command(cutoff, "3.9", "/out/lock.txt", "https://index.invalid/simple")
    for args in (compile_args, install_args):
        assert args[:3] == ["uv", "pip", args[2]]
        assert args[args.index("--exclude-newer") + 1] == stamp
    assert compile_args[2] == "compile"
    assert install_args[2] == "install"


def test_commands_without_cutoff_have_no_flag() -> None:
    """Covers code-pulse R8.1."""
    assert "--exclude-newer" not in compile_command(None, "3.9", "r.txt", "https://i.invalid")
    assert "--exclude-newer" not in install_command(None, "3.9", "l.txt", "https://i.invalid")


def test_parse_lock_reads_pins_and_skips_noise() -> None:
    """Covers code-pulse R8.2."""
    text = (
        "# generated\n"
        "--index-url https://i.invalid\n"
        "alpha==1.0\n"
        "    # via beta\n"
        "Beta_Pkg[extra]==2.1.0 \\\n"
        "    --hash=sha256:abc\n"
        "\n"
    )
    assert parse_lock(text) == [Pin("alpha", "1.0"), Pin("Beta_Pkg", "2.1.0")]


def test_lock_hash_ignores_comments_and_depends_on_inputs() -> None:
    """Covers code-pulse R8.2."""
    a = lock_hash("# c1\nalpha==1\n", "3.9", "linux/amd64")
    b = lock_hash("# c2\nalpha==1\n", "3.9", "linux/amd64")
    assert a == b
    assert a != lock_hash("alpha==1\n", "3.10", "linux/amd64")
    assert a != lock_hash("alpha==1\n", "3.9", "linux/arm64")
    assert a != lock_hash("alpha==2\n", "3.9", "linux/amd64")


def test_venv_command_uses_the_build_time_python_offline() -> None:
    """Covers code-pulse R9.1, R20.1: uv venv picks the image's managed Python for /env."""
    cmd = venv_command("3.9")
    assert cmd[:2] == ["uv", "venv"]
    assert cmd[cmd.index("--python") + 1] == "3.9"
    assert cmd[cmd.index("--python-preference") + 1] == "only-managed"
    assert "--allow-existing" in cmd
    assert cmd[-1] == "/env"
    assert "--index-url" not in cmd

"""Tests for core.blobstore. Covers worker-foundation R9."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import (
    BlobNotFound,
    BlobStore,
    FilesystemBlobStore,
    InvalidBlobKey,
    MemoryBlobStore,
    validate_key,
)

# Segments start with "x" so Windows device names (con, nul) never appear.
_segment = st.from_regex(r"x[a-z0-9_-]{0,6}", fullmatch=True)
_key = st.lists(_segment, min_size=1, max_size=3).map("/".join)
_entries = st.dictionaries(_key, st.binary(max_size=64), max_size=6).filter(
    lambda d: not any(a != b and b.startswith(a + "/") for a in d for b in d)
)

Factory = Callable[[Path], BlobStore]
FACTORIES: dict[str, Factory] = {
    "memory": lambda _p: MemoryBlobStore(),
    "filesystem": lambda p: FilesystemBlobStore(p),
}


@pytest.mark.parametrize("kind", sorted(FACTORIES))
@settings(max_examples=40, deadline=None)
@given(entries=_entries, prefix_len=st.integers(min_value=0, max_value=4))
def test_stores_behave_identically(kind: str, entries: dict[str, bytes], prefix_len: int) -> None:
    """Covers worker-foundation R9: round trip, size, sha256, list and prefix delete."""
    with tempfile.TemporaryDirectory() as tmp:
        store = FACTORIES[kind](Path(tmp))
        for key, data in entries.items():
            ref = store.put(key, data)
            assert (ref.key, ref.size) == (key, len(data))
            assert ref.sha256 == hashlib.sha256(data).hexdigest()
            assert store.get(key) == data
            assert store.exists(key)
        assert store.list_prefix("") == sorted(entries)
        prefix = next(iter(entries), "x")[:prefix_len]
        expected = sorted(k for k in entries if k.startswith(prefix))
        assert store.list_prefix(prefix) == expected
        assert store.delete_prefix(prefix) == len(expected)
        assert store.list_prefix("") == sorted(set(entries) - set(expected))
        for key in expected:
            assert not store.exists(key)


@pytest.mark.parametrize("kind", sorted(FACTORIES))
def test_missing_get_and_delete(kind: str, tmp_path: Path) -> None:
    """Covers worker-foundation R9: missing get raises, missing delete succeeds."""
    store = FACTORIES[kind](tmp_path)
    with pytest.raises(BlobNotFound):
        store.get("xnone/file")
    assert not store.exists("xnone/file")
    store.delete("xnone/file")


@pytest.mark.parametrize("kind", sorted(FACTORIES))
def test_overwrite(kind: str, tmp_path: Path) -> None:
    """Covers worker-foundation R9: a second put replaces the first."""
    store = FACTORIES[kind](tmp_path)
    store.put("xa", b"one")
    store.put("xa", b"two")
    assert store.get("xa") == b"two"


_BAD_KEYS = [
    "",
    "/abs",
    "a/../b",
    "..",
    "a\\b",
    "Upper",
    "sp ace",
    "a//b",
    "a/./b",
    "ü",
    "a" * 513,
]


@pytest.mark.parametrize("kind", sorted(FACTORIES))
@pytest.mark.parametrize("bad", _BAD_KEYS)
def test_invalid_keys_rejected_before_storage(kind: str, bad: str, tmp_path: Path) -> None:
    """Covers worker-foundation R9: invalid keys fail before touching storage."""
    store = FACTORIES[kind](tmp_path)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    for call in (
        lambda: store.put(bad, b"x"),
        lambda: store.get(bad),
        lambda: store.exists(bad),
        lambda: store.delete(bad),
    ):
        with pytest.raises(InvalidBlobKey):
            call()
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


@pytest.mark.parametrize("kind", sorted(FACTORIES))
def test_invalid_prefix_rejected(kind: str, tmp_path: Path) -> None:
    """Covers worker-foundation R9: prefixes follow the key character rules."""
    store = FACTORIES[kind](tmp_path)
    for call in (lambda: store.list_prefix("../x"), lambda: store.delete_prefix("/x")):
        with pytest.raises(InvalidBlobKey):
            call()


def test_max_length_key_valid() -> None:
    """Covers worker-foundation R9: 512 characters is allowed."""
    key = "a" * 512
    assert validate_key(key) == key


def test_no_temp_file_after_put(tmp_path: Path) -> None:
    """Covers worker-foundation R9: put leaves only the final file."""
    store = FilesystemBlobStore(tmp_path)
    store.put("xlogs/run/a.log", b"data")
    files = [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()]
    assert files == ["xlogs/run/a.log"]

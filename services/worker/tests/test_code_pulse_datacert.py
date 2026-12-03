"""Tests for per-run data certificates."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

# cryptography is pinned by the worker-foundation project; skip until it is installed.
pytest.importorskip("cryptography")

from cryptography import x509  # type: ignore[import-not-found, unused-ignore]
from cryptography.hazmat.primitives.asymmetric import (  # type: ignore[import-not-found, unused-ignore]
    ec,
)

from necromancer_worker.code_pulse.datacert import make_run_certificates

NOW = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
HOSTS = ["data.example.test", "files.example.test"]


class FixedClock:
    def now(self) -> datetime:
        return NOW


def _load(path: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificate(path.read_bytes())


def test_leaf_has_exactly_the_given_sans(tmp_path: Path) -> None:
    """Covers code-pulse R11.10."""
    certs = make_run_certificates(HOSTS, FixedClock(), tmp_path)
    san = _load(certs.cert_path).extensions.get_extension_for_class(x509.SubjectAlternativeName)
    assert san.value.get_values_for_type(x509.DNSName) == HOSTS
    assert len(list(san.value)) == len(HOSTS)


def test_validity_is_one_day_from_clock(tmp_path: Path) -> None:
    """Covers code-pulse R11.10."""
    certs = make_run_certificates(HOSTS, FixedClock(), tmp_path)
    for path in (certs.ca_pem_path, certs.cert_path):
        cert = _load(path)
        assert cert.not_valid_before_utc == NOW
        assert cert.not_valid_after_utc == NOW + timedelta(days=1)


def test_leaf_is_signed_by_ca(tmp_path: Path) -> None:
    """Covers code-pulse R11.10."""
    certs = make_run_certificates(HOSTS, FixedClock(), tmp_path)
    ca = _load(certs.ca_pem_path)
    leaf = _load(certs.cert_path)
    assert leaf.issuer == ca.subject
    ca_public = ca.public_key()
    assert isinstance(ca_public, ec.EllipticCurvePublicKey)
    algorithm = leaf.signature_hash_algorithm
    assert algorithm is not None
    ca_public.verify(leaf.signature, leaf.tbs_certificate_bytes, ec.ECDSA(algorithm))


def test_files_only_under_dest_dir(tmp_path: Path) -> None:
    """Covers code-pulse R11.10."""
    dest = tmp_path / "run"
    certs = make_run_certificates(HOSTS, FixedClock(), dest)
    for path in (certs.ca_pem_path, certs.cert_path, certs.key_path):
        assert path.parent == dest
    assert sorted(p.name for p in dest.iterdir()) == ["ca.pem", "leaf.key", "leaf.pem"]
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_key_mode_is_private(tmp_path: Path) -> None:
    """Covers code-pulse R11.10."""
    certs = make_run_certificates(HOSTS, FixedClock(), tmp_path)
    assert certs.key_path.stat().st_mode & 0o777 == 0o600


def test_rejects_empty_hosts_and_naive_clock(tmp_path: Path) -> None:
    """Covers code-pulse R11.10."""
    with pytest.raises(ValueError):
        make_run_certificates([], FixedClock(), tmp_path)

    class Naive:
        def now(self) -> datetime:
            return datetime(2030, 1, 1)

    with pytest.raises(ValueError):
        make_run_certificates(HOSTS, Naive(), tmp_path)

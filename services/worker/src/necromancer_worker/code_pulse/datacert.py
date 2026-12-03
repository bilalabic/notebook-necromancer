"""Per-run CA and leaf certificate for the in-sandbox data server (R11.10)."""

from __future__ import annotations

import ipaddress
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from cryptography import x509  # type: ignore[import-not-found, unused-ignore]
from cryptography.hazmat.primitives import (  # type: ignore[import-not-found, unused-ignore]
    hashes,
    serialization,
)
from cryptography.hazmat.primitives.asymmetric import (  # type: ignore[import-not-found, unused-ignore]
    ec,
)
from cryptography.x509.oid import NameOID  # type: ignore[import-not-found, unused-ignore]

logger = logging.getLogger(__name__)

VALIDITY = timedelta(days=1)


class _Clock(Protocol):
    def now(self) -> datetime: ...


@dataclass(frozen=True, slots=True)
class RunCerts:
    """Paths of the files written for one run."""

    ca_pem_path: Path
    cert_path: Path
    key_path: Path


def _write(path: Path, data: bytes, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.chmod(path, mode)


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def make_run_certificates(hosts: Sequence[str], clock: _Clock, dest_dir: Path) -> RunCerts:
    """Create a one-day CA and a leaf whose DNS SANs are exactly ``hosts``."""
    names = list(dict.fromkeys(hosts))
    if not names:
        raise ValueError("at least one host name is required")
    for host in names:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            continue
        raise ValueError("host names must be DNS names, not IP addresses")

    moment = clock.now()
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("clock.now() must be timezone-aware")
    not_before = moment.astimezone(UTC)
    not_after = not_before + VALIDITY

    dest_dir.mkdir(parents=True, exist_ok=True)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = _name("necromancer run CA")
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(_name(names[0]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(h) for h in names]), critical=False
        )
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_pem_path = dest_dir / "ca.pem"
    cert_path = dest_dir / "leaf.pem"
    key_path = dest_dir / "leaf.key"
    _write(ca_pem_path, ca_cert.public_bytes(serialization.Encoding.PEM), 0o644)
    _write(cert_path, leaf_cert.public_bytes(serialization.Encoding.PEM), 0o644)
    _write(
        key_path,
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        0o600,
    )
    # The CA key is never written: it is dropped once the leaf is signed.
    logger.info("run certificates written for %d host(s)", len(names))
    return RunCerts(ca_pem_path=ca_pem_path, cert_path=cert_path, key_path=key_path)

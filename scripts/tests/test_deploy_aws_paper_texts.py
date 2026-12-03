"""Tests for scripts/deploy/aws_paper_texts.py. Covers docs/deploy.md 1c (paper_texts bucket)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy"))

import aws_paper_texts as apt

BUCKET = "necro-paper-texts-test"
ACCOUNT = "123456789012"


def test_writes_three_documents(tmp_path: Path) -> None:
    """The script writes exactly the three files the runbook uploads, as valid JSON."""
    code = apt.main(["--bucket", BUCKET, "--account-id", ACCOUNT, "--out-dir", str(tmp_path)])
    assert code == 0
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["bucket-policy.json", "iam-policy.json", "lifecycle.json"]
    for path in tmp_path.iterdir():
        json.loads(path.read_text(encoding="utf-8"))


def test_bucket_policy_refuses_plain_http_and_other_accounts() -> None:
    """TLS only, SSE-S3 only, and no principal from another account."""
    policy = apt.bucket_policy(BUCKET, ACCOUNT)
    by_sid = {s["Sid"]: s for s in policy["Statement"]}
    assert all(s["Effect"] == "Deny" for s in policy["Statement"])
    tls = by_sid["DenyInsecureTransport"]
    assert tls["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}
    assert f"arn:aws:s3:::{BUCKET}/*" in tls["Resource"]
    sse = by_sid["DenyOtherEncryption"]["Condition"]["StringNotEqualsIfExists"]
    assert sse == {"s3:x-amz-server-side-encryption": "AES256"}
    other = by_sid["DenyOtherAccounts"]["Condition"]["StringNotEquals"]
    assert other == {"aws:PrincipalAccount": ACCOUNT}


def test_lifecycle_expires_only_intake_objects() -> None:
    """Confidential intake objects get a backstop expiry; paper texts never expire."""
    rules = apt.lifecycle(7)["Rules"]
    expiring = [r for r in rules if "Expiration" in r]
    assert len(expiring) == 1
    assert expiring[0]["Filter"] == {"Prefix": "intake/"}
    assert expiring[0]["Expiration"] == {"Days": 7}
    assert any("AbortIncompleteMultipartUpload" in r for r in rules)
    assert all(r["Status"] == "Enabled" for r in rules)
    assert not any("NoncurrentVersionExpiration" in r for r in rules)  # versioning stays off


def test_iam_policy_reaches_this_bucket_only() -> None:
    """The store's user may list the bucket and get, put and delete objects in it, nothing else."""
    statements = apt.iam_policy(BUCKET)["Statement"]
    actions = sorted(
        a
        for s in statements
        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    )
    assert actions == ["s3:DeleteObject", "s3:GetObject", "s3:ListBucket", "s3:PutObject"]
    resources = {s["Resource"] for s in statements}
    assert resources == {f"arn:aws:s3:::{BUCKET}", f"arn:aws:s3:::{BUCKET}/*"}
    assert all(s["Effect"] == "Allow" for s in statements)


@pytest.mark.parametrize(
    "bucket",
    ["UPPER", "ab", "a..b", "192.168.1.1", "-start", "end-", "has_underscore", "x" * 64],
)
def test_invalid_bucket_names_are_refused(bucket: str, tmp_path: Path) -> None:
    """A name S3 would reject stops the script before any file is written."""
    code = apt.main([f"--bucket={bucket}", "--account-id", ACCOUNT, "--out-dir", str(tmp_path)])
    assert code == 2
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("account", ["12345", "abcdefghijkl", "1234567890123"])
def test_invalid_account_id_is_refused(account: str) -> None:
    """The account id must be 12 digits."""
    with pytest.raises(apt.DeployError):
        apt.documents(BUCKET, account, 7)


def test_intake_days_must_be_positive() -> None:
    """A zero-day expiry would delete manuscripts before their run could read them."""
    with pytest.raises(apt.DeployError):
        apt.lifecycle(0)

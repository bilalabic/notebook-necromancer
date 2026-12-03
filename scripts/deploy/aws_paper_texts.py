"""Write the AWS documents for the private `paper_texts` S3 bucket (docs/deploy.md, 1c).

The `paper_texts` blob store holds paper texts and confidential manuscripts, which can carry a
paper's target numbers, so it lives in its own bucket with its own IAM user. This script only
writes three JSON files; it calls no AWS API and reads no credential:

  bucket-policy.json  refuse non-TLS requests and PutObject with an encryption other than SSE-S3
  lifecycle.json      expire `intake/` objects after a backstop period; abort stale uploads
  iam-policy.json     the store's IAM user: list this bucket, get/put/delete its objects

Versioning stays off on purpose (the runbook says so): a delete must remove the only copy, so a
confidential manuscript cannot survive as a noncurrent version.

Usage:
  python scripts/deploy/aws_paper_texts.py --bucket <name> --account-id <12 digits> --out-dir <dir>
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# S3 general purpose bucket names: 3-63 characters, lowercase letters, digits, dots and
# hyphens, starting and ending with a letter or digit; no "..", and not shaped like an IP.
BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
IP_LIKE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
ACCOUNT_ID = re.compile(r"^\d{12}$")
INTAKE_PREFIX = "intake/"
# The confidential cleanup deletes intake objects right after the run (scheduler-events R16.8,
# R20); this expiration only catches a cleanup that failed.
DEFAULT_INTAKE_DAYS = 7
ABORT_MULTIPART_DAYS = 1
IAM_USER = "necro-paper-texts"


class DeployError(Exception):
    """A precondition failed."""


def check_bucket(name: str) -> str:
    if not BUCKET_NAME.match(name) or ".." in name or IP_LIKE.match(name):
        raise DeployError(f"not a valid S3 bucket name: {name!r}")
    return name


def check_account(account_id: str) -> str:
    if not ACCOUNT_ID.match(account_id):
        raise DeployError("the AWS account id must be 12 digits")
    return account_id


def bucket_policy(bucket: str, account_id: str) -> dict[str, Any]:
    """TLS only, and no PutObject that asks for an encryption other than SSE-S3."""
    arn = f"arn:aws:s3:::{bucket}"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "DenyInsecureTransport",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:*",
                "Resource": [arn, f"{arn}/*"],
                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
            },
            {
                "Sid": "DenyOtherEncryption",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:PutObject",
                "Resource": f"{arn}/*",
                "Condition": {
                    "StringNotEqualsIfExists": {"s3:x-amz-server-side-encryption": "AES256"}
                },
            },
            {
                "Sid": "DenyOtherAccounts",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:*",
                "Resource": [arn, f"{arn}/*"],
                "Condition": {"StringNotEquals": {"aws:PrincipalAccount": account_id}},
            },
        ],
    }


def lifecycle(intake_days: int) -> dict[str, Any]:
    """Backstop expiry for confidential intake objects; paper texts themselves never expire."""
    if intake_days < 1:
        raise DeployError("the intake expiration must be at least 1 day")
    return {
        "Rules": [
            {
                "ID": "intake-backstop-expiry",
                "Status": "Enabled",
                "Filter": {"Prefix": INTAKE_PREFIX},
                "Expiration": {"Days": intake_days},
            },
            {
                "ID": "abort-incomplete-uploads",
                "Status": "Enabled",
                "Filter": {},
                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": ABORT_MULTIPART_DAYS},
            },
        ]
    }


def iam_policy(bucket: str) -> dict[str, Any]:
    """The store's IAM user: this bucket only, and only what core.blobstore needs."""
    arn = f"arn:aws:s3:::{bucket}"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ListThisBucket",
                "Effect": "Allow",
                "Action": "s3:ListBucket",
                "Resource": arn,
            },
            {
                "Sid": "ObjectsInThisBucket",
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                "Resource": f"{arn}/*",
            },
        ],
    }


def documents(bucket: str, account_id: str, intake_days: int) -> dict[str, dict[str, Any]]:
    bucket = check_bucket(bucket)
    account_id = check_account(account_id)
    return {
        "bucket-policy.json": bucket_policy(bucket, account_id),
        "lifecycle.json": lifecycle(intake_days),
        "iam-policy.json": iam_policy(bucket),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--intake-days", type=int, default=DEFAULT_INTAKE_DAYS)
    args = parser.parse_args(argv)
    try:
        docs = documents(args.bucket, args.account_id, args.intake_days)
    except DeployError as error:
        print(f"aws_paper_texts: {error}", file=sys.stderr)
        return 2
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for name, doc in docs.items():
        path = args.out_dir / name
        path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"aws_paper_texts: wrote {path}")
    print(f"aws_paper_texts: IAM user name used in docs/deploy.md: {IAM_USER}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

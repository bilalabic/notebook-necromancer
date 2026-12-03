"""Resolver settings read through ``core.settings``. Covers resolver R16.1, R16.2, R16.5."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from necromancer_worker.core.settings import (
    Secret,
    SettingsError,
    env_float,
    env_int,
    env_secret,
    env_str,
)

PREFIX = "RESOLVER_"
# Name of the dedicated paper-text blob store in core.settings / core.blobstore (R10.5).
PAPER_TEXTS_STORE = "paper_texts"


@dataclass(frozen=True)
class ResolverSettings:
    """Resolver settings; defaults come from resolver design.md "Decisions".

    Each overridable field is read from ``RESOLVER_`` plus the upper-cased field name.
    """

    http_timeout_s: float = 30.0
    rate_crossref_per_s: float = 10.0
    rate_ror_per_s: float = 5.0
    rate_datacite_per_s: float = 10.0
    rate_github_per_s: float = 1.0
    cache_ttl_s: int = 86400
    subunit_evidence_count: int = 3
    institution_candidate_limit: int = 20
    github_code_owner_share: float = 0.5
    git_timeout_s: int = 300
    kaggle_executable: str = "kaggle"
    max_download_bytes: int = 104857600
    paper_text_store: str = PAPER_TEXTS_STORE
    github_token: Secret | None = None  # Secret masks its own repr and str
    kaggle_api_token: Secret | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ResolverSettings:
        """Read ``RESOLVER_<FIELD>`` overrides plus ``GITHUB_TOKEN`` and ``KAGGLE_API_TOKEN``."""
        source: Mapping[str, str] = os.environ if env is None else env
        d = cls()

        def var(name: str) -> str:
            return PREFIX + name.upper()

        def num(name: str, default: float) -> float:
            value = env_float(source, var(name), default)
            if value <= 0:
                raise SettingsError(f"{var(name)} must be positive")
            return value

        def count(name: str, default: int) -> int:
            value = env_int(source, var(name), default)
            if value <= 0:
                raise SettingsError(f"{var(name)} must be positive")
            return value

        share = env_float(source, var("github_code_owner_share"), d.github_code_owner_share)
        if not 0 < share <= 1:
            raise SettingsError(f"{var('github_code_owner_share')} must be in (0, 1]")
        return cls(
            http_timeout_s=num("http_timeout_s", d.http_timeout_s),
            rate_crossref_per_s=num("rate_crossref_per_s", d.rate_crossref_per_s),
            rate_ror_per_s=num("rate_ror_per_s", d.rate_ror_per_s),
            rate_datacite_per_s=num("rate_datacite_per_s", d.rate_datacite_per_s),
            rate_github_per_s=num("rate_github_per_s", d.rate_github_per_s),
            cache_ttl_s=count("cache_ttl_s", d.cache_ttl_s),
            subunit_evidence_count=count("subunit_evidence_count", d.subunit_evidence_count),
            institution_candidate_limit=count(
                "institution_candidate_limit", d.institution_candidate_limit
            ),
            github_code_owner_share=share,
            git_timeout_s=count("git_timeout_s", d.git_timeout_s),
            kaggle_executable=env_str(source, var("kaggle_executable"), d.kaggle_executable),
            max_download_bytes=count("max_download_bytes", d.max_download_bytes),
            github_token=env_secret(source, "GITHUB_TOKEN", required=False),
            kaggle_api_token=env_secret(source, "KAGGLE_API_TOKEN", required=False),
        )

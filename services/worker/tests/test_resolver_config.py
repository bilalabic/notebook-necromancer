"""Tests for resolver settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from necromancer_worker.core.settings import SettingsError
from necromancer_worker.resolver.config import ResolverSettings

_ENV_EXAMPLE = Path(__file__).resolve().parents[3] / ".env.example"


def test_defaults() -> None:
    """Covers resolver R16.1. Covers resolver R4.6. Covers resolver R5.6. Covers resolver R6.2."""
    s = ResolverSettings.from_env({})
    assert s.http_timeout_s == 30
    assert (s.rate_crossref_per_s, s.rate_ror_per_s) == (10, 5)
    assert (s.rate_datacite_per_s, s.rate_github_per_s) == (10, 1)
    assert s.cache_ttl_s == 86400
    assert s.subunit_evidence_count == 3
    assert s.institution_candidate_limit == 20
    assert s.github_code_owner_share == 0.5
    assert s.git_timeout_s == 300
    assert s.kaggle_executable == "kaggle"
    assert s.max_download_bytes == 104857600
    assert s.paper_text_store == "paper_texts"
    assert s.github_token is None
    assert s.kaggle_api_token is None


def test_environment_override() -> None:
    """Covers resolver R16.2. Covers resolver R13.7."""
    env = {
        "RESOLVER_HTTP_TIMEOUT_S": "5",
        "RESOLVER_CACHE_TTL_S": "60",
        "RESOLVER_KAGGLE_EXECUTABLE": "/opt/kaggle",
        "RESOLVER_GITHUB_CODE_OWNER_SHARE": "0.6",
        "RESOLVER_RATE_CROSSREF_PER_S": "2",
        "RESOLVER_RATE_ROR_PER_S": "3",
        "RESOLVER_RATE_DATACITE_PER_S": "4",
        "RESOLVER_RATE_GITHUB_PER_S": "0.5",
    }
    s = ResolverSettings.from_env(env)
    assert s.http_timeout_s == 5
    assert s.cache_ttl_s == 60
    assert s.kaggle_executable == "/opt/kaggle"
    assert s.github_code_owner_share == 0.6
    assert s.rate_crossref_per_s == 2
    assert s.rate_ror_per_s == 3
    assert s.rate_datacite_per_s == 4
    assert s.rate_github_per_s == 0.5


def test_documented_variables_match_fields() -> None:
    """Covers resolver R16.2."""
    documented = {
        line.split("=", 1)[0].strip()
        for line in _ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if line.startswith("RESOLVER_")
    }
    read = {
        "RESOLVER_" + name.upper()
        for name in ResolverSettings.__dataclass_fields__
        if name not in {"paper_text_store", "github_token", "kaggle_api_token"}
    }
    assert documented == read


def test_invalid_override_names_variable() -> None:
    """Covers resolver R16.2."""
    with pytest.raises(SettingsError, match="RESOLVER_CACHE_TTL_S"):
        ResolverSettings.from_env({"RESOLVER_CACHE_TTL_S": "0"})


def test_secrets_masked() -> None:
    """Covers resolver R16.5. Covers resolver R13.7."""
    s = ResolverSettings.from_env(
        {"GITHUB_TOKEN": "gh-synthetic-value", "KAGGLE_API_TOKEN": "kg-synthetic-value"}
    )
    assert s.github_token is not None and s.github_token.reveal() == "gh-synthetic-value"
    assert s.kaggle_api_token is not None
    assert s.kaggle_api_token.reveal() == "kg-synthetic-value"
    for text in (repr(s), str(s), f"{s}"):
        assert "gh-synthetic-value" not in text
        assert "kg-synthetic-value" not in text

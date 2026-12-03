"""HTTP clients for the external sources the resolver reads."""

from __future__ import annotations

from necromancer_worker.core.http import Unavailable
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import SourceUnavailable

_UNAVAILABLE_REASONS = {
    "timeout": "timeout",
    "connect_error": "connection_error",
    "rate_limited": "rate_limited",
    "server_error": "http_5xx",
}


def unavailable_to_source(service: str, result: Unavailable) -> SourceUnavailable:
    """Map ``core.http.Unavailable`` to the resolver's ``SourceUnavailable``."""
    return SourceUnavailable(service, _UNAVAILABLE_REASONS.get(result.kind, result.kind))


def host_min_intervals(settings: ResolverSettings) -> dict[str, float]:
    """Per-host minimum spacing for ``core.http.HttpPolicy.host_min_interval_s`` (R16.3)."""
    return {
        "api.crossref.org": 1.0 / settings.rate_crossref_per_s,
        "api.ror.org": 1.0 / settings.rate_ror_per_s,
        "api.datacite.org": 1.0 / settings.rate_datacite_per_s,
        "api.github.com": 1.0 / settings.rate_github_per_s,
    }

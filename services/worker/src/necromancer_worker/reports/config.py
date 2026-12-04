"""Reports settings read through ``core.settings``. Covers reports R3, R13, R14, R15, R16."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from necromancer_worker.core.settings import (
    Secret,
    SettingsError,
    env_int,
    env_secret,
    env_str,
)

DEFAULT_BANNED_PHRASES = "the paper is wrong|papers are wrong|fraud|fake"
_PHRASE_SEPARATOR = "|"


def _parse_phrases(raw: str) -> tuple[str, ...]:
    found: list[str] = []
    for part in raw.split(_PHRASE_SEPARATOR):
        phrase = part.strip()
        if phrase and phrase.lower() not in (item.lower() for item in found):
            found.append(phrase)
    return tuple(found)


@dataclass(frozen=True)
class ReportsSettings:
    """Reports settings; each field is read from the environment variable named in ``from_env``."""

    evidence_max_lines: int = 40
    diff_context_lines: int = 3
    pdf_max_attempts: int = 3
    banned_phrases: tuple[str, ...] = _parse_phrases(DEFAULT_BANNED_PHRASES)
    notify_digest_window_min: int = 60
    notify_max_chars: int = 500
    notify_max_attempts: int = 5
    notify_claim_lease_s: int = 300
    panel_url: str | None = None
    telegram_bot_token: Secret | None = None  # Secret masks its own repr and str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ReportsSettings:
        """Read the ``REPORT_*`` and ``NOTIFY_*`` variables, ``NECRO_PANEL_URL`` and the token."""
        source: Mapping[str, str] = os.environ if env is None else env
        d = cls()

        def count(name: str, default: int, *, minimum: int = 1) -> int:
            value = env_int(source, name, default)
            if value < minimum:
                raise SettingsError(f"{name} must be at least {minimum}")
            return value

        phrases = _parse_phrases(env_str(source, "REPORT_BANNED_PHRASES", DEFAULT_BANNED_PHRASES))
        if not phrases:
            raise SettingsError("REPORT_BANNED_PHRASES lists no phrase")
        panel_url = env_str(source, "NECRO_PANEL_URL", "").rstrip("/")
        return cls(
            evidence_max_lines=count("REPORT_EVIDENCE_MAX_LINES", d.evidence_max_lines),
            diff_context_lines=count("REPORT_DIFF_CONTEXT_LINES", d.diff_context_lines, minimum=0),
            pdf_max_attempts=count("REPORT_PDF_MAX_ATTEMPTS", d.pdf_max_attempts),
            banned_phrases=phrases,
            notify_digest_window_min=count("NOTIFY_DIGEST_WINDOW", d.notify_digest_window_min),
            notify_max_chars=count("NOTIFY_MAX_CHARS", d.notify_max_chars),
            notify_max_attempts=count("NOTIFY_MAX_ATTEMPTS", d.notify_max_attempts),
            notify_claim_lease_s=count("NOTIFY_CLAIM_LEASE_S", d.notify_claim_lease_s),
            panel_url=panel_url or None,
            telegram_bot_token=env_secret(source, "TELEGRAM_BOT_TOKEN", required=False),
        )

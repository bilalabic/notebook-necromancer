"""Production finding sink writing validated, masked cards to ``public.findings``.

Covers reports R3.1, R3.2, R12. Every stage writes through ``add_finding(run_id, card)`` using
only the database role and DSN that owns its stage, inserting without ``RETURNING`` because the
non-reporter stage roles hold ``INSERT`` on ``public.findings`` and never ``SELECT``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Final

from psycopg.types.json import Jsonb

from necromancer_worker.core.db import DbConfigError, DbRole, connect, transaction
from necromancer_worker.core.settings import Secret
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports import masking
from necromancer_worker.reports.diff import finding_key
from necromancer_worker.reports.findings import (
    DEFAULT_EVIDENCE_MAX_LINES,
    priority,
    validate_card,
)
from necromancer_worker.reports.types import CardStage

logger = logging.getLogger(__name__)

STAGE_ROLES: Final[Mapping[CardStage, DbRole]] = {
    CardStage.LINK_CHECK: DbRole.LINK_PULSE,
    CardStage.REPAIRING: DbRole.REPAIRER,
    CardStage.VERIFYING: DbRole.VERIFIER,
    CardStage.REPORTED: DbRole.REPORTER,
}

STAGE_ENV_VARS: Final[Mapping[CardStage, str]] = {
    CardStage.LINK_CHECK: "NECRO_DB_URL_LINK_PULSE",
    CardStage.REPAIRING: "NECRO_DB_URL_REPAIRER",
    CardStage.VERIFYING: "NECRO_DB_URL_VERIFIER",
    CardStage.REPORTED: "NECRO_DB_URL_REPORTER",
}

_TEXT_FIELDS: Final[tuple[str, ...]] = (
    "what_broke",
    "why",
    "before_snippet",
    "after_snippet",
    "cell_id",
    "notebook_path",
    "url",
    "file",
    "finding_key",
)

_INSERT_FINDING: Final = """
INSERT INTO public.findings (
    run_id,
    stage,
    what_broke,
    why,
    evidence,
    before_snippet,
    after_snippet,
    fix_status,
    class,
    priority,
    cell_id,
    notebook_path,
    url,
    claim_id,
    file,
    line,
    finding_key
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
)
"""


class ConfigurationError(DbConfigError):
    """The process holds no database DSN for the card's stage (never carries a DSN)."""


class InvalidCardError(ValueError):
    """A finding card failed schema or rule validation (R3.2)."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = tuple(errors)
        super().__init__("; ".join(self.errors))


def _safe_mask_field(text: str, field: str, dropped: list[str]) -> str:
    """Mask one card text field; on masking error drop its content and record the name (R12.3)."""
    try:
        return masking.mask_text(text)
    except Exception:
        dropped.append(field)
        return ""


def _prepare_card(
    run_id: str,
    card: Mapping[str, JsonValue],
    *,
    max_evidence_lines: int,
) -> dict[str, JsonValue]:
    """Copy, normalize, fill defaults, mask text and validate a card without mutating ``card``."""
    prepared: dict[str, JsonValue] = dict(card)

    card_run_id = prepared.get("run_id")
    if card_run_id is None:
        prepared["run_id"] = run_id
    elif card_run_id != run_id:
        raise InvalidCardError(["run_id: card run_id does not match run_id argument"])

    # Accept the shorthand snippet keys while keeping CARD_SCHEMA names canonical.
    if prepared.get("before_snippet") is None and "before" in prepared:
        prepared["before_snippet"] = prepared.pop("before")
    if prepared.get("after_snippet") is None and "after" in prepared:
        prepared["after_snippet"] = prepared.pop("after")

    if prepared.get("priority") is None:
        prepared["priority"] = priority(prepared).value

    dropped: list[str] = []
    for field in _TEXT_FIELDS:
        value = prepared.get(field)
        if isinstance(value, str):
            prepared[field] = _safe_mask_field(value, field, dropped)

    evidence = prepared.get("evidence")
    if isinstance(evidence, Mapping):
        masked_evidence, ev_dropped = masking.mask_document(dict(evidence))
        prepared["evidence"] = masked_evidence
        dropped.extend(f"evidence{path.removeprefix('$')}" for path in ev_dropped)

    if dropped:
        logger.warning(
            "dropped finding card fields after masking error: %s",
            ", ".join(dropped),
        )

    existing_key = prepared.get("finding_key")
    if existing_key is None or existing_key == "":
        prepared["finding_key"] = finding_key(prepared)

    errors = validate_card(prepared, max_lines=max_evidence_lines)
    if prepared.get("class") == "scientific" and prepared.get("after_snippet") is not None:
        scientific_msg = "after_snippet: a scientific card has no after snippet"
        if scientific_msg not in errors:
            errors.append(scientific_msg)
    if errors:
        raise InvalidCardError(errors)

    return prepared


class PgFindingSink:
    """Production ``FindingSink`` writing cards to ``public.findings`` as the card's stage role.

    Exposes ``add_finding(run_id: str, card: Mapping[str, JsonValue]) -> None``, the exact
    signature expected by scheduler-events' ``CardSink`` and the verifier's ``RegistryFindingSink``.
    """

    def __init__(
        self,
        dsns: Mapping[CardStage, str],
        *,
        max_evidence_lines: int = DEFAULT_EVIDENCE_MAX_LINES,
        statement_timeout_ms: int | None = None,
    ) -> None:
        if max_evidence_lines < 1:
            raise ValueError("max_evidence_lines must be at least 1")
        stored: dict[CardStage, Secret] = {}
        for stage, raw in dsns.items():
            if not isinstance(stage, CardStage):
                raise ConfigurationError(f"unknown finding stage: {stage!r}")
            if raw and raw.strip():
                stored[stage] = Secret(raw)
        self._dsns: Mapping[CardStage, Secret] = stored
        self._max_evidence_lines = max_evidence_lines
        self._statement_timeout_ms = statement_timeout_ms

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str],
        *,
        max_evidence_lines: int = DEFAULT_EVIDENCE_MAX_LINES,
        statement_timeout_ms: int | None = None,
    ) -> PgFindingSink:
        """Build a sink from whichever stage DSN environment variables are present in ``env``."""
        dsns: dict[CardStage, str] = {}
        for stage, var in STAGE_ENV_VARS.items():
            raw = env.get(var, "")
            if raw.strip():
                dsns[stage] = raw
        return cls(
            dsns,
            max_evidence_lines=max_evidence_lines,
            statement_timeout_ms=statement_timeout_ms,
        )

    def __repr__(self) -> str:
        stages = ", ".join(stage.value for stage in sorted(self._dsns, key=lambda s: s.value))
        return f"PgFindingSink(stages=[{stages}])"

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        """Validate, mask and insert one card using the DSN of ``card['stage']``.

        Fills missing ``priority`` and ``finding_key``, masks every text field (R12), validates
        against ``CARD_SCHEMA`` and card rules (R3.2), and inserts into ``public.findings``
        without ``RETURNING``. Raises ``ConfigurationError`` when the process holds no DSN for
        the card's stage, and ``InvalidCardError`` when the card is invalid.
        """
        prepared = _prepare_card(
            run_id,
            card,
            max_evidence_lines=self._max_evidence_lines,
        )
        stage = CardStage(str(prepared["stage"]))
        secret = self._dsns.get(stage)
        if secret is None:
            env_var = STAGE_ENV_VARS[stage]
            raise ConfigurationError(
                f"no database DSN configured for stage {stage.value!r} ({env_var})"
            )

        role = STAGE_ROLES[stage]
        conn_env = {STAGE_ENV_VARS[stage]: secret.reveal()}
        evidence = prepared.get("evidence")
        params = (
            prepared["run_id"],
            stage.value,
            prepared["what_broke"],
            prepared["why"],
            None if evidence is None else Jsonb(evidence),
            prepared.get("before_snippet"),
            prepared.get("after_snippet"),
            prepared.get("fix_status"),
            prepared["class"],
            prepared["priority"],
            prepared.get("cell_id"),
            prepared.get("notebook_path"),
            prepared.get("url"),
            prepared.get("claim_id"),
            prepared.get("file"),
            prepared.get("line"),
            prepared["finding_key"],
        )
        with (
            connect(
                role,
                env=conn_env,
                statement_timeout_ms=self._statement_timeout_ms,
            ) as conn,
            transaction(conn),
        ):
            conn.execute(_INSERT_FINDING, params)

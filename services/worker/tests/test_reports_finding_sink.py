"""Tests for PgFindingSink and findings table parity. Covers reports R3, R12.

When ``20261205020000_reports_tables.sql`` is already present in ``supabase/migrations``, every
database test runs directly against the migration's ``public.findings`` table, constraints,
RLS policies and grants. Until that migration merges onto this branch, the module fixture creates
a stand-in ``public.findings`` table matching ``.kiro/specs/reports/design.md`` (Data model)
when ``to_regclass('public.findings')`` is null.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from necromancer_worker.core import logging as core_logging
from necromancer_worker.core.db import DbConfigError, DbRole
from necromancer_worker.core.migrate import apply_migrations, fresh_database
from necromancer_worker.core.settings import Secret
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports import masking
from necromancer_worker.reports.diff import finding_key
from necromancer_worker.reports.finding_sink import (
    STAGE_ENV_VARS,
    STAGE_ROLES,
    ConfigurationError,
    InvalidCardError,
    PgFindingSink,
)
from necromancer_worker.reports.findings import WORKS_TEXT, validate_card
from necromancer_worker.reports.types import CardStage, FixStatus, Priority

Conn = psycopg.Connection[Any]

_TEST_PASSWORD = "synthetic-sink-test-pw"

# Exact DDL, CHECK constraints, RLS policies and grants from reports/design.md (Data model).
_STANDIN_FINDINGS_DDL = """
CREATE TABLE public.findings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id uuid NOT NULL,
    stage text NOT NULL CHECK (stage IN ('link_check', 'repairing', 'verifying', 'reported')),
    what_broke text NOT NULL CHECK (length(what_broke) > 0),
    why text NOT NULL,
    evidence jsonb CHECK (
        evidence IS NULL
        OR (
            jsonb_typeof(evidence) = 'object'
            AND evidence ? 'excerpt'
            AND evidence ? 'log_location'
        )
    ),
    before_snippet text,
    after_snippet text,
    fix_status text CHECK (
        fix_status IN (
            'works_in_sandbox',
            'failed_in_sandbox',
            'rejected_scientific_cell',
            'rejected_target_constant'
        )
    ),
    class text NOT NULL CHECK (class IN ('plumbing', 'scientific')),
    priority text NOT NULL CHECK (priority IN ('high', 'medium', 'low')),
    cell_id text,
    notebook_path text,
    url text,
    claim_id uuid,
    file text,
    line int,
    finding_key text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (class <> 'scientific' OR after_snippet IS NULL),
    CHECK (stage <> 'reported' OR fix_status IS NULL)
);

ALTER TABLE public.findings ENABLE ROW LEVEL SECURITY;

CREATE POLICY engine_necro_link_pulse_insert
    ON public.findings FOR INSERT TO necro_link_pulse WITH CHECK (true);
CREATE POLICY engine_necro_repairer_insert
    ON public.findings FOR INSERT TO necro_repairer WITH CHECK (true);
CREATE POLICY engine_necro_verifier_insert
    ON public.findings FOR INSERT TO necro_verifier WITH CHECK (true);
CREATE POLICY engine_necro_reporter_insert
    ON public.findings FOR INSERT TO necro_reporter WITH CHECK (true);
CREATE POLICY engine_necro_reporter_select
    ON public.findings FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_necro_reporter_delete
    ON public.findings FOR DELETE TO necro_reporter USING (true);

REVOKE ALL ON public.findings FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.findings TO authenticated;
GRANT INSERT ON public.findings TO necro_link_pulse, necro_repairer, necro_verifier;
GRANT SELECT, INSERT, DELETE ON public.findings TO necro_reporter;
"""

_DIRECT_INSERT = """
INSERT INTO public.findings (
    run_id, stage, what_broke, why, evidence, before_snippet, after_snippet,
    fix_status, class, priority, cell_id, notebook_path, url, claim_id,
    file, line, finding_key
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
)
"""

_SELECT_FINDINGS = """
SELECT
    run_id::text, stage, what_broke, why, evidence, before_snippet, after_snippet,
    fix_status, class, priority, cell_id, notebook_path, url, claim_id::text,
    file, line, finding_key
FROM public.findings
WHERE run_id = %s
ORDER BY created_at, id
"""


def _uuid() -> str:
    return str(uuid.uuid4())


def _dsn_for(db_url: str, role: DbRole, password: str = _TEST_PASSWORD) -> str:
    params = conninfo_to_dict(db_url)
    params["user"] = role.value
    params["password"] = password
    return make_conninfo(**params)  # type: ignore[arg-type]


def _card(run_id: str, **over: JsonValue) -> dict[str, JsonValue]:
    base: dict[str, JsonValue] = {
        "what_broke": "missing import",
        "why": "package foo is not installed",
        "evidence": {"excerpt": "ModuleNotFoundError: foo", "log_location": "logs/repairing"},
        "before_snippet": "import foo",
        "after_snippet": "import foo_compat as foo",
        "fix_status": FixStatus.WORKS.value,
        "class": "plumbing",
        "priority": Priority.MEDIUM.value,
        "stage": CardStage.REPAIRING.value,
        "run_id": run_id,
    }
    base.update(over)
    return base


@pytest.fixture(autouse=True)
def _clean_secret_registry() -> Iterator[None]:
    core_logging.clear_secrets()
    yield
    core_logging.clear_secrets()


@pytest.fixture(scope="module")
def sink_db() -> Iterator[tuple[str, dict[CardStage, str]]]:
    """Migrated database with role passwords set and ``public.findings`` ready."""
    admin_url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    roles = tuple(STAGE_ROLES.values())
    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
            exists = conn.execute("SELECT to_regclass('public.findings')").fetchone()
            if exists is None or exists[0] is None:
                conn.execute(_STANDIN_FINDINGS_DDL)
            for role in roles:
                conn.execute(
                    sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                        sql.Identifier(role.value),
                        sql.Literal(_TEST_PASSWORD),
                    )
                )
            conn.commit()
        dsns = {stage: _dsn_for(url, role) for stage, role in STAGE_ROLES.items()}
        try:
            yield url, dsns
        finally:
            with psycopg.connect(admin_url, autocommit=True) as admin:
                for role in roles:
                    admin.execute(
                        sql.SQL("ALTER ROLE {} WITH PASSWORD NULL").format(
                            sql.Identifier(role.value)
                        )
                    )


@pytest.fixture(scope="module")
def parity_conn(sink_db: tuple[str, dict[CardStage, str]]) -> Iterator[Conn]:
    """Single reusable connection as ``necro_reporter`` for the Hypothesis parity test."""
    _url, dsns = sink_db
    with psycopg.connect(dsns[CardStage.REPORTED], autocommit=False) as conn:
        yield conn


# ---------------------------------------------------------------------------
# Unit tests (no database required)
# ---------------------------------------------------------------------------


def test_missing_dsn_raises_without_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers reports R3.2."""
    called = False

    def fail_connect(*args: object, **kwargs: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("connect must not be called when stage DSN is absent")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    sink = PgFindingSink(
        {CardStage.LINK_CHECK: "postgresql://necro_link_pulse:pw_secret@db.invalid:5432/app"}
    )
    run_id = _uuid()
    with pytest.raises(ConfigurationError) as exc_info:
        sink.add_finding(run_id, _card(run_id, stage=CardStage.REPAIRING.value))
    assert not called
    assert "repairing" in str(exc_info.value)
    assert "NECRO_DB_URL_REPAIRER" in str(exc_info.value)
    assert "pw_secret" not in str(exc_info.value)
    assert "pw_secret" not in repr(sink)


def test_from_env_builds_present_stage_dsns_and_masks_repr() -> None:
    """Covers reports R3.1, R12."""
    env = {
        STAGE_ENV_VARS[CardStage.LINK_CHECK]: "postgresql://necro_link_pulse:pw1@db.invalid:5432/a",
        STAGE_ENV_VARS[CardStage.REPAIRING]: "   ",
        STAGE_ENV_VARS[CardStage.VERIFYING]: "postgresql://necro_verifier:pw2@db.invalid:5432/a",
    }
    sink = PgFindingSink.from_env(env)
    text = repr(sink)
    assert "link_check" in text
    assert "verifying" in text
    assert "repairing" not in text
    assert "pw1" not in text
    assert "pw2" not in text


def test_wrong_role_dsn_rejected_without_leaking_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers reports R3.2, R12."""

    def fail_connect(*args: object, **kwargs: object) -> object:
        raise AssertionError("wrong role must be rejected before connecting")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    wrong_dsn = "postgresql://necro_reporter:supersecretpw@db.invalid:5432/app"
    sink = PgFindingSink({CardStage.REPAIRING: wrong_dsn})
    run_id = _uuid()
    with pytest.raises(DbConfigError) as exc_info:
        sink.add_finding(run_id, _card(run_id, stage=CardStage.REPAIRING.value))
    assert "necro_repairer" in str(exc_info.value)
    assert "supersecretpw" not in str(exc_info.value)


@pytest.mark.parametrize(
    "overrides",
    [
        {"what_broke": ""},
        {"stage": "unknown_stage"},
        {"class": "other"},
        {"priority": "urgent"},
        {"fix_status": "maybe"},
        {"class": "scientific", "after_snippet": "x = 2", "fix_status": None},
        {"class": "scientific", "after_snippet": "", "fix_status": None},
        {"class": "scientific", "after": "x = 2", "after_snippet": None, "fix_status": None},
        {"stage": "reported", "fix_status": FixStatus.FAILED.value},
        {"fix_status": FixStatus.FAILED.value, "why": f"claimed {WORKS_TEXT}"},
        {"evidence": {"excerpt": "only excerpt"}},
        {"evidence": {"excerpt": "\n".join("x" for _ in range(41)), "log_location": "logs/1"}},
        {"claim_id": "not-a-uuid"},
        {"line": 0},
    ],
)
def test_invalid_card_rejected_before_connecting(
    overrides: dict[str, JsonValue], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers reports R3.2, R4.2, R5.2."""

    def fail_connect(*args: object, **kwargs: object) -> object:
        raise AssertionError("invalid card must fail before connecting")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    sink = PgFindingSink(
        {
            stage: f"postgresql://{role.value}:pw@db.invalid:5432/app"
            for stage, role in STAGE_ROLES.items()
        }
    )
    run_id = _uuid()
    payload = _card(run_id)
    for key, value in overrides.items():
        if key == "after":
            payload.pop("after_snippet", None)
        payload[key] = value
    with pytest.raises(InvalidCardError):
        sink.add_finding(run_id, payload)


def test_run_id_mismatch_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers reports R3.2."""

    def fail_connect(*args: object, **kwargs: object) -> object:
        raise AssertionError("mismatched run_id must fail before connecting")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    sink = PgFindingSink(
        {CardStage.REPAIRING: "postgresql://necro_repairer:pw@db.invalid:5432/app"}
    )
    with pytest.raises(InvalidCardError, match="run_id"):
        sink.add_finding(_uuid(), _card(_uuid()))


def test_invalid_constructor_args() -> None:
    """Covers reports R3.2."""
    with pytest.raises(ValueError, match="max_evidence_lines"):
        PgFindingSink({}, max_evidence_lines=0)
    with pytest.raises(ConfigurationError, match="unknown finding stage"):
        PgFindingSink({"bad": "postgresql://x@localhost/y"})  # type: ignore[dict-item]


# ---------------------------------------------------------------------------
# Database tests (real Postgres roles, RLS, grants and CHECK constraints)
# ---------------------------------------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize(
    ("stage", "overrides"),
    [
        (
            CardStage.LINK_CHECK,
            {
                "what_broke": "Link dead: data https://example.org/data.csv",
                "why": "HTTP 404 on primary host",
                "evidence": {
                    "excerpt": "GET https://example.org/data.csv -> 404",
                    "log_location": "link_checks/42",
                },
                "before_snippet": "https://example.org/data.csv",
                "after_snippet": None,
                "fix_status": None,
                "class": "plumbing",
                "priority": None,
                "lost_item": True,
                "url": "https://example.org/data.csv",
            },
        ),
        (
            CardStage.REPAIRING,
            {
                "what_broke": "deprecated numpy alias",
                "why": "np.float was removed",
                "evidence": {"excerpt": "AttributeError: np.float", "log_location": "logs/rep"},
                "before_snippet": "x = np.float(1)",
                "after_snippet": "x = float(1)",
                "fix_status": FixStatus.WORKS.value,
                "class": "plumbing",
                "priority": None,
                "cell_id": "cell-03",
                "notebook_path": "analysis/main.ipynb",
            },
        ),
        (
            CardStage.VERIFYING,
            {
                "what_broke": "hardcoded literal in repaired code",
                "why": "constant matched table entry",
                "evidence": {"excerpt": "cheat check failed", "log_location": "logs/ver"},
                "before_snippet": None,
                "after_snippet": None,
                "fix_status": FixStatus.REJECTED_CONSTANT.value,
                "class": "scientific",
                "priority": None,
                "claim_id": str(uuid.UUID(int=77)),
                "file": "analysis/run.py",
                "line": 19,
            },
        ),
        (
            CardStage.REPORTED,
            {
                "what_broke": "environment install failed",
                "why": "resolver could not satisfy pins",
                "evidence": {"excerpt": "ResolutionImpossible", "log_location": "logs/env"},
                "before_snippet": None,
                "after_snippet": None,
                "fix_status": None,
                "class": "plumbing",
                "priority": None,
                "blocks_run": True,
            },
        ),
    ],
)
def test_each_stage_inserts_with_its_own_role(
    sink_db: tuple[str, dict[CardStage, str]],
    stage: CardStage,
    overrides: dict[str, JsonValue],
) -> None:
    """Covers reports R3.1, R3.2, R3.6."""
    _url, dsns = sink_db
    # Give the sink ONLY this stage's DSN, proving it connects strictly as this stage's role.
    sink = PgFindingSink({stage: dsns[stage]})
    run_id = _uuid()
    raw_card: dict[str, JsonValue] = {"stage": stage.value, **overrides}
    original_snapshot = dict(raw_card)

    sink.add_finding(run_id, raw_card)

    # Caller's mapping was never mutated.
    assert raw_card == original_snapshot

    with psycopg.connect(dsns[CardStage.REPORTED]) as reporter_conn:
        rows = reporter_conn.execute(_SELECT_FINDINGS, (run_id,)).fetchall()
    assert len(rows) == 1
    row = rows[0]
    (
        stored_run_id,
        stored_stage,
        stored_what,
        stored_why,
        stored_evidence,
        stored_before,
        stored_after,
        stored_fix_status,
        stored_class,
        stored_priority,
        stored_cell_id,
        stored_notebook,
        stored_url,
        stored_claim_id,
        stored_file,
        stored_line,
        stored_key,
    ) = row

    assert stored_run_id == run_id
    assert stored_stage == stage.value
    assert stored_what == overrides["what_broke"]
    assert stored_why == overrides["why"]
    assert stored_evidence == overrides["evidence"]
    assert stored_before == overrides["before_snippet"]
    assert stored_after == overrides["after_snippet"]
    assert stored_fix_status == overrides["fix_status"]
    assert stored_class == overrides["class"]
    expected_priority = (
        Priority.MEDIUM.value if stage is CardStage.REPAIRING else Priority.HIGH.value
    )
    assert stored_priority == expected_priority
    assert stored_cell_id == overrides.get("cell_id")
    assert stored_notebook == overrides.get("notebook_path")
    assert stored_url == overrides.get("url")
    assert stored_claim_id == overrides.get("claim_id")
    assert stored_file == overrides.get("file")
    assert stored_line == overrides.get("line")
    assert stored_key == finding_key(
        {
            "stage": stored_stage,
            "what_broke": stored_what,
            "cell_id": stored_cell_id,
            "url": stored_url,
        }
    )

    # Attempting to insert a card for a different stage with this single-stage sink raises and
    # writes nothing.
    other_stage = CardStage.LINK_CHECK if stage is not CardStage.LINK_CHECK else CardStage.REPORTED
    with pytest.raises(ConfigurationError):
        sink.add_finding(
            run_id,
            _card(
                run_id,
                stage=other_stage.value,
                fix_status=None,
                after_snippet=None,
            ),
        )
    with psycopg.connect(dsns[CardStage.REPORTED]) as reporter_conn:
        count_row = reporter_conn.execute(
            "SELECT count(*) FROM public.findings WHERE run_id = %s", (run_id,)
        ).fetchone()
    assert count_row == (1,)


@pytest.mark.db
def test_non_reporter_stage_roles_insert_without_select(
    sink_db: tuple[str, dict[CardStage, str]],
) -> None:
    """Covers reports R3.1, R3.2."""
    _url, dsns = sink_db
    for stage in (CardStage.LINK_CHECK, CardStage.REPAIRING, CardStage.VERIFYING):
        with psycopg.connect(dsns[stage]) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT id FROM public.findings LIMIT 1")
            conn.rollback()


@pytest.mark.db
def test_before_after_shorthand_keys_persist(
    sink_db: tuple[str, dict[CardStage, str]],
) -> None:
    """Covers reports R3.1."""
    _url, dsns = sink_db
    sink = PgFindingSink({CardStage.LINK_CHECK: dsns[CardStage.LINK_CHECK]})
    run_id = _uuid()
    link_card: dict[str, JsonValue] = {
        "what_broke": "Link recovered from wayback",
        "why": "Original returned 404; archived snapshot verified",
        "evidence": {"excerpt": "GET -> 404; wayback -> 200", "log_location": "link_checks/7"},
        "before": "https://old.example.org/data.csv",
        "after": "https://web.archive.org/example/data.csv",
        "fix_status": None,
        "class": "plumbing",
        "priority": Priority.LOW.value,
        "stage": CardStage.LINK_CHECK.value,
        "run_id": run_id,
    }
    sink.add_finding(run_id, link_card)
    with psycopg.connect(dsns[CardStage.REPORTED]) as conn:
        row = conn.execute(
            "SELECT before_snippet, after_snippet FROM public.findings WHERE run_id = %s",
            (run_id,),
        ).fetchone()
    assert row == (
        "https://old.example.org/data.csv",
        "https://web.archive.org/example/data.csv",
    )


@pytest.mark.db
def test_sink_masks_pattern_and_engine_secrets_before_insert(
    sink_db: tuple[str, dict[CardStage, str]],
) -> None:
    """Covers reports R12.1, R12.2."""
    _url, dsns = sink_db
    engine_secret = "ENGINE_SYNTH_SECRET_987654321"
    core_logging.register_secret_values([Secret(engine_secret)])

    openai_key = "sk-proj-" + "aB1cD2eF3gH4iJ5kL6mN7oP8qR"
    github_key = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    aws_key = "AKIA" + "1234567890ABCDEF"
    hf_key = "hf_" + "aBcDeFgHiJkLmNoPqRsTuVwXyZ012345"

    sink = PgFindingSink({CardStage.REPAIRING: dsns[CardStage.REPAIRING]})
    run_id = _uuid()
    card_with_secrets = _card(
        run_id,
        what_broke=f"Auth error using {openai_key}",
        why=f"Token {github_key} and {engine_secret} appeared in cell output",
        evidence={
            "excerpt": f"AWS={aws_key}\nHF={hf_key}\nENG={engine_secret}",
            "log_location": f"logs/{engine_secret}/repairing",
        },
        before_snippet=f"API_KEY = '{openai_key}'",
        after_snippet=f"# removed {github_key}",
        url=f"https://example.org/data?key={engine_secret}",
        file=f"dir/{engine_secret}/run.py",
        notebook_path=f"nb/{aws_key}.ipynb",
    )
    sink.add_finding(run_id, card_with_secrets)

    with psycopg.connect(dsns[CardStage.REPORTED]) as conn:
        row = conn.execute(_SELECT_FINDINGS, (run_id,)).fetchone()
    assert row is not None
    serialized = " ".join(str(part) for part in row if part is not None)
    for secret in (openai_key, github_key, aws_key, hf_key, engine_secret):
        assert secret not in serialized
    assert "***" in str(row[2])  # what_broke
    assert "***" in str(row[3])  # why
    assert "***" in str(row[4])  # evidence
    assert "***" in str(row[5])  # before_snippet
    assert "***" in str(row[6])  # after_snippet
    # finding_key is derived from the masked card, never the raw secret.
    assert row[16] == finding_key(
        {
            "stage": row[1],
            "what_broke": row[2],
            "cell_id": row[10],
            "url": row[12],
        }
    )


@pytest.mark.db
def test_masking_error_drops_field_and_logs_name(
    sink_db: tuple[str, dict[CardStage, str]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Covers reports R12.3."""
    _url, dsns = sink_db
    real_mask = masking.mask_text

    def boom_on_trigger(text: str) -> str:
        if "TRIGGER_MASK_BOOM" in text:
            raise RuntimeError("masker failure")
        return real_mask(text)

    monkeypatch.setattr(masking, "mask_text", boom_on_trigger)
    sink = PgFindingSink({CardStage.REPAIRING: dsns[CardStage.REPAIRING]})
    run_id = _uuid()
    with caplog.at_level(logging.WARNING):
        sink.add_finding(
            run_id,
            _card(
                run_id,
                why="contains TRIGGER_MASK_BOOM secret",
                evidence={
                    "excerpt": "boom TRIGGER_MASK_BOOM line",
                    "log_location": "logs/repairing",
                },
            ),
        )

    with psycopg.connect(dsns[CardStage.REPORTED]) as conn:
        row = conn.execute(
            "SELECT why, evidence FROM public.findings WHERE run_id = %s", (run_id,)
        ).fetchone()
    assert row == ("", {"excerpt": "", "log_location": "logs/repairing"})
    assert "why" in caplog.text
    assert "evidence.excerpt" in caplog.text
    assert "TRIGGER_MASK_BOOM" not in caplog.text


# ---------------------------------------------------------------------------
# Property-based parity test: validate_card vs public.findings constraints
# ---------------------------------------------------------------------------

_SAFE_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-.:/"
_SAFE_NONEMPTY = st.text(alphabet=_SAFE_ALPHABET, min_size=1, max_size=24)
_SAFE_TEXT = st.text(alphabet=_SAFE_ALPHABET, min_size=0, max_size=24)
_VALID_UUID = st.uuids().map(str)
_MAYBE_UUID = st.one_of(_VALID_UUID, st.just("not-a-uuid"), st.none())
_OPTIONAL_UUID = st.one_of(st.none(), _VALID_UUID, st.just("not-a-uuid"))

_EVIDENCE_STRATEGY: st.SearchStrategy[JsonValue] = st.one_of(
    st.none(),
    st.fixed_dictionaries({"excerpt": _SAFE_TEXT, "log_location": _SAFE_TEXT}),
    st.just({}),
    st.just({"excerpt": "only excerpt"}),
    st.just({"log_location": "only location"}),
    st.just(["not", "an", "object"]),
    st.just("plain string"),
    st.just(42),
)

_CARD_STRATEGY: st.SearchStrategy[dict[str, JsonValue]] = st.fixed_dictionaries(
    {
        "run_id": st.one_of(_VALID_UUID, _VALID_UUID, st.just("not-a-uuid"), st.none()),
        "stage": st.one_of(
            st.sampled_from([s.value for s in CardStage]),
            st.sampled_from([s.value for s in CardStage]),
            st.just("nowhere"),
            st.none(),
        ),
        "what_broke": st.one_of(_SAFE_NONEMPTY, _SAFE_NONEMPTY, st.just(""), st.none()),
        "why": st.one_of(_SAFE_TEXT, _SAFE_TEXT, st.none()),
        "evidence": _EVIDENCE_STRATEGY,
        "before_snippet": st.one_of(st.none(), _SAFE_NONEMPTY),
        "after_snippet": st.one_of(st.none(), _SAFE_NONEMPTY),
        "fix_status": st.one_of(
            st.none(),
            st.sampled_from([s.value for s in FixStatus]),
            st.just("maybe"),
        ),
        "class": st.one_of(
            st.sampled_from(["plumbing", "scientific"]),
            st.sampled_from(["plumbing", "scientific"]),
            st.just("other"),
            st.none(),
        ),
        "priority": st.one_of(
            st.sampled_from([p.value for p in Priority]),
            st.sampled_from([p.value for p in Priority]),
            st.just("urgent"),
            st.none(),
        ),
        "cell_id": st.one_of(st.none(), _SAFE_NONEMPTY),
        "notebook_path": st.one_of(st.none(), _SAFE_NONEMPTY),
        "url": st.one_of(st.none(), _SAFE_NONEMPTY),
        "claim_id": _OPTIONAL_UUID,
        "file": st.one_of(st.none(), _SAFE_NONEMPTY),
        "line": st.one_of(st.none(), st.integers(min_value=1, max_value=10_000)),
    }
)


class _RollbackSavepoint(Exception):
    """Sentinel to roll back a successful parity-test insert cleanly."""


@pytest.mark.db
@settings(max_examples=120, deadline=None)
@given(card=_CARD_STRATEGY)
@example(
    card={
        "run_id": str(uuid.UUID(int=1)),
        "stage": "repairing",
        "what_broke": "import error",
        "why": "missing module",
        "evidence": {"excerpt": "ImportError", "log_location": "logs/1"},
        "before_snippet": "import a",
        "after_snippet": "import b",
        "fix_status": "works_in_sandbox",
        "class": "plumbing",
        "priority": "medium",
        "cell_id": "c1",
        "notebook_path": "nb.ipynb",
        "url": None,
        "claim_id": None,
        "file": "a.py",
        "line": 10,
    }
)
@example(
    card={
        "run_id": str(uuid.UUID(int=2)),
        "stage": "verifying",
        "what_broke": "scientific mismatch",
        "why": "differs from table",
        "evidence": None,
        "before_snippet": None,
        "after_snippet": "x = 1",
        "fix_status": None,
        "class": "scientific",
        "priority": "high",
        "cell_id": None,
        "notebook_path": None,
        "url": None,
        "claim_id": str(uuid.UUID(int=3)),
        "file": "m.py",
        "line": 4,
    }
)
@example(
    card={
        "run_id": str(uuid.UUID(int=4)),
        "stage": "reported",
        "what_broke": "build failed",
        "why": "dependency conflict",
        "evidence": None,
        "before_snippet": None,
        "after_snippet": None,
        "fix_status": "failed_in_sandbox",
        "class": "plumbing",
        "priority": "high",
        "cell_id": None,
        "notebook_path": None,
        "url": None,
        "claim_id": None,
        "file": None,
        "line": None,
    }
)
def test_validate_card_and_table_agree_on_generated_cards(
    parity_conn: Conn,
    card: dict[str, JsonValue],
) -> None:
    """Covers reports R3.2: validate_card and public.findings accept and reject the same cards."""
    key = finding_key(card)
    card_with_key = {**card, "finding_key": key}
    accepted_by_code = validate_card(card_with_key) == []

    evidence = card["evidence"]
    params = (
        card["run_id"],
        card["stage"],
        card["what_broke"],
        card["why"],
        None if evidence is None else Jsonb(evidence),
        card["before_snippet"],
        card["after_snippet"],
        card["fix_status"],
        card["class"],
        card["priority"],
        card["cell_id"],
        card["notebook_path"],
        card["url"],
        card["claim_id"],
        card["file"],
        card["line"],
        key,
    )
    accepted_by_db = False
    try:
        with parity_conn.transaction():
            parity_conn.execute(_DIRECT_INSERT, params)
            accepted_by_db = True
            raise _RollbackSavepoint
    except _RollbackSavepoint:
        pass
    except psycopg.Error:
        accepted_by_db = False

    assert accepted_by_code == accepted_by_db, (
        f"parity mismatch: validate_card={accepted_by_code}, table={accepted_by_db}, card={card!r}"
    )

"""Tests for the repair process environment guard (synthetic values only)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.db import DbRole
from necromancer_worker.repair.guard_env import RepairEnvironmentError, check

ALLOWED = {
    "NECRO_DB_URL_REPAIRER": DbRole.REPAIRER.value,
    "NECRO_DB_URL_CODE_PULSE": DbRole.CODE_PULSE.value,
    "NECRO_DB_URL_LINK_PULSE": DbRole.LINK_PULSE.value,
}
OTHER_ROLES = [
    role for role in DbRole if role not in (DbRole.REPAIRER, DbRole.CODE_PULSE, DbRole.LINK_PULSE)
]
BENIGN = [
    "PATH",
    "HOME",
    "OPENAI_API_KEY_PUBLIC",
    "OPENAI_API_KEY_PRIVATE",
    "OPENAI_MODEL_REPAIR",
    "REPAIR_MAX_ROUNDS",
    "NECRO_DB_STATEMENT_TIMEOUT_MS",
    "NECRO_LOG_LEVEL",
]
STORES = ["REPORTS", "PAPER_TEXT", "PAPERS", "ARCHIVE", "X"]
FIELDS = ["ENDPOINT", "BUCKET", "ACCESS_KEY", "SECRET_KEY", "BACKEND", "ROOT", "REGION"]

WORDS = st.from_regex(r"[a-z0-9]{3,10}", fullmatch=True)
SECRETS = WORDS.map(lambda word: f"zq-secret-{word}")


def _dsn(user: str, password: str, host: str) -> str:
    return f"postgresql://{user}:{password}@{host}.invalid:5432/necro"


@st.composite
def allowed_envs(draw: st.DrawFn) -> dict[str, str]:
    """An environment inside the allow-list, with arbitrary extras that are not guarded."""
    env: dict[str, str] = {}
    for name, role in ALLOWED.items():
        if draw(st.booleans()):
            env[name] = _dsn(role, draw(SECRETS), draw(WORDS))
    if draw(st.booleans()):
        env["NECRO_BLOB_STORES"] = "main"
    for field in draw(st.lists(st.sampled_from(FIELDS), unique=True, max_size=len(FIELDS))):
        env[f"NECRO_BLOB_MAIN_{field}"] = draw(SECRETS)
    for name in draw(st.lists(st.sampled_from(BENIGN), unique=True, max_size=len(BENIGN))):
        env[name] = draw(SECRETS)
    return env


@st.composite
def violations(draw: st.DrawFn) -> tuple[dict[str, str], str]:
    """One forbidden variable (name, plus its extra entries) and the name that must be reported."""
    kind = draw(
        st.sampled_from(
            ["service_key", "foreign_db", "wrong_role", "admin_user", "stores", "foreign_blob"]
        )
    )
    secret = draw(SECRETS)
    if kind == "service_key":
        return {"SUPABASE_SERVICE_ROLE_KEY": secret}, "SUPABASE_SERVICE_ROLE_KEY"
    if kind == "foreign_db":
        role = draw(st.sampled_from(OTHER_ROLES))
        name = "NECRO_DB_URL_" + role.value.removeprefix("necro_").upper()
        return {name: _dsn(role.value, secret, "db")}, name
    if kind == "wrong_role":
        name = draw(st.sampled_from(sorted(ALLOWED)))
        wrong = draw(st.sampled_from([r.value for r in DbRole if r.value != ALLOWED[name]]))
        return {name: _dsn(wrong, secret, "db")}, name
    if kind == "admin_user":
        name = draw(st.sampled_from(sorted(ALLOWED)))
        user = draw(st.sampled_from(["postgres", "supabase_admin"]))
        return {name: _dsn(user, secret, "db")}, name
    if kind == "stores":
        value = draw(
            st.sampled_from(["", "main,reports", "reports", "MAIN", " main", "main ", "paper_text"])
        )
        return {"NECRO_BLOB_STORES": value}, "NECRO_BLOB_STORES"
    store = draw(st.sampled_from(STORES))
    name = f"NECRO_BLOB_{store}_{draw(st.sampled_from(FIELDS))}"
    return {name: secret}, name


@given(allowed_envs())
def test_allowed_environment_passes(env: dict[str, str]) -> None:
    """Covers repair-loop R15.2, R15.5. Allowed variables and unrelated ones pass."""
    check(env)


@given(allowed_envs(), violations())
def test_any_forbidden_variable_is_refused_by_name_only(
    base: dict[str, str], violation: tuple[dict[str, str], str]
) -> None:
    """Covers repair-loop R15.2, R15.5. Refusal names the variable and holds no value."""
    extra, name = violation
    env = {**base, **extra}
    with pytest.raises(RepairEnvironmentError) as caught:
        check(env)
    message = str(caught.value)
    assert name in message
    for value in env.values():
        if value:
            assert value not in message


@given(allowed_envs(), st.lists(violations(), min_size=2, max_size=4))
def test_every_forbidden_variable_is_named(
    base: dict[str, str], found: list[tuple[dict[str, str], str]]
) -> None:
    """Covers repair-loop R15.2, R15.5. A mixed environment reports all offenders."""
    env = dict(base)
    for extra, _ in found:
        env.update(extra)
    with pytest.raises(RepairEnvironmentError) as caught:
        check(env)
    for _, name in found:
        assert name in str(caught.value)


@given(st.sampled_from(STORES), st.sampled_from(FIELDS), SECRETS)
def test_other_blob_stores_are_refused_beside_main(store: str, field: str, secret: str) -> None:
    """Covers repair-loop R15.5. A second store is refused even with `main` configured."""
    env = {
        "NECRO_BLOB_STORES": "main",
        "NECRO_BLOB_MAIN_BACKEND": "local",
        f"NECRO_BLOB_{store}_{field}": secret,
    }
    with pytest.raises(RepairEnvironmentError, match=f"NECRO_BLOB_{store}_{field}"):
        check(env)


def test_empty_environment_and_empty_dsn_values_pass() -> None:
    """Covers repair-loop R15.2. Unset and empty allowed variables are not a violation."""
    check({})
    check({name: "" for name in ALLOWED})


def test_unparseable_or_ambiguous_dsn_is_refused() -> None:
    """Covers repair-loop R15.2. A DSN whose user cannot be told fails closed."""
    name = "NECRO_DB_URL_REPAIRER"
    for dsn in (
        "host=db.invalid user=necro_repairer",
        "necro_repairer",
        "postgresql://db.invalid/necro",
        "postgresql://necro_repairer@db.invalid/necro?user=postgres",
        "postgresql://necro_repairer@[::1/necro",
    ):
        with pytest.raises(RepairEnvironmentError, match=name):
            check({name: dsn})


def test_percent_encoded_user_is_decoded_before_comparison() -> None:
    """Covers repair-loop R15.2. An encoded `postgres` is still the admin user."""
    with pytest.raises(RepairEnvironmentError):
        check({"NECRO_DB_URL_CODE_PULSE": "postgresql://%70ostgres:pw@db.invalid/necro"})
    check({"NECRO_DB_URL_CODE_PULSE": "postgresql://necro%5Fcode%5Fpulse:pw@db.invalid/necro"})


def test_lower_case_spellings_of_forbidden_names_are_refused() -> None:
    """Covers repair-loop R15.2, R15.5. Names are matched case-insensitively."""
    for name in (
        "supabase_service_role_key",
        "necro_db_url_verifier",
        "necro_db_url_repairer",
        "necro_blob_stores",
        "necro_blob_main_backend",
        "Necro_Blob_Other_Root",
    ):
        with pytest.raises(RepairEnvironmentError):
            check({name: "zq-value"})


def test_blob_variable_without_a_main_field_is_refused() -> None:
    """Covers repair-loop R15.5. Only `NECRO_BLOB_MAIN_<field>` is allowed."""
    for name in ("NECRO_BLOB_MAIN", "NECRO_BLOB_", "NECRO_BLOB_MAINLY_ROOT"):
        with pytest.raises(RepairEnvironmentError, match=name):
            check({name: "zq-value"})

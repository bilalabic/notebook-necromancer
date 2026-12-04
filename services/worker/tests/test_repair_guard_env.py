"""Tests for the repair process environment guard (synthetic values only)."""

from __future__ import annotations

import string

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
STORES = ["REPORTS", "PAPER_TEXTS", "PAPER_TEXT", "PAPERS", "ARCHIVE", "X"]
FIELDS = ["ENDPOINT", "BUCKET", "ACCESS_KEY", "SECRET_KEY", "BACKEND", "ROOT", "REGION"]

WORDS = st.from_regex(r"[a-z0-9]{3,10}", fullmatch=True)
SECRETS = WORDS.map(lambda word: f"zq-secret-{word}")
PROJECT_REFS = st.text(alphabet=string.ascii_lowercase, min_size=20, max_size=20)
VALID_REF = "abcdefghijklmnopqrst"
MALFORMED_SUFFIXES = [
    "",
    "abc",
    "abcdefghijklmnopqrs",  # 19 chars
    "abcdefghijklmnopqrstu",  # 21 chars
    "ABCDEFGHIJKLMNOPQRST",  # uppercase
    "abcdefghij0123456789",  # digits
    "abcdefghij_klmnopqrs",  # underscore
    "abcdefghij-klmnopqrs",  # hyphen
    ".abcdefghijklmnopqrst",  # double dot
    "abcdefghijklmnopqrst.extra",  # extra dot segment
    "abcdefghijklmnopqrst%0a",  # encoded trailing newline
    "postgres",
]


def _dsn(user: str, password: str, host: str) -> str:
    return f"postgresql://{user}:{password}@{host}.invalid:5432/necro"


@st.composite
def allowed_envs(draw: st.DrawFn) -> dict[str, str]:
    """An environment inside the allow-list, with arbitrary extras that are not guarded."""
    env: dict[str, str] = {}
    for name, role in ALLOWED.items():
        if draw(st.booleans()):
            user = f"{role}.{draw(PROJECT_REFS)}" if draw(st.booleans()) else role
            env[name] = _dsn(user, draw(SECRETS), draw(WORDS))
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
            [
                "service_key",
                "foreign_db",
                "wrong_role",
                "admin_user",
                "malformed_suffix",
                "stores",
                "foreign_blob",
            ]
        )
    )
    secret = draw(SECRETS)
    if kind == "service_key":
        return {"SUPABASE_SERVICE_ROLE_KEY": secret}, "SUPABASE_SERVICE_ROLE_KEY"
    if kind == "foreign_db":
        role = draw(st.sampled_from(OTHER_ROLES))
        name = "NECRO_DB_URL_" + role.value.removeprefix("necro_").upper()
        user = f"{role.value}.{draw(PROJECT_REFS)}" if draw(st.booleans()) else role.value
        return {name: _dsn(user, secret, "db")}, name
    if kind == "wrong_role":
        name = draw(st.sampled_from(sorted(ALLOWED)))
        wrong = draw(st.sampled_from([r.value for r in DbRole if r.value != ALLOWED[name]]))
        user = f"{wrong}.{draw(PROJECT_REFS)}" if draw(st.booleans()) else wrong
        return {name: _dsn(user, secret, "db")}, name
    if kind == "admin_user":
        name = draw(st.sampled_from(sorted(ALLOWED)))
        base = draw(st.sampled_from(["postgres", "supabase_admin"]))
        user = f"{base}.{draw(PROJECT_REFS)}" if draw(st.booleans()) else base
        return {name: _dsn(user, secret, "db")}, name
    if kind == "malformed_suffix":
        name = draw(st.sampled_from(sorted(ALLOWED)))
        suffix = draw(st.sampled_from(MALFORMED_SUFFIXES))
        return {name: _dsn(f"{ALLOWED[name]}.{suffix}", secret, "db")}, name
    if kind == "stores":
        value = draw(
            st.sampled_from(
                [
                    "",
                    "main,reports",
                    "main,paper_texts",
                    "reports",
                    "paper_texts",
                    "MAIN",
                    " main",
                    "main ",
                    "paper_text",
                ]
            )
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


@pytest.mark.parametrize(("name", "role"), sorted(ALLOWED.items()))
def test_supavisor_pooler_user_form_is_accepted_for_allowed_roles(name: str, role: str) -> None:
    """Covers repair-loop R15.2. Supavisor `<role>.<20-lowercase-letter-ref>` passes."""
    check({name: _dsn(f"{role}.{VALID_REF}", "zq-secret-pw", "pooler")})
    encoded = role.replace("_", "%5F") + "%2E" + VALID_REF
    check({name: _dsn(encoded, "zq-secret-pw", "pooler")})


@pytest.mark.parametrize("suffix", MALFORMED_SUFFIXES)
def test_supavisor_malformed_suffix_is_refused(suffix: str) -> None:
    """Covers repair-loop R15.2. Malformed pooler suffixes fail closed without leaking values."""
    name = "NECRO_DB_URL_REPAIRER"
    dsn = _dsn(f"necro_repairer.{suffix}", "zq-secret-pw", "pooler")
    with pytest.raises(RepairEnvironmentError) as caught:
        check({name: dsn})
    message = str(caught.value)
    assert name in message
    assert "zq-secret-pw" not in message


@pytest.mark.parametrize("role", OTHER_ROLES)
def test_forbidden_db_roles_are_refused_with_supavisor_suffix(role: DbRole) -> None:
    """Covers repair-loop R15.2. Non-repair roles stay forbidden in Supavisor pooler form."""
    name = "NECRO_DB_URL_" + role.value.removeprefix("necro_").upper()
    dsn = _dsn(f"{role.value}.{VALID_REF}", "zq-secret-pw", "pooler")
    with pytest.raises(RepairEnvironmentError, match=name):
        check({name: dsn})


@pytest.mark.parametrize(
    "user",
    [
        f"necro_code_pulse.{VALID_REF}",
        f"necro_verifier.{VALID_REF}",
        f"necro_resolver.{VALID_REF}",
        f"postgres.{VALID_REF}",
        f"supabase_admin.{VALID_REF}",
        f"necro_repairer_x.{VALID_REF}",
        f"x.necro_repairer.{VALID_REF}",
        f".necro_repairer.{VALID_REF}",
    ],
)
def test_wrong_or_admin_role_with_supavisor_suffix_is_refused(user: str) -> None:
    """Covers repair-loop R15.2. Wrong roles and admin users with pooler refs are refused."""
    name = "NECRO_DB_URL_REPAIRER"
    dsn = _dsn(user, "zq-secret-pw", "pooler")
    with pytest.raises(RepairEnvironmentError, match=name):
        check({name: dsn})


def test_supavisor_pooler_with_query_user_override_is_refused() -> None:
    """Covers repair-loop R15.2. A query `user=` parameter still fails closed."""
    name = "NECRO_DB_URL_REPAIRER"
    dsn = (
        f"postgresql://necro_repairer.{VALID_REF}:zq-pw@pooler.invalid:5432/postgres?user=postgres"
    )
    with pytest.raises(RepairEnvironmentError, match=name):
        check({name: dsn})


def test_forbidden_stores_reports_and_paper_texts_are_refused() -> None:
    """Covers repair-loop R15.5. Reports and paper_texts stores stay refused with pooler DSNs."""
    base = {
        name: _dsn(f"{role}.{VALID_REF}", "zq-secret-pw", "pooler")
        for name, role in ALLOWED.items()
    }
    for stores_value in ("main,reports", "main,paper_texts", "reports", "paper_texts"):
        with pytest.raises(RepairEnvironmentError, match="NECRO_BLOB_STORES"):
            check({**base, "NECRO_BLOB_STORES": stores_value})
    for forbidden_var in ("NECRO_BLOB_REPORTS_BUCKET", "NECRO_BLOB_PAPER_TEXTS_BUCKET"):
        with pytest.raises(RepairEnvironmentError, match=forbidden_var):
            check({**base, "NECRO_BLOB_STORES": "main", forbidden_var: "zq-bucket"})

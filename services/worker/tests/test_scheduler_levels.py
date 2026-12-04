"""Tests for scheduler.levels."""

from __future__ import annotations

import itertools
from collections.abc import Mapping

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.scheduler.levels import (
    ValidationError,
    dedupe_key,
    derive_confidential,
    normalize_kind_and_level,
    validate_request,
)
from necromancer_worker.scheduler.types import (
    CLIENT_KINDS,
    RUN_DERIVED,
    EnqueueRequest,
    JobKind,
    RequestSource,
)

TARGET = "target-1"
PAPER = "paper-1"
RUN = "run-1"

AUTOMATIC = (RequestSource.SCHEDULE, RequestSource.EVENT, RequestSource.CATCH_UP)
EXPLICIT = (RequestSource.PANEL, RequestSource.CREW)

ids = st.uuids().map(str)


def code_request(source: RequestSource, level: int = 1, **extra: object) -> EnqueueRequest:
    """Return a code_pulse request for the synthetic paper."""
    return EnqueueRequest(
        kind=JobKind.CODE_PULSE,
        source=source,
        requested_level=level,
        target_id=TARGET,
        paper_id=PAPER,
        **extra,  # type: ignore[arg-type]
    )


def ok(result: EnqueueRequest | ValidationError) -> EnqueueRequest:
    """Return the request, failing the test on a validation error."""
    assert isinstance(result, EnqueueRequest), result
    return result


def field_of(result: EnqueueRequest | ValidationError) -> str:
    """Return the field of a validation error, failing the test on a request."""
    assert isinstance(result, ValidationError), result
    return result.field


# --- levels per source (R18) -------------------------------------------------------------


@pytest.mark.parametrize("source", AUTOMATIC)
@pytest.mark.parametrize("given_level", [0, 1, 2, 3])
def test_automatic_code_pulse_is_level_one(source: RequestSource, given_level: int) -> None:
    """Covers scheduler-events R18.1, R2.5."""
    result = ok(validate_request(code_request(source, given_level), "engine"))
    assert result.kind is JobKind.CODE_PULSE
    assert result.requested_level == 1


@pytest.mark.parametrize("source", EXPLICIT)
@pytest.mark.parametrize("given_level", [0, 1, 2])
@pytest.mark.parametrize("caller", ["jwt", "engine"])
def test_explicit_code_pulse_keeps_the_given_level(
    source: RequestSource, given_level: int, caller: str
) -> None:
    """Covers scheduler-events R18.2."""
    result = ok(validate_request(code_request(source, given_level), caller))  # type: ignore[arg-type]
    assert result.kind is JobKind.CODE_PULSE
    assert result.requested_level == given_level


@pytest.mark.parametrize("source", EXPLICIT)
def test_explicit_code_pulse_without_level_is_level_one(source: RequestSource) -> None:
    """Covers scheduler-events R18.2."""
    req = EnqueueRequest(kind=JobKind.CODE_PULSE, source=source, paper_id=PAPER)
    assert ok(validate_request(req, "jwt")).requested_level == 1


@pytest.mark.parametrize("given_level", [0, 1, 2])
def test_submission_code_pulse_is_level_two_or_lower_given(given_level: int) -> None:
    """Covers scheduler-events R18.4."""
    result = ok(validate_request(code_request(RequestSource.SUBMISSION, given_level), "engine"))
    assert result.kind is JobKind.CODE_PULSE
    assert result.requested_level == given_level


def test_submission_code_pulse_is_capped_at_level_two() -> None:
    """Covers scheduler-events R18.4, R2.5."""
    result = ok(validate_request(code_request(RequestSource.SUBMISSION, 3), "engine"))
    assert result.kind is JobKind.CODE_PULSE
    assert result.requested_level == 2


@pytest.mark.parametrize("source", EXPLICIT)
def test_level_three_code_pulse_becomes_full_replication(source: RequestSource) -> None:
    """Covers scheduler-events R18.5, R18.3."""
    result = ok(validate_request(code_request(source, 3), "jwt"))
    assert result.kind is JobKind.FULL_REPLICATION
    assert result.requested_level == 3


@pytest.mark.parametrize("source", EXPLICIT)
@pytest.mark.parametrize("given_level", [0, 1, 2, 3])
def test_full_replication_is_always_level_three(source: RequestSource, given_level: int) -> None:
    """Covers scheduler-events R18.3."""
    req = EnqueueRequest(
        kind=JobKind.FULL_REPLICATION, source=source, requested_level=given_level, paper_id=PAPER
    )
    result = ok(validate_request(req, "engine"))
    assert result.kind is JobKind.FULL_REPLICATION
    assert result.requested_level == 3


@pytest.mark.parametrize("source", [*AUTOMATIC, RequestSource.SUBMISSION], ids=lambda s: s.value)
def test_full_replication_refused_unless_panel_or_crew(source: RequestSource) -> None:
    """Covers scheduler-events R2.5, R18.3."""
    req = EnqueueRequest(kind=JobKind.FULL_REPLICATION, source=source, paper_id=PAPER)
    assert field_of(validate_request(req, "engine")) == "source"
    assert field_of(normalize_kind_and_level(req)) == "source"


def test_level_three_from_schedule_never_becomes_full_replication() -> None:
    """Covers scheduler-events R2.5, R18.1."""
    for source in AUTOMATIC:
        result = ok(validate_request(code_request(source, 3), "engine"))
        assert result.kind is JobKind.CODE_PULSE


def test_link_pulse_keeps_its_level() -> None:
    """Covers scheduler-events R18.1."""
    req = EnqueueRequest(
        kind=JobKind.LINK_PULSE, source=RequestSource.SCHEDULE, requested_level=0, paper_id=PAPER
    )
    assert ok(validate_request(req, "engine")).requested_level == 0


@pytest.mark.parametrize("level", [-1, 4, 99])
@pytest.mark.parametrize("caller", ["jwt", "engine"])
def test_level_outside_range_is_refused(level: int, caller: str) -> None:
    """Covers scheduler-events R3.5."""
    result = validate_request(code_request(RequestSource.PANEL, level), caller)  # type: ignore[arg-type]
    assert field_of(result) == "requested_level"


# --- signed-in caller limits (R3.9) ------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(CLIENT_KINDS))
def test_jwt_accepts_client_kinds(kind: JobKind) -> None:
    """Covers scheduler-events R3.9."""
    payload: Mapping[str, JsonValue] = (
        {"name": "Synthetic Institute"} if kind is JobKind.INSTITUTION_SEARCH else {}
    )
    req = EnqueueRequest(
        kind=kind,
        source=RequestSource.PANEL,
        target_id=TARGET,
        paper_id=PAPER,
        payload=payload,
    )
    assert isinstance(validate_request(req, "jwt"), EnqueueRequest)


@pytest.mark.parametrize("kind", [k for k in JobKind if k not in CLIENT_KINDS])
def test_jwt_refuses_other_kinds(kind: JobKind) -> None:
    """Covers scheduler-events R3.9."""
    req = EnqueueRequest(
        kind=kind, source=RequestSource.PANEL, target_id=TARGET, paper_id=PAPER, run_id=RUN
    )
    assert field_of(validate_request(req, "jwt")) == "kind"


@pytest.mark.parametrize("source", [*AUTOMATIC, RequestSource.SUBMISSION], ids=lambda s: s.value)
def test_jwt_refuses_other_sources(source: RequestSource) -> None:
    """Covers scheduler-events R3.9."""
    assert field_of(validate_request(code_request(source), "jwt")) == "source"


def test_jwt_refuses_payload_outside_institution_search() -> None:
    """Covers scheduler-events R3.9."""
    req = code_request(RequestSource.PANEL, payload={"intake": "x"})
    assert field_of(validate_request(req, "jwt")) == "payload"


def test_jwt_institution_search_allows_only_name_and_ror_id() -> None:
    """Covers scheduler-events R3.9."""
    base = {"name": "Synthetic Institute", "ror_id": "https://ror.org/000000000"}
    req = EnqueueRequest(kind=JobKind.INSTITUTION_SEARCH, source=RequestSource.CREW, payload=base)
    assert isinstance(validate_request(req, "jwt"), EnqueueRequest)
    extra = EnqueueRequest(
        kind=JobKind.INSTITUTION_SEARCH,
        source=RequestSource.CREW,
        payload={**base, "journal_space_id": "x"},
    )
    assert field_of(validate_request(extra, "jwt")) == "payload"


def test_jwt_drops_account_and_journal_space() -> None:
    """Covers scheduler-events R3.9."""
    req = code_request(RequestSource.PANEL, account_id="acct", journal_space_id="space")
    result = ok(validate_request(req, "jwt"))
    assert result.account_id is None
    assert result.journal_space_id is None
    kept = ok(validate_request(req, "engine"))
    assert kept.account_id == "acct"
    assert kept.journal_space_id == "space"


@pytest.mark.parametrize("kind", sorted(RUN_DERIVED))
@pytest.mark.parametrize("caller", ["jwt", "engine"])
def test_run_derived_kinds_are_refused_for_every_caller(kind: JobKind, caller: str) -> None:
    """Covers scheduler-events R3.9, R22.2."""
    req = EnqueueRequest(kind=kind, source=RequestSource.CREW, run_id=RUN, target_id=TARGET)
    assert field_of(validate_request(req, caller)) == "kind"  # type: ignore[arg-type]


def test_jwt_cannot_lower_confidential() -> None:
    """Covers scheduler-events R22.1."""
    req = code_request(RequestSource.PANEL, confidential=True)
    assert ok(validate_request(req, "jwt")).confidential is True


# --- engine callers and other validation (R3.5) ------------------------------------------


@pytest.mark.parametrize(
    "kind",
    [
        JobKind.TARGET_CHECK,
        JobKind.ECOSYSTEM_SCAN,
        JobKind.NOTIFY_DIGEST,
    ],
)
def test_engine_may_enqueue_internal_kinds(kind: JobKind) -> None:
    """Covers scheduler-events R3.9."""
    payload: Mapping[str, JsonValue] = (
        {"run_type": "link_pulse"} if kind is JobKind.TARGET_CHECK else {}
    )
    req = EnqueueRequest(
        kind=kind, source=RequestSource.SCHEDULE, target_id=TARGET, payload=payload
    )
    assert isinstance(validate_request(req, "engine"), EnqueueRequest)


def test_target_check_needs_a_run_type() -> None:
    """Covers scheduler-events R3.3, R3.5."""
    req = EnqueueRequest(kind=JobKind.TARGET_CHECK, source=RequestSource.SCHEDULE, target_id=TARGET)
    assert field_of(validate_request(req, "engine")) == "payload"
    bad = EnqueueRequest(
        kind=JobKind.TARGET_CHECK,
        source=RequestSource.SCHEDULE,
        target_id=TARGET,
        payload={"run_type": "full_replication"},
    )
    assert field_of(validate_request(bad, "engine")) == "payload"


def test_unknown_kind_and_source_name_their_field() -> None:
    """Covers scheduler-events R3.5."""
    bad_kind = EnqueueRequest(
        kind="delete_everything",  # type: ignore[arg-type]
        source=RequestSource.PANEL,
        paper_id=PAPER,
    )
    assert field_of(validate_request(bad_kind, "engine")) == "kind"
    bad_source = EnqueueRequest(
        kind=JobKind.LINK_PULSE,
        source="cron",  # type: ignore[arg-type]
        paper_id=PAPER,
    )
    assert field_of(validate_request(bad_source, "engine")) == "source"


@pytest.mark.parametrize("kind", [JobKind.LINK_PULSE, JobKind.CODE_PULSE, JobKind.FULL_REPLICATION])
def test_run_kinds_need_a_target_or_a_paper(kind: JobKind) -> None:
    """Covers scheduler-events R3.5."""
    req = EnqueueRequest(kind=kind, source=RequestSource.PANEL)
    assert field_of(validate_request(req, "engine")) == "target_id"
    assert isinstance(
        validate_request(
            EnqueueRequest(kind=kind, source=RequestSource.PANEL, paper_id=PAPER), "engine"
        ),
        EnqueueRequest,
    )
    assert isinstance(
        validate_request(
            EnqueueRequest(kind=kind, source=RequestSource.PANEL, target_id=TARGET), "engine"
        ),
        EnqueueRequest,
    )


def test_resolve_target_needs_a_target() -> None:
    """Covers scheduler-events R3.5, R3.7."""
    req = EnqueueRequest(kind=JobKind.RESOLVE_TARGET, source=RequestSource.PANEL)
    assert field_of(validate_request(req, "jwt")) == "target_id"
    paper_only = EnqueueRequest(
        kind=JobKind.RESOLVE_TARGET, source=RequestSource.PANEL, paper_id=PAPER
    )
    assert field_of(validate_request(paper_only, "jwt")) == "target_id"


@pytest.mark.parametrize("payload", [{}, {"name": ""}, {"name": "   "}, {"name": 7}])
def test_institution_search_needs_a_name(payload: Mapping[str, JsonValue]) -> None:
    """Covers scheduler-events R3.5, R3.7."""
    req = EnqueueRequest(
        kind=JobKind.INSTITUTION_SEARCH, source=RequestSource.PANEL, payload=payload
    )
    assert field_of(validate_request(req, "jwt")) == "name"


def test_institution_search_needs_no_target() -> None:
    """Covers scheduler-events R3.5, R3.7."""
    req = EnqueueRequest(
        kind=JobKind.INSTITUTION_SEARCH,
        source=RequestSource.PANEL,
        payload={"name": "Synthetic Institute"},
    )
    assert isinstance(validate_request(req, "jwt"), EnqueueRequest)


def test_institution_search_ror_id_must_be_text() -> None:
    """Covers scheduler-events R3.9."""
    req = EnqueueRequest(
        kind=JobKind.INSTITUTION_SEARCH,
        source=RequestSource.PANEL,
        payload={"name": "Synthetic Institute", "ror_id": 5},
    )
    assert field_of(validate_request(req, "jwt")) == "payload"


def test_validation_returns_the_request_unchanged_when_nothing_applies() -> None:
    """Covers scheduler-events R3.5."""
    req = code_request(RequestSource.PANEL, 2, confidential=True, account_id="acct")
    assert validate_request(req, "engine") == req


# --- dedupe key (R3.3) -------------------------------------------------------------------


def test_dedupe_key_formats() -> None:
    """Covers scheduler-events R3.3."""
    for kind in (JobKind.LINK_PULSE, JobKind.CODE_PULSE, JobKind.FULL_REPLICATION):
        assert dedupe_key(kind, TARGET, PAPER, None, {}) == "paper:paper-1"
        assert dedupe_key(kind, TARGET, None, None, {}) == "target:target-1"
    assert (
        dedupe_key(JobKind.TARGET_CHECK, TARGET, None, None, {"run_type": "link_pulse"})
        == "target:target-1:link_pulse"
    )
    assert dedupe_key(JobKind.RESOLVE_TARGET, TARGET, None, None, {}) == "target:target-1"
    assert dedupe_key(JobKind.NOTIFY_DIGEST, TARGET, None, None, {}) == "target:target-1"
    for kind in RUN_DERIVED - {JobKind.NOTIFY}:
        assert dedupe_key(kind, TARGET, PAPER, RUN, {}) == "run:run-1"


@pytest.mark.parametrize(
    "kind", [JobKind.INSTITUTION_SEARCH, JobKind.ECOSYSTEM_SCAN, JobKind.NOTIFY]
)
def test_dedupe_key_is_none_for_kinds_without_one(kind: JobKind) -> None:
    """Covers scheduler-events R3.3."""
    assert dedupe_key(kind, TARGET, PAPER, RUN, {"name": "x"}) is None
    assert dedupe_key(kind, None, None, None, {}) is None


def test_dedupe_key_requires_the_identifier_of_its_kind() -> None:
    """Covers scheduler-events R3.3."""
    with pytest.raises(ValueError):
        dedupe_key(JobKind.CODE_PULSE, None, None, None, {})
    with pytest.raises(ValueError):
        dedupe_key(JobKind.RENDER_PDF, TARGET, PAPER, None, {})
    with pytest.raises(ValueError):
        dedupe_key(JobKind.RESOLVE_TARGET, None, PAPER, None, {})
    with pytest.raises(ValueError):
        dedupe_key(JobKind.TARGET_CHECK, TARGET, None, None, {})


@given(
    kind=st.sampled_from(sorted(RUN_DERIVED - {JobKind.NOTIFY}, key=lambda k: k.value)),
    target=ids,
    paper=ids,
    run_a=ids,
    run_b=ids,
)
def test_run_derived_key_differs_for_two_runs_of_one_paper(
    kind: JobKind, target: str, paper: str, run_a: str, run_b: str
) -> None:
    """Covers scheduler-events R3.3."""
    key_a = dedupe_key(kind, target, paper, run_a, {})
    key_b = dedupe_key(kind, target, paper, run_b, {})
    assert key_a is not None
    assert key_b is not None
    assert (key_a == key_b) == (run_a == run_b)


@given(target=ids, paper=ids)
def test_target_check_link_and_code_keys_differ(target: str, paper: str) -> None:
    """Covers scheduler-events R3.3."""
    link = dedupe_key(JobKind.TARGET_CHECK, target, paper, None, {"run_type": "link_pulse"})
    code = dedupe_key(JobKind.TARGET_CHECK, target, paper, None, {"run_type": "code_pulse"})
    assert link is not None
    assert code is not None
    assert link != code


@given(
    kind=st.sampled_from([JobKind.LINK_PULSE, JobKind.CODE_PULSE, JobKind.FULL_REPLICATION]),
    paper_a=ids,
    paper_b=ids,
    target=ids,
)
def test_pulse_keys_follow_the_paper(
    kind: JobKind, paper_a: str, paper_b: str, target: str
) -> None:
    """Covers scheduler-events R3.3."""
    key_a = dedupe_key(kind, target, paper_a, None, {})
    key_b = dedupe_key(kind, target, paper_b, None, {})
    assert (key_a == key_b) == (paper_a == paper_b)


# --- confidential flag (R22.1) -----------------------------------------------------------


@pytest.mark.parametrize(
    ("requested", "paper", "submission", "expected"),
    [
        (False, None, False, False),
        (False, False, False, False),
        (True, None, False, True),
        (False, True, False, True),
        (False, None, True, True),
        (True, True, True, True),
    ],
)
def test_derive_confidential_table(
    requested: bool, paper: bool | None, submission: bool, expected: bool
) -> None:
    """Covers scheduler-events R22.1."""
    assert derive_confidential(requested, paper, submission) is expected


@given(
    requested=st.booleans(),
    paper=st.one_of(st.none(), st.booleans()),
    submission=st.booleans(),
)
def test_derive_confidential_is_the_or_of_its_inputs(
    requested: bool, paper: bool | None, submission: bool
) -> None:
    """Covers scheduler-events R22.1."""
    result = derive_confidential(requested, paper, submission)
    assert result is (requested or bool(paper) or submission)
    if requested or paper or submission:
        assert result is True


def test_derive_confidential_never_false_when_any_input_is_true() -> None:
    """Covers scheduler-events R22.1."""
    for requested, paper, submission in itertools.product(
        (False, True), (None, False, True), (False, True)
    ):
        if requested or paper or submission:
            assert derive_confidential(requested, paper, submission) is True

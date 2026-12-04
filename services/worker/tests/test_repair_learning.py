"""Tests for the ``recipe_learning`` job (synthetic data only)."""

from __future__ import annotations

import ast
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageResult
from necromancer_worker.repair import learning as learning_module
from necromancer_worker.repair.learning import (
    DONE,
    NO_PATTERN,
    PAPER_SPECIFIC,
    JobPayloadError,
    LearningDeps,
    PayloadJobVerdicts,
    candidate_id,
    make_run_recipe_learning,
    paper_specific,
)
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.testing import FakeJobVerdicts, MemoryRecipeStore, MemoryRepairStore
from necromancer_worker.repair.types import (
    Attempt,
    FixKind,
    FixSource,
    FixStatus,
    LearningState,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RecipeUse,
    RepairCell,
    RunClosure,
    Signature,
)
from necromancer_worker.repair.working_copy import WorkingCopy

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SIG = Signature("ImportError", "cannot import name <id> from pkg-a", "pkg-a")
OTHER_SIG = Signature("ValueError", "bad value <num>", "pkg-b")
SRC = Path(learning_module.__file__).resolve()


def _settings() -> WorkerSettings:
    return WorkerSettings(
        environment="test",
        log_level="INFO",
        cache_dir=Path(".cache/test"),
        http_timeout_s=10.0,
        db_statement_timeout_ms=1000,
        blob_stores={},
    )


def _payload(
    run_id: str = "run-1",
    paper_id: str = "paper-1",
    *,
    final_attempt: bool = False,
    reached_verifying: bool = True,
    confidential: bool = False,
) -> dict[str, JsonValue]:
    return {
        "run_id": run_id,
        "paper_id": paper_id,
        "final_attempt": final_attempt,
        "reached_verifying": reached_verifying,
        "confidential": confidential,
    }


def _ctx(
    payload: Mapping[str, JsonValue] | None = None,
    *,
    run_id: str = "run-1",
    confidential: bool = False,
) -> StageContext:
    return StageContext(
        run_id=run_id,
        paper_id="",
        job_id="job-1",
        stage="reported",
        confidential=confidential,
        requested_level=1,
        settings=_settings(),
        clock=FakeClock(NOW),
        logger=logging.getLogger("test.learning"),
        blobs={},
        payload=_payload(run_id) if payload is None else payload,
    )


def _code_diff(old: str, new: str, path: str = "train.py") -> str:
    wc = WorkingCopy((), {path: old})
    wc.edit_file(path, old, new)
    return wc.diff()


def _deps_diff(old: str, new: str) -> str:
    wc = WorkingCopy((), {"requirements.txt": old})
    wc.set_dependencies(new, "requirements.txt")
    return wc.diff()


def _attempt(
    *,
    run_id: str = "run-1",
    status: FixStatus | None = FixStatus.WORKS_IN_SANDBOX,
    source: FixSource = FixSource.MODEL,
    recipe_id: str | None = None,
    signature: Signature = SIG,
    kind: FixKind = FixKind.MISSING_DEPENDENCY,
    diff: str | None = None,
    changed_lines: int = 1,
) -> Attempt:
    return Attempt(
        run_id=run_id,
        round=1,
        signature=signature,
        package_version=None,
        source=source,
        recipe_id=recipe_id,
        fix_kind=kind,
        diff=_code_diff("import old_name\n", "import new_name\n") if diff is None else diff,
        changed_lines=changed_lines,
        bundle_key="runs/run-1/repair/x.json",
        fix_status=status,
        reject_reason=None,
        execution_id="exec-1" if status is FixStatus.WORKS_IN_SANDBOX else None,
        refused_tool_calls=(),
        tokens=0,
        explanation="synthetic",
        created_at=NOW,
    )


class _Env:
    """A store pair, the handler and a helper that runs the job for one run."""

    def __init__(self, *, promote_papers: int = 3) -> None:
        self.store = MemoryRepairStore()
        self.recipes = MemoryRecipeStore()
        self.deps = LearningDeps(
            store=self.store,
            recipes=self.recipes,
            verdicts=PayloadJobVerdicts(),
            settings=RepairSettings(promote_papers=promote_papers),
        )
        self.handler = make_run_recipe_learning(self.deps)

    def run(
        self,
        run_id: str = "run-1",
        paper_id: str = "paper-1",
        *,
        attempts: Sequence[Attempt] = (),
        **flags: bool,
    ) -> StageResult:
        for attempt in attempts:
            self.store.add_attempt(attempt)
        return self.handler(_ctx(_payload(run_id, paper_id, **flags), run_id=run_id))


def _rejected(result: StageResult) -> list[Mapping[str, JsonValue]]:
    value = result.details["rejected"]
    assert isinstance(value, list)
    return [item for item in value if isinstance(item, dict)]


def _only_recipe(env: _Env) -> Recipe:
    found = env.recipes.lookup(SIG)
    assert len(found) == 1
    return found[0]


# -- payload ----------------------------------------------------------------------------------


def test_payload_verdicts_read_the_payload() -> None:
    """Covers repair-loop R13.11."""
    closure = PayloadJobVerdicts().run_closure(
        _ctx(_payload("r9", "p9", final_attempt=True, reached_verifying=False))
    )
    assert closure == RunClosure(
        run_id="r9", paper_id="p9", final_attempt=True, reached_verifying=False, confidential=False
    )


@pytest.mark.parametrize(
    ("payload_flag", "ctx_flag"), [(True, False), (False, True), (True, True), (False, False)]
)
def test_confidential_is_the_payload_value_or_the_context_value(
    payload_flag: bool, ctx_flag: bool
) -> None:
    """Covers repair-loop R13.11."""
    ctx = _ctx(_payload(confidential=payload_flag), confidential=ctx_flag)
    assert PayloadJobVerdicts().run_closure(ctx).confidential is (payload_flag or ctx_flag)


@pytest.mark.parametrize(
    "key", ["run_id", "paper_id", "final_attempt", "reached_verifying", "confidential"]
)
def test_a_missing_payload_key_raises(key: str) -> None:
    """Covers repair-loop R13.11."""
    payload = _payload()
    del payload[key]
    with pytest.raises(JobPayloadError, match=key):
        PayloadJobVerdicts().run_closure(_ctx(payload))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("run_id", 7),
        ("run_id", ""),
        ("paper_id", None),
        ("final_attempt", "true"),
        ("final_attempt", 1),
        ("reached_verifying", None),
        ("confidential", "false"),
        ("confidential", 0),
    ],
)
def test_a_mistyped_payload_key_raises(key: str, value: JsonValue) -> None:
    """Covers repair-loop R13.11."""
    payload = _payload()
    payload[key] = value
    with pytest.raises(JobPayloadError, match=key):
        PayloadJobVerdicts().run_closure(_ctx(payload))


def test_the_production_verdicts_satisfy_the_port() -> None:
    """Covers repair-loop R13.11."""
    from necromancer_worker.repair.ports import JobVerdicts

    assert isinstance(PayloadJobVerdicts(), JobVerdicts)


# -- runs that change nothing ----------------------------------------------------------------


class _TouchedStore(MemoryRepairStore):
    """A repair store that records whether the attempts were read."""

    def __init__(self) -> None:
        super().__init__()
        self.read = False

    def attempts(self, run_id: str) -> Sequence[Attempt]:
        self.read = True
        return super().attempts(run_id)


@pytest.mark.parametrize("where", ["payload", "context"])
def test_a_confidential_run_changes_no_recipe_and_records_done(where: str) -> None:
    """Covers repair-loop R13.5, R13.11."""
    env = _Env()
    store = _TouchedStore()
    env.deps = LearningDeps(store, env.recipes, PayloadJobVerdicts(), RepairSettings())
    env.handler = make_run_recipe_learning(env.deps)
    store.add_attempt(_attempt())
    payload = _payload(confidential=where == "payload")
    result = env.handler(_ctx(payload, confidential=where == "context"))
    assert result.outcome == DONE
    assert env.recipes.lookup(SIG) == []
    assert env.recipes.uses == ()
    assert store.learning_state("run-1") is LearningState.DONE
    assert not store.read


def test_a_run_that_never_reached_verifying_changes_no_recipe_and_records_done() -> None:
    """Covers repair-loop R13.1, R13.9."""
    env = _Env()
    env.recipes.upsert_shipped([_library("shipped-1")])
    result = env.run(
        attempts=[_attempt(), _attempt(source=FixSource.RECIPE, recipe_id="shipped-1")],
        reached_verifying=False,
    )
    assert result.outcome == DONE
    assert env.recipes.lookup(SIG)[0].id == "shipped-1"
    assert env.recipes.get("shipped-1") == _library("shipped-1")
    assert env.recipes.uses == ()
    assert env.store.learning_state("run-1") is LearningState.DONE


def test_no_attempt_means_done_and_nothing_stored() -> None:
    """Covers repair-loop R13.1."""
    env = _Env()
    result = env.run()
    assert result.outcome == DONE
    assert env.store.learning_state("run-1") is LearningState.DONE
    assert env.recipes.uses == ()


# -- candidates --------------------------------------------------------------------------------


def _library(recipe_id: str, signature: Signature = SIG) -> Recipe:
    return Recipe(
        id=recipe_id,
        signature=signature,
        kind=FixKind.MISSING_DEPENDENCY,
        description="synthetic shipped recipe",
        status=RecipeStatus.LIBRARY,
        verified_count=4,
    )


def test_a_verified_model_fix_becomes_a_candidate_with_count_one() -> None:
    """Covers repair-loop R13.1."""
    env = _Env()
    result = env.run(attempts=[_attempt()])
    recipe = _only_recipe(env)
    assert result.outcome == DONE
    assert recipe.status is RecipeStatus.CANDIDATE
    assert recipe.origin is RecipeOrigin.LEARNED
    assert recipe.verified_count == 1
    assert recipe.signature == SIG
    assert recipe.kind is FixKind.MISSING_DEPENDENCY
    assert recipe.before == "import old_name"
    assert recipe.after == "import new_name"
    assert recipe.id == candidate_id(SIG, FixKind.MISSING_DEPENDENCY.value)
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", recipe.id)
    (use,) = env.recipes.uses
    assert (use.recipe_id, use.run_id, use.paper_id, use.counted) == (
        recipe.id,
        "run-1",
        "paper-1",
        True,
    )
    assert env.store.learning_state("run-1") is LearningState.DONE
    assert result.details["candidates_created"] == [recipe.id]


def test_without_the_job_nothing_is_created() -> None:
    """Covers repair-loop R13.1, R13.7."""
    env = _Env()
    env.store.add_attempt(_attempt())
    assert env.recipes.lookup(SIG) == []
    assert env.store.learning_state("run-1") is None


@pytest.mark.parametrize(
    "status",
    [
        FixStatus.REJECTED_TARGET_CONSTANT,
        FixStatus.FAILED_IN_SANDBOX,
        FixStatus.REJECTED_SCIENTIFIC_CELL,
        None,
    ],
)
def test_only_a_working_fix_the_verifier_left_alone_is_learned(status: FixStatus | None) -> None:
    """Covers repair-loop R13.1, R13.6."""
    env = _Env()
    env.run(attempts=[_attempt(status=status)])
    assert env.recipes.lookup(SIG) == []
    assert env.recipes.uses == ()


def test_a_fix_the_verifier_rejected_after_the_trial_is_not_counted_or_promoted() -> None:
    """Covers repair-loop R13.3, R13.4, R13.6."""
    env = _Env(promote_papers=1)
    env.recipes.create_candidate(_candidate("cand-1"))
    attempt_id = env.store.add_attempt(
        _attempt(source=FixSource.RECIPE, recipe_id="cand-1", signature=SIG)
    )
    env.store.set_fix_status(
        attempt_id, FixStatus.REJECTED_TARGET_CONSTANT, execution_id=None, reason="rejected"
    )
    env.run()
    assert env.recipes.get("cand-1") == _candidate("cand-1")
    assert env.recipes.uses == ()


def test_rule_fixes_are_not_learned() -> None:
    """Covers repair-loop R13.1."""
    env = _Env()
    env.run(attempts=[_attempt(source=FixSource.RULE)])
    assert env.recipes.lookup(SIG) == []


def test_a_model_fix_with_a_recipe_for_its_signature_creates_nothing() -> None:
    """Covers repair-loop R13.1."""
    env = _Env()
    env.recipes.upsert_shipped([_library("shipped-1")])
    env.run(attempts=[_attempt()])
    assert [r.id for r in env.recipes.lookup(SIG)] == ["shipped-1"]
    assert env.recipes.uses == ()


def test_the_smallest_working_model_fix_of_a_signature_is_the_candidate() -> None:
    """Covers repair-loop R13.1."""
    env = _Env()
    big = _attempt(diff=_code_diff("import a_big\nimport b_big\n", "import a_x\nimport b_x\n"))
    small = _attempt(diff=_code_diff("import small_a\n", "import small_b\n"), changed_lines=1)
    env.run(attempts=[_with_lines(big, 2), small])
    recipe = _only_recipe(env)
    assert recipe.before == "import small_a"


def _with_lines(attempt: Attempt, lines: int) -> Attempt:
    return replace(attempt, changed_lines=lines)


def test_two_signatures_give_two_candidates() -> None:
    """Covers repair-loop R13.1."""
    env = _Env()
    env.run(
        attempts=[
            _attempt(),
            _attempt(signature=OTHER_SIG, diff=_code_diff("import q_old\n", "import q_new\n")),
        ]
    )
    assert len(env.recipes.lookup(SIG)) == 1
    assert len(env.recipes.lookup(OTHER_SIG)) == 1


def test_a_deletion_has_an_empty_after_and_an_insertion_no_before() -> None:
    """Covers repair-loop R13.1."""
    env = _Env()
    env.run(
        attempts=[
            _attempt(diff=_code_diff("import keep\nimport drop_me\n", "import keep\n")),
            _attempt(
                signature=OTHER_SIG,
                diff=_code_diff("import keep\n", "import keep\nimport add_me\n"),
            ),
        ]
    )
    deleted = _only_recipe(env)
    assert (deleted.before, deleted.after) == ("import drop_me", "")
    (inserted,) = env.recipes.lookup(OTHER_SIG)
    assert (inserted.before, inserted.after) == (None, "import add_me")


def test_a_second_run_of_the_job_changes_nothing() -> None:
    """Covers repair-loop R13.3, R13.8."""
    env = _Env()
    env.run(attempts=[_attempt()])
    env.run()
    assert _only_recipe(env).verified_count == 1
    assert len(env.recipes.uses) == 1


def test_the_job_runs_on_the_run_in_its_payload() -> None:
    """Covers repair-loop R13.11."""
    env = _Env()
    env.store.add_attempt(_attempt(run_id="run-2"))
    env.run("run-1")
    assert env.recipes.lookup(SIG) == []
    env.run("run-2")
    assert len(env.recipes.lookup(SIG)) == 1


# -- the paper-value filter ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("lr = 0.01\n", "lr = 0.02\n"),
        ("n = load(x)\n", "n = load(x, 5)\n"),
        ("rate = 1e-3\n", "rate = rate\n"),
        ("size = 0x1F\n", "size = size\n"),
        ("if x < 5:\n    pass\n", "if x < 6:\n    pass\n"),
        ("x<5\n", "x<6\n"),
        ("a = read('/data/set.csv')\n", "a = read('data')\n"),
        ("a = read('data/set')\n", "a = read('data')\n"),
        ("a = read('notes.txt')\n", "a = read('notes')\n"),
        ("a = fetch('https://host.example/set')\n", "a = fetch(url)\n"),
        ("a = fetch(url)\n", "a = fetch('ftp://host.example/set')\n"),
        ("path = ~/data\n", "path = data\n"),
        ("path = ../data\n", "path = data\n"),
        ("path = C:\\data\\set\n", "path = data\n"),
    ],
)
def test_a_paper_specific_value_stores_no_candidate(old: str, new: str) -> None:
    """Covers repair-loop R13.2."""
    env = _Env()
    result = env.run(attempts=[_attempt(diff=_code_diff(old, new))])
    assert env.recipes.lookup(SIG) == []
    assert env.recipes.uses == ()
    assert result.outcome == DONE
    assert [r["reason"] for r in _rejected(result)] == [PAPER_SPECIFIC]
    assert env.store.learning_state("run-1") is LearningState.DONE


def test_a_file_name_of_the_working_copy_stores_no_candidate() -> None:
    """Covers repair-loop R13.2."""
    env = _Env()
    diff = _code_diff("load(results_final)\n", "load(results_final_v)\n", "results_final")
    result = env.run(attempts=[_attempt(diff=diff)])
    assert env.recipes.lookup(SIG) == []
    assert [r["reason"] for r in _rejected(result)] == [PAPER_SPECIFIC]


def test_a_notebook_cell_name_and_cell_id_count_as_working_copy_names() -> None:
    """Covers repair-loop R13.2."""
    cell = RepairCell("cellkeyqq", "work/analysis.ipynb", 0, "use(cellkeyqq)\n")
    wc = WorkingCopy([cell], {})
    wc.edit_cell("cellkeyqq", "use(analysis)\n")
    env = _Env()
    env.run(attempts=[_attempt(diff=wc.diff())])
    assert env.recipes.lookup(SIG) == []


def test_version_specifiers_of_requirement_lines_are_allowed() -> None:
    """Covers repair-loop R13.2."""
    env = _Env()
    diff = _deps_diff("pandas\nnumpy\n", "pandas<2,>=1.4\nnumpy\n")
    env.run(attempts=[_attempt(kind=FixKind.PACKAGE_VERSION, diff=diff)])
    recipe = _only_recipe(env)
    assert recipe.after is not None and "pandas<2,>=1.4" in recipe.after
    assert recipe.kind is FixKind.PACKAGE_VERSION


def test_version_specifiers_of_a_pip_install_cell_line_are_allowed() -> None:
    """Covers repair-loop R13.2."""
    env = _Env()
    diff = _code_diff("%pip install pandas\n", '%pip install -q "pandas==1.5.3" numpy~=1.24\n')
    env.run(attempts=[_attempt(kind=FixKind.PACKAGE_VERSION, diff=diff)])
    assert _only_recipe(env).after == '%pip install -q "pandas==1.5.3" numpy~=1.24'


def test_a_number_in_a_requirement_line_that_is_not_a_specifier_is_refused() -> None:
    """Covers repair-loop R13.2."""
    env = _Env()
    diff = _deps_diff("pandas\n", "pandas\nseed 42\n")
    env.run(attempts=[_attempt(kind=FixKind.MISSING_DEPENDENCY, diff=diff)])
    assert env.recipes.lookup(SIG) == []


def test_digits_inside_identifiers_are_not_numeric_literals() -> None:
    """Covers repair-loop R13.2."""
    env = _Env()
    env.run(attempts=[_attempt(diff=_code_diff("t = np.float64\n", "t = np.float32\n"))])
    assert _only_recipe(env).after == "t = np.float32"


@pytest.mark.parametrize(
    "diff",
    [
        "",
        _deps_diff("a\n", "a\n"),
        _code_diff("import a\n", "import a\n"),
    ],
)
def test_a_diff_without_a_pattern_stores_no_candidate(diff: str) -> None:
    """Covers repair-loop R13.1."""
    env = _Env()
    result = env.run(attempts=[_attempt(diff=diff)])
    assert env.recipes.lookup(SIG) == []
    assert [r["reason"] for r in _rejected(result)] == [NO_PATTERN]


def test_a_fix_over_two_files_has_no_single_pattern() -> None:
    """Covers repair-loop R13.1."""
    wc = WorkingCopy((), {"one.py": "import a\n", "two.py": "import b\n"})
    wc.edit_file("one.py", "import a", "import c")
    wc.edit_file("two.py", "import b", "import d")
    env = _Env()
    result = env.run(attempts=[_attempt(diff=wc.diff())])
    assert env.recipes.lookup(SIG) == []
    assert [r["reason"] for r in _rejected(result)] == [NO_PATTERN]


def test_a_cell_order_fix_has_no_pattern() -> None:
    """Covers repair-loop R13.1."""
    wc = WorkingCopy(
        [RepairCell("k1", "nb.ipynb", 0, "a\n"), RepairCell("k2", "nb.ipynb", 1, "b\n")], {}
    )
    wc.move_cell("k2", 0)
    env = _Env()
    result = env.run(attempts=[_attempt(kind=FixKind.CELL_ORDER, diff=wc.diff())])
    assert env.recipes.lookup(SIG) == []
    assert [r["reason"] for r in _rejected(result)] == [NO_PATTERN]


def test_paper_specific_function_on_plain_texts() -> None:
    """Covers repair-loop R13.2."""
    assert not paper_specific(["import a", "x = np.float64"])
    assert paper_specific(["x = 3"])
    assert paper_specific(["go(results.csv)"], working_copy_names=["results.csv"])
    assert not paper_specific(["go(results)"], working_copy_names=["results.csv"])
    assert not paper_specific(["pandas==1.5"], dependency_lines=["pandas==1.5"])
    assert paper_specific(["pandas==1.5"])


_ORACLE_SPECIFIER = re.compile(r"(?:===|==|~=|!=|<=|>=|<|>)\d[\w.*+!]*")
_ORACLE_NUMBER = re.compile(r"(?<!\w)\d")


def _has_literal(text: str) -> bool:
    return _ORACLE_NUMBER.search(_ORACLE_SPECIFIER.sub("", text)) is not None


_CODE_LINES = st.text(
    alphabet=st.sampled_from(list("abcxyz_ 0123456789.=<>+-*/\\'\"()[]:,%!~$e")),
    min_size=1,
    max_size=24,
).filter(lambda s: s.strip() != "" and "\n" not in s)
_REQUIREMENTS = st.builds(
    lambda name, op, version: f"{name}{op}{version}" if op else name,
    st.sampled_from(["pkg-a", "pkg_b", "pkg.c", "pkg3d"]),
    st.sampled_from(["", "==", ">=", "<", "~=", "!="]),
    st.sampled_from(["1", "2.0", "1.4.7", "3.*", "0.9rc1"]),
)


@given(old=_CODE_LINES, new=_CODE_LINES)
@settings(max_examples=250, deadline=None)
def test_no_stored_candidate_holds_a_numeric_literal_outside_version_specifiers(
    old: str, new: str
) -> None:
    """Covers repair-loop R13.2."""
    if old == new:
        return
    path = "work.py"
    wc = WorkingCopy((), {path: f"{old}\n"})
    wc.edit_file(path, old, new)
    env = _Env()
    env.run(attempts=[_attempt(diff=wc.diff())])
    for recipe in env.recipes.lookup(SIG):
        for text in (recipe.before, recipe.after, recipe.description, recipe.signature.message):
            assert text is None or not _has_literal(text)
        assert recipe.versions is None


@given(old=_REQUIREMENTS, new=_REQUIREMENTS, extra=st.sampled_from(["", "seed 7", "n=9"]))
@settings(max_examples=150, deadline=None)
def test_requirement_lines_never_smuggle_a_literal_through(old: str, new: str, extra: str) -> None:
    """Covers repair-loop R13.2."""
    if old == new:
        return
    after = f"{new}\n{extra}\n" if extra else f"{new}\n"
    env = _Env()
    env.run(attempts=[_attempt(kind=FixKind.PACKAGE_VERSION, diff=_deps_diff(f"{old}\n", after))])
    for recipe in env.recipes.lookup(SIG):
        for text in (recipe.before, recipe.after):
            assert text is None or not _has_literal(text)
        if extra:
            pytest.fail("a line with a bare number was stored")


# -- counting and promotion ------------------------------------------------------------------


def _candidate(recipe_id: str, signature: Signature = SIG, *, count: int = 1) -> Recipe:
    return Recipe(
        id=recipe_id,
        signature=signature,
        kind=FixKind.MISSING_DEPENDENCY,
        description="synthetic candidate",
        status=RecipeStatus.CANDIDATE,
        verified_count=count,
        before="import old_name",
        after="import new_name",
        origin=RecipeOrigin.LEARNED,
    )


def test_a_recipe_fix_raises_the_count_by_one_once_per_run() -> None:
    """Covers repair-loop R13.3."""
    env = _Env()
    env.recipes.upsert_shipped([_library("shipped-1")])
    result = env.run(
        attempts=[
            _attempt(source=FixSource.RECIPE, recipe_id="shipped-1"),
            _attempt(source=FixSource.RECIPE, recipe_id="shipped-1"),
        ]
    )
    recipe = env.recipes.get("shipped-1")
    assert recipe is not None
    assert recipe.verified_count == 5
    assert recipe.status is RecipeStatus.LIBRARY
    (use,) = env.recipes.uses
    assert use == RecipeUse(
        "shipped-1", "run-1", "paper-1", FixStatus.WORKS_IN_SANDBOX, counted=True
    )
    assert result.details["uses_counted"] == ["shipped-1"]


def test_a_recipe_fix_that_failed_in_the_sandbox_counts_nothing() -> None:
    """Covers repair-loop R13.3."""
    env = _Env()
    env.recipes.upsert_shipped([_library("shipped-1")])
    env.run(
        attempts=[
            _attempt(
                source=FixSource.RECIPE, recipe_id="shipped-1", status=FixStatus.FAILED_IN_SANDBOX
            )
        ]
    )
    assert env.recipes.uses == ()


def test_an_attempt_that_names_an_unknown_recipe_is_skipped() -> None:
    """Covers repair-loop R13.3."""
    env = _Env()
    result = env.run(attempts=[_attempt(source=FixSource.RECIPE, recipe_id="gone")])
    assert result.outcome == DONE
    assert env.recipes.uses == ()


def test_three_distinct_papers_promote_a_candidate_to_proposed_never_library() -> None:
    """Covers repair-loop R13.4."""
    env = _Env()
    env.run("run-a", "paper-a", attempts=[_attempt(run_id="run-a")])
    candidate = _only_recipe(env)
    assert candidate.status is RecipeStatus.CANDIDATE
    env.run(
        "run-b",
        "paper-b",
        attempts=[_attempt(run_id="run-b", source=FixSource.RECIPE, recipe_id=candidate.id)],
    )
    assert _only_recipe(env).status is RecipeStatus.CANDIDATE
    result = env.run(
        "run-c",
        "paper-c",
        attempts=[_attempt(run_id="run-c", source=FixSource.RECIPE, recipe_id=candidate.id)],
    )
    promoted = _only_recipe(env)
    assert promoted.status is RecipeStatus.PROPOSED
    assert promoted.status.value != RecipeStatus.LIBRARY.value
    assert promoted.verified_count == 3
    assert result.details["promoted"] == [candidate.id]
    assert [r.id for r in env.recipes.proposed()] == [candidate.id]


def test_two_runs_on_the_same_paper_do_not_promote() -> None:
    """Covers repair-loop R13.4."""
    env = _Env()
    env.run("run-a", "paper-a", attempts=[_attempt(run_id="run-a")])
    candidate = _only_recipe(env)
    for run_id in ("run-b", "run-c"):
        env.run(
            run_id,
            "paper-a",
            attempts=[_attempt(run_id=run_id, source=FixSource.RECIPE, recipe_id=candidate.id)],
        )
    after = _only_recipe(env)
    assert after.status is RecipeStatus.CANDIDATE
    assert after.verified_count == 3


def test_the_promotion_threshold_is_the_setting() -> None:
    """Covers repair-loop R13.4."""
    env = _Env(promote_papers=2)
    env.run("run-a", "paper-a", attempts=[_attempt(run_id="run-a")])
    candidate = _only_recipe(env)
    env.run(
        "run-b",
        "paper-b",
        attempts=[_attempt(run_id="run-b", source=FixSource.RECIPE, recipe_id=candidate.id)],
    )
    assert _only_recipe(env).status is RecipeStatus.PROPOSED


def test_a_shipped_recipe_is_counted_but_never_changes_status() -> None:
    """Covers repair-loop R13.4."""
    env = _Env(promote_papers=1)
    env.recipes.upsert_shipped([_library("shipped-1")])
    env.run(attempts=[_attempt(source=FixSource.RECIPE, recipe_id="shipped-1")])
    recipe = env.recipes.get("shipped-1")
    assert recipe is not None and recipe.status is RecipeStatus.LIBRARY


def test_a_confidential_run_does_not_promote() -> None:
    """Covers repair-loop R13.4, R13.5."""
    env = _Env(promote_papers=1)
    env.recipes.create_candidate(_candidate("cand-1", count=2))
    env.run(
        attempts=[_attempt(source=FixSource.RECIPE, recipe_id="cand-1")],
        confidential=True,
    )
    assert env.recipes.get("cand-1") == _candidate("cand-1", count=2)


# -- failure handling ------------------------------------------------------------------------


class _BrokenStore(MemoryRepairStore):
    """A repair store whose attempts cannot be read."""

    def attempts(self, run_id: str) -> Sequence[Attempt]:
        raise ConnectionError("database down")


def _broken_env() -> tuple[_Env, _BrokenStore]:
    env = _Env()
    store = _BrokenStore()
    env.deps = LearningDeps(store, env.recipes, PayloadJobVerdicts(), RepairSettings())
    env.handler = make_run_recipe_learning(env.deps)
    return env, store


def test_an_exception_on_the_final_attempt_records_failed() -> None:
    """Covers repair-loop R13.8."""
    env, store = _broken_env()
    result = env.handler(_ctx(_payload(final_attempt=True)))
    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert result.details == {"error": "ConnectionError"}
    assert store.learning_state("run-1") is LearningState.FAILED


def test_an_exception_before_the_final_attempt_records_nothing() -> None:
    """Covers repair-loop R13.8."""
    env, store = _broken_env()
    result = env.handler(_ctx(_payload(final_attempt=False)))
    assert result.outcome == "failed"
    assert result.error_class is ErrorClass.INFRASTRUCTURE
    assert store.learning_state("run-1") is None


def test_a_bad_payload_on_the_final_attempt_fails_the_job_terminally() -> None:
    """Covers repair-loop R13.8, R13.11."""
    env = _Env()
    payload = _payload(final_attempt=True)
    del payload["paper_id"]
    result = env.handler(_ctx(payload))
    assert result.outcome == "failed"
    assert env.store.learning_state("run-1") is LearningState.FAILED
    assert env.recipes.uses == ()


def test_a_bad_payload_before_the_final_attempt_records_nothing() -> None:
    """Covers repair-loop R13.8, R13.11."""
    env = _Env()
    result = env.handler(_ctx({}))
    assert result.outcome == "failed"
    assert env.store.learning_state("run-1") is None


def test_a_failure_while_recording_failed_still_returns_failed() -> None:
    """Covers repair-loop R13.8."""

    class _Worse(_BrokenStore):
        def set_learning_state(self, run_id: str, state: LearningState) -> None:
            raise ConnectionError("still down")

    env = _Env()
    env.deps = LearningDeps(_Worse(), env.recipes, PayloadJobVerdicts(), RepairSettings())
    env.handler = make_run_recipe_learning(env.deps)
    result = env.handler(_ctx(_payload(final_attempt=True)))
    assert result.outcome == "failed"


def test_a_fake_verdict_source_works_in_place_of_the_payload() -> None:
    """Covers repair-loop R13.11."""
    verdicts = FakeJobVerdicts(
        default=RunClosure("run-1", "paper-1", False, True, confidential=False)
    )
    env = _Env()
    env.deps = LearningDeps(env.store, env.recipes, verdicts, RepairSettings())
    env.handler = make_run_recipe_learning(env.deps)
    env.store.add_attempt(_attempt())
    assert env.handler(_ctx({})).outcome == DONE
    assert len(env.recipes.lookup(SIG)) == 1


class _FlakyRecipes(MemoryRecipeStore):
    """A recipe store whose first ``record_use`` fails."""

    def __init__(self) -> None:
        super().__init__()
        self.failures = 1

    def record_use(self, use: RecipeUse) -> None:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("dropped")
        super().record_use(use)


def test_a_candidate_left_uncounted_by_a_failed_job_is_counted_on_the_retry() -> None:
    """Covers repair-loop R13.1, R13.8."""
    env = _Env()
    flaky = _FlakyRecipes()
    env.recipes = flaky
    env.deps = LearningDeps(env.store, flaky, PayloadJobVerdicts(), RepairSettings())
    env.handler = make_run_recipe_learning(env.deps)
    first = env.run(attempts=[_attempt()])
    assert first.outcome == "failed"
    assert env.store.learning_state("run-1") is None
    assert _only_recipe(env).verified_count == 0
    second = env.run()
    assert second.outcome == DONE
    assert _only_recipe(env).verified_count == 1
    assert len(flaky.uses) == 1


# -- boundaries --------------------------------------------------------------------------------


def test_the_module_keeps_to_the_repairer_boundaries() -> None:
    """Covers repair-loop R13.7."""
    text = SRC.read_text(encoding="utf-8")
    for forbidden in ("claims", "claim_results", "paper_texts"):
        assert forbidden not in text
    imported: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    banned = ("verifier", "link_pulse", "reports", "scheduler", "code_pulse", "openai", "git")
    for module in imported:
        assert not any(part in banned for part in module.split("."))

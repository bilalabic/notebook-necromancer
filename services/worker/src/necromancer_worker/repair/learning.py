"""The ``recipe_learning`` job: candidates, counting and promotion. Covers repair-loop R13.1-R13.9,
R13.11.

The job runs once per closed run (``ctx.stage`` is ``reported``). It is the only code that creates,
counts or promotes a recipe (R13.7). It reads what it needs to know about the run from
``JobVerdicts`` (the job payload and the context, never a database) and the run's attempts from
the repair store, whose ``fix_status`` the verifier may have changed to ``rejected_target_constant``
in the meantime. A run that never reached ``verifying`` and a confidential run change no recipe
and only record that the job ran (R13.5, R13.9).

Every working fix of a run does one of two things:

* a model fix whose signature has no recipe becomes a ``candidate`` with ``verified_count`` 1,
  unless its fields hold a paper-specific value: a numeric literal other than a package version
  specifier, or a URL, path or file name from the run's working copy (R13.1, R13.2);
* a recipe fix gets one counted ``recipe_uses`` row, which raises ``verified_count`` by one
  (R13.3).

A candidate that has worked on ``REPAIR_PROMOTE_PAPERS`` distinct papers becomes ``proposed``.
The engine never sets ``library`` (R13.4).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final

from packaging.requirements import InvalidRequirement, Requirement

from necromancer_worker.core.ids import stable_key
from necromancer_worker.core.stage import ErrorClass, JsonValue, StageContext, StageResult
from necromancer_worker.repair.ports import JobVerdicts, RecipeStore, RepairStore
from necromancer_worker.repair.settings import RepairSettings
from necromancer_worker.repair.types import (
    Attempt,
    FixSource,
    FixStatus,
    LearningState,
    Recipe,
    RecipeOrigin,
    RecipeStatus,
    RecipeUse,
    RunClosure,
    Signature,
)

DONE: Final[str] = "done"
PAPER_SPECIFIC: Final[str] = "paper-specific value"
NO_PATTERN: Final[str] = "no single before/after pattern"

_CELL_ORDER_SUFFIX: Final[str] = " (cell order)"
_DEV_NULL: Final[str] = "/dev/null"

# A digit that does not continue an identifier: a numeric literal (``1``, ``.5``, ``0x1F``).
# ``float64`` and ``py3dtiles`` hold no literal.
_NUMBER: Final[re.Pattern[str]] = re.compile(r"(?<!\w)\d")
_URL: Final[re.Pattern[str]] = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|\bwww\.", re.IGNORECASE)
_STRING: Final[re.Pattern[str]] = re.compile(r"""(['"])(.*?)\1""")
# The contents of a string literal that name a path or a file: a separator, a leading ``~``, or a
# file extension.
_PATHISH_STRING: Final[re.Pattern[str]] = re.compile(r"[\\/]|^~|\.[A-Za-z0-9]{1,5}$")
# A path outside a string: absolute, home, relative, or with a drive letter.
_PATH_START: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s(\[{=,:])(?:~|\.{1,2}|[A-Za-z]:)?[\\/]+[\w.-]"
)
_INSTALL: Final[re.Pattern[str]] = re.compile(
    r"^\s*[!%]?\s*(?:python[0-9.]*\s+-m\s+)?(?:pip[0-9.]*|conda|mamba|uv\s+pip)\s+install\b",
    re.IGNORECASE,
)
_DEPENDENCY_FILE: Final[re.Pattern[str]] = re.compile(
    r"^(?:requirements[\w.-]*\.txt|environment\.ya?ml|pyproject\.toml)$", re.IGNORECASE
)
_HUNK: Final[re.Pattern[str]] = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


class JobPayloadError(ValueError):
    """A key of the ``recipe_learning`` payload is missing or has the wrong type (R13.11)."""


def _text(payload: Mapping[str, JsonValue], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise JobPayloadError(f"payload key {key!r} must be a non-empty string")
    return value


def _flag(payload: Mapping[str, JsonValue], key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise JobPayloadError(f"payload key {key!r} must be a boolean")
    return value


class PayloadJobVerdicts:
    """``JobVerdicts`` over the job payload that scheduler-events writes; it needs no database.

    The run is confidential when the payload or the context says so (R13.11). A missing or
    mistyped key raises ``JobPayloadError``, so the job fails instead of guessing.
    """

    def run_closure(self, ctx: StageContext) -> RunClosure:
        """Return the closure of the run named by ``ctx.payload``."""
        payload = ctx.payload
        return RunClosure(
            run_id=_text(payload, "run_id"),
            paper_id=_text(payload, "paper_id"),
            final_attempt=_flag(payload, "final_attempt"),
            reached_verifying=_flag(payload, "reached_verifying"),
            confidential=_flag(payload, "confidential") or ctx.confidential,
        )


# -- the paper-value filter (R13.2) -----------------------------------------------------------


def _requirement_name(token: str) -> str | None:
    """The package name of one requirement token, or ``None`` when it is not a requirement."""
    try:
        requirement = Requirement(token.strip("\"',"))
    except InvalidRequirement:
        return None
    extras = f"[{','.join(sorted(requirement.extras))}]" if requirement.extras else ""
    return requirement.name + extras


def _without_specifiers(text: str, dependency_lines: Collection[str]) -> str:
    """Return ``text`` with the version specifiers of requirement lines removed.

    A requirement line is a line of a dependency file (``dependency_lines``) or the packages of a
    ``pip install`` style command. Anywhere else a version-like ``<5`` is a comparison with a
    number and stays in the text.
    """
    kept: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        install = _INSTALL.match(stripped)
        if install is not None:
            tokens = [t for t in stripped[install.end() :].split() if not t.startswith("-")]
            names = [_requirement_name(token) for token in tokens]
            kept.append(stripped if None in names else " ".join(n for n in names if n))
        elif stripped in dependency_lines:
            name = _requirement_name(stripped)
            kept.append(line if name is None else name)
        else:
            kept.append(line)
    return "\n".join(kept)


def _names_file(text: str, names: Collection[str]) -> bool:
    return any(
        re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text) is not None for name in names
    )


def _names_path(text: str) -> bool:
    if _PATH_START.search(text):
        return True
    return any(_PATHISH_STRING.search(match.group(2)) for match in _STRING.finditer(text))


def paper_specific(
    texts: Collection[str],
    *,
    working_copy_names: Collection[str] = (),
    dependency_lines: Collection[str] = (),
) -> bool:
    """True when a text holds a value that belongs to a paper (R13.2).

    That is a URL, a path, a name of a file of the working copy (``working_copy_names``), or a
    numeric literal other than the version specifier of a requirement. Requirement lines are the
    lines of ``dependency_lines`` and the packages of ``pip install`` commands; package names are
    not checked for digits.
    """
    for text in texts:
        if _URL.search(text) or _names_file(text, working_copy_names):
            return True
        plain = _without_specifiers(text, dependency_lines)
        if _names_path(plain) or _NUMBER.search(plain):
            return True
    return False


# -- reading the stored diff of an attempt ----------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Pattern:
    """The before/after pattern of one attempt and the names the diff mentions."""

    before: str | None
    after: str | None
    names: frozenset[str]
    dependency_lines: frozenset[str]


@dataclass(slots=True)
class _Section:
    path: str
    cell_order: bool
    dependency: bool
    hunks: list[tuple[list[str], list[str]]]


def _clean_path(raw: str) -> str | None:
    name = raw.split("\t", 1)[0]
    if name == _DEV_NULL:
        return None
    return name[2:] if name[:2] in ("a/", "b/") else name


def _sections(diff: str) -> list[_Section]:
    """Parse a unified diff by its hunk header counts, so a removed line that starts with
    ``--`` is never read as a file header."""
    lines = diff.split("\n")
    sections: list[_Section] = []
    old_path: str | None = None
    index = 0
    while index < len(lines):
        line = lines[index]
        if (
            line.startswith("--- ")
            and index + 1 < len(lines)
            and lines[index + 1].startswith("+++ ")
        ):
            old_path = _clean_path(line[4:])
            new_path = _clean_path(lines[index + 1][4:])
            full = new_path or old_path or ""
            order = full.endswith(_CELL_ORDER_SUFFIX)
            path = full.removesuffix(_CELL_ORDER_SUFFIX)
            base = PurePosixPath(path.split("#", 1)[0]).name
            sections.append(_Section(path, order, bool(_DEPENDENCY_FILE.match(base)), []))
            index += 2
            continue
        hunk = _HUNK.match(line)
        if hunk is not None and sections:
            old_left = int(hunk.group(1)) if hunk.group(1) is not None else 1
            new_left = int(hunk.group(2)) if hunk.group(2) is not None else 1
            removed: list[str] = []
            added: list[str] = []
            index += 1
            while index < len(lines) and (old_left > 0 or new_left > 0 or lines[index][:1] == "\\"):
                body = lines[index]
                if body.startswith("-"):
                    removed.append(body[1:])
                    old_left -= 1
                elif body.startswith("+"):
                    added.append(body[1:])
                    new_left -= 1
                elif body.startswith("\\"):
                    pass
                else:
                    old_left -= 1
                    new_left -= 1
                index += 1
            sections[-1].hunks.append((removed, added))
            continue
        index += 1
    return sections


def _names_of(path: str) -> set[str]:
    file_part, _, cell_id = path.partition("#")
    names = {file_part, PurePosixPath(file_part).name, cell_id}
    return {name for name in names if len(name) > 1}


def _trim(lines: list[str]) -> str:
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    while lines and not lines[0].strip():
        lines = lines[1:]
    return "\n".join(lines)


def _pattern_from_diff(diff: str, package: str) -> _Pattern | str:
    """Return the before/after pattern of a stored diff, or the reason it has none.

    A pattern needs one file or cell, and one hunk unless the file is a dependency file. Removed
    lines are the ``before`` text and added lines the ``after`` text; an insertion has no
    ``before`` and a deletion has an empty ``after``.
    """
    sections = _sections(diff)
    names: set[str] = set()
    for section in sections:
        names |= _names_of(section.path)
    names = {n for n in names if n.lower() != package.lower()}
    code = [s for s in sections if not s.cell_order]
    if len(code) != 1 or not code[0].hunks:
        return NO_PATTERN
    section = code[0]
    if len(section.hunks) > 1 and not section.dependency:
        return NO_PATTERN
    removed = [line for hunk in section.hunks for line in hunk[0]]
    added = [line for hunk in section.hunks for line in hunk[1]]
    before, after = _trim(removed), _trim(added)
    if not before and not after:
        return NO_PATTERN
    dependency_lines = (
        frozenset(line.strip() for line in removed + added) if section.dependency else frozenset()
    )
    return _Pattern(
        before=before or None,
        after=after,
        names=frozenset(names),
        dependency_lines=dependency_lines,
    )


# -- the job ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LearningDeps:
    """What ``run_recipe_learning`` needs: the repairer's stores, the payload reader, limits."""

    store: RepairStore
    recipes: RecipeStore
    verdicts: JobVerdicts
    settings: RepairSettings


def candidate_id(signature: Signature, kind: str) -> str:
    """The recipe ID of the candidate for a signature: a slug, fixed by the signature."""
    digest = stable_key(signature.exception, signature.message, signature.package)
    return f"learned-{kind}-{digest[:12]}"


@dataclass(slots=True)
class _Report:
    created: list[str]
    counted: list[str]
    promoted: list[str]
    rejected: list[dict[str, JsonValue]]

    def details(self, run_id: str) -> dict[str, JsonValue]:
        return {
            "run_id": run_id,
            "candidates_created": list(self.created),
            "uses_counted": list(self.counted),
            "promoted": list(self.promoted),
            "rejected": list(self.rejected),
        }


class _Learner:
    def __init__(self, deps: LearningDeps, closure: RunClosure, logger: logging.Logger) -> None:
        self._deps = deps
        self._closure = closure
        self._log = logger
        self.report = _Report([], [], [], [])

    def run(self) -> None:
        working = [
            a
            for a in self._deps.store.attempts(self._closure.run_id)
            if a.fix_status is FixStatus.WORKS_IN_SANDBOX
        ]
        counted: set[str] = set()
        by_signature: dict[Signature, Attempt] = {}
        for attempt in working:
            if attempt.source is FixSource.RECIPE and attempt.recipe_id:
                if attempt.recipe_id not in counted:
                    counted.add(attempt.recipe_id)
                    self._count_recipe(attempt.recipe_id)
            elif attempt.source is FixSource.MODEL:
                best = by_signature.get(attempt.signature)
                if best is None or attempt.changed_lines < best.changed_lines:
                    by_signature[attempt.signature] = attempt
        for attempt in by_signature.values():
            self._learn_model_fix(attempt)

    def _use(self, recipe_id: str) -> None:
        closure = self._closure
        self._deps.recipes.record_use(
            RecipeUse(
                recipe_id=recipe_id,
                run_id=closure.run_id,
                paper_id=closure.paper_id,
                result=FixStatus.WORKS_IN_SANDBOX,
                counted=True,
            )
        )
        self.report.counted.append(recipe_id)

    def _count_recipe(self, recipe_id: str) -> None:
        if self._deps.recipes.get(recipe_id) is None:
            self._log.warning("recipe_learning: attempt names an unknown recipe %s", recipe_id)
            return
        self._use(recipe_id)
        self._promote_if_due(recipe_id)

    def _promote_if_due(self, recipe_id: str) -> None:
        recipes = self._deps.recipes
        recipe = recipes.get(recipe_id)
        if recipe is None or recipe.status is not RecipeStatus.CANDIDATE:
            return
        closure = self._closure
        papers = recipes.count_verified(recipe_id, closure.run_id, closure.paper_id)
        if papers >= self._deps.settings.promote_papers:
            recipes.set_status(recipe_id, RecipeStatus.PROPOSED)
            self.report.promoted.append(recipe_id)

    def _reject(self, attempt: Attempt, reason: str) -> None:
        self._log.info("recipe_learning: no candidate from attempt %s: %s", attempt.id, reason)
        self.report.rejected.append({"attempt_id": attempt.id or "", "reason": reason})

    def _learn_model_fix(self, attempt: Attempt) -> None:
        recipes = self._deps.recipes
        signature = attempt.signature
        recipe_id = candidate_id(signature, attempt.fix_kind.value)
        existing = recipes.lookup(signature)
        if existing:
            # A candidate this job created and never counted (the job stopped between the two
            # writes) gets its use now; any other recipe already covers the signature.
            first = existing[0]
            if (
                first.id == recipe_id
                and first.origin is RecipeOrigin.LEARNED
                and first.status is RecipeStatus.CANDIDATE
                and first.verified_count == 0
            ):
                self._use(recipe_id)
                self._promote_if_due(recipe_id)
            return
        pattern = _pattern_from_diff(attempt.diff, signature.package)
        if isinstance(pattern, str):
            self._reject(attempt, pattern)
            return
        description = f"Learned {attempt.fix_kind.value} fix for {signature.exception}"
        texts = [signature.message, description, pattern.before or "", pattern.after or ""]
        if paper_specific(
            texts,
            working_copy_names=pattern.names,
            dependency_lines=pattern.dependency_lines,
        ):
            self._reject(attempt, PAPER_SPECIFIC)
            return
        recipes.create_candidate(
            Recipe(
                id=recipe_id,
                signature=signature,
                kind=attempt.fix_kind,
                description=description,
                status=RecipeStatus.CANDIDATE,
                verified_count=0,
                before=pattern.before,
                after=pattern.after,
                origin=RecipeOrigin.LEARNED,
            )
        )
        self.report.created.append(recipe_id)
        # The counted use raises ``verified_count`` from 0 to 1 and lets later runs on other
        # papers count this paper once.
        self._use(recipe_id)
        self._promote_if_due(recipe_id)


def make_run_recipe_learning(deps: LearningDeps) -> Callable[[StageContext], StageResult]:
    """Return the ``recipe_learning`` job handler bound to ``deps`` (R13)."""

    def run_recipe_learning(ctx: StageContext) -> StageResult:
        closure: RunClosure | None = None
        try:
            closure = deps.verdicts.run_closure(ctx)
            if closure.confidential or not closure.reached_verifying:
                deps.store.set_learning_state(closure.run_id, LearningState.DONE)
                return StageResult(DONE, details={"run_id": closure.run_id, "changed": False})
            learner = _Learner(deps, closure, ctx.logger)
            learner.run()
            deps.store.set_learning_state(closure.run_id, LearningState.DONE)
            return StageResult(DONE, details=learner.report.details(closure.run_id))
        except Exception as exc:
            return _failed(deps, ctx, closure, exc)

    return run_recipe_learning


def _failed(
    deps: LearningDeps, ctx: StageContext, closure: RunClosure | None, exc: Exception
) -> StageResult:
    """Record ``failed`` only on the final attempt; either way report ``failed`` (R13.8)."""
    ctx.logger.error("recipe_learning failed: %s", type(exc).__name__, exc_info=True)
    if closure is not None:
        final, run_id = closure.final_attempt, closure.run_id
    else:
        final, run_id = ctx.payload.get("final_attempt") is True, ctx.run_id
    if final and run_id:
        try:
            deps.store.set_learning_state(run_id, LearningState.FAILED)
        except Exception as recording:
            ctx.logger.error(
                "recipe_learning could not record failed: %s", type(recording).__name__
            )
    return StageResult("failed", ErrorClass.INFRASTRUCTURE, details={"error": type(exc).__name__})

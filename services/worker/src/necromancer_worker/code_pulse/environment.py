"""Install chain and environment cache (code-pulse R9, R10, R19.4, R19.7).

Chain: compile with the cutoff, verify every pin against the index, hash the lock, look the
hash up in the cache, claim the build, create the ``/env`` venv with the paper's Python,
install the lock, install the engine packages. The first successful step names the install
path: pinned to the publication date, else unpinned, else an environment error. A dependency
list changed by the repairer runs the same chain and records ``repaired``.

Environments built by confidential runs are stored under a salted key, saved with
``confidential=True`` and never returned by lookups. Confidential runs may reuse
non-confidential environments.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from necromancer_worker.code_pulse.ports import CodePulseStore, PackageIndex
from necromancer_worker.code_pulse.sandbox.runner import InstallRequest, InstallResult
from necromancer_worker.code_pulse.sandbox.spec import RunMounts
from necromancer_worker.code_pulse.timemachine import (
    ERROR_ENVIRONMENT,
    ERROR_NETWORK,
    LOCK_OUTPUT_PATH,
    Pin,
    compile_command,
    install_command,
    lock_hash,
    parse_lock,
    venv_command,
    verify_cutoff,
)
from necromancer_worker.code_pulse.types import EnvironmentRecord, InstallPath

logger = logging.getLogger(__name__)

ERROR_INFRASTRUCTURE = "infrastructure"
DEFER_SECONDS = 30
STATUS_BUILDING = "building"
STATUS_READY = "ready"
STATUS_FAILED = "failed"
REQUIREMENTS_NAME = "requirements.in"
ENGINE_NAME = "engine.txt"
LOCK_NAME = "lock.txt"
DEFAULT_ENGINE_PACKAGES = ("ipykernel",)
LEVEL3_ENGINE_PACKAGES = ("ipykernel", "dill")


class _Clock(Protocol):
    def now(self) -> datetime: ...


class _Blob(Protocol):
    def put(self, key: str, data: bytes) -> object: ...


class _Runner(Protocol):
    def run_install(self, req: InstallRequest) -> InstallResult: ...


class EnvContext(Protocol):
    """The part of the stage context the builder uses."""

    @property
    def run_id(self) -> str: ...

    @property
    def confidential(self) -> bool: ...

    @property
    def clock(self) -> _Clock: ...

    @property
    def blob(self) -> _Blob: ...


@dataclass(frozen=True, slots=True)
class EnvPlan:
    """Everything one environment build needs.

    `out_dir` is the worker-side path of the install container's ``/out``; the worker writes
    the requirements and engine package lists there and reads the compiled lock from it.
    `envs_root` is the worker-side mount of the ``necro_envs`` volume. The builder creates the
    environment's directory there before the install container mounts it, because Docker
    refuses a volume subpath that does not exist. `None` skips that step.
    `python` is the paper's Python version; the chain creates ``/env`` with it.
    """

    image: str
    python: str
    python_path: str
    platform: str
    requirements_text: str
    cutoff: date | None
    out_dir: Path
    mounts: RunMounts
    index_url: str = "https://pypi.org/simple"
    repaired: bool = False
    level3: bool = False
    envs_root: Path | None = None


@dataclass(frozen=True, slots=True)
class EnvOutcome:
    """Result of a build: `ready`, `deferred` (claim lost) or `failed`."""

    status: str
    env: EnvironmentRecord | None = None
    cache_hit: bool = False
    error_class: str | None = None
    install_log: str | None = None
    reason: str | None = None
    not_before: datetime | None = None


@dataclass(frozen=True, slots=True)
class EnvironmentInfo:
    """What the repairer may know about an environment. Never carries claim values."""

    python_version: str
    platform: str
    install_path: str | None
    packages: tuple[str, ...]
    engine_packages: tuple[str, ...]
    status: str
    install_log_excerpt: str | None


def environment_info(env: EnvironmentRecord, log_excerpt: str | None) -> EnvironmentInfo:
    """Summarise an environment record for the repair loop."""
    return EnvironmentInfo(
        python_version=env.python_version,
        platform=env.platform,
        install_path=env.install_path.value if env.install_path is not None else None,
        packages=env.packages,
        engine_packages=env.engine_packages,
        status=env.status,
        install_log_excerpt=log_excerpt,
    )


def _env_key(lock: str, ctx: EnvContext) -> str:
    """Cache key: the lock hash, salted per run for confidential builds."""
    if not ctx.confidential:
        return lock
    return hashlib.sha256(f"confidential:{ctx.run_id}:{lock}".encode()).hexdigest()


def _lookup(store: CodePulseStore, lock: str) -> EnvironmentRecord | None:
    """A cached environment; confidential ones are never offered."""
    found = store.find_environment(lock)
    if found is None or found.confidential:
        return None
    return found


@dataclass(frozen=True, slots=True)
class _Step:
    ok: bool
    error_class: str | None = None
    excerpt: str | None = None
    reason: str | None = None


def _run(
    runner: _Runner,
    ctx: EnvContext,
    plan: EnvPlan,
    name: str,
    cmd: list[str],
    env_key: str | None,
) -> InstallResult:
    mounts = RunMounts(
        workspace_subpath=plan.mounts.workspace_subpath,
        out_subpath=plan.mounts.out_subpath,
        env_subpath=env_key if env_key is not None else plan.mounts.env_subpath,
        data_subpath=None,
        env_read_only=False,
    )
    return runner.run_install(
        InstallRequest(run_id=ctx.run_id, name=name, image=plan.image, mounts=mounts, cmd=cmd)
    )


def _failure(result: InstallResult) -> _Step:
    return _Step(False, result.error_class or ERROR_ENVIRONMENT, result.log_excerpt)


def _format_pins(pins: list[Pin]) -> tuple[str, ...]:
    return tuple(f"{p.name}=={p.version}" for p in pins)


def _attempt(
    ctx: EnvContext,
    plan: EnvPlan,
    runner: _Runner,
    store: CodePulseStore,
    index: PackageIndex,
    cutoff: date | None,
    path: InstallPath,
) -> EnvOutcome:
    """One link of the chain: compile, verify, cache lookup, claim, install, save."""
    mode = "pinned" if cutoff is not None else "unpinned"
    plan.out_dir.mkdir(parents=True, exist_ok=True)
    (plan.out_dir / REQUIREMENTS_NAME).write_text(
        plan.requirements_text, encoding="utf-8", newline="\n"
    )
    compiled = _run(
        runner,
        ctx,
        plan,
        f"compile-{mode}",
        compile_command(cutoff, plan.python, f"/out/{REQUIREMENTS_NAME}", plan.index_url),
        None,
    )
    if not compiled.ok:
        return EnvOutcome(
            STATUS_FAILED,
            error_class=compiled.error_class or ERROR_ENVIRONMENT,
            install_log=compiled.log_excerpt,
            reason=f"compile_{mode}_failed",
        )
    lock_path = plan.out_dir / LOCK_NAME
    try:
        lock_text = lock_path.read_text(encoding="utf-8")
    except OSError:
        logger.warning("compiled lock file missing for %s", mode)
        return EnvOutcome(
            STATUS_FAILED,
            error_class=ERROR_ENVIRONMENT,
            install_log=compiled.log_excerpt,
            reason=f"compile_{mode}_no_lock",
        )
    pins = parse_lock(lock_text)
    if cutoff is not None:
        check = verify_cutoff(pins, cutoff, index)
        if not check.ok:
            return EnvOutcome(
                STATUS_FAILED,
                error_class=check.error_class or ERROR_ENVIRONMENT,
                install_log=compiled.log_excerpt,
                reason=check.reason,
            )
    lock = lock_hash(lock_text, plan.python, plan.platform)
    cached = _lookup(store, lock)
    if cached is not None and cached.status == STATUS_READY:
        logger.info("environment cache hit, no install")
        return EnvOutcome(STATUS_READY, env=cached, cache_hit=True)
    key = _env_key(lock, ctx)
    existing = store.find_environment(key)
    retry_failed = existing is not None and existing.status == STATUS_FAILED
    if not retry_failed and not store.claim_environment_build(key, ctx.run_id):
        return EnvOutcome(
            "deferred",
            reason="environment_build_claimed",
            not_before=ctx.clock.now() + timedelta(seconds=DEFER_SECONDS),
        )
    engine = LEVEL3_ENGINE_PACKAGES if plan.level3 else DEFAULT_ENGINE_PACKAGES
    engine_text = "\n".join(engine) + "\n"
    (plan.out_dir / ENGINE_NAME).write_text(engine_text, encoding="utf-8", newline="\n")
    if plan.envs_root is not None:
        (plan.envs_root / key).mkdir(parents=True, exist_ok=True)
    steps = (
        (f"venv-{mode}", venv_command(plan.python)),
        (
            f"install-{mode}",
            install_command(cutoff, plan.python_path, LOCK_OUTPUT_PATH, plan.index_url),
        ),
        (
            f"engine-{mode}",
            install_command(cutoff, plan.python_path, f"/out/{ENGINE_NAME}", plan.index_url),
        ),
    )
    ctx.blob.put(f"envs/{key}/{LOCK_NAME}", lock_text.encode("utf-8"))
    for name, cmd in steps:
        done = _run(runner, ctx, plan, name, cmd, key)
        if done.log_excerpt is not None:
            ctx.blob.put(f"envs/{key}/{name}.log", done.log_excerpt.encode("utf-8"))
        if not done.ok:
            step = _failure(done)
            failed = _record(key, plan, path, pins, engine, STATUS_FAILED, ctx.confidential)
            store.save_environment(failed)
            return EnvOutcome(
                STATUS_FAILED,
                env=failed,
                error_class=step.error_class,
                install_log=step.excerpt,
                reason=f"{name}_failed",
            )
    env = _record(key, plan, path, pins, engine, STATUS_READY, ctx.confidential)
    store.save_environment(env)
    return EnvOutcome(STATUS_READY, env=env)


def _record(
    key: str,
    plan: EnvPlan,
    path: InstallPath,
    pins: list[Pin],
    engine: tuple[str, ...],
    status: str,
    confidential: bool,
) -> EnvironmentRecord:
    return EnvironmentRecord(
        lock_hash=key,
        python_version=plan.python,
        platform=plan.platform,
        install_path=path,
        packages=_format_pins(pins),
        engine_packages=engine,
        lock_key=f"envs/{key}/{LOCK_NAME}",
        status=status,
        confidential=confidential,
    )


def build_environment(
    ctx: EnvContext,
    plan: EnvPlan,
    runner: _Runner,
    store: CodePulseStore,
    index: PackageIndex,
) -> EnvOutcome:
    """Run the install chain and return the environment, a deferral or the failure."""
    attempts: list[tuple[date | None, InstallPath]] = []
    if plan.cutoff is not None:
        attempts.append(
            (plan.cutoff, InstallPath.REPAIRED if plan.repaired else InstallPath.PINNED)
        )
    attempts.append((None, InstallPath.REPAIRED if plan.repaired else InstallPath.UNPINNED))
    last = EnvOutcome(STATUS_FAILED, error_class=ERROR_ENVIRONMENT, reason="no_attempt")
    last_env: EnvironmentRecord | None = None
    for cutoff, path in attempts:
        outcome = _attempt(ctx, plan, runner, store, index, cutoff, path)
        if outcome.status != STATUS_FAILED:
            if outcome.status == STATUS_READY and outcome.env is not None:
                store.update_code_run(ctx.run_id, lock_hash=outcome.env.lock_hash)
            return outcome
        if outcome.env is not None:
            last_env = outcome.env
        if outcome.error_class in (ERROR_INFRASTRUCTURE, ERROR_NETWORK):
            return outcome
        last = outcome
    if last_env is not None:
        store.update_code_run(ctx.run_id, lock_hash=last_env.lock_hash)
        if last.env is None:
            last = EnvOutcome(
                last.status,
                env=last_env,
                cache_hit=last.cache_hit,
                error_class=last.error_class,
                install_log=last.install_log,
                reason=last.reason,
                not_before=last.not_before,
            )
    return last

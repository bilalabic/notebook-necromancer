"""Tests for the install chain and the environment cache."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from necromancer_worker.code_pulse.environment import (
    EnvPlan,
    build_environment,
    environment_info,
)
from necromancer_worker.code_pulse.sandbox.runner import InstallRequest, InstallResult
from necromancer_worker.code_pulse.sandbox.spec import RunMounts
from necromancer_worker.code_pulse.testing import (
    FakeCodePulseStore,
    FakePackageIndex,
    FakeSandboxRunner,
)
from necromancer_worker.code_pulse.timemachine import lock_hash
from necromancer_worker.code_pulse.types import EnvironmentRecord, InstallPath

LOCK = "alpha==1.0\nbeta==2.0\n"
CUTOFF = date(2020, 1, 1)
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class _Clock:
    def now(self) -> datetime:
        return NOW


@dataclass
class _Blob:
    items: dict[str, bytes] = field(default_factory=dict)

    def put(self, key: str, data: bytes) -> None:
        self.items[key] = data


@dataclass
class _Ctx:
    run_id: str = "run-1"
    confidential: bool = False
    clock: _Clock = field(default_factory=_Clock)
    blob: _Blob = field(default_factory=_Blob)


def _index(upload_year: int = 2019) -> FakePackageIndex:
    when = datetime(upload_year, 6, 1, tzinfo=UTC)
    return FakePackageIndex({"alpha": {"1.0": when}, "beta": {"2.0": when}})


def _plan(tmp_path: Path, **kw: object) -> EnvPlan:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    (out / "lock.txt").write_text(LOCK, encoding="utf-8")
    base = EnvPlan(
        image="notebook-necromancer/sandbox:py39",
        python="3.9",
        python_path="/env/bin/python",
        platform="linux/amd64",
        requirements_text="alpha\nbeta\n",
        cutoff=CUTOFF,
        out_dir=out,
        mounts=RunMounts(workspace_subpath="r/ws", out_subpath="r/out"),
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def _ready(key: str, confidential: bool = False) -> EnvironmentRecord:
    return EnvironmentRecord(
        key, "3.9", "linux/amd64", InstallPath.PINNED, ("alpha==1.0",), ("ipykernel",),
        f"envs/{key}/lock.txt", "ready", confidential,
    )  # fmt: skip


def _fail(excerpt: str = "boom") -> InstallResult:
    return InstallResult(False, 1, "environment", None, "k", excerpt)


def _ok() -> InstallResult:
    return InstallResult(True, 0, None, None, "k", "fine")


def test_pinned_chain_records_pinned_path(tmp_path: Path) -> None:
    """Covers code-pulse R9.1, R9.6, R10.4, R10.5."""
    ctx, runner, store = _Ctx(), FakeSandboxRunner(), FakeCodePulseStore()
    out = build_environment(ctx, _plan(tmp_path), runner, store, _index())
    assert out.status == "ready" and out.env is not None
    assert out.env.install_path is InstallPath.PINNED
    assert len(runner.install_requests) == 4
    assert "--exclude-newer" in runner.install_requests[0].cmd  # type: ignore[operator]
    key = lock_hash(LOCK, "3.9", "linux/amd64")
    assert store.find_environment(key) == out.env
    assert store.code_run("run-1").lock_hash == key
    assert out.env.packages == ("alpha==1.0", "beta==2.0")
    assert out.env.engine_packages == ("ipykernel",)
    assert ctx.blob.items[f"envs/{key}/lock.txt"] == LOCK.encode()
    assert f"envs/{key}/install-pinned.log" in ctx.blob.items


def test_chain_creates_the_env_venv_with_the_paper_python_before_installing(
    tmp_path: Path,
) -> None:
    """Covers code-pulse R9.1, R9.5: /env exists, made with the paper's Python, before installs."""
    runner = FakeSandboxRunner()
    out = build_environment(_Ctx(), _plan(tmp_path), runner, FakeCodePulseStore(), _index())
    assert out.env is not None
    requests = runner.install_requests
    assert [r.name for r in requests] == [
        "compile-pinned",
        "venv-pinned",
        "install-pinned",
        "engine-pinned",
    ]
    compile_cmd, venv_cmd, install_cmd, engine_cmd = (list(r.cmd or ()) for r in requests)
    assert venv_cmd[:4] == ["uv", "venv", "--python", "3.9"]
    assert "--python-preference" in venv_cmd and "only-managed" in venv_cmd
    assert venv_cmd[-1] == "/env"
    # Compile has no /env mount, so it asks for the version; the installs use the venv.
    assert compile_cmd[compile_cmd.index("--python") + 1] == "3.9"
    for cmd in (install_cmd, engine_cmd):
        assert cmd[cmd.index("--python") + 1] == "/env/bin/python"
    key = out.env.lock_hash
    assert requests[0].mounts.env_subpath is None
    for request in requests[1:]:
        assert request.mounts.env_subpath == key and not request.mounts.env_read_only
    # ipykernel is an engine package, installed into /env by the last step.
    assert out.env.engine_packages == ("ipykernel",)
    assert "ipykernel" in (tmp_path / "out" / "engine.txt").read_text(encoding="utf-8")


def test_venv_failure_is_an_environment_failure_with_its_log(tmp_path: Path) -> None:
    """Covers code-pulse R9.3, R9.5."""
    runner = FakeSandboxRunner(install_results=[_ok(), _fail("no python 3.9")])
    store = FakeCodePulseStore()
    ctx = _Ctx()
    out = build_environment(ctx, _plan(tmp_path, cutoff=None), runner, store, _index())
    assert out.status == "failed" and out.error_class == "environment"
    assert out.reason == "venv-unpinned_failed"
    assert out.install_log == "no python 3.9"
    assert [r.name for r in runner.install_requests] == ["compile-unpinned", "venv-unpinned"]
    key = lock_hash(LOCK, "3.9", "linux/amd64")
    saved = store.find_environment(key)
    assert saved is not None and saved.status == "failed"


class _DirCheckingRunner(FakeSandboxRunner):
    """Records whether the environment directory existed when each install container ran."""

    def __init__(self, envs_root: Path) -> None:
        super().__init__()
        self.envs_root = envs_root
        self.existed: dict[str, bool] = {}

    def run_install(self, req: InstallRequest) -> InstallResult:
        if req.mounts.env_subpath is not None:
            self.existed[req.name] = (self.envs_root / req.mounts.env_subpath).is_dir()
        return super().run_install(req)


def test_environment_directory_exists_before_any_container_mounts_it(tmp_path: Path) -> None:
    """Covers code-pulse R9.7: Docker refuses a volume subpath that does not exist."""
    envs = tmp_path / "envs"
    envs.mkdir()
    runner = _DirCheckingRunner(envs)
    out = build_environment(
        _Ctx(), _plan(tmp_path, envs_root=envs), runner, FakeCodePulseStore(), _index()
    )
    assert out.env is not None
    assert runner.existed == {"venv-pinned": True, "install-pinned": True, "engine-pinned": True}
    assert (envs / out.env.lock_hash).is_dir()


def test_confidential_environment_directory_uses_the_salted_key(tmp_path: Path) -> None:
    """Covers code-pulse R19.4: the directory follows the stored key, not the plain lock hash."""
    envs = tmp_path / "envs"
    envs.mkdir()
    out = build_environment(
        _Ctx("run-c", True),
        _plan(tmp_path, envs_root=envs),
        FakeSandboxRunner(),
        FakeCodePulseStore(),
        _index(),
    )
    assert out.env is not None
    assert [p.name for p in envs.iterdir()] == [out.env.lock_hash]
    assert out.env.lock_hash != lock_hash(LOCK, "3.9", "linux/amd64")


def test_cache_hit_creates_no_directory(tmp_path: Path) -> None:
    """Covers code-pulse R10.1."""
    envs = tmp_path / "envs"
    envs.mkdir()
    store = FakeCodePulseStore()
    store.save_environment(_ready(lock_hash(LOCK, "3.9", "linux/amd64")))
    out = build_environment(
        _Ctx(), _plan(tmp_path, envs_root=envs), FakeSandboxRunner(), store, _index()
    )
    assert out.cache_hit and list(envs.iterdir()) == []


def test_level3_adds_dill_as_engine_package(tmp_path: Path) -> None:
    """Covers code-pulse R9.5."""
    out = build_environment(
        _Ctx(), _plan(tmp_path, level3=True), FakeSandboxRunner(), FakeCodePulseStore(), _index()
    )
    assert out.env is not None and out.env.engine_packages == ("ipykernel", "dill")
    assert not set(out.env.engine_packages) & set(out.env.packages)


def test_cached_lock_hash_causes_no_install(tmp_path: Path) -> None:
    """Covers code-pulse R10.1."""
    runner, store = FakeSandboxRunner(), FakeCodePulseStore()
    key = lock_hash(LOCK, "3.9", "linux/amd64")
    store.save_environment(_ready(key))
    out = build_environment(_Ctx(), _plan(tmp_path), runner, store, _index())
    assert out.cache_hit and out.status == "ready"
    assert len(runner.install_requests) == 1  # the compile only
    assert runner.install_requests[0].name == "compile-pinned"


def test_lost_claim_defers_for_thirty_seconds(tmp_path: Path) -> None:
    """Covers code-pulse R10.3."""
    runner, store = FakeSandboxRunner(), FakeCodePulseStore()
    store.claim_environment_build(lock_hash(LOCK, "3.9", "linux/amd64"), "other-run")
    out = build_environment(_Ctx(), _plan(tmp_path), runner, store, _index())
    assert out.status == "deferred"
    assert out.not_before == NOW + timedelta(seconds=30)
    assert len(runner.install_requests) == 1


def test_pin_after_cutoff_falls_back_to_unpinned(tmp_path: Path) -> None:
    """Covers code-pulse R9.2."""
    runner, store = FakeSandboxRunner(), FakeCodePulseStore()
    out = build_environment(_Ctx(), _plan(tmp_path), runner, store, _index(upload_year=2021))
    assert out.env is not None and out.env.install_path is InstallPath.UNPINNED
    assert "--exclude-newer" not in runner.install_requests[-1].cmd  # type: ignore[operator]


def test_pinned_install_failure_falls_back_to_unpinned(tmp_path: Path) -> None:
    """Covers code-pulse R9.2."""
    runner = FakeSandboxRunner(install_results=[_ok(), _ok(), _fail()])  # compile, venv, install
    out = build_environment(_Ctx(), _plan(tmp_path), runner, FakeCodePulseStore(), _index())
    assert out.env is not None and out.env.install_path is InstallPath.UNPINNED


def test_all_steps_fail_gives_environment_error_with_log(tmp_path: Path) -> None:
    """Covers code-pulse R9.3."""
    runner = FakeSandboxRunner(
        install_results=[_ok(), _ok(), _fail("pinned"), _ok(), _ok(), _fail("last log")]
    )
    store = FakeCodePulseStore()
    out = build_environment(_Ctx(), _plan(tmp_path), runner, store, _index())
    assert out.status == "failed" and out.error_class == "environment"
    assert out.install_log == "last log"
    key = lock_hash(LOCK, "3.9", "linux/amd64")
    assert out.env is not None and out.env.lock_hash == key and out.env.status == "failed"
    assert store.code_run("run-1").lock_hash == key


def test_rerun_reusing_failed_lock_hash_records_lock_hash_on_second_run(tmp_path: Path) -> None:
    """Covers code-pulse R9.3, R10.4: a rerun against a failed lock_hash records its lock_hash."""
    store = FakeCodePulseStore()
    key = lock_hash(LOCK, "3.9", "linux/amd64")

    first_runner = FakeSandboxRunner(install_results=[_ok(), _ok(), _fail("first boom")])
    first = build_environment(
        _Ctx("run-1"), _plan(tmp_path, cutoff=None), first_runner, store, _index()
    )
    assert first.status == "failed" and first.error_class == "environment"
    assert store.code_run("run-1").lock_hash == key

    # Second run sees the existing failed environment (skips claim) and fails again.
    second_runner = FakeSandboxRunner(install_results=[_ok(), _ok(), _fail("second boom")])
    second = build_environment(
        _Ctx("run-2"), _plan(tmp_path, cutoff=None), second_runner, store, _index()
    )
    assert second.status == "failed" and second.error_class == "environment"
    assert second.env is not None and second.env.lock_hash == key
    assert store.code_run("run-2").lock_hash == key


def test_failed_pinned_install_followed_by_unpinned_compile_error_keeps_lock_hash(
    tmp_path: Path,
) -> None:
    """Covers code-pulse R9.3: lock_hash from an earlier failed install is still persisted."""
    store = FakeCodePulseStore()
    key = lock_hash(LOCK, "3.9", "linux/amd64")
    runner = FakeSandboxRunner(
        install_results=[_ok(), _ok(), _fail("pinned install"), _fail("unpinned compile")]
    )
    out = build_environment(_Ctx("run-1"), _plan(tmp_path), runner, store, _index())
    assert out.status == "failed" and out.error_class == "environment"
    assert out.reason == "compile_unpinned_failed"
    assert out.env is not None and out.env.lock_hash == key
    assert store.code_run("run-1").lock_hash == key


def test_repaired_dependency_list_records_repaired(tmp_path: Path) -> None:
    """Covers code-pulse R9.4."""
    out = build_environment(
        _Ctx(),
        _plan(tmp_path, repaired=True),
        FakeSandboxRunner(),
        FakeCodePulseStore(),
        _index(),
    )
    assert out.env is not None and out.env.install_path is InstallPath.REPAIRED


def test_index_outage_is_network_error_without_install(tmp_path: Path) -> None:
    """Covers code-pulse R8.3, R9.3."""
    runner = FakeSandboxRunner()
    index = FakePackageIndex(unavailable=True)
    out = build_environment(_Ctx(), _plan(tmp_path), runner, FakeCodePulseStore(), index)
    assert out.status == "failed" and out.error_class == "network_external"
    assert len(runner.install_requests) == 1


def test_infrastructure_failure_stops_the_chain(tmp_path: Path) -> None:
    """Covers code-pulse R9.3."""
    runner = FakeSandboxRunner(unavailable=True)
    out = build_environment(_Ctx(), _plan(tmp_path), runner, FakeCodePulseStore(), _index())
    assert out.status == "failed" and out.error_class == "infrastructure"
    assert len(runner.install_requests) == 1


def test_confidential_build_is_saved_confidential_and_never_offered(tmp_path: Path) -> None:
    """Covers code-pulse R19.4, R19.7."""
    store = FakeCodePulseStore()
    key = lock_hash(LOCK, "3.9", "linux/amd64")
    first = build_environment(
        _Ctx("run-c", True), _plan(tmp_path), FakeSandboxRunner(), store, _index()
    )
    assert first.env is not None and first.env.confidential
    assert first.env.lock_hash != key
    assert store.find_environment(key) is None
    runner = FakeSandboxRunner()
    second = build_environment(_Ctx("run-p"), _plan(tmp_path), runner, store, _index())
    assert not second.cache_hit and second.env is not None and not second.env.confidential
    assert len(runner.install_requests) == 4


def test_confidential_run_reuses_public_environment(tmp_path: Path) -> None:
    """Covers code-pulse R19.7."""
    store = FakeCodePulseStore()
    key = lock_hash(LOCK, "3.9", "linux/amd64")
    store.save_environment(_ready(key))
    runner = FakeSandboxRunner()
    out = build_environment(_Ctx("run-c", True), _plan(tmp_path), runner, store, _index())
    assert out.cache_hit and len(runner.install_requests) == 1


def test_environment_info_is_complete() -> None:
    """Covers code-pulse R10.6, R10.7."""
    env = _ready("abc")
    info = environment_info(env, "log tail")
    assert info.python_version == "3.9" and info.platform == "linux/amd64"
    assert info.install_path == "pinned_to_publication_date"
    assert info.packages == ("alpha==1.0",) and info.engine_packages == ("ipykernel",)
    assert info.install_log_excerpt == "log tail"

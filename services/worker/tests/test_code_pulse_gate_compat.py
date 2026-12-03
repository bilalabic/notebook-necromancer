"""Every container spec the worker builds passes the gate policy (code-pulse R12.1, R12.4).

The gate policy is standard-library only, so it is loaded here by file path.
"""

from __future__ import annotations

import importlib.util
import json
import string
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.code_pulse.sandbox.runner import SandboxSettings
from necromancer_worker.code_pulse.sandbox.spec import (
    INSTALL_ENV_NAMES,
    NOTEBOOK_ENV_NAMES,
    ContainerSpec,
    Limits,
    RunMounts,
    install_spec,
    notebook_spec,
    probe_spec,
    sample_spec,
)

POLICY_PATH = Path(__file__).resolve().parents[3] / "services" / "sandbox" / "gate" / "policy.py"
IMAGE = "notebook-necromancer/sandbox:py3.12"
ALL_MOUNTS = RunMounts(
    workspace_subpath="run1/ws",
    out_subpath="run1/out",
    env_subpath="abc/venv",
    data_subpath="run1",
)


def _load_policy() -> ModuleType:
    name = "necro_gate_policy_under_test"
    spec = importlib.util.spec_from_file_location(name, POLICY_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


policy = _load_policy()
CONFIG = policy.GatePolicyConfig(images=frozenset({IMAGE}))


def _decide(spec: ContainerSpec) -> Any:
    body = json.dumps(spec.to_api_body()).encode("utf-8")
    return policy.decide("POST", "/containers/create", {}, body, lambda _i: None, CONFIG)


def _assert_allowed(spec: ContainerSpec) -> None:
    decision = _decide(spec)
    assert decision.allowed, decision.reason
    assert decision.rewritten_body is not None
    assert json.loads(decision.rewritten_body)["Labels"]["necro.managed"] == "true"


def _notebook_env() -> dict[str, str]:
    return {name: "1" for name in NOTEBOOK_ENV_NAMES}


def _install_env() -> dict[str, str]:
    return {name: "1" for name in INSTALL_ENV_NAMES - {"HTTPS_PROXY", "HTTP_PROXY"}}


def test_default_limits_are_inside_the_gate_maxima() -> None:
    """Covers code-pulse R12.4."""
    limits = SandboxSettings().limits
    assert limits.pids <= CONFIG.max_pids
    assert limits.nano_cpus <= CONFIG.max_nano_cpus
    assert limits.memory_bytes <= CONFIG.max_memory


def test_notebook_spec_is_allowed_with_loopback_hosts() -> None:
    """Covers code-pulse R12.4 and Decision 3."""
    hosts = {"data.example.org": "127.0.0.1", "files.example.net": "127.0.0.1"}
    spec = notebook_spec(IMAGE, ALL_MOUNTS, SandboxSettings().limits, _notebook_env(), hosts)
    assert spec.to_api_body()["HostConfig"]["ExtraHosts"]
    _assert_allowed(spec)


def test_notebook_spec_is_allowed_without_hosts_or_mounts() -> None:
    """Covers code-pulse R12.4."""
    _assert_allowed(notebook_spec(IMAGE, RunMounts(), SandboxSettings().limits, {}, {}))


def test_sample_spec_is_allowed() -> None:
    """Covers code-pulse R12.4."""
    _assert_allowed(sample_spec(IMAGE, ALL_MOUNTS, SandboxSettings().limits, _notebook_env()))


def test_probe_spec_is_allowed() -> None:
    """Covers code-pulse R12.4."""
    _assert_allowed(probe_spec(IMAGE, SandboxSettings().limits))


def test_install_spec_is_allowed() -> None:
    """Covers code-pulse R12.4."""
    spec = install_spec(
        IMAGE, ALL_MOUNTS, SandboxSettings().limits, "http://egress:3128", _install_env()
    )
    _assert_allowed(spec)
    writable = RunMounts(env_subpath="abc/venv", env_read_only=False)
    _assert_allowed(install_spec(IMAGE, writable, SandboxSettings().limits, "http://egress:3128"))


_slug = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=1, max_size=12)
_subpath = st.lists(_slug, min_size=1, max_size=4).map("/".join)
_opt_subpath = st.none() | _subpath
_limits = st.builds(
    Limits,
    pids=st.integers(1, 512),
    nano_cpus=st.integers(1, 4_000_000_000),
    memory_bytes=st.integers(1, 8 * 1024**3),
    disk_bytes=st.integers(1, 64 * 1024**3),
)
_mounts = st.builds(
    RunMounts,
    workspace_subpath=_opt_subpath,
    out_subpath=_opt_subpath,
    env_subpath=_opt_subpath,
    data_subpath=_opt_subpath,
    env_read_only=st.booleans(),
)
_hosts = st.dictionaries(
    st.from_regex(r"[a-z][a-z0-9]{0,8}\.[a-z]{2,6}", fullmatch=True),
    st.just("127.0.0.1"),
    max_size=4,
)


@given(_mounts, _limits, _hosts)
def test_every_builder_output_is_allowed(
    mounts: RunMounts, limits: Limits, hosts: dict[str, str]
) -> None:
    """Covers code-pulse R12.4: no spec builder produces a body the gate refuses."""
    specs = [
        notebook_spec(IMAGE, mounts, limits, _notebook_env(), hosts),
        sample_spec(IMAGE, mounts, limits, _notebook_env()),
        probe_spec(IMAGE, limits),
        install_spec(IMAGE, mounts, limits, "http://egress:3128", _install_env()),
    ]
    for spec in specs:
        _assert_allowed(spec)

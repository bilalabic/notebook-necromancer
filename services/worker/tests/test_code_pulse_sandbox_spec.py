"""Tests for container specs (code-pulse R9.7, R12.1, R12.2, R12.5, R13.1)."""

from __future__ import annotations

import os
import string
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.code_pulse.sandbox.spec import (
    ALL_ENV_NAMES,
    INSTALL_ENV_NAMES,
    NOTEBOOK_ENV_NAMES,
    ContainerSpec,
    Limits,
    RunMounts,
    SpecError,
    install_spec,
    notebook_spec,
    probe_spec,
    sample_spec,
)

SECRET_NAMES = [
    "DATABASE_URL",
    "NECRO_DATABASE_URL",
    "NECRO_CODE_PULSE_DATABASE_URL",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "OPENAI_API_KEY_PUBLIC",
    "OPENAI_API_KEY_PRIVATE",
    "OPENAI_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "GITHUB_TOKEN",
    "KAGGLE_API_TOKEN",
    "STITCH_API_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
]

_ALNUM = string.ascii_letters + string.digits
_slug = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=1, max_size=12)
_subpath = st.lists(_slug, min_size=1, max_size=4).map("/".join)
_opt_subpath = st.none() | _subpath
_limits = st.builds(
    Limits,
    pids=st.integers(1, 4096),
    nano_cpus=st.integers(1, 8_000_000_000),
    memory_bytes=st.integers(1, 64 * 1024**3),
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
_safe_value = st.text(alphabet=string.ascii_lowercase + string.digits + "/.-_", max_size=20)
_notebook_env = st.dictionaries(st.sampled_from(sorted(NOTEBOOK_ENV_NAMES)), _safe_value)
_install_env = st.dictionaries(
    st.sampled_from(sorted(INSTALL_ENV_NAMES - {"HTTPS_PROXY", "HTTP_PROXY"})), _safe_value
)
_hosts = st.dictionaries(
    st.from_regex(r"[a-z][a-z0-9]{0,8}\.[a-z]{2,6}", fullmatch=True),
    st.just("127.0.0.1"),
    max_size=4,
)
_secret_values = st.one_of(
    st.text(_ALNUM, min_size=24, max_size=40).map(lambda s: "sk-" + s),
    st.text(string.ascii_uppercase + string.digits, min_size=16, max_size=16).map(
        lambda s: "AKIA" + s
    ),
    st.text(_ALNUM, min_size=36, max_size=40).map(lambda s: "ghp_" + s),
    st.text("0123456789abcdef", min_size=32, max_size=32).map(lambda s: "KGAT_" + s),
    st.text(_ALNUM, min_size=30, max_size=40).map(lambda s: "hf_" + s),
)

IMAGE = "necro-sandbox@sha256:" + "a" * 64


def _check_invariants(body: dict[str, Any], network: str) -> None:
    host = body["HostConfig"]
    assert body["User"] == "10001:10001"
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges"]
    assert host["Privileged"] is False
    assert host["NetworkMode"] == network
    assert host["Memory"] == host["MemorySwap"] > 0
    assert host["PidsLimit"] > 0
    assert host["NanoCpus"] > 0
    assert body["Labels"]["necro.managed"] == "true"
    for path in ("/tmp", "/work"):
        opts = host["Tmpfs"][path]
        assert opts.endswith(f"size={_disk(host)}") or f"size={_disk(host)}" in opts
        assert "nosuid" in opts and "nodev" in opts
    for mount in host["Mounts"]:
        assert mount["Type"] == "volume"
        assert mount["Source"] in {"necro_runs", "necro_envs", "necro_data"}
        sub = mount["VolumeOptions"]["Subpath"]
        assert sub and not sub.startswith("/") and ".." not in sub.split("/")
    names = {entry.split("=", 1)[0] for entry in body["Env"]}
    assert names <= ALL_ENV_NAMES
    assert "Binds" not in host
    assert "Devices" not in host


def _disk(host: dict[str, Any]) -> int:
    return int(host["Tmpfs"]["/tmp"].rsplit("size=", 1)[1])


@given(_mounts, _limits, _notebook_env, _hosts)
def test_notebook_invariants(
    mounts: RunMounts, limits: Limits, env: dict[str, str], hosts: dict[str, str]
) -> None:
    """Covers code-pulse R12.1, R12.2, R13.1."""
    spec = notebook_spec(IMAGE, mounts, limits, env, hosts)
    body = spec.to_api_body()
    _check_invariants(body, "none")
    assert body["HostConfig"]["Sysctls"] == {"net.ipv4.ip_unprivileged_port_start": "0"}
    assert len(body["HostConfig"].get("ExtraHosts", [])) == len(hosts)
    assert _disk(body["HostConfig"]) == limits.disk_bytes


@given(_mounts, _limits, _notebook_env)
def test_sample_invariants(mounts: RunMounts, limits: Limits, env: dict[str, str]) -> None:
    """Covers code-pulse R12.1, R12.2."""
    body = sample_spec(IMAGE, mounts, limits, env).to_api_body()
    _check_invariants(body, "none")
    assert "Sysctls" not in body["HostConfig"]
    assert "ExtraHosts" not in body["HostConfig"]


@given(_limits)
def test_probe_invariants(limits: Limits) -> None:
    """Covers code-pulse R12.1."""
    body = probe_spec(IMAGE, limits).to_api_body()
    _check_invariants(body, "none")
    assert body["HostConfig"]["Mounts"] == []
    assert body["Env"] == []


@given(_mounts, _limits, _install_env, st.just("http://necro-egress:3128"))
def test_install_invariants(
    mounts: RunMounts, limits: Limits, env: dict[str, str], proxy: str
) -> None:
    """Covers code-pulse R9.7, R12.1, R12.2."""
    body = install_spec(IMAGE, mounts, limits, proxy, env).to_api_body()
    _check_invariants(body, "necro_index")
    entries = dict(e.split("=", 1) for e in body["Env"])
    assert entries["HTTPS_PROXY"] == proxy
    assert entries["HTTP_PROXY"] == proxy
    assert set(entries) <= INSTALL_ENV_NAMES
    assert "ExtraHosts" not in body["HostConfig"]


def test_install_env_mount_is_writable_when_asked() -> None:
    """Covers code-pulse R9.7."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    mounts = RunMounts(env_subpath="abc/venv", env_read_only=False)
    body = install_spec(IMAGE, mounts, limits, "http://p:1").to_api_body()
    assert body["HostConfig"]["Mounts"][0]["ReadOnly"] is False
    nb = notebook_spec(IMAGE, RunMounts(env_subpath="abc/venv"), limits, {}, {})
    assert nb.to_api_body()["HostConfig"]["Mounts"][0]["ReadOnly"] is True


@given(st.sampled_from(SECRET_NAMES), _safe_value)
def test_secret_variable_names_refused(name: str, value: str) -> None:
    """Covers code-pulse R12.5, R13.1."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    with pytest.raises(SpecError):
        notebook_spec(IMAGE, RunMounts(), limits, {name: value}, {})
    with pytest.raises(SpecError):
        sample_spec(IMAGE, RunMounts(), limits, {name: value})
    with pytest.raises(SpecError):
        install_spec(IMAGE, RunMounts(), limits, "http://p:1", {name: value})


@given(st.sampled_from(sorted(ALL_ENV_NAMES)), _secret_values)
def test_secret_shaped_values_refused(name: str, value: str) -> None:
    """Covers code-pulse R12.5, R13.1."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    if name in NOTEBOOK_ENV_NAMES:
        with pytest.raises(SpecError):
            notebook_spec(IMAGE, RunMounts(), limits, {name: value}, {})
    if name in INSTALL_ENV_NAMES:
        with pytest.raises(SpecError):
            install_spec(IMAGE, RunMounts(), limits, "http://p:1", {name: value})


def test_secret_in_proxy_url_refused() -> None:
    """Covers code-pulse R13.1."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    with pytest.raises(SpecError):
        install_spec(IMAGE, RunMounts(), limits, "http://u:sk-" + "a" * 30 + "@p:1")


def test_os_environ_secrets_do_not_reach_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers code-pulse R12.5."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    mounts = RunMounts(workspace_subpath="r1/ws", out_subpath="r1/out")
    before = notebook_spec(IMAGE, mounts, limits, {"LANG": "C.UTF-8"}, {}).to_api_body()
    before_install = install_spec(IMAGE, mounts, limits, "http://p:1").to_api_body()
    for name in SECRET_NAMES:
        monkeypatch.setenv(name, "sk-" + "b" * 30)
    monkeypatch.setenv("NECRO_KERNEL_NAME", "from-process-env")
    assert "OPENAI_API_KEY" in os.environ
    after = notebook_spec(IMAGE, mounts, limits, {"LANG": "C.UTF-8"}, {}).to_api_body()
    after_install = install_spec(IMAGE, mounts, limits, "http://p:1").to_api_body()
    assert after == before
    assert after_install == before_install
    assert "from-process-env" not in repr(after)


@given(
    st.text(alphabet=string.ascii_uppercase + "_", min_size=1, max_size=20).map(
        lambda s: "NECRO_" + s
    )
)
def test_unknown_necro_prefixed_name_refused(name: str) -> None:
    """Covers code-pulse R12.5."""
    if name in ALL_ENV_NAMES:
        return
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    with pytest.raises(SpecError):
        notebook_spec(IMAGE, RunMounts(), limits, {name: "x"}, {})
    with pytest.raises(SpecError):
        ContainerSpec(IMAGE, ("true",), limits, "none", env=((name, "x"),))


def test_install_only_names_refused_for_notebook() -> None:
    """Covers code-pulse R12.5."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    with pytest.raises(SpecError):
        notebook_spec(IMAGE, RunMounts(), limits, {"HTTPS_PROXY": "http://p:1"}, {})
    with pytest.raises(SpecError):
        install_spec(IMAGE, RunMounts(), limits, "http://p:1", {"NECRO_LEVEL": "1"})


@pytest.mark.parametrize("sub", ["", "/abs", "a/../b", "..", "a//b", "a\\b", "a\x00b", "a/.."])
def test_bad_subpaths_refused(sub: str) -> None:
    """Covers code-pulse R12.1, R13.1."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    for name in ("workspace_subpath", "out_subpath", "env_subpath", "data_subpath"):
        kwargs: dict[str, Any] = {name: sub}
        with pytest.raises(SpecError):
            notebook_spec(IMAGE, RunMounts(**kwargs), limits, {}, {})


@pytest.mark.parametrize(
    "hosts",
    [{"bad host": "127.0.0.1"}, {"example.org": "10.0.0.1"}, {"-x.org": "127.0.0.1"}],
)
def test_bad_extra_hosts_refused(hosts: dict[str, str]) -> None:
    """Covers code-pulse R12.1."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    with pytest.raises(SpecError):
        notebook_spec(IMAGE, RunMounts(), limits, {}, hosts)


@pytest.mark.parametrize("bad", [0, -1, True])
def test_non_positive_limits_refused(bad: int) -> None:
    """Covers code-pulse R12.2."""
    base: dict[str, Any] = {"pids": 1, "nano_cpus": 1, "memory_bytes": 1, "disk_bytes": 1}
    for name in base:
        with pytest.raises(SpecError):
            Limits(**{**base, name: bad})


def test_bad_image_refused() -> None:
    """Covers code-pulse R12.1."""
    limits = Limits(64, 1_000_000_000, 1024**3, 1024**3)
    with pytest.raises(SpecError):
        probe_spec("bad image;rm", limits)

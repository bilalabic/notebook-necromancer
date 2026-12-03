"""Container specs with isolation and limits (R9.7, R12.1, R12.2, R12.5, R13.1).

Builders take every value as an argument and never read ``os.environ``. The container
environment is built only from explicit name lists; no name is accepted by prefix.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from necromancer_worker.code_pulse.secrets_mask import load_patterns

USER = "10001:10001"
MANAGED_LABEL = "necro.managed"
NETWORK_NONE = "none"
NETWORK_INDEX = "necro_index"
VOLUME_RUNS = "necro_runs"
VOLUME_ENVS = "necro_envs"
VOLUME_DATA = "necro_data"
ALLOWED_VOLUMES = frozenset({VOLUME_RUNS, VOLUME_ENVS, VOLUME_DATA})
UNPRIVILEGED_PORT_SYSCTL = "net.ipv4.ip_unprivileged_port_start"
LOOPBACK = "127.0.0.1"

COMMON_ENV_NAMES = frozenset({"HOME", "LANG", "PYTHONHASHSEED"})
NOTEBOOK_ENV_NAMES = COMMON_ENV_NAMES | frozenset(
    {
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "NECRO_CELL_TIMEOUT_S",
        "NECRO_KERNEL_NAME",
        "NECRO_LEVEL",
        "NECRO_CELL_IDS",
        "NECRO_UNTIL_CELL",
        "NECRO_CHECKPOINT",
        "NECRO_OUT_MAX_BYTES",
        "NECRO_FILE_TYPES",
    }
)
INSTALL_ENV_NAMES = COMMON_ENV_NAMES | frozenset(
    {"HTTPS_PROXY", "HTTP_PROXY", "UV_INDEX_URL", "UV_EXCLUDE_NEWER"}
)
ALL_ENV_NAMES = NOTEBOOK_ENV_NAMES | INSTALL_ENV_NAMES

_HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,255}")

DEFAULT_NOTEBOOK_CMD = ("python", "-m", "necro_sandbox.run")
DEFAULT_SAMPLE_CMD = ("python", "-m", "necro_sandbox.sample")
DEFAULT_PROBE_CMD = ("python", "-c", "pass")
DEFAULT_INSTALL_CMD = ("python", "-m", "necro_sandbox.install")


class SpecError(ValueError):
    """A container spec would break an isolation rule."""


@dataclass(frozen=True, slots=True)
class Limits:
    """Resource limits applied to one container."""

    pids: int
    nano_cpus: int
    memory_bytes: int
    disk_bytes: int

    def __post_init__(self) -> None:
        for name in ("pids", "nano_cpus", "memory_bytes", "disk_bytes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise SpecError(f"limit {name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class RunMounts:
    """Volume subpaths for one container; an unset subpath means no such mount."""

    workspace_subpath: str | None = None
    out_subpath: str | None = None
    env_subpath: str | None = None
    data_subpath: str | None = None
    env_read_only: bool = True


@dataclass(frozen=True, slots=True)
class VolumeMount:
    volume: str
    subpath: str
    target: str
    read_only: bool

    def __post_init__(self) -> None:
        if self.volume not in ALLOWED_VOLUMES:
            raise SpecError("volume not allowed")
        _check_subpath(self.subpath)
        if not self.target.startswith("/") or ".." in self.target.split("/"):
            raise SpecError("mount target must be an absolute path")

    def to_api(self) -> dict[str, Any]:
        return {
            "Type": "volume",
            "Source": self.volume,
            "Target": self.target,
            "ReadOnly": self.read_only,
            "VolumeOptions": {"Subpath": self.subpath},
        }


def _check_subpath(sub: str) -> None:
    if (
        not isinstance(sub, str)
        or not sub
        or sub.startswith("/")
        or "\\" in sub
        or "\x00" in sub
        or any(part in ("..", "") for part in sub.split("/"))
    ):
        raise SpecError("volume subpath not allowed")


def _check_value(name: str, value: str) -> None:
    if not isinstance(value, str) or "\x00" in value:
        raise SpecError(f"environment value for {name} is not valid text")
    probe = f'{name}="{value}"' if value else name
    for text in (value, probe):
        if any(p.search(text) for p in load_patterns()):
            raise SpecError(f"environment value for {name} looks like a secret")


def _check_env(env: Mapping[str, str], allowed: frozenset[str]) -> tuple[tuple[str, str], ...]:
    for name in env:
        if name not in allowed:
            raise SpecError(f"environment name not allowed: {name!r}")
        _check_value(name, env[name])
    return tuple(sorted(env.items()))


@dataclass(frozen=True, slots=True)
class ContainerSpec:
    """One container to create. ``to_api_body`` gives the Docker Engine create body."""

    image: str
    cmd: tuple[str, ...]
    limits: Limits
    network_mode: str
    env: tuple[tuple[str, str], ...] = ()
    mounts: tuple[VolumeMount, ...] = ()
    extra_hosts: tuple[tuple[str, str], ...] = ()
    unprivileged_ports: bool = False
    working_dir: str = "/work"
    labels: tuple[tuple[str, str], ...] = field(default=((MANAGED_LABEL, "true"),))

    def __post_init__(self) -> None:
        if not _IMAGE.fullmatch(self.image):
            raise SpecError("image reference not allowed")
        if self.network_mode not in (NETWORK_NONE, NETWORK_INDEX):
            raise SpecError("network mode not allowed")
        _check_env(dict(self.env), ALL_ENV_NAMES)
        if self.extra_hosts and self.network_mode != NETWORK_NONE:
            raise SpecError("extra hosts only for containers without network")
        for host, ip in self.extra_hosts:
            if not _HOSTNAME.fullmatch(host) or ip != LOOPBACK:
                raise SpecError("extra host must map a host name to 127.0.0.1")

    def to_api_body(self) -> dict[str, Any]:
        size = f"size={self.limits.disk_bytes}"
        tmpfs_opts = f"rw,nosuid,nodev,mode=1777,{size}"
        host: dict[str, Any] = {
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "Privileged": False,
            "NetworkMode": self.network_mode,
            "PidsLimit": self.limits.pids,
            "NanoCpus": self.limits.nano_cpus,
            "Memory": self.limits.memory_bytes,
            "MemorySwap": self.limits.memory_bytes,
            "Tmpfs": {"/tmp": tmpfs_opts, "/work": tmpfs_opts},
            "Mounts": [m.to_api() for m in self.mounts],
        }
        if self.extra_hosts:
            host["ExtraHosts"] = [f"{h}:{ip}" for h, ip in self.extra_hosts]
        if self.unprivileged_ports:
            host["Sysctls"] = {UNPRIVILEGED_PORT_SYSCTL: "0"}
        return {
            "Image": self.image,
            "User": USER,
            "Cmd": list(self.cmd),
            "Env": [f"{k}={v}" for k, v in self.env],
            "WorkingDir": self.working_dir,
            "Labels": dict(self.labels),
            "HostConfig": host,
        }


def _mounts(mounts: RunMounts) -> tuple[VolumeMount, ...]:
    out: list[VolumeMount] = []
    if mounts.workspace_subpath is not None:
        out.append(VolumeMount(VOLUME_RUNS, mounts.workspace_subpath, "/workspace", True))
    if mounts.out_subpath is not None:
        out.append(VolumeMount(VOLUME_RUNS, mounts.out_subpath, "/out", False))
    if mounts.env_subpath is not None:
        out.append(VolumeMount(VOLUME_ENVS, mounts.env_subpath, "/env", mounts.env_read_only))
    if mounts.data_subpath is not None:
        out.append(VolumeMount(VOLUME_DATA, mounts.data_subpath, "/data", True))
    return tuple(out)


def _hosts(extra_hosts: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(extra_hosts.items()))


def notebook_spec(
    image: str,
    mounts: RunMounts,
    limits: Limits,
    env: Mapping[str, str],
    extra_hosts: Mapping[str, str],
    cmd: Sequence[str] = DEFAULT_NOTEBOOK_CMD,
) -> ContainerSpec:
    """Notebook container: no network, loopback data server on low ports."""
    return ContainerSpec(
        image=image,
        cmd=tuple(cmd),
        limits=limits,
        network_mode=NETWORK_NONE,
        env=_check_env(env, NOTEBOOK_ENV_NAMES),
        mounts=_mounts(mounts),
        extra_hosts=_hosts(extra_hosts),
        unprivileged_ports=True,
    )


def sample_spec(
    image: str,
    mounts: RunMounts,
    limits: Limits,
    env: Mapping[str, str],
    cmd: Sequence[str] = DEFAULT_SAMPLE_CMD,
) -> ContainerSpec:
    """Row-limited sample helper container (Parquet): no network, no data server."""
    return ContainerSpec(
        image=image,
        cmd=tuple(cmd),
        limits=limits,
        network_mode=NETWORK_NONE,
        env=_check_env(env, NOTEBOOK_ENV_NAMES),
        mounts=_mounts(mounts),
    )


def probe_spec(image: str, limits: Limits, cmd: Sequence[str] = DEFAULT_PROBE_CMD) -> ContainerSpec:
    """Image presence probe: created and removed, never started with data or mounts."""
    return ContainerSpec(
        image=image,
        cmd=tuple(cmd),
        limits=limits,
        network_mode=NETWORK_NONE,
    )


def install_spec(
    image: str,
    mounts: RunMounts,
    limits: Limits,
    proxy_url: str,
    env: Mapping[str, str] | None = None,
    cmd: Sequence[str] = DEFAULT_INSTALL_CMD,
) -> ContainerSpec:
    """Install container: joins ``necro_index`` only and reaches the index through the proxy."""
    values = dict(env or {})
    if "HTTPS_PROXY" in values or "HTTP_PROXY" in values:
        raise SpecError("proxy variables come from proxy_url only")
    values["HTTPS_PROXY"] = proxy_url
    values["HTTP_PROXY"] = proxy_url
    # The image user has no home directory and the root filesystem is read-only, so uv's cache
    # ($HOME/.cache/uv) must live on the size-limited /tmp tmpfs.
    values.setdefault("HOME", "/tmp")
    values.setdefault("LANG", "C.UTF-8")
    return ContainerSpec(
        image=image,
        cmd=tuple(cmd),
        limits=limits,
        network_mode=NETWORK_INDEX,
        env=_check_env(values, INSTALL_ENV_NAMES),
        mounts=_mounts(mounts),
    )

"""Pure allow-list policy for the Docker socket gate (code-pulse design Decision 1).

Standard library only. ``decide`` returns a ``Decision``; it never raises on bad input.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, TypeGuard

MANAGED_LABEL = "necro.managed"
MANAGED_VALUE = "true"

ALLOWED_TOP_KEYS = frozenset(
    {
        "Image",
        "User",
        "Cmd",
        "Entrypoint",
        "Env",
        "WorkingDir",
        "Labels",
        "HostConfig",
        "NetworkDisabled",
        "StopTimeout",
    }
)
ALLOWED_HOST_KEYS = frozenset(
    {
        "ReadonlyRootfs",
        "Privileged",
        "CapDrop",
        "SecurityOpt",
        "NetworkMode",
        "PidsLimit",
        "NanoCpus",
        "Memory",
        "MemorySwap",
        "Tmpfs",
        "Mounts",
        "ExtraHosts",
        "Sysctls",
        "Ulimits",
        "AutoRemove",
    }
)
ALLOWED_VOLUMES = frozenset({"necro_runs", "necro_envs", "necro_data"})
ALLOWED_NETWORKS = frozenset({"none", "necro_index"})
ALLOWED_SYSCTLS = frozenset({"net.ipv4.ip_unprivileged_port_start"})


@dataclass(frozen=True, slots=True)
class GatePolicyConfig:
    """Configured images and maxima. Defaults are conservative."""

    images: frozenset[str] = field(default_factory=frozenset)
    max_pids: int = 512
    max_nano_cpus: int = 4_000_000_000
    max_memory: int = 8 * 1024**3
    max_nofile: int = 65536
    max_nproc: int = 1024
    max_tmpfs_bytes: int = 16 * 1024**3


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    reason: str
    rewritten_body: bytes | None = None


def _deny(reason: str) -> Decision:
    return Decision(False, reason, None)


_PREFIX = re.compile(r"/v\d+\.\d+(?=/)")
_ID = r"([A-Za-z0-9][A-Za-z0-9_.-]{0,127})"
# Every pattern is applied with fullmatch, so a trailing newline never matches.
_ROUTES: tuple[tuple[str, re.Pattern[str], str, frozenset[str]], ...] = (
    ("POST", re.compile(r"/containers/create"), "create", frozenset({"name"})),
    ("POST", re.compile(rf"/containers/{_ID}/start"), "start", frozenset()),
    ("POST", re.compile(rf"/containers/{_ID}/wait"), "wait", frozenset({"condition"})),
    (
        "GET",
        re.compile(rf"/containers/{_ID}/logs"),
        "logs",
        frozenset({"stdout", "stderr", "follow", "timestamps", "since", "until", "tail"}),
    ),
    ("DELETE", re.compile(rf"/containers/{_ID}"), "remove", frozenset({"v", "force"})),
    ("GET", re.compile(r"/_ping"), "ping", frozenset()),
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_USER = re.compile(r"(\d{1,9})(?::(\d{1,9}))?")
_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)
_TMPFS_OPTS = re.compile(r"[a-z0-9_=,]*")
_HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
LOOPBACK = "127.0.0.1"


def _is_int(v: object) -> TypeGuard[int]:
    return isinstance(v, int) and not isinstance(v, bool)


def _str_list(v: object) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _check_user(user: object) -> str | None:
    if not isinstance(user, str):
        return "User must be a string"
    m = _USER.fullmatch(user)
    if not m or int(m.group(1)) == 0 or (m.group(2) is not None and int(m.group(2)) == 0):
        return "User must be numeric and non-root"
    return None


def _check_mounts(mounts: object, cfg: GatePolicyConfig) -> str | None:
    if not isinstance(mounts, list):
        return "Mounts must be a list"
    for m in mounts:
        if not isinstance(m, dict):
            return "mount must be an object"
        target = m.get("Target")
        if not isinstance(target, str) or not target.startswith("/") or ".." in target.split("/"):
            return "mount Target must be an absolute path"
        if not set(m) <= {"Type", "Source", "Target", "ReadOnly", "VolumeOptions", "TmpfsOptions"}:
            return "mount key not allowed"
        if "ReadOnly" in m and not isinstance(m["ReadOnly"], bool):
            return "mount ReadOnly must be a bool"
        kind = m.get("Type")
        if kind == "volume":
            if m.get("Source") not in ALLOWED_VOLUMES:
                return "mount volume not allowed"
            if "TmpfsOptions" in m:
                return "volume mount with TmpfsOptions"
            vo = m.get("VolumeOptions")
            if not isinstance(vo, dict) or set(vo) != {"Subpath"}:
                return "volume mount needs exactly VolumeOptions.Subpath"
            sub = vo["Subpath"]
            if (
                not isinstance(sub, str)
                or not sub
                or sub.startswith("/")
                or ".." in sub.split("/")
                or "\\" in sub
            ):
                return "volume subpath not allowed"
        elif kind == "tmpfs":
            if "Source" in m or "VolumeOptions" in m:
                return "tmpfs mount with Source or VolumeOptions"
            to = m.get("TmpfsOptions", {})
            if not isinstance(to, dict) or not set(to) <= {"SizeBytes", "Mode"}:
                return "TmpfsOptions key not allowed"
            size = to.get("SizeBytes")
            if size is not None and (not _is_int(size) or size <= 0 or size > cfg.max_tmpfs_bytes):
                return "tmpfs size out of range"
            if "Mode" in to and (not _is_int(to["Mode"]) or not 0 <= to["Mode"] <= 0o1777):
                return "tmpfs mode out of range"
        else:
            return "mount type not allowed"
    return None


def _check_ulimits(ulimits: object, cfg: GatePolicyConfig) -> str | None:
    if not isinstance(ulimits, list):
        return "Ulimits must be a list"
    maxima = {"nofile": cfg.max_nofile, "nproc": cfg.max_nproc}
    for u in ulimits:
        if not isinstance(u, dict) or set(u) != {"Name", "Soft", "Hard"}:
            return "ulimit shape not allowed"
        name = u["Name"]
        if name not in maxima:
            return "ulimit name not allowed"
        for k in ("Soft", "Hard"):
            v = u[k]
            if not _is_int(v) or v < 0 or v > maxima[name]:
                return "ulimit value out of range"
    return None


def _check_host(host: object, cfg: GatePolicyConfig) -> str | None:
    if not isinstance(host, dict):
        return "HostConfig must be an object"
    extra = set(host) - ALLOWED_HOST_KEYS
    if extra:
        return f"HostConfig key not allowed: {sorted(extra)[0]}"
    if host.get("ReadonlyRootfs") is not True:
        return "ReadonlyRootfs must be true"
    if "Privileged" in host and host["Privileged"] is not False:
        return "Privileged must be false"
    if host.get("CapDrop") != ["ALL"]:
        return 'CapDrop must be ["ALL"]'
    if host.get("SecurityOpt") != ["no-new-privileges"]:
        return 'SecurityOpt must be ["no-new-privileges"]'
    if host.get("NetworkMode") not in ALLOWED_NETWORKS:
        return "NetworkMode not allowed"
    limits = (
        ("PidsLimit", cfg.max_pids),
        ("NanoCpus", cfg.max_nano_cpus),
        ("Memory", cfg.max_memory),
        ("MemorySwap", cfg.max_memory),
    )
    for key, maximum in limits:
        v = host.get(key)
        if not _is_int(v) or v <= 0 or v > maximum:
            return f"{key} missing or out of range"
    if host["MemorySwap"] != host["Memory"]:
        return "MemorySwap must equal Memory"
    if "Mounts" in host:
        err = _check_mounts(host["Mounts"], cfg)
        if err:
            return err
    if "Tmpfs" in host:
        tmpfs = host["Tmpfs"]
        if not isinstance(tmpfs, dict):
            return "Tmpfs must be an object"
        for path, opts in tmpfs.items():
            if (
                not isinstance(path, str)
                or not path.startswith("/")
                or ".." in path.split("/")
                or not isinstance(opts, str)
                or not _TMPFS_OPTS.fullmatch(opts)
                or any(o in {"suid", "dev", "exec"} for o in opts.split(","))
            ):
                return "Tmpfs entry not allowed"
    if "Sysctls" in host:
        sc = host["Sysctls"]
        if not isinstance(sc, dict) or not set(sc) <= ALLOWED_SYSCTLS:
            return "Sysctls not allowed"
        if not all(isinstance(v, str) for v in sc.values()):
            return "Sysctls values must be strings"
    if "Ulimits" in host:
        err = _check_ulimits(host["Ulimits"], cfg)
        if err:
            return err
    if "AutoRemove" in host and not isinstance(host["AutoRemove"], bool):
        return "AutoRemove must be a bool"
    if "ExtraHosts" in host:
        err = _check_extra_hosts(host["ExtraHosts"])
        if err:
            return err
    return None


def _check_extra_hosts(hosts: object) -> str | None:
    """Only ``<hostname>:127.0.0.1`` entries (the loopback data server) are allowed."""
    if hosts is None:
        return None
    if not isinstance(hosts, list):
        return "ExtraHosts must be a list"
    for entry in hosts:
        if not isinstance(entry, str):
            return "ExtraHosts entry must be a string"
        name, _, address = entry.rpartition(":")
        if not _HOSTNAME.fullmatch(name) or address != LOOPBACK:
            return "ExtraHosts entry must map a host name to 127.0.0.1"
    return None


def _validate_create(obj: object, cfg: GatePolicyConfig) -> tuple[str | None, dict[str, Any]]:
    if not isinstance(obj, dict):
        return "create body must be a JSON object", {}
    extra = set(obj) - ALLOWED_TOP_KEYS
    if extra:
        return f"top-level key not allowed: {sorted(extra)[0]}", {}
    if obj.get("Image") not in cfg.images:
        return "image not in allow-list", {}
    err = _check_user(obj.get("User"))
    if err:
        return err, {}
    for key in ("Cmd", "Entrypoint"):
        if key in obj and not _str_list(obj[key]):
            return f"{key} must be a list of strings", {}
    if "Env" in obj and (
        not _str_list(obj["Env"]) or not all(_ENV.fullmatch(e) for e in obj["Env"])
    ):
        return "Env must be NAME=value strings", {}
    if "WorkingDir" in obj and not (
        isinstance(obj["WorkingDir"], str) and obj["WorkingDir"].startswith("/")
    ):
        return "WorkingDir must be an absolute path", {}
    if "NetworkDisabled" in obj and not isinstance(obj["NetworkDisabled"], bool):
        return "NetworkDisabled must be a bool", {}
    if "StopTimeout" in obj and (not _is_int(obj["StopTimeout"]) or obj["StopTimeout"] < 0):
        return "StopTimeout must be a non-negative integer", {}
    labels = obj.get("Labels", {})
    if not isinstance(labels, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in labels.items()
    ):
        return "Labels must map strings to strings", {}
    err = _check_host(obj.get("HostConfig"), cfg)
    if err:
        return err, {}
    return None, obj


def decide(
    method: str,
    path: str,
    query: Mapping[str, str],
    body: bytes | Mapping[str, Any] | None,
    labels_of: Callable[[str], Mapping[str, str] | None],
    config: GatePolicyConfig | None = None,
) -> Decision:
    """Allow or refuse one Docker API request.

    ``labels_of(container_id)`` returns the container's labels, or None if unknown.
    """
    cfg = config or GatePolicyConfig()
    p = _PREFIX.sub("", path, count=1) if _PREFIX.match(path) else path
    for m, pattern, op, query_keys in _ROUTES:
        match = pattern.fullmatch(p)
        if match is None:
            continue
        if method != m:
            return _deny("method not allowed")
        if not set(query) <= query_keys:
            return _deny("query parameter not allowed")
        if op == "ping":
            return Decision(True, "ok")
        if op != "create":
            labels = labels_of(match.group(1))
            if not labels or labels.get(MANAGED_LABEL) != MANAGED_VALUE:
                return _deny("container is not managed")
            return Decision(True, "ok")
        if "name" in query and not _NAME.fullmatch(query["name"]):
            return _deny("container name not allowed")
        obj: object
        if isinstance(body, Mapping):
            obj = dict(body)
        elif isinstance(body, (bytes, bytearray)):
            try:
                obj = json.loads(bytes(body))
            except (ValueError, UnicodeDecodeError):
                return _deny("create body is not valid JSON")
        else:
            return _deny("create body missing")
        err, checked = _validate_create(obj, cfg)
        if err:
            return _deny(err)
        labels_out = dict(checked.get("Labels", {}))
        labels_out[MANAGED_LABEL] = MANAGED_VALUE
        out = dict(checked)
        out["Labels"] = labels_out
        return Decision(True, "ok", json.dumps(out, separators=(",", ":")).encode("utf-8"))
    return _deny("endpoint not allowed")

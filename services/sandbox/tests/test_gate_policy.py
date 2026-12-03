"""Tests for the gate policy. Covers code-pulse R12.4."""

from __future__ import annotations

import copy
import json
from typing import Any

from gate.policy import (
    ALLOWED_HOST_KEYS,
    ALLOWED_TOP_KEYS,
    GatePolicyConfig,
    decide,
)
from hypothesis import given
from hypothesis import strategies as st

IMAGE = "necro-sandbox@sha256:" + "a" * 64
CFG = GatePolicyConfig(images=frozenset({IMAGE}))
MANAGED = {"necro.managed": "true"}


def valid_body() -> dict[str, Any]:
    return {
        "Image": IMAGE,
        "User": "10001:10001",
        "Cmd": ["run"],
        "Entrypoint": ["python"],
        "Env": ["HOME=/work"],
        "WorkingDir": "/work",
        "Labels": {"x": "y"},
        "NetworkDisabled": True,
        "StopTimeout": 5,
        "HostConfig": {
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "NetworkMode": "none",
            "PidsLimit": 256,
            "NanoCpus": 1_000_000_000,
            "Memory": 1024**3,
            "MemorySwap": 1024**3,
            "Tmpfs": {"/tmp": "size=1048576,noexec"},
            "Mounts": [
                {
                    "Type": "volume",
                    "Source": "necro_runs",
                    "Target": "/in",
                    "ReadOnly": True,
                    "VolumeOptions": {"Subpath": "run1"},
                },
                {"Type": "tmpfs", "Target": "/work", "TmpfsOptions": {"SizeBytes": 1048576}},
            ],
            "ExtraHosts": [],
            "Sysctls": {"net.ipv4.ip_unprivileged_port_start": "0"},
            "Ulimits": [{"Name": "nofile", "Soft": 1024, "Hard": 1024}],
            "AutoRemove": False,
        },
    }


def create(body: Any, query: dict[str, str] | None = None) -> Any:
    return decide("POST", "/containers/create", query or {}, body, lambda _i: None, CFG)


def test_valid_body_allowed_and_labelled() -> None:
    """Covers code-pulse R12.4."""
    d = create(valid_body())
    assert d.allowed, d.reason
    assert d.rewritten_body is not None
    assert json.loads(d.rewritten_body)["Labels"]["necro.managed"] == "true"
    assert json.loads(d.rewritten_body)["Labels"]["x"] == "y"
    assert create(json.dumps(valid_body()).encode()).allowed
    prefixed = decide("POST", "/v1.45/containers/create", {}, valid_body(), lambda _i: None, CFG)
    assert prefixed.allowed


def test_managed_operations() -> None:
    """Covers code-pulse R12.4."""
    for m, p in [
        ("POST", "/containers/abc/start"),
        ("POST", "/containers/abc/wait"),
        ("GET", "/containers/abc/logs"),
        ("DELETE", "/containers/abc"),
        ("DELETE", "/v1.45/containers/abc"),
    ]:
        assert decide(m, p, {}, None, lambda _i: MANAGED, CFG).allowed
        assert not decide(m, p, {}, None, lambda _i: {}, CFG).allowed
        assert not decide(m, p, {}, None, lambda _i: None, CFG).allowed
    assert decide("GET", "/_ping", {}, None, lambda _i: None, CFG).allowed


def test_trailing_newline_paths_refused() -> None:
    """Covers code-pulse R12.4."""
    for m, p in [
        ("GET", "/_ping\n"),
        ("POST", "/containers/create\n"),
        ("POST", "/containers/abc/start\n"),
        ("DELETE", "/containers/abc\n"),
        ("GET", "/containers/abc/logs\n"),
    ]:
        assert not decide(m, p, {}, valid_body(), lambda _i: MANAGED, CFG).allowed


def test_bad_names_and_users_with_newline_refused() -> None:
    """Covers code-pulse R12.4."""
    assert not create(valid_body(), {"name": "abc\n"}).allowed
    body = valid_body()
    body["User"] = "10001\n"
    assert not create(body).allowed


@given(
    st.sampled_from(["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]),
    st.sampled_from(
        [
            "/containers/abc/exec",
            "/containers/abc/attach",
            "/containers/abc/archive",
            "/containers/abc/kill",
            "/containers/json",
            "/images/create",
            "/build",
            "/networks/create",
            "/volumes/create",
            "/exec/abc/start",
            "/swarm/init",
            "/info",
            "/containers/abc/../x",
            "/containers/create/x",
            "/_ping\n",
        ]
    )
    | st.text(alphabet="abc/._-\n", max_size=30),
)
def test_non_allow_listed_refused(method: str, path: str) -> None:
    """Covers code-pulse R12.4."""
    d = decide(method, path, {}, valid_body(), lambda _i: MANAGED, CFG)
    parts = path.split("/")
    ident_ok = len(parts) > 2 and parts[2][:1].isalnum() and parts[2].isascii()
    id_chars = ident_ok and all(c.isalnum() or c in "_.-" for c in parts[2])
    shaped = (
        (method, path) in {("POST", "/containers/create"), ("GET", "/_ping")}
        or (
            len(parts) == 4
            and parts[:2] == ["", "containers"]
            and id_chars
            and parts[3] in {"start", "wait", "logs"}
            and method == ("GET" if parts[3] == "logs" else "POST")
        )
        or (
            len(parts) == 3
            and parts[:2] == ["", "containers"]
            and id_chars
            and parts[2] != "create"
            and method == "DELETE"
        )
    )
    if not shaped:
        assert not d.allowed


def _mutations() -> list[tuple[list[str], Any]]:
    h = "HostConfig"
    volume = {"Type": "volume", "Source": "necro_runs", "Target": "/in"}
    return [
        (["Image"], "evil:latest"),
        (["User"], "0"),
        (["User"], "root"),
        (["User"], "0:0"),
        (["Cmd"], "run"),
        (["Cmd"], [1]),
        (["Entrypoint"], "python"),
        (["Entrypoint"], [None]),
        (["Env"], "HOME=/work"),
        (["Env"], ["noequals"]),
        (["Env"], ["=x"]),
        (["Env"], [1]),
        (["WorkingDir"], "work"),
        (["WorkingDir"], 5),
        (["Labels"], ["a"]),
        (["Labels"], {"a": 1}),
        (["Labels"], {1: "a"}),
        (["NetworkDisabled"], "yes"),
        (["NetworkDisabled"], 1),
        (["StopTimeout"], -1),
        (["StopTimeout"], "5"),
        (["StopTimeout"], True),
        ([h, "ReadonlyRootfs"], False),
        ([h, "CapDrop"], []),
        ([h, "CapDrop"], ["NET_RAW"]),
        ([h, "SecurityOpt"], ["seccomp=unconfined"]),
        ([h, "SecurityOpt"], []),
        ([h, "NetworkMode"], "host"),
        ([h, "NetworkMode"], "bridge"),
        ([h, "PidsLimit"], 10**9),
        ([h, "NanoCpus"], 10**15),
        ([h, "Memory"], 10**15),
        ([h, "MemorySwap"], 10**15),
        ([h, "Sysctls"], {"kernel.shm_rmid_forced": "1"}),
        ([h, "Ulimits"], [{"Name": "core", "Soft": 1, "Hard": 1}]),
        ([h, "Ulimits"], [{"Name": "nofile", "Soft": 10**9, "Hard": 10**9}]),
        ([h, "Mounts"], [{"Type": "bind", "Source": "/", "Target": "/host"}]),
        ([h, "Mounts"], [{**volume, "Source": "other", "VolumeOptions": {"Subpath": "a"}}]),
        ([h, "Mounts"], [volume]),
        ([h, "Mounts"], [{**volume, "VolumeOptions": {"Subpath": "../x"}}]),
        ([h, "Tmpfs"], {"/tmp": "suid"}),
        ([h, "Tmpfs"], {"tmp": "size=1"}),
        ([h, "ExtraHosts"], ["evil:1.2.3.4"]),
        ([h, "Privileged"], True),
        ([h, "AutoRemove"], "yes"),
        ([h, "AutoRemove"], 1),
    ]


@given(st.sampled_from(_mutations()))
def test_each_key_mutation_refused(mutation: tuple[list[str], Any]) -> None:
    """Covers code-pulse R12.4."""
    path, value = mutation
    body = valid_body()
    target = body
    for k in path[:-1]:
        target = target[k]
    target[path[-1]] = copy.deepcopy(value)
    assert not create(body).allowed


def test_every_allowed_key_has_a_mutation() -> None:
    """Covers code-pulse R12.4."""
    covered_top = {m[0][0] for m in _mutations()}
    covered_host = {m[0][1] for m in _mutations() if m[0][0] == "HostConfig"}
    assert covered_top == ALLOWED_TOP_KEYS
    assert covered_host == ALLOWED_HOST_KEYS


def test_missing_required_keys_refused() -> None:
    """Covers code-pulse R12.4."""
    for key in ("ReadonlyRootfs", "CapDrop", "SecurityOpt", "NetworkMode", "PidsLimit", "Memory"):
        body = valid_body()
        del body["HostConfig"][key]
        assert not create(body).allowed
    for key in ("Image", "User", "HostConfig"):
        body = valid_body()
        del body[key]
        assert not create(body).allowed


DANGEROUS = [
    "CapAdd",
    "Devices",
    "Binds",
    "Runtime",
    "CgroupParent",
    "PidMode",
    "IpcMode",
    "UsernsMode",
    "VolumesFrom",
    "DeviceRequests",
]


@given(
    st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh", min_size=1, max_size=12)
    | st.sampled_from(DANGEROUS),
    st.booleans(),
)
def test_unknown_or_dangerous_key_refused(key: str, top: bool) -> None:
    """Covers code-pulse R12.4."""
    known = ALLOWED_TOP_KEYS if top else ALLOWED_HOST_KEYS
    body = valid_body()
    (body if top else body["HostConfig"])[key] = True
    if key not in known:
        assert not create(body).allowed


def test_dangerous_keys_not_in_allow_lists() -> None:
    """Covers code-pulse R12.4."""
    for key in DANGEROUS:
        assert key not in ALLOWED_TOP_KEYS
        assert key not in ALLOWED_HOST_KEYS
        for top in (True, False):
            body = valid_body()
            (body if top else body["HostConfig"])[key] = True
            assert not create(body).allowed


def test_bad_bodies_refused() -> None:
    """Covers code-pulse R12.4."""
    assert not create(b"not json").allowed
    assert not create(b"[]").allowed
    assert not create(None).allowed
    d = decide("POST", "/containers/create", {"platform": "x"}, valid_body(), lambda _i: None, CFG)
    assert not d.allowed


def _with_host(key: str, value: Any) -> dict[str, Any]:
    body = valid_body()
    body["HostConfig"][key] = value
    return body


def test_privileged_allowed_only_when_exactly_false() -> None:
    """Covers code-pulse R12.4: the spec builders send Privileged false."""
    assert create(_with_host("Privileged", False)).allowed
    bad_values: list[Any] = [True, 0, 1, "false", "true", None, [], {}]
    for value in bad_values:
        assert not create(_with_host("Privileged", value)).allowed, value
    assert create(json.dumps(_with_host("Privileged", False)).encode()).allowed
    assert not create(json.dumps(_with_host("Privileged", True)).encode()).allowed


def test_extra_hosts_allow_only_loopback_entries() -> None:
    """Covers code-pulse R12.4 and Decision 3: host names map to 127.0.0.1 only."""
    for entries in (
        [],
        None,
        ["data.example.org:127.0.0.1"],
        ["a:127.0.0.1", "b.example.org:127.0.0.1", "x-1.y:127.0.0.1"],
    ):
        assert create(_with_host("ExtraHosts", entries)).allowed, entries


def test_extra_hosts_other_entries_refused() -> None:
    """Covers code-pulse R12.4 and Decision 3."""
    refused: list[Any] = [
        ["evil:127.0.0.2"],
        ["evil:1.2.3.4"],
        ["evil:host-gateway"],
        ["evil:0.0.0.0"],
        ["evil:::1"],
        ["evil:127.0.0.1:80"],
        ["evil:127.0.0.10"],
        ["bad host:127.0.0.1"],
        ["-x.org:127.0.0.1"],
        ["x.org-:127.0.0.1"],
        [":127.0.0.1"],
        ["127.0.0.1"],
        ["a:b:127.0.0.1"],
        ["a:127.0.0.1\n"],
        ["a\n:127.0.0.1"],
        ["ok:127.0.0.1", "evil:10.0.0.1"],
        ["ok:127.0.0.1", 5],
        "ok:127.0.0.1",
        {"ok": "127.0.0.1"},
        [None],
        5,
    ]
    for entries in refused:
        assert not create(_with_host("ExtraHosts", entries)).allowed, entries

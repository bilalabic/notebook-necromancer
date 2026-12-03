"""Container engine port and its client for the Docker socket gate.

Only create, start, wait, logs and remove exist. The gate URL comes from the
``NECRO_GATE_URL`` setting and is passed in by the caller.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote

from necromancer_worker.code_pulse.sandbox.spec import ContainerSpec

log = logging.getLogger(__name__)

ERROR_CLASS_INFRASTRUCTURE = "infrastructure"


class EngineError(Exception):
    """Base class of container engine failures."""

    error_class = ERROR_CLASS_INFRASTRUCTURE


class EngineUnavailable(EngineError):
    """The gate refused the call or could not be reached."""


class ImageMissing(EngineError):
    """The image named by a spec is not present on the host."""


@dataclass(frozen=True, slots=True)
class WaitResult:
    """Outcome of waiting for a container: an exit code, or a timeout."""

    exit_code: int | None
    timed_out: bool = False


@runtime_checkable
class ContainerEngine(Protocol):
    def create(self, spec: ContainerSpec) -> str: ...

    def start(self, container_id: str) -> None: ...

    def wait(self, container_id: str, timeout_s: float) -> WaitResult: ...

    def logs(self, container_id: str, max_bytes: int) -> str: ...

    def remove(self, container_id: str) -> None: ...


class GateEngine:
    """ContainerEngine over the gate's HTTP endpoint.

    `client` is an `httpx.Client`. httpx is imported here, not at module level, so the
    fakes in `testing` stay importable where httpx is not installed.
    """

    def __init__(self, base_url: str, client: Any) -> None:
        self._httpx: Any = importlib.import_module("httpx")
        self._base = base_url.rstrip("/")
        self._client: Any = client

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any:
        url = f"{self._base}{path}"
        try:
            if timeout is None:
                response = self._client.request(method, url, json=json, params=params)
            else:
                response = self._client.request(
                    method, url, json=json, params=params, timeout=timeout
                )
        except self._httpx.TimeoutException:
            raise
        except self._httpx.HTTPError as exc:
            log.warning("gate unreachable: %s", type(exc).__name__)
            raise EngineUnavailable("container gate unreachable") from exc
        if response.status_code == 403:
            raise EngineUnavailable("container gate refused the request")
        return response

    @staticmethod
    def _check(response: Any, what: str) -> None:
        if response.status_code >= 400:
            raise EngineUnavailable(f"container {what} failed with status {response.status_code}")

    @staticmethod
    def _cid(container_id: str) -> str:
        return quote(container_id, safe="")

    def create(self, spec: ContainerSpec) -> str:
        response = self._request("POST", "/containers/create", json=spec.to_api_body())
        if response.status_code == 404:
            raise ImageMissing("image not present on the host")
        if response.status_code >= 400:
            raise EngineUnavailable(f"container create failed with status {response.status_code}")
        try:
            container_id = response.json()["Id"]
        except (ValueError, KeyError, TypeError) as exc:
            raise EngineUnavailable("container create returned no id") from exc
        if not isinstance(container_id, str) or not container_id:
            raise EngineUnavailable("container create returned no id")
        return container_id

    def start(self, container_id: str) -> None:
        response = self._request("POST", f"/containers/{self._cid(container_id)}/start")
        if response.status_code == 304:
            return
        self._check(response, "start")

    def wait(self, container_id: str, timeout_s: float) -> WaitResult:
        try:
            response = self._request(
                "POST",
                f"/containers/{self._cid(container_id)}/wait",
                timeout=timeout_s,
            )
        except self._httpx.TimeoutException:
            return WaitResult(exit_code=None, timed_out=True)
        self._check(response, "wait")
        try:
            code = response.json()["StatusCode"]
        except (ValueError, KeyError, TypeError) as exc:
            raise EngineUnavailable("container wait returned no status") from exc
        if isinstance(code, bool) or not isinstance(code, int):
            raise EngineUnavailable("container wait returned no status")
        return WaitResult(exit_code=code)

    def logs(self, container_id: str, max_bytes: int) -> str:
        response = self._request(
            "GET",
            f"/containers/{self._cid(container_id)}/logs",
            params={"stdout": "1", "stderr": "1"},
        )
        self._check(response, "logs")
        data = _demultiplex(response.content)
        return data[: max(0, max_bytes)].decode("utf-8", errors="replace")

    def remove(self, container_id: str) -> None:
        response = self._request(
            "DELETE",
            f"/containers/{self._cid(container_id)}",
            params={"force": "true", "v": "true"},
        )
        if response.status_code == 404:
            return
        self._check(response, "remove")


def gate_engine_from_env(env: Mapping[str, str]) -> GateEngine:
    """Build the gate client from ``NECRO_GATE_URL``; the only place that reads that name."""
    httpx = importlib.import_module("httpx")
    env_str = importlib.import_module("necromancer_worker.core.settings").env_str
    return GateEngine(env_str(env, "NECRO_GATE_URL"), httpx.Client())


def _demultiplex(raw: bytes) -> bytes:
    """Strip Docker's 8-byte stream frame headers; plain text passes through."""
    out = bytearray()
    pos = 0
    while pos + 8 <= len(raw):
        stream, size = raw[pos], int.from_bytes(raw[pos + 4 : pos + 8], "big")
        if stream not in (0, 1, 2) or raw[pos + 1 : pos + 4] != b"\x00\x00\x00":
            return raw
        out += raw[pos + 8 : pos + 8 + size]
        pos += 8 + size
    if pos != len(raw):
        return raw
    return bytes(out)

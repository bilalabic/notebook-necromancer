"""Classification of a probe's hop chain into a link state and reason.

Covers link-pulse R2.1-R2.4 and R2.8. ``dead`` is produced only for a GET 404 or 410 and for a
DNS NXDOMAIN; every other failure, including an outage or rate limit on either side, is
``could_not_check``.
"""

from __future__ import annotations

from collections.abc import Sequence

from necromancer_worker.link_pulse.types import Hop, LinkState, Reason

# Statuses a probe follows as redirects (the ``Location`` header is resolved by the probe).
REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})

# ``Hop.error`` values the probe records, equal to the reason codes they map to.
_ERROR_REASONS: dict[str, Reason] = {
    Reason.DNS_NXDOMAIN.value: Reason.DNS_NXDOMAIN,
    Reason.BLOCKED_ADDRESS.value: Reason.BLOCKED_ADDRESS,
    Reason.TIMEOUT.value: Reason.TIMEOUT,
    Reason.TLS_ERROR.value: Reason.TLS_ERROR,
    Reason.CONNECTION_ERROR.value: Reason.CONNECTION_ERROR,
}


def _classify_error(error: str) -> tuple[LinkState, str]:
    reason = _ERROR_REASONS.get(error, Reason.CONNECTION_ERROR)
    if reason is Reason.DNS_NXDOMAIN:
        return LinkState.DEAD, reason.value
    return LinkState.COULD_NOT_CHECK, reason.value


def _classify_status(status: int, method: str) -> tuple[LinkState, str]:
    if 200 <= status < 300:
        return LinkState.ALIVE, Reason.HTTP_2XX.value
    if status in (404, 410):
        if method.upper() == "GET":
            reason = Reason.HTTP_404 if status == 404 else Reason.HTTP_410
            return LinkState.DEAD, reason.value
        # A HEAD 404/410 is never final: the GET must confirm it (R2.5).
        return LinkState.COULD_NOT_CHECK, Reason.HTTP_OTHER.value
    if status in (401, 403):
        return LinkState.COULD_NOT_CHECK, Reason.ACCESS_DENIED.value
    if status == 429:
        return LinkState.COULD_NOT_CHECK, Reason.HTTP_429.value
    if 500 <= status < 600:
        return LinkState.COULD_NOT_CHECK, Reason.HTTP_5XX.value
    return LinkState.COULD_NOT_CHECK, Reason.HTTP_OTHER.value


def classify(hops: Sequence[Hop], redirect_limit: int) -> tuple[LinkState, str]:
    """Classify the hop chain of one probe as ``(state, reason)``.

    Only the last hop decides, except that a chain with more redirects than ``redirect_limit``
    is ``could_not_check`` / ``redirect_limit`` whatever its last hop says.
    """
    if not hops:
        return LinkState.COULD_NOT_CHECK, Reason.CONNECTION_ERROR.value
    redirects = sum(1 for hop in hops if hop.status in REDIRECT_STATUSES)
    if redirects > redirect_limit:
        return LinkState.COULD_NOT_CHECK, Reason.REDIRECT_LIMIT.value
    last = hops[-1]
    if last.error is not None:
        return _classify_error(last.error)
    if last.status is None:
        return LinkState.COULD_NOT_CHECK, Reason.HTTP_OTHER.value
    return _classify_status(last.status, last.method)

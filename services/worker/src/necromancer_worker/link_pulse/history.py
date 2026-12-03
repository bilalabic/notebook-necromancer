"""Pure history logic of link-pulse: the reference state and the transition of a new check.

Covers link-pulse R8.2-R8.6. No I/O: the checker passes the earlier states of one artifact
(newest first, as ``LinkCheckStore.previous_states`` returns them) and the new state.
"""

from __future__ import annotations

from collections.abc import Sequence

from necromancer_worker.link_pulse.types import LinkState, Transition


def reference_state(previous_newest_first: Sequence[LinkState]) -> LinkState | None:
    """Return the newest earlier state that is not ``could_not_check``, else ``None`` (R8.2)."""
    for state in previous_newest_first:
        if state is not LinkState.COULD_NOT_CHECK:
            return state
    return None


def transition(reference: LinkState | None, new: LinkState) -> Transition:
    """Return the transition of ``new`` against its reference state (R8.3-R8.6).

    A ``could_not_check`` result is ``not_checked`` and never counts as died (R8.5).
    """
    if new is LinkState.COULD_NOT_CHECK:
        return Transition.NOT_CHECKED
    if reference is LinkState.ALIVE and new in (LinkState.DEAD, LinkState.RECOVERED):
        return Transition.DIED
    if reference is LinkState.RECOVERED and new is LinkState.DEAD:
        return Transition.DIED
    if reference is LinkState.DEAD and new in (LinkState.RECOVERED, LinkState.ALIVE):
        return Transition.CAME_BACK
    if reference is None:
        return Transition.FIRST_CHECK
    return Transition.UNCHANGED

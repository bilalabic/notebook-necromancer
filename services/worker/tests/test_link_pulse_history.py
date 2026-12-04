"""Tests for the link-pulse reference state and transition logic.

Covers link-pulse R8.
"""

from __future__ import annotations

import itertools

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.link_pulse.history import reference_state, transition
from necromancer_worker.link_pulse.types import LinkState, Transition

_ALL_STATES = tuple(LinkState)
_states = st.sampled_from(_ALL_STATES)
_sequences = st.lists(_states, max_size=12)


def _reference_reference(oldest_first: list[LinkState]) -> LinkState | None:
    """Independent reference: scan the history from the oldest end, keeping the last real state."""
    chosen: LinkState | None = None
    for state in oldest_first:
        if state != LinkState.COULD_NOT_CHECK:
            chosen = state
    return chosen


def _reference_transition(reference: LinkState | None, new: LinkState) -> Transition:
    """Independent reference written as a lookup table over (reference, new)."""
    if new == LinkState.COULD_NOT_CHECK:
        return Transition.NOT_CHECKED
    table: dict[tuple[LinkState | None, LinkState], Transition] = {
        (LinkState.ALIVE, LinkState.DEAD): Transition.DIED,
        (LinkState.ALIVE, LinkState.RECOVERED): Transition.DIED,
        (LinkState.RECOVERED, LinkState.DEAD): Transition.DIED,
        (LinkState.DEAD, LinkState.RECOVERED): Transition.CAME_BACK,
        (LinkState.DEAD, LinkState.ALIVE): Transition.CAME_BACK,
    }
    if (reference, new) in table:
        return table[(reference, new)]
    return Transition.FIRST_CHECK if reference is None else Transition.UNCHANGED


@given(_sequences)
def test_reference_state_matches_independent_reference(oldest_first: list[LinkState]) -> None:
    """Covers link-pulse R8.2. The reference state skips could_not_check checks."""
    newest_first = list(reversed(oldest_first))
    assert reference_state(newest_first) == _reference_reference(oldest_first)


@given(_sequences)
def test_reference_state_is_never_could_not_check(newest_first: list[LinkState]) -> None:
    """Covers link-pulse R8.2. The reference is never could_not_check."""
    assert reference_state(newest_first) != LinkState.COULD_NOT_CHECK


@given(_states, st.lists(st.just(LinkState.COULD_NOT_CHECK), max_size=6), _sequences)
def test_reference_state_ignores_leading_could_not_check(
    state: LinkState, noise: list[LinkState], rest: list[LinkState]
) -> None:
    """Covers link-pulse R8.2. Newer could_not_check checks do not hide the older real state."""
    if state == LinkState.COULD_NOT_CHECK:
        return
    assert reference_state([*noise, state, *rest]) == state


def test_reference_state_none_without_history() -> None:
    """Covers link-pulse R8.2. No earlier check, or only could_not_check, gives None."""
    assert reference_state([]) is None
    assert reference_state([LinkState.COULD_NOT_CHECK] * 3) is None


@given(st.one_of(st.none(), _states), _states)
def test_transition_matches_independent_reference(
    reference: LinkState | None, new: LinkState
) -> None:
    """Covers link-pulse R8.3, R8.4, R8.5 and R8.6 over every (reference, new) pair."""
    assert transition(reference, new) == _reference_transition(reference, new)


def test_transition_full_table() -> None:
    """Covers link-pulse R8.3-R8.6. Every reference and new state pair is exercised."""
    references: tuple[LinkState | None, ...] = (None, *_ALL_STATES)
    for reference, new in itertools.product(references, _ALL_STATES):
        assert transition(reference, new) == _reference_transition(reference, new)


def test_transition_died_cases() -> None:
    """Covers link-pulse R8.3. Alive to dead or recovered, and recovered to dead, died."""
    assert transition(LinkState.ALIVE, LinkState.DEAD) is Transition.DIED
    assert transition(LinkState.ALIVE, LinkState.RECOVERED) is Transition.DIED
    assert transition(LinkState.RECOVERED, LinkState.DEAD) is Transition.DIED


def test_transition_came_back_cases() -> None:
    """Covers link-pulse R8.4. Dead to recovered or alive is came_back."""
    assert transition(LinkState.DEAD, LinkState.RECOVERED) is Transition.CAME_BACK
    assert transition(LinkState.DEAD, LinkState.ALIVE) is Transition.CAME_BACK


def test_transition_could_not_check_is_not_checked() -> None:
    """Covers link-pulse R8.5. A could_not_check result is never counted as died."""
    for reference in (None, *_ALL_STATES):
        assert transition(reference, LinkState.COULD_NOT_CHECK) is Transition.NOT_CHECKED


def test_transition_first_check_and_unchanged() -> None:
    """Covers link-pulse R8.6. No reference is first_check, an equal state is unchanged."""
    assert transition(None, LinkState.ALIVE) is Transition.FIRST_CHECK
    assert transition(None, LinkState.DEAD) is Transition.FIRST_CHECK
    assert transition(LinkState.ALIVE, LinkState.ALIVE) is Transition.UNCHANGED
    assert transition(LinkState.DEAD, LinkState.DEAD) is Transition.UNCHANGED
    assert transition(LinkState.RECOVERED, LinkState.RECOVERED) is Transition.UNCHANGED
    assert transition(LinkState.RECOVERED, LinkState.ALIVE) is Transition.UNCHANGED


def test_alive_could_not_check_dead_gives_died() -> None:
    """Covers link-pulse R8.2 and R8.3. The could_not_check check in between is skipped."""
    previous_newest_first = [LinkState.COULD_NOT_CHECK, LinkState.ALIVE]
    reference = reference_state(previous_newest_first)
    assert reference is LinkState.ALIVE
    assert transition(reference, LinkState.DEAD) is Transition.DIED


@given(_sequences)
def test_replayed_history_matches_reference(states_oldest_first: list[LinkState]) -> None:
    """Covers link-pulse R8.2-R8.6. Replaying a run sequence gives the reference transitions."""
    seen_newest_first: list[LinkState] = []
    seen_oldest_first: list[LinkState] = []
    for new in states_oldest_first:
        reference = reference_state(seen_newest_first)
        expected_reference = _reference_reference(seen_oldest_first)
        assert reference == expected_reference
        assert transition(reference, new) == _reference_transition(expected_reference, new)
        seen_newest_first.insert(0, new)
        seen_oldest_first.append(new)

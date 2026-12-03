"""Primary revision choice for a code snapshot (code-pulse R1.10-R1.12)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime

from necromancer_worker.code_pulse.types import Commit, RevisionChoice, RevisionSource


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("commit date must be timezone-aware")
    return moment.astimezone(UTC)


def choose_revision(commits: Sequence[Commit], publication_date: date) -> RevisionChoice:
    """Pick the last commit on or before the publication date, by UTC commit date.

    With no such commit, fall back to the earliest commit. An empty history gives
    source CURRENT with no sha.
    """
    if not commits:
        return RevisionChoice(None, None, RevisionSource.CURRENT, "no_commits")
    normalised = sorted((_utc(c.committed_at), c.sha) for c in commits)
    before = [item for item in normalised if item[0].date() <= publication_date]
    if before:
        moment, sha = before[-1]
        return RevisionChoice(sha, moment, RevisionSource.PUBLICATION_DATE, None)
    moment, sha = normalised[0]
    return RevisionChoice(
        sha, moment, RevisionSource.EARLIEST_COMMIT, "no_commit_before_publication"
    )

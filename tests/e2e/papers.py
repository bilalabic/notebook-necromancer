"""The two demo papers the harness drives. Identifiers only: no result values of any paper."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class PaperCase:
    """One target of the golden path, as listed in docs/demo-papers.md."""

    key: str
    number: int
    doi: str
    repo: str
    notebook: str
    expect: Literal["fix_tried", "runs"]
    level: int = 1  # requested verification level: 1 is the smoke test (code-pulse R1)


EMOGI = PaperCase(
    key="emogi",
    number=6,
    doi="10.1038/s42256-021-00325-y",
    repo="schulter/EMOGI",
    notebook="example/create_toy_example.ipynb",
    expect="fix_tried",
)

MOVIE_SCENES = PaperCase(
    key="movie_scenes",
    number=9,
    doi="10.1371/journal.pone.0228579",
    repo="llafcode/The_FSD_dataset",
    notebook="Story Related Scene Classification in the Flintstones.ipynb",
    expect="runs",
)

CASES = (EMOGI, MOVIE_SCENES)

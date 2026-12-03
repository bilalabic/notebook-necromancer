"""Reading the produced value or figure at a claim's output locator.

Covers verifier R6.1, R6.2, R6.3. A locator is fixed from the cell source before any output is
read. These functions take the locator and the recorded output only: the paper's value is never
an input, so a produced value cannot be chosen by its closeness to the paper.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import PurePosixPath, PureWindowsPath

from necromancer_worker.verifier.numbers import parse_number
from necromancer_worker.verifier.ports import CellOutput
from necromancer_worker.verifier.types import Locator

_NUMBER_TOKEN = re.compile(
    r"""
    (?<![A-Za-z0-9_.])
    [+\-\u2212]?
    (?:
        (?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?
        |
        \.[0-9]+
    )
    (?:[eE][+\-]?[0-9]+)?
    %?
    """,
    re.VERBOSE,
)


def _numbers(text: str) -> Iterator[Decimal]:
    """Yield the parseable numbers of ``text`` in reading order."""
    for match in _NUMBER_TOKEN.finditer(text):
        value = parse_number(match.group(0))
        if value is not None:
            yield value


def _labeled_value(label: str, texts: tuple[str, ...]) -> Decimal | None:
    label = label.strip()
    if not label:
        return None
    for text in texts:
        for line in text.splitlines():
            start = line.find(label)
            while start != -1:
                after = line[start + len(label) :]
                for value in _numbers(after):
                    return value
                start = line.find(label, start + 1)
    return None


def _ordinal_value(ordinal: int, texts: tuple[str, ...]) -> Decimal | None:
    if ordinal < 1:
        return None
    seen = 0
    for text in texts:
        for value in _numbers(text):
            seen += 1
            if seen == ordinal:
                return value
    return None


def read_value(locator: Locator, output: CellOutput) -> Decimal | None:
    """Return the number at ``locator`` in the cell's text outputs, or None.

    ``labeled_value`` takes the first parseable number after the label on the same text line;
    ``ordinal_value`` takes the nth (1-based) number of the text outputs in order. Other locator
    kinds and locators without their field give None.
    """
    if locator.kind == "labeled_value" and locator.label is not None:
        return _labeled_value(locator.label, output.texts)
    if locator.kind == "ordinal_value" and locator.ordinal is not None:
        return _ordinal_value(locator.ordinal, output.texts)
    return None


def _base_name(name: str) -> str:
    return PurePosixPath(PureWindowsPath(name).as_posix()).name


def figure_file(locator: Locator, output: CellOutput) -> str | None:
    """Return the produced file name of a ``figure_file`` locator, or None.

    The name is returned only when the cell produced it: an exact match of the recorded file
    names, else a match on the base name (the source may name a path, the run records names).
    """
    if locator.kind != "figure_file" or not locator.file_name:
        return None
    if locator.file_name in output.figure_files:
        return locator.file_name
    wanted = _base_name(locator.file_name)
    if not wanted:
        return None
    for produced in output.figure_files:
        if _base_name(produced) == wanted:
            return produced
    return None

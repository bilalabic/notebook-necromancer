"""Numeric-literal and operator guard. Covers repair-loop R8.2.

A repair may fix plumbing (versions, imports, paths, platform calls, hardware fallbacks) and
never a formula or a parameter (necro-rules 2 and 3). This guard compares the tokens of the old
and the new text and rejects the change when a NUMBER token or an arithmetic or comparison
operator was added, removed or changed. It reads nothing but the two texts, so it needs no
target number and none of the paper's claims.

Not counted, so a change there passes:

* import statements (any logical line that starts with ``import`` or ``from``);
* the contents of string literals, which covers path strings and device strings ("cpu",
  "cuda", "cuda:N", "mps") because a string is one token that is never compared;
* a ``/`` next to a string literal (``Path(root) / "data"``), which joins a path;
* a decorator ``@`` at the start of a statement;
* comments, blank lines and layout;
* IPython magics and shell escapes (``%pip``, ``!pip``), which are stripped first;
* dependency files (``requirements.txt``, ``environment.yml``, ``pyproject.toml``).

Every other file is checked the same way, so a changed parameter in a configuration file is
caught too. Text that cannot be tokenized is rejected, never accepted (fail closed). Numbers and
operators inside the braces of an f-string are counted: only its literal text is exempt.
"""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Final

from necromancer_worker.repair.protection import ProtectionResult

# The verdict has the shape of the protection verdict, so ``check_proposal`` can return either.
GuardResult = ProtectionResult

REASON: Final[str] = "changes a formula or parameter"
_UNREADABLE: Final[str] = "cannot be checked for formula or parameter changes"

_DEPENDENCY_NAMES: Final[frozenset[str]] = frozenset(
    {"requirements.txt", "environment.yml", "environment.yaml", "pyproject.toml"}
)

_OPERATORS: Final[frozenset[str]] = frozenset(
    {
        "+", "-", "*", "/", "//", "%", "**", "@", "<<", ">>", "&", "|", "^", "~",
        "+=", "-=", "*=", "/=", "//=", "%=", "**=", "@=", "<<=", ">>=", "&=", "|=", "^=",
        "<", ">", "<=", ">=", "==", "!=", "<>",
    }
)  # fmt: skip

_STRING_TOKENS: Final[frozenset[int]] = frozenset(
    {tokenize.STRING, tokenize.FSTRING_START, tokenize.FSTRING_END}
)
_SKIPPED_TOKENS: Final[frozenset[int]] = frozenset(
    {tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT}
)
_MAGIC_ASSIGNMENT: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_][\w.]*\s*=\s*[!%]")


def _is_dependency_file(path: str) -> bool:
    name = PurePosixPath(path.replace("\\", "/")).name.lower()
    return name in _DEPENDENCY_NAMES or (name.startswith("requirements") and name.endswith(".txt"))


def _is_magic(line: str) -> bool:
    stripped = line.lstrip()
    return stripped.startswith(("%", "!")) or _MAGIC_ASSIGNMENT.match(stripped) is not None


def _ends_with_backslash(line: str) -> bool:
    return line.rstrip("\r\n").endswith("\\")


def strip_magics(text: str) -> str:
    """Blank out IPython magic and shell lines, keeping a ``%`` that continues an expression.

    A line counts as a magic only at the start of a statement: not inside brackets, not inside a
    string and not after a backslash continuation. Lines that continue a magic with a trailing
    backslash are blanked with it.
    """
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    depth = 0
    delimiter: str | None = None
    continued = False
    index = 0
    while index < len(lines):
        line = lines[index]
        if depth == 0 and delimiter is None and not continued and _is_magic(line):
            while _ends_with_backslash(lines[index]) and index + 1 < len(lines):
                index += 1
            out.append("\n")
            index += 1
            continue
        position = 0
        while position < len(line):
            char = line[position]
            if delimiter is not None:
                if char == "\\":
                    position += 2
                elif line.startswith(delimiter, position):
                    position += len(delimiter)
                    delimiter = None
                else:
                    position += 1
                continue
            if char == "#":
                break
            if char in "'\"":
                delimiter = char * 3 if line.startswith(char * 3, position) else char
                position += len(delimiter)
                continue
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth = max(0, depth - 1)
            position += 1
        if delimiter in ("'", '"') and not _ends_with_backslash(line):
            delimiter = None
        continued = delimiter is None and _ends_with_backslash(line)
        out.append(line)
        index += 1
    return "".join(out)


def _statements(text: str) -> Iterator[list[tokenize.TokenInfo]]:
    """Yield the tokens of each simple statement; ``;`` ends a statement as NEWLINE does."""
    current: list[tokenize.TokenInfo] = []
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in _SKIPPED_TOKENS:
            continue
        if token.type in (tokenize.NEWLINE, tokenize.ENDMARKER) or (
            token.type == tokenize.OP and token.string == ";"
        ):
            if current:
                yield current
            current = []
            continue
        current.append(token)
    if current:
        yield current


def _is_import_statement(statement: list[tokenize.TokenInfo]) -> bool:
    first = statement[0]
    return first.type == tokenize.NAME and first.string in ("import", "from")


def _joins_path(statement: list[tokenize.TokenInfo], index: int) -> bool:
    """Return whether the ``/`` at ``index`` has a string literal as a neighbour."""
    neighbours = []
    if index > 0:
        neighbours.append(statement[index - 1])
    if index + 1 < len(statement):
        neighbours.append(statement[index + 1])
    return any(token.type in _STRING_TOKENS for token in neighbours)


def _guarded_tokens(text: str) -> list[tuple[str, str]]:
    """Return the NUMBER and operator tokens that count, in order."""
    found: list[tuple[str, str]] = []
    for statement in _statements(strip_magics(text)):
        if _is_import_statement(statement):
            continue
        for index, token in enumerate(statement):
            if token.type == tokenize.NUMBER:
                found.append(("NUMBER", token.string))
            elif token.type == tokenize.OP and token.string in _OPERATORS:
                if token.string == "@" and index == 0:
                    continue
                if token.string == "/" and _joins_path(statement, index):
                    continue
                found.append(("OP", token.string))
    return found


def check_literals(path: str, before: str, after: str) -> GuardResult:
    """Reject a change that adds, removes or changes a number or an arithmetic/comparison operator.

    ``path`` selects the exemption for dependency files; ``before`` and ``after`` are the old and
    new text of a ``.py`` file, a notebook cell or another file.
    """
    if before == after or _is_dependency_file(path):
        return GuardResult.accept()
    try:
        old_tokens = _guarded_tokens(before)
        new_tokens = _guarded_tokens(after)
    except (tokenize.TokenError, SyntaxError, ValueError):
        return GuardResult.reject(f"{path} {_UNREADABLE}")
    if old_tokens != new_tokens:
        return GuardResult.reject(REASON)
    return GuardResult.accept()

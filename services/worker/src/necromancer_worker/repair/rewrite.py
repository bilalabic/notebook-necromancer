"""Apply a recipe's ``before``/``after`` pattern to code. Covers repair-loop R4.7.

``apply_pattern`` rewrites Python source (a ``.py`` file or one notebook cell) as a syntax-tree
rewrite with libcst. Patterns are Python text with ``$name`` metavariables. A metavariable binds
one expression (or one name) of the source, and the same name used twice must bind equal code.
Inside a string literal a metavariable binds the matching piece of the string text, so a path
prefix can be swapped without touching the rest of the path.

Only the matched nodes are replaced. Comments, blank lines, quoting and the formatting of every
other line are kept, so the reported diff is the smallest change. When nothing matches, or the
patterns or the source do not parse, or the result would not parse, the result is ``None`` and
the recipe counts as not matching.

Three pattern shapes exist:

* an expression pattern with an expression ``after`` replaces the matching expression nodes,
  adding parentheses only where the new node would change the meaning of its surroundings;
* any other pattern is a run of whole statements; it replaces a matching run of consecutive
  statements in any block, keeping the comments above the run and the comment at the end of its
  last line, and an empty ``after`` deletes the run;
* ``apply_line`` replaces a whole line of a dependency file by exact text.

This module holds no recipe knowledge: every behaviour comes from the patterns it is given.
"""

from __future__ import annotations

import dataclasses
import logging
import re
from collections.abc import Callable, Iterator
from typing import Any, Final, cast

import libcst as cst
from libcst import MaybeSentinel

_LOG = logging.getLogger(__name__)

# ``$name`` becomes this prefix plus the name before parsing, so patterns are valid Python.
_PREFIX: Final = "_necro_mv_"
_META: Final = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_MARK: Final = re.compile(re.escape(_PREFIX) + r"([A-Za-z_][A-Za-z0-9_]*)")
_LINE: Final = re.compile(r"[^\n]*\n|[^\n]+")

# Fields that carry only formatting or tokens: ignored when matching, copied when rebuilding.
_FORMAT_FIELDS: Final = frozenset(
    {
        "comma",
        "semicolon",
        "lpar",
        "rpar",
        "lbracket",
        "rbracket",
        "lbrace",
        "rbrace",
        "equal",
        "colon",
        "first_colon",
        "second_colon",
        "leading_lines",
        "lines_after_decorators",
        "leading_whitespace",
        "trailing_whitespace",
        "header",
        "footer",
        "indent",
    }
)

# Parents in which a replacement of the given kind needs no parentheses.
_LOOSE_SAFE: Final = frozenset(
    {
        cst.Arg,
        cst.Element,
        cst.DictElement,
        cst.Expr,
        cst.Return,
        cst.Assign,
        cst.AugAssign,
        cst.AnnAssign,
        cst.Index,
    }
)
_STRICT_SAFE: Final = frozenset({cst.Expr, cst.Return, cst.Assign})
_LOOSE_KINDS: Final = (
    cst.BinaryOperation,
    cst.BooleanOperation,
    cst.UnaryOperation,
    cst.Comparison,
    cst.IfExp,
    cst.Lambda,
    cst.Await,
)
_STRICT_KINDS: Final = (cst.Tuple, cst.Yield)

_Binding = cst.CSTNode | str
_Bindings = dict[str, _Binding]
_Post = Callable[[cst.CSTNode, cst.CSTNode | None], cst.CSTNode]


class _Unbound(Exception):
    """A metavariable of ``after`` has no usable binding."""


def _skipped(name: str) -> bool:
    return name in _FORMAT_FIELDS or name.startswith("whitespace")


def _fields(node: cst.CSTNode) -> tuple[dataclasses.Field[Any], ...]:
    return dataclasses.fields(cast("Any", node))


def _is_mv(node: cst.CSTNode) -> bool:
    return isinstance(node, cst.Name) and node.value.startswith(_PREFIX)


def _mv_name(node: cst.Name) -> str:
    return node.value[len(_PREFIX) :]


def _has_marks(node: cst.CSTNode) -> bool:
    return isinstance(node, cst.SimpleString) and _MARK.search(node.raw_value) is not None


# --- matching ---------------------------------------------------------------------------------


def _bind(bindings: _Bindings, name: str, value: _Binding) -> bool:
    if name not in bindings:
        bindings[name] = value
        return True
    old = bindings[name]
    if isinstance(old, str) and isinstance(value, str):
        return old == value
    if isinstance(old, cst.CSTNode) and isinstance(value, cst.CSTNode):
        return _match(old, value, {})
    return False


def _match_string(pattern: cst.SimpleString, target: cst.SimpleString, bindings: _Bindings) -> bool:
    if pattern.prefix.lower() != target.prefix.lower():
        return False
    parts = _MARK.split(pattern.raw_value)
    seen: set[str] = set()
    regex = ""
    for index, part in enumerate(parts):
        if index % 2 == 0:
            regex += re.escape(part)
        elif part in seen:
            regex += f"(?P={part})"
        else:
            seen.add(part)
            regex += f"(?P<{part}>.*?)"
    found = re.fullmatch(regex, target.raw_value, re.DOTALL)
    if found is None:
        return False
    return all(_bind(bindings, name, found.group(name)) for name in seen)


def _match_value(pattern: object, target: object, bindings: _Bindings) -> bool:
    if isinstance(pattern, MaybeSentinel) or isinstance(target, MaybeSentinel):
        return True
    if isinstance(pattern, cst.CSTNode) and isinstance(target, cst.CSTNode):
        return _match(pattern, target, bindings)
    if isinstance(pattern, tuple | list) and isinstance(target, tuple | list):
        return len(pattern) == len(target) and all(
            _match_value(p, t, bindings) for p, t in zip(pattern, target, strict=True)
        )
    return bool(pattern == target)


def _match(pattern: cst.CSTNode, target: cst.CSTNode, bindings: _Bindings) -> bool:
    """Return whether ``target`` has the shape of ``pattern``, filling ``bindings``."""
    if isinstance(pattern, cst.Name) and _is_mv(pattern):
        return isinstance(target, cst.BaseExpression) and _bind(bindings, _mv_name(pattern), target)
    if type(pattern) is not type(target):
        return False
    if isinstance(pattern, cst.SimpleString) and _has_marks(pattern):
        return isinstance(target, cst.SimpleString) and _match_string(pattern, target, bindings)
    for field in _fields(pattern):
        if _skipped(field.name):
            continue
        if not _match_value(getattr(pattern, field.name), getattr(target, field.name), bindings):
            return False
    return True


# --- traversal --------------------------------------------------------------------------------


def _children(node: cst.CSTNode) -> Iterator[cst.CSTNode]:
    for field in _fields(node):
        if _skipped(field.name):
            continue
        value = getattr(node, field.name)
        if isinstance(value, cst.CSTNode):
            yield value
        elif isinstance(value, tuple | list):
            yield from (item for item in value if isinstance(item, cst.CSTNode))


def _variables(node: cst.CSTNode) -> set[str]:
    """Return the metavariable names used anywhere under ``node``."""
    found: set[str] = set()
    if isinstance(node, cst.Name) and _is_mv(node):
        found.add(_mv_name(node))
    elif isinstance(node, cst.SimpleString):
        found.update(_MARK.findall(node.raw_value))
    for child in _children(node):
        found |= _variables(child)
    return found


def _transform(node: cst.CSTNode, post: _Post, parent: cst.CSTNode | None = None) -> cst.CSTNode:
    """Rebuild ``node`` bottom-up; ``post`` sees each rebuilt node with its original parent."""
    changes: dict[str, object] = {}
    for field in _fields(node):
        if _skipped(field.name):
            continue
        value = getattr(node, field.name)
        if isinstance(value, cst.CSTNode):
            new_value = _transform(value, post, node)
            if new_value is not value:
                changes[field.name] = new_value
        elif isinstance(value, tuple | list) and any(isinstance(v, cst.CSTNode) for v in value):
            items = [_transform(v, post, node) if isinstance(v, cst.CSTNode) else v for v in value]
            if any(new is not old for new, old in zip(items, value, strict=True)):
                changes[field.name] = tuple(items)
    rebuilt = node.with_changes(**changes) if changes else node
    return post(rebuilt, parent)


# --- building replacements --------------------------------------------------------------------


def _parens(node: cst.CSTNode) -> tuple[object, ...]:
    """Return the opening parentheses of ``node`` (empty when it has none)."""
    return tuple(cast("Any", getattr(node, "lpar", ())))


def _needs_parens(node: cst.CSTNode, parent: cst.CSTNode | None) -> bool:
    if not isinstance(node, cst.BaseExpression) or _parens(node):
        return False
    if parent is None:
        return False
    if isinstance(node, cst.NamedExpr):
        return True
    if isinstance(node, _STRICT_KINDS):
        return type(parent) not in _STRICT_SAFE
    if isinstance(node, _LOOSE_KINDS):
        return type(parent) not in _LOOSE_SAFE
    return False


def _parenthesize(node: cst.CSTNode) -> cst.CSTNode:
    return node.with_changes(lpar=[cst.LeftParen()], rpar=[cst.RightParen()])


def _substituter(bindings: _Bindings) -> _Post:
    """Return a ``_transform`` callback that fills metavariables from ``bindings``."""

    def post(node: cst.CSTNode, parent: cst.CSTNode | None) -> cst.CSTNode:
        if isinstance(node, cst.Name) and _is_mv(node):
            value = bindings.get(_mv_name(node))
            if not isinstance(value, cst.CSTNode):
                raise _Unbound(_mv_name(node))
            return _parenthesize(value) if _needs_parens(value, parent) else value
        if isinstance(node, cst.SimpleString) and _has_marks(node):
            raw = node.raw_value
            pieces = _MARK.split(raw)
            for index in range(1, len(pieces), 2):
                text = bindings.get(pieces[index])
                if not isinstance(text, str):
                    raise _Unbound(pieces[index])
                pieces[index] = text
            return cst.SimpleString(
                value=node.prefix + node.quote + "".join(pieces) + node.quote,
                lpar=node.lpar,
                rpar=node.rpar,
            )
        return node

    return post


def _fit_expression(
    new: cst.CSTNode, original: cst.CSTNode, parent: cst.CSTNode | None
) -> cst.CSTNode:
    """Keep the parentheses the original node had; add some only where the meaning needs them."""
    if _parens(original) and not _parens(new):
        old = cast("Any", original)
        return new.with_changes(lpar=old.lpar, rpar=old.rpar)
    return _parenthesize(new) if _needs_parens(new, parent) else new


def _statement_run(
    after: tuple[cst.BaseStatement, ...],
    bindings: _Bindings,
    first: cst.CSTNode,
    last: cst.CSTNode,
) -> list[cst.BaseStatement]:
    """Return ``after`` filled in, carrying over the comments around the replaced run."""
    run = [cast("cst.BaseStatement", _transform(s, _substituter(bindings))) for s in after]
    if not run:
        return run
    above = tuple(getattr(first, "leading_lines", ()))
    own = tuple(getattr(run[0], "leading_lines", ()))
    run[0] = run[0].with_changes(leading_lines=above + own)
    if isinstance(last, cst.SimpleStatementLine) and isinstance(run[-1], cst.SimpleStatementLine):
        run[-1] = run[-1].with_changes(trailing_whitespace=last.trailing_whitespace)
    return run


# --- public API -------------------------------------------------------------------------------


def _lone_expression(module: cst.Module) -> cst.BaseExpression | None:
    if len(module.body) != 1:
        return None
    line = module.body[0]
    if not isinstance(line, cst.SimpleStatementLine) or len(line.body) != 1:
        return None
    statement = line.body[0]
    return statement.value if isinstance(statement, cst.Expr) else None


def _parse_pattern(text: str) -> cst.Module | None:
    try:
        return cst.parse_module(_META.sub(_PREFIX + r"\1", text))
    except (cst.ParserSyntaxError, cst.CSTValidationError):
        return None


def apply_pattern(source: str, before: str, after: str) -> str | None:
    """Rewrite every match of ``before`` in ``source`` as ``after``; ``None`` when none match.

    ``before`` and ``after`` are Python text with ``$name`` metavariables; every metavariable of
    ``after`` must appear in ``before``. The result always parses as Python.
    """
    if _PREFIX in source:
        return None
    pattern, template = _parse_pattern(before), _parse_pattern(after)
    if pattern is None or template is None or not pattern.body:
        _LOG.warning("recipe pattern does not parse; treated as not matching")
        return None
    pattern_expr, template_expr = _lone_expression(pattern), _lone_expression(template)
    if pattern_expr is not None and _is_mv(pattern_expr):
        _LOG.warning("recipe pattern is a bare metavariable; treated as not matching")
        return None
    if not _variables(template) <= _variables(pattern):
        _LOG.warning("recipe after-pattern uses a metavariable the before-pattern lacks")
        return None
    try:
        module = cst.parse_module(source)
    except (cst.ParserSyntaxError, cst.CSTValidationError):
        return None

    hits = 0

    def expression_post(node: cst.CSTNode, parent: cst.CSTNode | None) -> cst.CSTNode:
        nonlocal hits
        if pattern_expr is None or template_expr is None:
            return node
        bindings: _Bindings = {}
        if not _match(pattern_expr, node, bindings):
            return node
        hits += 1
        filled = _transform(template_expr, _substituter(bindings))
        return _fit_expression(filled, node, parent)

    def statement_post(node: cst.CSTNode, parent: cst.CSTNode | None) -> cst.CSTNode:
        nonlocal hits
        if not isinstance(node, cst.Module | cst.IndentedBlock):
            return node
        body, size = list(node.body), len(pattern.body)
        out: list[cst.BaseStatement] = []
        index = 0
        while index < len(body):
            bindings: _Bindings = {}
            window = body[index : index + size]
            if len(window) == size and all(
                _match(p, t, bindings) for p, t in zip(pattern.body, window, strict=True)
            ):
                hits += 1
                out.extend(_statement_run(tuple(template.body), bindings, window[0], window[-1]))
                index += size
            else:
                out.append(body[index])
                index += 1
        if len(out) == len(body) and all(a is b for a, b in zip(out, body, strict=True)):
            return node
        if not out and isinstance(node, cst.IndentedBlock):
            out = [cst.SimpleStatementLine((cst.Pass(),))]
        return node.with_changes(body=out)

    use_expression = pattern_expr is not None and template_expr is not None
    try:
        rewritten = _transform(module, expression_post if use_expression else statement_post)
    except (_Unbound, cst.CSTValidationError):
        return None
    if hits == 0:
        return None
    code = cast("cst.Module", rewritten).code
    try:
        cst.parse_module(code)
    except (cst.ParserSyntaxError, cst.CSTValidationError):
        return None
    return code


def apply_line(text: str, before: str, after: str) -> str | None:
    """Replace each line of ``text`` equal to ``before`` by ``after``; ``None`` when none match.

    Used for dependency files. The comparison is exact (line ending aside) and the line ending
    is kept. An empty ``after`` removes the line. Patterns that span lines never match.
    """
    if not before or "\n" in before or "\r" in before or "\n" in after or "\r" in after:
        return None
    out: list[str] = []
    hit = False
    for segment in _LINE.findall(text):
        ending = "\r\n" if segment.endswith("\r\n") else "\n" if segment.endswith("\n") else ""
        body = segment[: len(segment) - len(ending)]
        if body != before:
            out.append(segment)
            continue
        hit = True
        if after:
            out.append(after + ending)
    return "".join(out) if hit else None

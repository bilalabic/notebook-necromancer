"""Breakage classification of a failing step. Covers repair-loop R6.1-R6.8.

The kinds are the breakage types of ``docs/product.md``. The classifier only reads the masked
error text of the failing step, its signature and the cell sources. Error text and cell sources
come from a paper's repository: they are data. They are matched with regular expressions and
parsed with ``ast``; nothing is evaluated, imported, fetched or followed.

The rules run in a fixed order and the first match wins:

1. a failed install step is ``install``;
2. a missing module is ``missing-dependency``, except ``google.colab``, which is
   ``platform-lock-in`` (R6.2, R6.5);
3. ``FileNotFoundError`` for ``/kaggle/input`` is ``platform-lock-in``, for another absolute or
   home path ``author-path`` (R6.4, R6.5);
4. ``NameError`` for a name that a later cell of the same notebook defines is ``cell-order``
   (R6.6);
5. an HTTP or URL read error on a data URL is ``dead-data-link``; a connection error to any other
   host is ``external-service`` (R6.3, R6.8);
6. a CUDA or GPU error is ``hardware-fallback`` (R6.7);
7. ``AttributeError``, ``ImportError`` or ``TypeError`` that names an installed package's API is
   ``package-version`` (R6.1);
8. anything else is ``unknown`` and goes to the repair agent.

A data URL is a URL whose path ends in a data file extension, or any URL read through a data
reader that the traceback or the failing cell shows. The standard library is not a package: a
removed standard library API is ``unknown``, not ``package-version``.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Sequence
from enum import StrEnum
from urllib.parse import urlsplit

from necromancer_worker.repair.signature import UNKNOWN_PACKAGE
from necromancer_worker.repair.types import FailingStep, RepairCell, Signature


class BreakageKind(StrEnum):
    """The plumbing breakage types plus ``install`` and ``unknown`` (design "Breakage rules")."""

    PACKAGE_VERSION = "package-version"
    MISSING_DEPENDENCY = "missing-dependency"
    DEAD_DATA_LINK = "dead-data-link"
    AUTHOR_PATH = "author-path"
    PLATFORM_LOCK_IN = "platform-lock-in"
    CELL_ORDER = "cell-order"
    HARDWARE = "hardware-fallback"
    EXTERNAL_SERVICE = "external-service"
    INSTALL = "install"
    UNKNOWN = "unknown"


_MODULE_NOT_FOUND = re.compile(r"No module named ['\"]?([\w.]+)['\"]?")
_CANNOT_IMPORT = re.compile(r"cannot import name ['\"]?[\w.]+['\"]? from ['\"]([\w.]+)['\"]")
_MODULE_ATTRIBUTE = re.compile(r"module ['\"]([\w.]+)['\"] has no attribute")
_NAME_ERROR = re.compile(r"name ['\"](\w+)['\"] is not defined")

_PLATFORM_MODULE = "google.colab"
_PLATFORM_PATH = re.compile(r"(?<![\w.])/kaggle/(?:input|working)\b|(?<![\w.])/content/drive\b")
# An absolute or home path that starts a word or a quoted string. A URL does not match: its
# slashes follow a colon or another slash.
_ABSOLUTE_PATH = re.compile(
    r"""(?:^|(?<=[\s'"(=]))(?:~[A-Za-z_]?[\w.\-]*[\\/]|[A-Za-z]:[\\/]|\\{2,}[\w.$\-]|/(?=[^\s'"/]))"""
)

_URL = re.compile(r"""(?:https?|ftps?)://[^\s'"<>)\]]+""", re.IGNORECASE)
_REQUEST_URL = re.compile(r"""\burl:\s*([^\s'"<>)\]]+)""", re.IGNORECASE)
_DATA_EXTENSIONS = frozenset(
    {
        ".csv", ".tsv", ".txt", ".json", ".jsonl", ".ndjson", ".parquet", ".feather", ".xlsx",
        ".xls", ".ods", ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".tar", ".npy", ".npz",
        ".h5", ".hdf5", ".hdf", ".pkl", ".pickle", ".mat", ".arff", ".sav", ".dta", ".rds",
        ".rdata", ".data", ".dat", ".xml", ".nc", ".fits", ".sas7bdat", ".orc", ".avro",
    }
)  # fmt: skip
_DATA_READER = re.compile(
    r"\bread_(?:csv|table|excel|json|parquet|feather|hdf|fwf|pickle|stata|sas|spss|xml|orc)\b"
    r"|\burlretrieve\b|\bload_dataset\b|\bfetch_openml\b|\bget_file\b|\bloadtxt\b|\bgenfromtxt\b"
    r"|\bdownload",
    re.IGNORECASE,
)
# Errors raised while reading a URL (HTTP status or transport).
_URL_READ_ERRORS = frozenset(
    {
        "HTTPError", "HTTPStatusError", "URLError", "ContentTooShortError", "RemoteDisconnected",
        "IncompleteRead", "TooManyRedirects", "ConnectionError", "ConnectTimeout", "ReadTimeout",
        "Timeout", "MaxRetryError", "NewConnectionError", "ProxyError", "SSLError", "ConnectError",
        "ConnectionRefusedError", "ConnectionResetError", "ConnectionAbortedError",
        "TimeoutError", "gaierror", "ReadError", "RequestException", "NameResolutionError",
    }
)  # fmt: skip
# The subset that says "could not reach the host" (R6.8). A status error is not one.
_CONNECTION_ERRORS = _URL_READ_ERRORS - {
    "HTTPError",
    "HTTPStatusError",
    "ContentTooShortError",
    "TooManyRedirects",
    "IncompleteRead",
    "RequestException",
}

_HARDWARE = re.compile(r"cuda|cudnn|cublas|nvidia|nvml|\bgpus?\b", re.IGNORECASE)
_PACKAGE_API_ERRORS = frozenset({"AttributeError", "ImportError", "TypeError"})
_IMPORT_ERRORS = frozenset({"ModuleNotFoundError", "ImportError"})

_STDLIB = sys.stdlib_module_names


def _is_installed_package(module: str) -> bool:
    """Whether a dotted module name is a third-party package, not the standard library."""
    top = module.lstrip(".").split(".", 1)[0]
    return bool(top) and top not in _STDLIB


def _is_platform_module(module: str) -> bool:
    return module == _PLATFORM_MODULE or module.startswith(_PLATFORM_MODULE + ".")


def _failing_cell(step: FailingStep, cells: Sequence[RepairCell]) -> RepairCell | None:
    if step.cell_id is None:
        return None
    return next((cell for cell in cells if cell.cell_id == step.cell_id), None)


# ---------------------------------------------------------------- cell order


class _DefinedNames(ast.NodeVisitor):
    """Names a cell binds at its top level (functions, classes, imports, assignments, loops)."""

    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Store):
            self.names.add(node.id)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.names.add(node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.names.add(node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.names.add(node.name)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.names.add(alias.asname or alias.name.split(".", 1)[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            self.names.add(alias.asname or alias.name)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.names.add(node.name)
        self.generic_visit(node)

    # Bodies of functions and lambdas and the targets of comprehensions are local scopes.
    def visit_Lambda(self, node: ast.Lambda) -> None:
        return None

    def visit_ListComp(self, node: ast.ListComp) -> None:
        return None

    def visit_SetComp(self, node: ast.SetComp) -> None:
        return None

    def visit_DictComp(self, node: ast.DictComp) -> None:
        return None

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        return None


_MAGIC_LINE = re.compile(r"^([ \t]*)[%!].*$", re.MULTILINE)


def _defines_name(source: str, name: str) -> bool:
    """Whether the cell source binds ``name`` at its top level."""
    cleaned = _MAGIC_LINE.sub(r"\1pass", source)
    try:
        tree = ast.parse(cleaned)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return _defines_name_by_text(source, name)
    visitor = _DefinedNames()
    visitor.visit(tree)
    return name in visitor.names


def _defines_name_by_text(source: str, name: str) -> bool:
    """Fallback for a source that does not parse: top-level definitions found by text."""
    word = re.escape(name)
    pattern = re.compile(
        rf"^(?:(?:async[ \t]+)?def|class)[ \t]+{word}\b"
        rf"|^{word}[ \t]*(?::[^=\n]+)?=(?!=)"
        rf"|^(?:import|from)\b.*\bas[ \t]+{word}\b"
        rf"|^import[ \t]+{word}\b"
        rf"|^from[ \t]+\S+[ \t]+import[ \t]+(?:.*,[ \t]*)?{word}\b",
        re.MULTILINE,
    )
    return pattern.search(source) is not None


def _is_cell_order(step: FailingStep, cells: Sequence[RepairCell]) -> bool:
    found = _NAME_ERROR.search(step.message)
    failing = _failing_cell(step, cells)
    if found is None or failing is None:
        return False
    name = found.group(1)
    return any(
        cell.notebook_path == failing.notebook_path
        and cell.index > failing.index
        and _defines_name(cell.source, name)
        for cell in cells
    )


# ---------------------------------------------------------------- data URLs and paths


def _urls(text: str) -> list[str]:
    return [*_URL.findall(text), *_REQUEST_URL.findall(text)]


def _has_data_extension(url: str) -> bool:
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    name = path.rsplit("/", 1)[-1].lower()
    suffixes = ["." + part for part in name.split(".")[1:]]
    return any(suffix in _DATA_EXTENSIONS for suffix in suffixes)


def _is_data_url_error(step: FailingStep, cells: Sequence[RepairCell]) -> bool:
    if any(_has_data_extension(url) for url in _urls(step.message)):
        return True
    if _DATA_READER.search(step.traceback):
        return True
    failing = _failing_cell(step, cells)
    return failing is not None and bool(
        _urls(failing.source) and _DATA_READER.search(failing.source)
    )


def _is_author_path_error(step: FailingStep) -> bool:
    return _ABSOLUTE_PATH.search(step.message) is not None


# ---------------------------------------------------------------- package API


def _names_package_api(step: FailingStep, sig: Signature, exception: str) -> bool:
    message = step.message
    if exception == "ImportError":
        found = _CANNOT_IMPORT.search(message)
        if found is not None:
            return _is_installed_package(found.group(1))
    if exception == "AttributeError":
        found = _MODULE_ATTRIBUTE.search(message)
        if found is not None:
            return _is_installed_package(found.group(1))
    return sig.package != UNKNOWN_PACKAGE and _is_installed_package(sig.package)


# ---------------------------------------------------------------- classify


def classify(step: FailingStep, sig: Signature, cells: Sequence[RepairCell]) -> BreakageKind:
    """The breakage type of a failing step (R6.1-R6.8); ``unknown`` when no rule matches."""
    if step.kind == "install":
        return BreakageKind.INSTALL
    exception = sig.exception.rsplit(".", 1)[-1]
    message = step.message

    if exception in _IMPORT_ERRORS:
        missing = _MODULE_NOT_FOUND.search(message)
        if missing is not None:
            if _is_platform_module(missing.group(1)):
                return BreakageKind.PLATFORM_LOCK_IN
            return BreakageKind.MISSING_DEPENDENCY
        imported_from = _CANNOT_IMPORT.search(message)
        if imported_from is not None and _is_platform_module(imported_from.group(1)):
            return BreakageKind.PLATFORM_LOCK_IN

    if exception == "FileNotFoundError":
        if _PLATFORM_PATH.search(message):
            return BreakageKind.PLATFORM_LOCK_IN
        if _is_author_path_error(step):
            return BreakageKind.AUTHOR_PATH

    if exception == "NameError" and _is_cell_order(step, cells):
        return BreakageKind.CELL_ORDER

    if exception in _URL_READ_ERRORS:
        if _is_data_url_error(step, cells):
            return BreakageKind.DEAD_DATA_LINK
        if exception in _CONNECTION_ERRORS:
            return BreakageKind.EXTERNAL_SERVICE

    if _HARDWARE.search(message):
        return BreakageKind.HARDWARE

    if exception in _PACKAGE_API_ERRORS and _names_package_api(step, sig, exception):
        return BreakageKind.PACKAGE_VERSION

    return BreakageKind.UNKNOWN

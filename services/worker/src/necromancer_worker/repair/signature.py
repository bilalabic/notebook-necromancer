"""Error signature: message normalisation, related package, signature. Covers repair-loop R2.1-R2.5.

Error text comes from a paper's repository and its dependencies. It is data: this module only
parses it with regular expressions and never evaluates, imports or follows anything in it.

The normaliser replaces the parts of a message that differ between machines and runs (paths, user
names, line numbers, addresses, IDs, temporary names, UUIDs, hashes, numbers) by placeholders, so
the same breakage in two papers yields the same signature (R2.1, R2.2). Names made of identifier
characters (modules, classes, functions, attributes) are kept, also when they contain digits such
as ``float64`` or ``h5py``. Every placeholder is free of digits, path separators and hex runs, so
a second pass changes nothing (R2.5).

The related package is the top-level name of the module named by a ``ModuleNotFoundError`` or
``ImportError`` (``google`` for ``google.colab``; the full module stays in the message), else the
top-level package of the innermost traceback frame outside the working copy, else ``unknown``
(R2.3). Its version from the environment information is returned beside the signature, never
inside it (R2.4).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from necromancer_worker.repair.types import EnvironmentInfo, FailingStep, Signature

PLACEHOLDERS = (
    "<path>",
    "<user>",
    "<line>",
    "<addr>",
    "<id>",
    "<tmp>",
    "<uuid>",
    "<hash>",
    "<num>",
)
UNKNOWN_PACKAGE = "unknown"
UNKNOWN_EXCEPTION = "unknown"
_MAX_PASSES = 8

_PATH_CHARS = r"\w.\-+@%~="
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_ESCAPE = re.compile(r"\x1b")

# Substitution order (see _STEPS): paths, UUIDs, addresses and hashes, temp names, line numbers,
# object IDs, other numbers.
_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
# 0x addresses, then hex hashes of 7 or more characters.
_ADDRESS = re.compile(r"\b0[xX][0-9a-fA-F]+\b")
_HASH = re.compile(r"\b[0-9a-fA-F]{7,}\b")
# Windows drive and UNC paths, home paths, POSIX absolute paths.
_WINDOWS_PATH = re.compile(rf"(?<!\w)[A-Za-z]:[\\/][{_PATH_CHARS}\\/]*")
_UNC_PATH = re.compile(rf"(?<![\w\\])\\\\[\w.\-$]+\\[{_PATH_CHARS}$\\]*")
_HOME_PATH = re.compile(
    rf"(?<![\w~])~(?:[\\/][{_PATH_CHARS}\\/]*"
    rf"|[A-Za-z_][\w.\-]*(?:[\\/][{_PATH_CHARS}\\/]*)?)"
)
_POSIX_PATH = re.compile(rf"(?<![\w/.:<>~\-])/[{_PATH_CHARS}/]+")
# Temporary names as the tempfile module makes them: "tmp" and eight characters.
_TEMP_NAME = re.compile(r"(?<![\w<])tmp[a-z0-9_]{8}\b")
# Line numbers.
_LINE = re.compile(r"(\blines?\s+)\d+(?!\w)", re.IGNORECASE)
_FILE_LINE = re.compile(r"(\.(?:py|ipynb|pyx)):\d+(?::\d+)?")
_PATH_LINE = re.compile(r"(?<=<path>):\d+(?::\d+)?")
# Object addresses and object IDs.
_OBJECT_AT = re.compile(r"(?<=object at )(?!<)(?=[0-9a-fA-F]*\d)[0-9a-fA-F]+\b")
_OBJECT_ID = re.compile(r"\b((?:id|pid|uid|gid)(?:\s*[=:#]\s*|\s+))\d\w*", re.IGNORECASE)
# Remaining numeric literals: a digit that does not continue an identifier.
_FLOAT_DIGITS = re.compile(r"\d+[eE]\d*")
_NUMBER = re.compile(r"(?<!\w)[+-]?\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?\w*(?:\.\w+)*")


def _hash_or_keep(match: re.Match[str]) -> str:
    """Replace a hex run only when it looks like a hash: digits and letters, one letter case.

    Digits with a lone exponent letter (``2718281828e``) are the start of a float, not a hash.
    """
    text = match.group()
    if _FLOAT_DIGITS.fullmatch(text):
        return text
    letters = [c for c in text if c.isalpha()]
    if not letters or len(letters) == len(text):
        return text
    if any(c.islower() for c in letters) and any(c.isupper() for c in letters):
        return text
    return "<hash>"


def _path_or_keep_dots(match: re.Match[str]) -> str:
    """Replace a path; trailing dots belong to the sentence, not to the path."""
    text = match.group()
    trimmed = text.rstrip(".")
    return "<path>" + text[len(trimmed) :]


def _home_or_user(match: re.Match[str]) -> str:
    """``~/x`` and ``~name/x`` are paths; a bare ``~name`` is a user name."""
    text = match.group()
    if "/" in text or "\\" in text:
        return _path_or_keep_dots(match)
    return "<user>"


_Replacement = str | Callable[[re.Match[str]], str]

# Paths come first: a path swallows the UUIDs, hashes and numbers inside it, so a path with a
# hash-like directory name still becomes one placeholder.
_STEPS: tuple[tuple[re.Pattern[str], _Replacement], ...] = (
    (_WINDOWS_PATH, _path_or_keep_dots),
    (_UNC_PATH, _path_or_keep_dots),
    (_HOME_PATH, _home_or_user),
    (_POSIX_PATH, _path_or_keep_dots),
    (_UUID, "<uuid>"),
    (_ADDRESS, "<addr>"),
    (_HASH, _hash_or_keep),
    (_TEMP_NAME, "<tmp>"),
    (_LINE, r"\1<line>"),
    (_FILE_LINE, r"\1:<line>"),
    (_PATH_LINE, ":<line>"),
    (_OBJECT_AT, "<addr>"),
    (_OBJECT_ID, r"\1<id>"),
    (_NUMBER, "<num>"),
)


def _normalize_once(text: str) -> str:
    for pattern, replacement in _STEPS:
        text = pattern.sub(replacement, text)
    return text.strip()


def normalize_message(message: str) -> str:
    """Replace volatile parts of an error message by placeholders (R2.2, R2.5).

    Terminal colour codes are dropped first; they carry digits but no meaning. Replacing a part can
    expose a boundary next to it (``0~a`` becomes ``<num>~a``), so the steps repeat until the text
    is stable. The result is therefore a fixed point and normalising it again changes nothing.
    """
    text = _ESCAPE.sub("", _ANSI.sub("", message)).strip()
    for _ in range(_MAX_PASSES):
        following = _normalize_once(text)
        if following == text:
            break
        text = following
    return text


_MODULE_NOT_FOUND = re.compile(r"No module named ['\"]?([\w.]+)['\"]?")
_CANNOT_IMPORT = re.compile(r"cannot import name ['\"]?[\w.]+['\"]? from ['\"]([\w.]+)['\"]")
_WHILE_IMPORTING = re.compile(r"while importing ['\"]?([\w.]+)['\"]?")
_IMPORT_ERRORS = frozenset({"ModuleNotFoundError", "ImportError"})
_FRAME = re.compile(r'^[ \t]*File[ \t]+(?:"([^"\n]+)"|([^\s"]+?):\d+)', re.MULTILINE)
_PYTHON_DIR = re.compile(r"python3(?:\.\d+)?")
_SITE_DIRS = frozenset({"site-packages", "dist-packages"})
_STDLIB_SKIP = frozenset({"lib-dynload", "site-packages", "dist-packages", "__pycache__"})
_NAME_SUFFIXES = (".py", ".pyc", ".pyi", ".so", ".pyd")
_PACKAGE_NAME = re.compile(r"[A-Za-z_][\w\-]*")
_DIST_SEPARATORS = re.compile(r"[-_.]+")


def _top_level(module: str) -> str | None:
    """The top-level name of a dotted module path, or None when it is not a plain name."""
    top = module.lstrip(".").split(".", 1)[0]
    return top if _PACKAGE_NAME.fullmatch(top) else None


def _module_from_message(message: str) -> str | None:
    for pattern in (_MODULE_NOT_FOUND, _CANNOT_IMPORT, _WHILE_IMPORTING):
        found = pattern.search(message)
        if found is not None:
            return found.group(1)
    return None


def _normalized_path(path: str) -> str:
    return path.replace("\\", "/").rstrip("/")


def _is_inside(path: str, root: str) -> bool:
    """Whether ``path`` is the root or below it (any separator; drive paths ignore case)."""
    candidate, base = _normalized_path(path), _normalized_path(root)
    if not base:
        return False
    if re.match(r"[A-Za-z]:", base):
        candidate, base = candidate.casefold(), base.casefold()
    return candidate == base or candidate.startswith(base + "/")


def _strip_suffix(name: str) -> str:
    for suffix in _NAME_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _package_of_path(path: str) -> str | None:
    """The top-level package a file path belongs to, for installed and standard library files."""
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    below: list[str] = []
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] in _SITE_DIRS:
            below = parts[index + 1 :]
            break
    else:
        for index in range(len(parts) - 1, 0, -1):
            is_unix_lib = parts[index - 1] in {"lib", "lib64"} and _PYTHON_DIR.fullmatch(
                parts[index]
            )
            if is_unix_lib or parts[index] == "Lib":
                below = parts[index + 1 :]
                break
    below = [part for part in below if part not in _STDLIB_SKIP]
    if not below:
        return None
    name = _strip_suffix(below[0])
    if name.startswith("__") and name.endswith("__"):
        return None
    top = name.split(".", 1)[0]
    return top if _PACKAGE_NAME.fullmatch(top) else None


def related_package(error: FailingStep, working_copy_root: str | None = None) -> str:
    """The package an error is about (R2.3).

    ``working_copy_root`` is the directory of the author's code; frames below it are skipped. Frames
    without a recognisable installed or standard library location are skipped as well.
    """
    if error.error_type.rsplit(".", 1)[-1] in _IMPORT_ERRORS:
        module = _module_from_message(error.message)
        top = _top_level(module) if module else None
        if top is not None:
            return top
    for found in reversed(list(_FRAME.finditer(error.traceback))):
        path = found.group(1) or found.group(2)
        if working_copy_root and _is_inside(path, working_copy_root):
            continue
        package = _package_of_path(path)
        if package is not None:
            return package
    return UNKNOWN_PACKAGE


def _canonical_distribution(name: str) -> str:
    return _DIST_SEPARATORS.sub("-", name).lower()


def _package_version(package: str, packages: Mapping[str, str]) -> str | None:
    if package == UNKNOWN_PACKAGE:
        return None
    wanted = _canonical_distribution(package)
    for name, version in packages.items():
        if _canonical_distribution(name) == wanted:
            return version
    return None


def build_signature(
    error: FailingStep, env: EnvironmentInfo, working_copy_root: str | None = None
) -> tuple[Signature, str | None]:
    """Build the signature of a failing step and the related package's version (R2.1, R2.4).

    The version is stored next to the signature by the caller; it is not part of it.
    """
    package = related_package(error, working_copy_root)
    signature = Signature(
        exception=error.error_type.strip() or UNKNOWN_EXCEPTION,
        message=normalize_message(error.message),
        package=package,
    )
    return signature, _package_version(package, env.packages)

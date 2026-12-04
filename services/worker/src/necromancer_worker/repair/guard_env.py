"""Environment guard for the repair process. Covers repair-loop R15.2 and R15.5.

The repair process must stay blind to the paper's claims and texts (necro-rules 2 and 4), so it
may hold only three database DSNs, each one logging in as its own role, and the ``main`` blob
store. ``check`` is an allow-list: it refuses to start when the environment holds anything
outside it.

* ``SUPABASE_SERVICE_ROLE_KEY`` in any form;
* a ``NECRO_DB_URL_*`` variable other than the three allowed ones;
* a DSN in an allowed variable whose user is ``postgres``, ``supabase_admin`` or not that
  variable's own role (either bare ``<role>`` or the Supavisor pooler form
  ``<role>.<20-lowercase-letter-ref>``), or that cannot be parsed (which fails closed);
* ``NECRO_BLOB_STORES`` with any value other than exactly ``main``;
* a ``NECRO_BLOB_<X>_*`` variable whose ``<X>`` is not ``MAIN``.

Names are compared in upper case, so a lower-case spelling of a forbidden name is still
refused; an allowed name must match exactly. The error names variables and never their values.
The module names no blob store other than ``main`` (the allow-list needs no other).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final
from urllib.parse import parse_qsl, unquote, urlsplit

from necromancer_worker.core.db import DbRole

_DB_PREFIX: Final[str] = "NECRO_DB_URL_"
_BLOB_PREFIX: Final[str] = "NECRO_BLOB_"
_BLOB_STORES: Final[str] = "NECRO_BLOB_STORES"
_ALLOWED_STORE: Final[str] = "main"
_ALLOWED_STORE_PREFIX: Final[str] = "NECRO_BLOB_MAIN_"
_SERVICE_ROLE_KEY: Final[str] = "SUPABASE_SERVICE_ROLE_KEY"
_ADMIN_USERS: Final[frozenset[str]] = frozenset({"postgres", "supabase_admin"})
# Supabase Supavisor Session Pooler appends ``.<project_ref>`` (20 lowercase ASCII letters).
_PROJECT_REF_RE: Final[re.Pattern[str]] = re.compile(r"[a-z]{20}")

# Allowed DSN variable -> the one role its DSN may log in as.
_ALLOWED_DSNS: Final[dict[str, str]] = {
    _DB_PREFIX + role.value.removeprefix("necro_").upper(): role.value
    for role in (DbRole.REPAIRER, DbRole.CODE_PULSE, DbRole.LINK_PULSE)
}


class RepairEnvironmentError(Exception):
    """The repair process environment holds a forbidden variable (names only, never values)."""


def _dsn_user(dsn: str) -> str | None:
    """Return the login user of a URL-form DSN, or None when it cannot be told.

    A ``user`` query parameter makes the answer ambiguous (libpq lets it override the URL),
    so it also gives None.
    """
    try:
        parts = urlsplit(dsn)
        queries = parse_qsl(parts.query, keep_blank_values=True)
        username = parts.username
    except ValueError:
        return None
    if not parts.scheme or any(key.lower() == "user" for key, _ in queries):
        return None
    return unquote(username) if username else None


def _user_matches_role(user: str, role: str) -> bool:
    """True for ``<role>`` or the Supavisor pooler form ``<role>.<20-lowercase-letter-ref>``."""
    if user == role:
        return True
    head, dot, ref = user.partition(".")
    return dot == "." and head == role and _PROJECT_REF_RE.fullmatch(ref) is not None


def _dsn_problem(name: str, value: str) -> bool:
    """True when the DSN in the allowed variable ``name`` must be refused."""
    if not value:
        return False  # an empty value is the same as unset
    user = _dsn_user(value)
    return user is None or user in _ADMIN_USERS or not _user_matches_role(user, _ALLOWED_DSNS[name])


def check(env: Mapping[str, str]) -> None:
    """Raise ``RepairEnvironmentError`` when ``env`` is outside the repair allow-list."""
    offenders: set[str] = set()
    for name, value in env.items():
        upper = name.upper()
        if upper == _SERVICE_ROLE_KEY:
            offenders.add(name)
        elif upper.startswith(_DB_PREFIX):
            if name not in _ALLOWED_DSNS or _dsn_problem(name, value):
                offenders.add(name)
        elif upper == _BLOB_STORES:
            if name != _BLOB_STORES or value != _ALLOWED_STORE:
                offenders.add(name)
        elif upper.startswith(_BLOB_PREFIX) and not name.startswith(_ALLOWED_STORE_PREFIX):
            offenders.add(name)
    if offenders:
        names = ", ".join(sorted(offenders))
        raise RepairEnvironmentError(
            f"the repair process environment holds forbidden variables: {names}"
        )

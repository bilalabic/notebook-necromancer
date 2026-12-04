"""Key selection by the confidential flag. Covers repair-loop R17.1-R17.5.

``select_key`` is the only code that names the two provider key variables.
"""

from __future__ import annotations

from collections.abc import Mapping

from necromancer_worker.core.settings import Secret
from necromancer_worker.model.types import KeyProject, KeyUnavailable

_PUBLIC_VARIABLE = "OPENAI_API_KEY_PUBLIC"
_PRIVATE_VARIABLE = "OPENAI_API_KEY_PRIVATE"


def select_key(confidential: bool | None, env: Mapping[str, str]) -> tuple[KeyProject, Secret]:
    """Return the project and key for a job's ``confidential`` flag.

    A confidential job gets the private key or ``KeyUnavailable``; it never gets the public
    key. A missing flag is refused. The returned key is a masked ``Secret``.
    """
    if confidential is None:
        raise KeyUnavailable("the call carries no confidential flag")
    if confidential:
        project, name = KeyProject.PRIVATE, _PRIVATE_VARIABLE
    else:
        project, name = KeyProject.PUBLIC, _PUBLIC_VARIABLE
    value = env.get(name, "")
    if value.strip() == "":
        raise KeyUnavailable(f"the {project.value} key is not set")
    return project, Secret(value)

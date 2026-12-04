"""Secret masking of every report output. Covers reports R12."""

from __future__ import annotations

from collections.abc import Mapping

from necromancer_worker.code_pulse import secrets_mask
from necromancer_worker.core import logging as core_logging
from necromancer_worker.core.stage import JsonValue

ROOT_PATH = "$"


def mask_text(text: str) -> str:
    """Mask code-pulse's shared patterns, then the registered engine secret values."""
    return core_logging.mask(secrets_mask.mask(text))


def mask_document(doc: JsonValue) -> tuple[JsonValue, list[str]]:
    """Mask every string (values and mapping keys) of a JSON document.

    Returns a new document and the paths of the strings whose masking raised; those strings
    are replaced by ``""``. Paths are built from masked keys only, so they never hold a secret.
    """
    dropped: list[str] = []
    return _walk(doc, ROOT_PATH, dropped), dropped


def _walk(node: JsonValue, path: str, dropped: list[str]) -> JsonValue:
    if isinstance(node, str):
        return _safe_mask(node, path, dropped)
    if isinstance(node, list):
        return [_walk(item, f"{path}[{index}]", dropped) for index, item in enumerate(node)]
    if isinstance(node, Mapping):
        return _walk_mapping(node, path, dropped)
    return node


def _walk_mapping(
    node: Mapping[str, JsonValue], path: str, dropped: list[str]
) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for position, (key, value) in enumerate(node.items()):
        try:
            masked_key = mask_text(key)
        except Exception:
            dropped.append(f"{path}.<key-{position}>")
            masked_key = ""
        child_path = f"{path}.{masked_key}" if masked_key else f"{path}.<key-{position}>"
        result[_free_key(result, masked_key)] = _walk(value, child_path, dropped)
    return result


def _free_key(used: Mapping[str, JsonValue], key: str) -> str:
    """Keep two keys that mask to the same text apart, so no value is lost."""
    if key not in used:
        return key
    counter = 2
    while f"{key}#{counter}" in used:
        counter += 1
    return f"{key}#{counter}"


def _safe_mask(text: str, path: str, dropped: list[str]) -> str:
    try:
        return mask_text(text)
    except Exception:
        dropped.append(path)
        return ""

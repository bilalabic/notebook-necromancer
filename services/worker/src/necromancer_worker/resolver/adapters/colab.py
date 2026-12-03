"""Colab adapter for Drive-hosted notebooks.

Covers resolver R14.1-R14.6. Only notebooks stored on Google Drive are downloaded, byte for
byte. ``colab.research.google.com/github/...`` URLs are GitHub sources (R1.9) and are always
served by the git adapter, so this adapter refuses them without making a request.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from necromancer_worker.resolver.sources import Downloader, NotFound, SourceUnavailable

MAX_NOTEBOOK_BYTES = 50 * 1024 * 1024
_DRIVE_URL = "https://drive.google.com/uc?export=download&id={id}"
_ID = r"([A-Za-z0-9_-]{10,})"
_COLAB_GITHUB_RE = re.compile(r"^(?:https?://)?colab\.research\.google\.com/github/", re.I)
_COLAB_DRIVE_RE = re.compile(rf"^(?:https?://)?colab\.research\.google\.com/drive/{_ID}", re.I)
_DRIVE_FILE_RE = re.compile(rf"^(?:https?://)?drive\.google\.com/file/d/{_ID}", re.I)
_DRIVE_ID_RE = re.compile(rf"^(?:https?://)?drive\.google\.com/[^?#]*\?(?:[^#]*&)?id={_ID}", re.I)


class ColabError(Exception):
    """A Colab failure with a fixed ``code``: not_supported, not_accessible, invalid_notebook."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def drive_file_id(url: str) -> str | None:
    """Return the Drive file id of a Drive-hosted notebook URL, or None."""
    text = url.strip()
    for pattern in (_COLAB_DRIVE_RE, _DRIVE_FILE_RE, _DRIVE_ID_RE):
        m = pattern.match(text)
        if m:
            return m.group(1)
    return None


def _valid_nbformat4(data: bytes) -> bool:
    try:
        loaded = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(loaded, dict):
        return False
    return loaded.get("nbformat") == 4 and isinstance(loaded.get("cells"), list)


class ColabAdapter:
    """Download Drive-hosted Colab notebooks without editing them (``drive.mount`` stays)."""

    def __init__(self, downloader: Downloader, max_bytes: int = MAX_NOTEBOOK_BYTES) -> None:
        self._downloader = downloader
        self._max_bytes = max_bytes

    def notebook(self, url: str, dest: Path) -> Path | SourceUnavailable:
        """Write the notebook at ``url`` to ``dest`` and return ``dest``."""
        if _COLAB_GITHUB_RE.match(url.strip()):
            raise ColabError("not_supported")
        file_id = drive_file_id(url)
        if file_id is None:
            raise ColabError("not_supported")
        answer = self._downloader.get_bytes(_DRIVE_URL.format(id=file_id), self._max_bytes)
        if isinstance(answer, SourceUnavailable):
            return answer
        if isinstance(answer, NotFound):
            raise ColabError("not_accessible")
        head = answer.lstrip()[:15].lower()
        if head.startswith((b"<!doctype", b"<html")):
            raise ColabError("not_accessible")
        if not _valid_nbformat4(answer):
            raise ColabError("invalid_notebook")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(answer)
        return dest

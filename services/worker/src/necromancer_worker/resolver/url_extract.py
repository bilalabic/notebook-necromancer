"""URL rejoining and host validation for text extracted from PDFs and manuscripts.

Two-column PDFs frequently break URLs across line boundaries (for example
``https://github\\n.com/org/repo`` or ``https://zenodo.org/records/\\n123456``). This module
rejoins unambiguous URL continuations without swallowing normal prose, and validates that
extracted URLs carry a multi-label hostname rather than a truncated single-label host such as
``https://github``.
"""

from __future__ import annotations

import re
from typing import Final
from urllib.parse import urlsplit

_TRAILING_PUNCT: Final = ".,;:!?'\"*_)]}>"
_URL_START_RE: Final = re.compile(
    r"(?:https?://[^\s<>\"'`\[\]{}()]*|"
    r"(?<![A-Za-z0-9.@/-])(?:www\.)?"
    r"(?:github(?:\.com)?|gitlab(?:\.com)?|bitbucket(?:\.org)?)(?:/[^\s<>\"'`\[\]{}()]*)?)",
    re.IGNORECASE,
)
_LINE_BREAK_RE: Final = re.compile(r"[ \t]*\r?\n[ \t]*")
_SAME_LINE_SPACE_RE: Final = re.compile(r"[ \t]+")
_NEXT_TOKEN_RE: Final = re.compile(r"[^\s<>\"'`\[\]{}()]+")
_TLD_CONTINUATION_RE: Final = re.compile(r"^\.[A-Za-z]{2,}(?:[./?&#][^\s<>\"'`\[\]{}()]*)?$")
_BARE_DOI_WRAP_RE: Final = re.compile(
    r"(?<![A-Za-z0-9/])((?:doi:[ \t]*)?10\.\d{4,9}/)[ \t]*\r?\n[ \t]*"
    r"([A-Za-z0-9][A-Za-z0-9._:/-]*)",
    re.IGNORECASE,
)
_DOI_PREFIX_PATH_RE: Final = re.compile(r"^/10\.\d{4,9}/$")

_PROSE_SLASH_WORDS: Final = frozenset({"and/or", "or/and", "yes/no", "either/or"})
_KNOWN_HOST_STEMS: Final = frozenset(
    {"github", "gitlab", "bitbucket", "zenodo", "osf", "kaggle", "doi", "arxiv", "www"}
)
_COMMON_TLDS: Final = frozenset(
    {
        "academy",
        "app",
        "biz",
        "cloud",
        "com",
        "data",
        "dev",
        "edu",
        "gov",
        "info",
        "int",
        "mil",
        "net",
        "online",
        "org",
        "research",
        "science",
        "site",
        "tech",
    }
)
_DNS_LABEL_RE: Final = re.compile(r"^[a-z](?:[a-z0-9-]*[a-z0-9])?$")
_PROSE_WORDS: Final = frozenset(
    {
        "a",
        "about",
        "abstract",
        "accepted",
        "acknowledgements",
        "acknowledgments",
        "additional",
        "after",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "author",
        "authors",
        "availability",
        "available",
        "be",
        "because",
        "been",
        "before",
        "both",
        "but",
        "by",
        "can",
        "citation",
        "code",
        "competing",
        "conclusion",
        "conclusions",
        "copyright",
        "data",
        "dataset",
        "datasets",
        "discussion",
        "during",
        "each",
        "editor",
        "figure",
        "figures",
        "files",
        "for",
        "from",
        "funding",
        "has",
        "have",
        "here",
        "however",
        "if",
        "in",
        "information",
        "introduction",
        "is",
        "it",
        "its",
        "many",
        "materials",
        "may",
        "methods",
        "more",
        "most",
        "next",
        "no",
        "not",
        "note",
        "of",
        "on",
        "only",
        "or",
        "other",
        "our",
        "paper",
        "please",
        "published",
        "received",
        "references",
        "results",
        "section",
        "see",
        "should",
        "some",
        "study",
        "such",
        "supplementary",
        "supporting",
        "table",
        "tables",
        "that",
        "the",
        "their",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "under",
        "was",
        "we",
        "were",
        "when",
        "where",
        "which",
        "while",
        "who",
        "will",
        "with",
    }
)


def has_valid_public_host(url: str) -> bool:
    """True when ``url`` is an http(s) URL with a multi-label hostname (contains a dot).

    Rejects truncated single-label hosts such as ``https://github`` or ``https://localhost``.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not host:
        return False
    trimmed = host.rstrip(".")
    if "." not in trimmed:
        return False
    return all(bool(label) for label in trimmed.split("."))


def _split_url_head(url: str) -> tuple[bool, str, str, bool]:
    """Return ``(has_scheme, host_part, path_part, has_path)`` for a URL fragment."""
    lower = url.lower()
    if lower.startswith(("http://", "https://")):
        after = url.split("://", 1)[1]
        if "/" in after:
            host, rest = after.split("/", 1)
            return True, host, "/" + rest, True
        return True, after, "", False
    if "/" in url:
        host, rest = url.split("/", 1)
        return False, host, "/" + rest, True
    return False, url, "", False


def _is_incomplete_slash_prefix(host_part: str, path_part: str) -> bool:
    """True when a URL ending in ``/`` is missing a required path segment."""
    host = host_part.lower()
    if path_part == "/":
        return True
    segments = [seg for seg in path_part.split("/") if seg]
    if (
        host
        in (
            "github.com",
            "www.github.com",
            "gitlab.com",
            "www.gitlab.com",
            "bitbucket.org",
            "www.bitbucket.org",
        )
        and len(segments) == 1
    ):
        return True
    if host in ("zenodo.org", "www.zenodo.org") and path_part.lower() in ("/record/", "/records/"):
        return True
    return host in ("doi.org", "dx.doi.org") and _DOI_PREFIX_PATH_RE.match(path_part) is not None


def _is_tld_label(label: str) -> bool:
    """True when ``label`` looks like a lowercase ASCII TLD (2-letter ccTLD or common gTLD)."""
    if not (label.isascii() and label.isalpha() and label.islower()):
        return False
    if label in _PROSE_WORDS:
        return False
    return len(label) == 2 or label in _COMMON_TLDS


def _is_domain_continuation_after_dot(stem: str, clean_tok: str) -> bool:
    """True when ``clean_tok`` continues a hostname split right after a dot.

    Allows ``github.\\ncom/org/repo``, ``api.github.\\ncom/org/repo``, ``github.\\nco.uk`` and
    ``colab.research.\\ngoogle.com/drive/1`` while rejecting sentence-ending bare hosts before
    prose such as ``zenodo.org.\\nFig. 2``, ``osf.io.\\n3.1`` or ``zenodo.org.\\nInput/output``.
    """
    if not clean_tok or clean_tok.lower() in _PROSE_SLASH_WORDS:
        return False
    host_rest = clean_tok.split("/", 1)[0]
    labels = host_rest.split(".")
    if not labels or not all(_DNS_LABEL_RE.match(label) for label in labels):
        return False
    first, tld = labels[0], labels[-1]
    if not (first.isascii() and first.isalpha() and first.islower()) or first in _PROSE_WORDS:
        return False
    if not (tld.isascii() and tld.isalpha() and tld.islower()) or not (2 <= len(tld) <= 12):
        return False
    if tld in _PROSE_WORDS:
        return False
    if "." in stem:
        if "." in host_rest:
            return True
        return "/" in clean_tok and _is_tld_label(host_rest)
    return True


def _should_join_line_break(url: str, next_tok: str, line_rest: str) -> bool:
    """True when ``next_tok`` on the next line is a wrapped continuation of ``url``."""
    if not next_tok:
        return False
    lower_next = next_tok.lower()
    if lower_next.startswith(("http://", "https://", "doi:")):
        return False
    if next_tok[0] in "#\\*><\"'([{":
        return False
    if url[-1] in ",;!)]}>":
        return False

    has_scheme, host_part, path_part, has_path = _split_url_head(url)
    clean_tok = next_tok.rstrip(_TRAILING_PUNCT)
    clean_lower = clean_tok.lower()

    # Rule A: continuation starts with a dot label (e.g. "https://github\n.com/org/repo").
    if (
        next_tok.startswith(".")
        and len(next_tok) >= 2
        and next_tok[1].isascii()
        and next_tok[1].isalpha()
    ):
        return not url.endswith((".", "/")) and bool(host_part)

    # Rule B: continuation starts with "/" after a multi-label host (e.g. "github.com\n/org/repo").
    if next_tok.startswith("/") and len(next_tok) >= 2:
        return (next_tok[1].isalnum() or next_tok[1] in "_~%.-") and "." in host_part

    # Rule C: continuation starts with a query separator (? or &).
    if has_scheme and next_tok[0] in "?&" and len(next_tok) >= 2 and next_tok[1].isalnum():
        return True

    # Rule D: break directly after scheme ("https://\ngithub.com/org/repo").
    if has_scheme and not host_part and not has_path:
        return next_tok[0].isalnum() and (
            "." in next_tok or "/" in next_tok or clean_lower in _KNOWN_HOST_STEMS
        )

    # Rule E: break right after a dot inside the hostname ("https://github.\ncom/org/repo").
    if not has_path and url.endswith(".") and len(host_part) > 1:
        return _is_domain_continuation_after_dot(host_part.rstrip("."), clean_tok)

    # Rule F: break after an internal delimiter inside a path/query (".../movie-\nscene").
    if has_path and url[-1] in "-_?&=~%" and next_tok[0].isalnum():
        return not (next_tok[0].isupper() and clean_lower in _PROSE_WORDS and line_rest.strip())

    # Rule G: break after "/" (e.g. "https://github.com/\norg/repo" or "zenodo.org/records/\n123").
    if url.endswith("/") and "." in host_part:
        if not clean_tok or not (clean_tok[0].isalnum() or clean_tok[0] in "_~%-"):
            return False
        if clean_lower in _PROSE_SLASH_WORDS:
            return False
        if any(ch in clean_tok for ch in "/_-~%?&="):
            return True
        if any(ch.isdigit() for ch in clean_tok):
            return True
        if "." in clean_tok:
            return True
        if any(ch.isupper() for ch in clean_tok[1:]):
            return True
        if _is_incomplete_slash_prefix(host_part, path_part) and clean_lower not in _PROSE_WORDS:
            if clean_tok[0].islower():
                return True
            if not line_rest.strip() or next_tok[-1] in ".,;)]}":
                return True
        return False

    return False


def _should_join_same_line_space(url: str, next_tok: str) -> bool:
    """True for a single-label host split by a space before its TLD (``github .com/...``)."""
    _, host_part, _, has_path = _split_url_head(url)
    if has_path or not host_part or "." in host_part:
        return False
    return _TLD_CONTINUATION_RE.match(next_tok) is not None


def _join_wrapped_bare_dois(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        prefix, suffix = match.group(1), match.group(2)
        clean = suffix.rstrip(_TRAILING_PUNCT)
        if clean and (
            any(ch.isdigit() for ch in clean) or "." in clean or "-" in clean or "/" in clean
        ):
            return prefix + suffix
        return match.group(0)

    return _BARE_DOI_WRAP_RE.sub(_replace, text)


def rejoin_wrapped_urls(text: str) -> str:
    """Rejoin URLs (and DOIs) broken across PDF line wraps without merging surrounding prose."""
    if not text:
        return text
    lower = text.lower()
    if (
        "://" not in lower
        and "github" not in lower
        and "gitlab" not in lower
        and "bitbucket" not in lower
        and "10." not in lower
    ):
        return text

    out: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        match = _URL_START_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        out.append(text[pos : match.start()])
        url = match.group(0)
        end = match.end()
        while end < length:
            lb = _LINE_BREAK_RE.match(text, end)
            if lb is not None:
                tok_m = _NEXT_TOKEN_RE.match(text, lb.end())
                if tok_m is None:
                    break
                next_tok = tok_m.group(0)
                nl_idx = text.find("\n", tok_m.end())
                line_rest = text[tok_m.end() : length if nl_idx == -1 else nl_idx]
                if _should_join_line_break(url, next_tok, line_rest):
                    url += next_tok
                    end = tok_m.end()
                    continue
                break
            sp = _SAME_LINE_SPACE_RE.match(text, end)
            if sp is not None:
                tok_m = _NEXT_TOKEN_RE.match(text, sp.end())
                if tok_m is not None and _should_join_same_line_space(url, tok_m.group(0)):
                    url += tok_m.group(0)
                    end = tok_m.end()
                    continue
            break
        out.append(url)
        pos = end
    joined = "".join(out)
    return _join_wrapped_bare_dois(joined)

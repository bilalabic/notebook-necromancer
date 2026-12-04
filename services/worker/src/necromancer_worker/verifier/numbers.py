"""Number parsing, formatting and normalization with ``Decimal`` only.

Covers verifier R2.1, R2.2, R6.4, R10.2.
"""

from __future__ import annotations

import re
from decimal import Context, Decimal, localcontext

_NUMBER = re.compile(
    r"""
    ^
    (?P<sign>[+-])?
    (?P<int>\d{1,3}(?:,\d{3})+|\d+)?
    (?:\.(?P<frac>\d+))?
    (?:[eE](?P<exp>[+-]?\d+))?
    $
    """,
    re.VERBOSE,
)
_MINUS_SIGNS = ("\u2212", "\u2012", "\u2013")
_MAX_EXPONENT = 400
_SCIENTIFIC_ABOVE = 30


def _split(text: str) -> tuple[str, str, str, int] | None:
    """Return (sign, int digits, fraction digits, exponent) or None when not a number."""
    cleaned = text.strip()
    for minus in _MINUS_SIGNS:
        cleaned = cleaned.replace(minus, "-")
    if cleaned.endswith("%"):
        cleaned = cleaned[:-1].rstrip()
    match = _NUMBER.match(cleaned)
    if match is None:
        return None
    int_part = (match.group("int") or "").replace(",", "")
    frac_part = match.group("frac") or ""
    if not int_part and not frac_part:
        return None
    exponent = int(match.group("exp") or 0)
    if abs(exponent) > _MAX_EXPONENT:
        return None
    return (match.group("sign") or "", int_part or "0", frac_part, exponent)


def parse_number(text: str) -> Decimal | None:
    """Parse ints, decimals, ``1,234.5``, ``1.2e-3`` and a trailing ``%`` (kept as printed).

    Returns None when ``text`` is not a plain number; NaN and infinity are never parsed.
    """
    parts = _split(text)
    if parts is None:
        return None
    sign, int_part, frac_part, exponent = parts
    fraction = f".{frac_part}" if frac_part else ""
    return Decimal(f"{sign}{int_part}{fraction}E{exponent}")


def format_number(value: Decimal) -> str:
    """Print ``value`` so that ``parse_number`` returns the same number."""
    if not value.is_finite():
        raise ValueError("only finite numbers can be formatted")
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and abs(value.adjusted()) > _SCIENTIFIC_ABOVE:
        return format(value, "E")
    return format(value, "f")


def normalize(value: Decimal) -> Decimal:
    """Strip trailing zeros without rounding: ``Decimal("0.830")`` -> ``Decimal("0.83")``."""
    if not value.is_finite():
        return value
    digits = len(value.as_tuple().digits)
    with localcontext(Context(prec=max(50, digits + 1))):
        result = value.normalize()
    return Decimal(0) if result == 0 else result


def last_digit_half_unit(value_text: str) -> Decimal:
    """Half a unit of the last printed digit: ``"0.830"`` -> 0.0005, ``"12"`` -> 0.5."""
    parts = _split(value_text)
    if parts is None:
        raise ValueError("value_text is not a number")
    _sign, _int_part, frac_part, exponent = parts
    with localcontext(Context(prec=50)):
        return Decimal(5).scaleb(exponent - len(frac_part) - 1)

"""Number rendering for order bodies; no rounding and no exchange I/O lives here."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from pycex.exceptions import InvalidOrderError


def wire_number(value: float, *, field: str, exchange: str) -> str:
    """``str(value)`` without exponent notation: ``1e-05`` -> ``"0.00001"``.

    Python switches a float to exponent form below ``1e-4``, a perfectly normal BTC
    size. Every other value keeps the exact text ``str()`` gives it, and no digit is
    ever rounded away: lot/tick rounding is the caller's decision. NaN/Infinity is
    refused here, before a request goes out.
    """
    text = str(value)
    try:
        number = Decimal(text)
    except InvalidOperation:
        number = Decimal("NaN")
    if not number.is_finite():
        raise InvalidOrderError(
            f"{exchange}: {field} must be a finite number, got {value!r}", code=field, exchange=exchange
        )
    return format(number, "f") if "e" in text.lower() else text

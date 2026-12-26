"""Numeric fields in exchange responses."""

import math
from decimal import Decimal
from typing import Any

from pycex.exceptions import ExchangeError
from pycex.exchanges._attached import number


def response_number(value: Any, field: str, exchange: str, *, signed: bool = False) -> Decimal:
    """Keep exact quantities, rejecting values that would become infinity or silently round to zero."""
    parsed = None if isinstance(value, str) and "_" in value else number(value)
    if parsed is not None and (signed or parsed >= 0):
        converted = float(parsed)
        if math.isfinite(converted) and (converted != 0 or parsed == 0):
            return parsed
    raise ExchangeError(f"{exchange}: invalid {field} in response", exchange=exchange)


def check_present(row: dict[str, Any], exchange: str, *fields: str) -> None:
    """Sparse acknowledgements may omit fields. An explicit invalid value is never a default."""
    for field in fields:
        if field in row:
            response_number(row[field], field, exchange)


def check_krw_order(row: dict[str, Any], exchange: str) -> None:
    """A market buy specifies a quote budget instead of volume. A market sell has no price."""
    check_present(row, exchange, "executed_volume")
    if row.get("ord_type") != "price":
        check_present(row, exchange, "volume")
    if row.get("ord_type") != "market":
        check_present(row, exchange, "price")

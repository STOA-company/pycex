"""Regression tests for strict side & order_type allowlists on KRW spot adapters.

Prevents malformed inputs such as ``side="buy "`` (trailing space) from falling through
an ``if side == "buy" else "ask"`` branch and flipping a KRW buy budget into a coin
market sell order.
"""

from __future__ import annotations

import json

import pytest
from pytest_httpx import HTTPXMock

from pycex.exceptions import InvalidOrderError
from pycex.exchanges.bithumb import Bithumb
from pycex.exchanges.korbit import Korbit
from pycex.exchanges.upbit import Upbit

ADAPTERS = [
    ("upbit", lambda: Upbit(api_key="k", secret="s")),
    ("bithumb", lambda: Bithumb(api_key="k", secret="s")),
    ("korbit", lambda: Korbit(api_key="k", secret="s")),
]


@pytest.mark.parametrize("name,factory", ADAPTERS)
@pytest.mark.parametrize(
    "bad_side",
    ["buy ", " buy", "BUY ", "sell ", " sell", "bid", "ask", "", "   ", "biuy"],
)
async def test_invalid_side_rejected_before_signing_or_http(
    httpx_mock: HTTPXMock, name: str, factory, bad_side: str
) -> None:
    ex = factory()
    try:
        with pytest.raises(InvalidOrderError) as exc_info:
            await ex.create_order("XRP/KRW", bad_side, "market", 5000)
        assert exc_info.value.exchange == name
        assert httpx_mock.get_requests() == []
    finally:
        await ex.close()


@pytest.mark.parametrize("name,factory", ADAPTERS)
@pytest.mark.parametrize(
    "bad_type",
    ["limit ", " limit", "market ", " market", "LIMIT ", "stop", "price", "", "   "],
)
async def test_invalid_order_type_rejected_before_signing_or_http(
    httpx_mock: HTTPXMock, name: str, factory, bad_type: str
) -> None:
    ex = factory()
    try:
        with pytest.raises(InvalidOrderError) as exc_info:
            await ex.create_order("XRP/KRW", "buy", bad_type, 5000, price=1000)
        assert exc_info.value.exchange == name
        assert httpx_mock.get_requests() == []
    finally:
        await ex.close()


async def test_upbit_valid_uppercase_buy_and_sell_preserved(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="POST",
        json={
            "uuid": "u-1",
            "side": "bid",
            "ord_type": "price",
            "price": "5000",
            "state": "wait",
            "market": "KRW-XRP",
            "created_at": "2026-12-29T00:00:00+09:00",
            "volume": None,
            "remaining_volume": None,
            "executed_volume": "0.0",
        },
    )
    ex = Upbit(api_key="k", secret="s")
    try:
        order = await ex.create_order("XRP/KRW", "BUY", "MARKET", 5000)
        req = httpx_mock.get_request()
        assert req is not None
        body = json.loads(req.content)
        assert body["side"] == "bid"
        assert body["ord_type"] == "price"
        assert body["price"] == "5000"
        assert "volume" not in body
        assert order.side == "buy"
        assert order.type == "market"
    finally:
        await ex.close()


async def test_bithumb_valid_uppercase_buy_preserved(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="POST",
        json={
            "uuid": "b-1",
            "side": "bid",
            "order_type": "price",
            "price": "5000",
            "state": "wait",
            "market": "KRW-XRP",
            "created_at": "2026-12-29T00:00:00+09:00",
            "volume": None,
            "remaining_volume": None,
            "executed_volume": "0.0",
        },
    )
    ex = Bithumb(api_key="k", secret="s")
    try:
        order = await ex.create_order("XRP/KRW", "BUY", "MARKET", 5000)
        req = httpx_mock.get_request()
        assert req is not None
        body = json.loads(req.content)
        assert body["side"] == "bid"
        assert body["order_type"] == "price"
        assert body["price"] == "5000"
        assert "volume" not in body
        assert order.side == "buy"
        assert order.type == "market"
    finally:
        await ex.close()

"""Offline parity tests for the 5 sibling exchange adapters.

Verifies the three boundary guards ported to Binance, Bybit, Upbit, Bithumb,
and DigitalX (zero network calls):
1. Small quantity/price serialization never emits exponent notation (e.g.
   ``1e-05`` -> ``"0.00001"``) and refuses ``NaN``/``Inf``/``bool`` before
   sending any request (``InvalidOrderError``).
2. Missing/empty/blank/bool order ids on order/cancel responses raise an
   outcome-unknown ``ExchangeError`` (``code is None``) instead of returning
   a fabricated/empty-id ``Order``.
3. ``null`` list/order-book fields decode safely to empty collections, while
   non-JSON HTTP 200 pages and scalar JSON bodies raise ``ExchangeError``.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

from pycex.exceptions import ExchangeError, InvalidOrderError
from pycex.exchanges.binance import Binance
from pycex.exchanges.bithumb import Bithumb
from pycex.exchanges.bybit import Bybit
from pycex.exchanges.digitalx import DigitalX
from pycex.exchanges.upbit import Upbit

HTML_MAINTENANCE = "<html><body>Maintenance</body></html>"
SCALARS = ["null", '"ok"', "42", "true"]


def _binance_order_ack(order_id: Any = 12345) -> dict[str, Any]:
    return {
        "orderId": order_id,
        "symbol": "BTCUSDT",
        "side": "BUY",
        "type": "LIMIT",
        "origQty": "0.00001",
        "price": "0.00005",
        "executedQty": "0",
        "status": "NEW",
        "updateTime": 1700000000000,
    }


def _bybit_ok(result: Any) -> dict[str, Any]:
    return {"retCode": 0, "retMsg": "OK", "result": result}


def _upbit_order_ack(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "uuid": "order-uuid-1",
        "side": "bid",
        "ord_type": "limit",
        "price": "0.00005",
        "state": "wait",
        "market": "KRW-BTC",
        "created_at": "2026-08-30T00:00:00+09:00",
        "volume": "0.00001",
        "remaining_volume": "0.00001",
        "executed_volume": "0",
    }
    base.update(overrides)
    return base


def _bithumb_order_ack(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "order_id": "order-id-1",
        "market": "KRW-BTC",
        "side": "bid",
        "order_type": "limit",
        "created_at": "2026-08-30T00:00:00+09:00",
    }
    base.update(overrides)
    return base


# ── 1. Small quantity/price serialization (no exponent notation) ──


@pytest.mark.parametrize(
    ("amount", "price", "expected_amount", "expected_price"),
    [
        (1e-05, 5e-05, "0.00001", "0.00005"),
        (1e-08, 2.5e-06, "0.00000001", "0.0000025"),
        (0.001, 100.5, "0.001", "100.5"),
    ],
)
async def test_binance_create_order_formats_small_numbers_without_exponent(
    httpx_mock: HTTPXMock,
    amount: float,
    price: float,
    expected_amount: str,
    expected_price: str,
) -> None:
    httpx_mock.add_response(method="POST", json=_binance_order_ack())
    async with Binance(api_key="k", secret="s") as ex:
        await ex.create_order("BTC/USDT", "buy", "limit", amount, price)
    req = httpx_mock.get_request()
    assert req.url.params["quantity"] == expected_amount
    assert req.url.params["price"] == expected_price
    assert "e" not in req.url.params["quantity"].lower()
    assert "e" not in req.url.params["price"].lower()


async def test_bybit_create_order_formats_small_numbers_without_exponent(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", json=_bybit_ok({"orderId": "o1"}))
    async with Bybit(api_key="k", secret="s") as ex:
        await ex.create_order("BTC/USDT", "buy", "limit", 1e-05, 2.5e-05)
    body = json.loads(httpx_mock.get_request().content)
    assert body["qty"] == "0.00001"
    assert body["price"] == "0.000025"


async def test_upbit_create_order_formats_small_numbers_without_exponent(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", json=_upbit_order_ack())
    httpx_mock.add_response(method="POST", json=_upbit_order_ack(ord_type="price", volume=None))
    httpx_mock.add_response(method="POST", json=_upbit_order_ack(side="ask", ord_type="market", price=None))
    async with Upbit(api_key="k", secret="s") as ex:
        await ex.create_order("BTC/KRW", "buy", "limit", 1e-05, 5e-05)
        await ex.create_order("BTC/KRW", "buy", "market", 1e-05)
        await ex.create_order("BTC/KRW", "sell", "market", 2.5e-06)
    reqs = httpx_mock.get_requests()
    b_limit, b_mbuy, b_msell = (json.loads(r.content) for r in reqs)
    assert b_limit["volume"] == "0.00001" and b_limit["price"] == "0.00005"
    assert b_mbuy["price"] == "0.00001"
    assert b_msell["volume"] == "0.0000025"


async def test_bithumb_create_order_formats_small_numbers_without_exponent(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", json=_bithumb_order_ack())
    httpx_mock.add_response(method="POST", json=_bithumb_order_ack(order_type="price"))
    httpx_mock.add_response(method="POST", json=_bithumb_order_ack(side="ask", order_type="market"))
    async with Bithumb(api_key="k", secret="s") as ex:
        await ex.create_order("BTC/KRW", "buy", "limit", 1e-05, 5e-05)
        await ex.create_order("BTC/KRW", "buy", "market", 1e-05)
        await ex.create_order("BTC/KRW", "sell", "market", 2.5e-06)
    reqs = httpx_mock.get_requests()
    b_limit, b_mbuy, b_msell = (json.loads(r.content) for r in reqs)
    assert b_limit["volume"] == "0.00001" and b_limit["price"] == "0.00005"
    assert b_mbuy["price"] == "0.00001"
    assert b_msell["volume"] == "0.0000025"


async def test_digitalx_create_order_formats_small_numbers_without_exponent(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", json={"success": True, "data": {"orderId": "dx-1"}})
    async with DigitalX(api_key="k", secret="s", sandbox=True) as ex:
        await ex.create_order("BTC/KRW", "buy", "limit", 1e-05, Decimal("1E-5"))
    form = httpx_mock.get_request().content.decode()
    assert "qty=0.00001" in form
    assert "price=0.00001" in form
    assert "1e-05" not in form.lower()


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf"), True, False])
@pytest.mark.parametrize("adapter_name", ["binance", "bybit", "upbit", "bithumb", "digitalx"])
async def test_non_finite_or_bool_rejected_before_network(
    httpx_mock: HTTPXMock, adapter_name: str, bad_value: Any
) -> None:
    ex: Any
    if adapter_name == "binance":
        ex = Binance(api_key="k", secret="s")
        symbol = "BTC/USDT"
    elif adapter_name == "bybit":
        ex = Bybit(api_key="k", secret="s")
        symbol = "BTC/USDT"
    elif adapter_name == "upbit":
        ex = Upbit(api_key="k", secret="s")
        symbol = "BTC/KRW"
    elif adapter_name == "bithumb":
        ex = Bithumb(api_key="k", secret="s")
        symbol = "BTC/KRW"
    else:
        ex = DigitalX(api_key="k", secret="s", sandbox=True)
        symbol = "BTC/KRW"
    async with ex:
        with pytest.raises(InvalidOrderError):
            await ex.create_order(symbol, "buy", "limit", bad_value, 100.0)
        with pytest.raises(InvalidOrderError):
            await ex.create_order(symbol, "buy", "limit", 0.01, bad_value)
    assert httpx_mock.get_requests() == []


# ── 2. Missing/empty/blank/bool order id -> outcome-unknown ExchangeError ──


@pytest.mark.parametrize("bad_id", [None, "", "   ", False, True, 0])
async def test_binance_missing_order_id_raises_unknown_outcome(httpx_mock: HTTPXMock, bad_id: Any) -> None:
    create_body = {k: v for k, v in _binance_order_ack(bad_id).items()}
    httpx_mock.add_response(method="POST", json=create_body)
    httpx_mock.add_response(method="DELETE", json=create_body)
    async with Binance(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError) as create_exc:
            await ex.create_order("BTC/USDT", "buy", "limit", 0.01, 100.0)
        assert create_exc.value.code is None
        with pytest.raises(ExchangeError) as cancel_exc:
            await ex.cancel_order("12345", "BTC/USDT")
        assert cancel_exc.value.code is None


@pytest.mark.parametrize("bad_id", [None, "", "   ", False, True])
async def test_bybit_missing_order_id_raises_unknown_outcome(httpx_mock: HTTPXMock, bad_id: Any) -> None:
    httpx_mock.add_response(method="POST", json=_bybit_ok({"orderId": bad_id}))
    httpx_mock.add_response(method="POST", json=_bybit_ok({"orderId": bad_id}))
    async with Bybit(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError) as create_exc:
            await ex.create_order("BTC/USDT", "buy", "limit", 0.01, 100.0)
        assert create_exc.value.code is None
        with pytest.raises(ExchangeError) as cancel_exc:
            await ex.cancel_order("o1", "BTC/USDT")
        assert cancel_exc.value.code is None


@pytest.mark.parametrize("bad_id", [None, "", "   ", False, True])
async def test_upbit_missing_uuid_raises_unknown_outcome(httpx_mock: HTTPXMock, bad_id: Any) -> None:
    httpx_mock.add_response(method="POST", json=_upbit_order_ack(uuid=bad_id))
    httpx_mock.add_response(method="DELETE", json=_upbit_order_ack(uuid=bad_id))
    async with Upbit(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError) as create_exc:
            await ex.create_order("BTC/KRW", "buy", "limit", 0.01, 100.0)
        assert create_exc.value.code is None
        with pytest.raises(ExchangeError) as cancel_exc:
            await ex.cancel_order("uuid-1", "BTC/KRW")
        assert cancel_exc.value.code is None


@pytest.mark.parametrize("bad_id", [None, "", "   ", False, True])
async def test_bithumb_missing_order_id_raises_unknown_outcome(httpx_mock: HTTPXMock, bad_id: Any) -> None:
    httpx_mock.add_response(method="POST", json=_bithumb_order_ack(order_id=bad_id))
    httpx_mock.add_response(method="DELETE", json=_bithumb_order_ack(order_id=bad_id))
    async with Bithumb(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError) as create_exc:
            await ex.create_order("BTC/KRW", "buy", "limit", 0.01, 100.0)
        assert create_exc.value.code is None
        with pytest.raises(ExchangeError) as cancel_exc:
            await ex.cancel_order("order-1", "BTC/KRW")
        assert cancel_exc.value.code is None


@pytest.mark.parametrize("bad_id", [None, "", "   ", False, True])
async def test_digitalx_missing_order_id_raises_unknown_outcome(httpx_mock: HTTPXMock, bad_id: Any) -> None:
    httpx_mock.add_response(method="POST", json={"success": True, "data": {"orderId": bad_id}})
    httpx_mock.add_response(method="DELETE", json={"success": True, "data": {"orderId": bad_id}})
    httpx_mock.add_response(method="DELETE", json={"success": True, "data": None})
    httpx_mock.add_response(method="GET", json={"success": True, "data": {"orderId": bad_id}})
    async with DigitalX(api_key="k", secret="s", sandbox=True) as ex:
        with pytest.raises(ExchangeError) as create_exc:
            await ex.create_order("BTC/KRW", "buy", "limit", 0.01, 100.0)
        assert create_exc.value.code is None
        with pytest.raises(ExchangeError) as delete_exc:
            await ex.cancel_order("dx-1", "BTC/KRW")
        assert delete_exc.value.code is None
        with pytest.raises(ExchangeError) as fetch_exc:
            await ex.cancel_order("dx-1", "BTC/KRW")
        assert fetch_exc.value.code is None


# ── 3. Null lists and order books decode safely to empty collections ──


async def test_binance_null_lists_and_order_book(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="GET", json={"bids": None, "asks": None})
    httpx_mock.add_response(method="GET", json={"symbols": None})
    httpx_mock.add_response(method="GET", json={"balances": None})
    async with Binance(api_key="k", secret="s") as ex:
        ob = await ex.fetch_order_book("BTC/USDT")
        assert ob.bids == [] and ob.asks == []
        assert await ex.fetch_markets() == []
        assert (await ex.fetch_balance()).assets == []


async def test_bybit_null_lists_and_order_book(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="GET", json=_bybit_ok({"b": None, "a": None, "ts": 0}))
    httpx_mock.add_response(method="GET", json=_bybit_ok({"list": None}))
    httpx_mock.add_response(method="GET", json=_bybit_ok({"list": None}))
    httpx_mock.add_response(method="GET", json=_bybit_ok({"list": None}))
    httpx_mock.add_response(method="GET", json=_bybit_ok({"list": None}))
    httpx_mock.add_response(method="GET", json=_bybit_ok({"list": None}))
    httpx_mock.add_response(method="GET", json=_bybit_ok({"list": [{"coin": None}]}))
    httpx_mock.add_response(method="GET", json=_bybit_ok(None))
    async with Bybit(api_key="k", secret="s") as ex:
        ob = await ex.fetch_order_book("BTC/USDT")
        assert ob.bids == [] and ob.asks == [] and ob.timestamp == 0
        assert await ex.fetch_open_orders("BTC/USDT") == []
        assert await ex.fetch_my_trades("BTC/USDT") == []
        assert await ex.fetch_markets() == []
        assert await ex.fetch_trades("BTC/USDT") == []
        assert await ex._fetch_candles_page("BTCUSDT", "1d", since=None, until=None, limit=1) == []
        assert (await ex.fetch_balance()).assets == []
        assert await ex.fetch_open_orders("BTC/USDT") == []


async def test_upbit_null_order_book_and_trades(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="GET", json=[{"orderbook_units": None, "timestamp": 1}])
    httpx_mock.add_response(method="GET", json=[])
    httpx_mock.add_response(
        method="GET",
        json=[
            {
                "uuid": "o1",
                "side": "bid",
                "market": "KRW-BTC",
                "created_at": "2026-08-30T00:00:00+09:00",
                "trades": None,
            }
        ],
    )
    async with Upbit(api_key="k", secret="s") as ex:
        ob = await ex.fetch_order_book("BTC/KRW")
        assert ob.bids == [] and ob.asks == []
        ob_empty = await ex.fetch_order_book("BTC/KRW")
        assert ob_empty.bids == [] and ob_empty.asks == []
        assert await ex.fetch_my_trades("BTC/KRW") == []


async def test_bithumb_null_lists_and_order_book(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="GET", json=[{"orderbook_units": None, "timestamp": 1}])
    httpx_mock.add_response(method="GET", json=[])
    httpx_mock.add_response(method="GET", json={"data": None})
    httpx_mock.add_response(method="GET", json={"data": None})
    httpx_mock.add_response(
        method="GET",
        json={"data": [{"order_id": "o1", "side": "bid", "market": "KRW-BTC"}]},
    )
    httpx_mock.add_response(method="GET", json={"uuid": "o1", "market": "KRW-BTC", "trades": None})
    async with Bithumb(api_key="k", secret="s") as ex:
        ob = await ex.fetch_order_book("BTC/KRW")
        assert ob.bids == [] and ob.asks == []
        ob_empty = await ex.fetch_order_book("BTC/KRW")
        assert ob_empty.bids == [] and ob_empty.asks == []
        assert await ex.fetch_open_orders("BTC/KRW") == []
        assert await ex.fetch_my_trades("BTC/KRW") == []
        assert await ex.fetch_my_trades("BTC/KRW") == []


async def test_digitalx_null_lists_and_order_book(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="GET", json={"success": True, "data": {"bids": None, "asks": None}})
    httpx_mock.add_response(method="GET", json={"success": True, "data": None})
    httpx_mock.add_response(method="GET", json={"success": True, "data": None})
    httpx_mock.add_response(method="GET", json={"success": True, "data": None})
    httpx_mock.add_response(method="GET", json={"success": True, "data": None})
    async with DigitalX(api_key="k", secret="s", sandbox=True) as ex:
        ob = await ex.fetch_order_book("BTC/KRW")
        assert ob.bids == [] and ob.asks == []
        ob_null = await ex.fetch_order_book("BTC/KRW")
        assert ob_null.bids == [] and ob_null.asks == []
        assert await ex.fetch_open_orders("BTC/KRW") == []
        assert (await ex.fetch_balance()).assets == []
        assert await ex.fetch_my_trades("BTC/KRW") == []


# ── 4. Non-JSON HTTP 200 and scalar JSON bodies raise ExchangeError ──


@pytest.mark.parametrize("raw_body", [HTML_MAINTENANCE, *SCALARS])
@pytest.mark.parametrize("adapter_name", ["binance", "bybit", "upbit", "bithumb", "digitalx"])
async def test_non_json_and_scalar_http_200_raise_exchange_error(
    httpx_mock: HTTPXMock, adapter_name: str, raw_body: str
) -> None:
    ex: Any
    if adapter_name == "binance":
        ex = Binance(api_key="k", secret="s")
        symbol = "BTC/USDT"
    elif adapter_name == "bybit":
        ex = Bybit(api_key="k", secret="s")
        symbol = "BTC/USDT"
    elif adapter_name == "upbit":
        ex = Upbit(api_key="k", secret="s")
        symbol = "BTC/KRW"
    elif adapter_name == "bithumb":
        ex = Bithumb(api_key="k", secret="s")
        symbol = "BTC/KRW"
    else:
        ex = DigitalX(api_key="k", secret="s", sandbox=True)
        symbol = "BTC/KRW"

    content_type = "text/html" if raw_body == HTML_MAINTENANCE else "application/json"
    for _ in range(4):
        httpx_mock.add_response(
            status_code=200,
            text=raw_body,
            headers={"content-type": content_type},
        )
    async with ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_order_book(symbol)
        with pytest.raises(ExchangeError):
            await ex.fetch_open_orders(symbol)
        with pytest.raises(ExchangeError):
            await ex.fetch_balance()
        with pytest.raises(ExchangeError):
            await ex.create_order(symbol, "buy", "limit", 0.01, 100.0)


@pytest.mark.parametrize("bad", [None, "", "bad", "NaN", False])
@pytest.mark.parametrize("field", ["volume", "executed_volume", "price"])
@pytest.mark.parametrize("venue", [Upbit, Bithumb, DigitalX])
async def test_invalid_spot_order_number(venue: Any, field: str, bad: Any, httpx_mock: HTTPXMock) -> None:
    if venue is DigitalX:
        key = {"volume": "qty", "executed_volume": "filledQty", "price": "price"}[field]
        row = {"orderId": "1", "orderType": "limit", "price": "1", "qty": "1", "filledQty": "0", key: bad}
        payload = {"success": True, "data": row}
    elif venue is Upbit:
        payload = _upbit_order_ack(**{field: bad})
    else:
        payload = _bithumb_order_ack(**{field: bad})
    httpx_mock.add_response(json=payload)
    async with venue(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_order("1", "BTC/KRW")


@pytest.mark.parametrize("bad", [None, "", "bad", "NaN", False])
@pytest.mark.parametrize(
    "venue,field",
    [(Binance, k) for k in ("balance", "availableBalance", "free", "locked")]
    + [(Bybit, k) for k in ("locked", "walletBalance")]
    + [(v, k) for v in (Upbit, Bithumb) for k in ("balance", "locked")]
    + [(DigitalX, k) for k in ("available", "tradeInUse", "withdrawalInUse")],
)
async def test_invalid_balance_number(venue: Any, field: str, bad: Any, httpx_mock: HTTPXMock) -> None:
    market = "spot"
    payload: Any
    if venue is Binance:
        if field in ("free", "locked"):
            payload = {"balances": [{"asset": "BTC", "free": "1", "locked": "1", field: bad}]}
        else:
            market = "linear"
            payload = [{"asset": "BTC", "balance": "2", "availableBalance": "1", field: bad}]
    elif venue is Bybit:
        coin = {"coin": "BTC", "walletBalance": "2", "locked": "1", field: bad}
        payload = _bybit_ok({"list": [{"coin": [coin]}]})
    elif venue is DigitalX:
        row = {"currency": "btc", "available": "1", "tradeInUse": "1", "withdrawalInUse": "1", field: bad}
        payload = {"success": True, "data": [row]}
    else:
        payload = [{"currency": "BTC", "balance": "1", "locked": "1", field: bad}]
    httpx_mock.add_response(json=payload)
    kwargs = {"market_type": market} if venue is Binance else {}
    async with venue(api_key="k", secret="s", **kwargs) as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_balance()


@pytest.mark.parametrize("bad", [None, ""])
@pytest.mark.parametrize(
    "field", ["lastPrice", "bid1Price", "ask1Price", "highPrice24h", "lowPrice24h", "volume24h", "turnover24h"]
)
async def test_bybit_invalid_ticker(field: str, bad: Any, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=_bybit_ok({"list": [{field: bad}]}))
    async with Bybit() as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_ticker("BTC/USDT")


@pytest.mark.parametrize("bad", [None, ""])
async def test_invalid_timestamp(bad: Any, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=_bybit_ok({"b": None, "a": None, "ts": bad}))
    httpx_mock.add_response(json=_bybit_ok({"list": [{"qty": "1", "cumExecQty": "0", "createdTime": bad}]}))
    httpx_mock.add_response(json={**_binance_order_ack(), "updateTime": bad})
    async with Bybit(api_key="k", secret="s") as ex:
        with pytest.raises((TypeError, ValueError)):
            await ex.fetch_order_book("BTC/USDT")
        with pytest.raises((TypeError, ValueError)):
            await ex.fetch_order("1", "BTC/USDT")
    async with Binance(api_key="k", secret="s") as other:
        with pytest.raises((TypeError, ValueError)):
            await other.fetch_order("1", "BTC/USDT")

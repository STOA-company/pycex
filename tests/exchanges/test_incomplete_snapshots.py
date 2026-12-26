"""Incomplete reads must not hide existing exposure or a partial execution."""

import asyncio
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pytest_httpx import HTTPXMock

from pycex.exceptions import ExchangeError
from pycex.exchanges.binance import Binance
from pycex.exchanges.bybit import Bybit

READS = ["fetch_positions", "fetch_open_orders", "fetch_other_account_exposure"]
POSITION = {"symbol": "BTCUSDT", "side": "Buy", "size": "1"}
ORDER = {"symbol": "BTCUSDT", "orderId": "123", "side": "Buy", "orderType": "Limit", "qty": "1"}


def mock_pages(httpx_mock: HTTPXMock, pages: list[Any]) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v5/account/info":
            result = {"marginMode": "REGULAR_MARGIN", "unifiedMarginStatus": 3}
        elif request.url.params.get("category") == "inverse" or (
            request.url.params.get("settleCoin") == "USDC" and request.url.path == "/v5/order/realtime"
        ):
            result = {"list": []}
        else:
            result = pages.pop(0)
        return httpx.Response(200, json={"retCode": 0, "result": result})

    httpx_mock.add_callback(respond, method="GET", is_reusable=True)


@pytest.mark.parametrize("method", READS)
@pytest.mark.parametrize("bad", [None, {}, {"list": None}])
@pytest.mark.parametrize("later", [False, True])
async def test_incomplete_page(method: str, bad: Any, later: bool, httpx_mock: HTTPXMock) -> None:
    row = {**ORDER, "cumExecQty": "0"} if method == "fetch_open_orders" else POSITION
    pages = [{"list": [row], "nextPageCursor": "next"}] if later else []
    mock_pages(httpx_mock, [*pages, bad])
    async with Bybit(api_key="k", secret="s", market_type="linear") as ex:
        with pytest.raises(ExchangeError):
            await getattr(ex, method)()


@pytest.mark.parametrize("method", READS)
async def test_snapshot_rechecks(method: str, httpx_mock: HTTPXMock) -> None:
    # The account has exposure even when a read fails.
    good = {"list": [{**ORDER, "cumExecQty": "0"} if method == "fetch_open_orders" else POSITION]}
    mock_pages(httpx_mock, [None, None, good, None, good])
    async with Bybit(api_key="k", secret="s", market_type="linear") as ex:
        read = getattr(ex, method)
        for _ in range(2):
            with pytest.raises(ExchangeError):
                await read()
        snapshot = await read()
        rows = snapshot["positions"] if method == "fetch_other_account_exposure" else snapshot
        assert len(rows) == 1
        results = await asyncio.gather(read(), read(), return_exceptions=True)
        assert sum(isinstance(r, ExchangeError) for r in results) == 1
        assert snapshot in results


def partial(venue: type[Binance] | type[Bybit], qty: Any) -> dict[str, Any]:
    if venue is Binance:
        row = {"orderId": 123, "side": "BUY", "type": "LIMIT", "origQty": "1", "status": "PARTIALLY_FILLED"}
        if qty != "missing":
            row["executedQty"] = qty
        return row
    row = {**ORDER, "orderStatus": "PartiallyFilled"}
    if qty != "missing":
        row["cumExecQty"] = qty
    return {"retCode": 0, "result": {"list": [row]}}


@pytest.mark.parametrize("venue", [Binance, Bybit])
@pytest.mark.parametrize("qty", [None, "missing", "", " ", False, True, "0", "-1", "NaN", "Inf", "bad"])
async def test_unknown_partial_fill(venue: type[Binance] | type[Bybit], qty: Any, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="GET", json=partial(venue, qty))
    async with venue(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_order("123", "BTC/USDT")


@pytest.mark.parametrize("venue", [Binance, Bybit])
async def test_partial_fill_rechecks(venue: type[Binance] | type[Bybit], httpx_mock: HTTPXMock) -> None:
    quantities = iter((None, None, "0.4", None, "0.4"))

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=partial(venue, next(quantities)))

    httpx_mock.add_callback(respond, method="GET", is_reusable=True)
    async with venue(api_key="k", secret="s") as ex:
        for _ in range(2):
            with pytest.raises(ExchangeError):
                await ex.fetch_order("123", "BTC/USDT")
        order = await ex.fetch_order("123", "BTC/USDT")
        assert order.filled == 0.4
        if venue is Bybit:
            assert order.filled_exact == Decimal("0.4")
            assert order.remaining_exact == Decimal("0.6")
        results = await asyncio.gather(
            ex.fetch_order("123", "BTC/USDT"), ex.fetch_order("123", "BTC/USDT"), return_exceptions=True
        )
        assert sum(isinstance(r, ExchangeError) for r in results) == 1
        assert order in results
    assert len(httpx_mock.get_requests()) == 5


@pytest.mark.parametrize("venue", [Binance, Bybit])
async def test_open_order_unknown_fill(venue: type[Binance] | type[Bybit], httpx_mock: HTTPXMock) -> None:
    data = partial(venue, None)
    if venue is Binance:
        data["symbol"] = "BTCUSDT"
    httpx_mock.add_response(method="GET", json=[data] if venue is Binance else data)
    async with venue(api_key="k", secret="s", market_type="linear") as ex:
        with pytest.raises(ExchangeError, match="partial"):
            await ex.fetch_open_orders()


async def test_bybit_canceled_partial_fill(httpx_mock: HTTPXMock) -> None:
    data = partial(Bybit, None)
    data["result"]["list"][0]["orderStatus"] = "PartiallyFilledCanceled"
    httpx_mock.add_response(method="GET", json=data)
    async with Bybit(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_order("123", "BTC/USDT")


@pytest.mark.parametrize("action", ["create", "cancel"])
@pytest.mark.parametrize("qty", [None, "0"])
async def test_binance_ambiguous_ack_reconcile_once(action: str, qty: str | None, httpx_mock: HTTPXMock) -> None:
    method = "POST" if action == "create" else "DELETE"
    httpx_mock.add_response(method=method, json=partial(Binance, qty))
    httpx_mock.add_response(method="GET", json=partial(Binance, "0.4"), is_optional=True)
    async with Binance(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError, match="partial"):
            if action == "create":
                await ex.create_order("BTC/USDT", "buy", "limit", 1, 100, client_order_id="test123")
            else:
                await ex.cancel_order("123", "BTC/USDT")
        order = await ex.fetch_order(None, "BTC/USDT", client_order_id="test123")
        assert order.filled == 0.4
    assert [r.method for r in httpx_mock.get_requests()] == [method, "GET"]


def order_response(venue: type[Binance] | type[Bybit], status: str, qty: Any, *, listing: bool = False) -> Any:
    data = partial(venue, qty)
    row = data if venue is Binance else data["result"]["list"][0]
    row["symbol"] = "BTCUSDT"
    key = "status" if venue is Binance else "orderStatus"
    if status:
        row[key] = status
    else:
        del row[key]
    return [data] if listing and venue is Binance else data


@pytest.mark.parametrize("market", ["spot", "linear"])
@pytest.mark.parametrize("qty", [None, "", " ", "missing"])
@pytest.mark.parametrize(
    ("venue", "status"),
    [(Binance, s) for s in ("FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "PARTIALLY_FILLED", "", "NEW")]
    + [
        (Bybit, s)
        for s in ("Filled", "Cancelled", "Deactivated", "PartiallyFilled", "PartiallyFilledCanceled", "", "New")
    ],
)
async def test_unknown_execution(
    venue: type[Binance] | type[Bybit], status: str, qty: Any, market: str, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(method="GET", json=order_response(venue, status, qty))
    async with venue(api_key="k", secret="s", market_type=market) as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_order("123", "BTC/USDT")


@pytest.mark.parametrize("venue", [Binance, Bybit])
@pytest.mark.parametrize("qty", ["0", "-1", "NaN", "Inf", False])
async def test_filled_requires_positive_execution(
    venue: type[Binance] | type[Bybit], qty: Any, httpx_mock: HTTPXMock
) -> None:
    status = "FILLED" if venue is Binance else "Filled"
    httpx_mock.add_response(method="GET", json=order_response(venue, status, qty))
    async with venue(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_order("123", "BTC/USDT")


@pytest.mark.parametrize("venue", [Binance, Bybit])
@pytest.mark.parametrize("market", ["spot", "linear"])
@pytest.mark.parametrize("listing", [False, True])
async def test_execution_rechecks(
    venue: type[Binance] | type[Bybit], market: str, listing: bool, httpx_mock: HTTPXMock
) -> None:
    status = ("NEW" if listing else "CANCELED") if venue is Binance else ("New" if listing else "Cancelled")
    for qty in (None, "0", None, None, None, "0" if listing else "0.4"):
        httpx_mock.add_response(
            method="GET", json=order_response(venue, status, qty, listing=listing), is_optional=True
        )

    async with venue(api_key="k", secret="s", market_type=market) as ex:

        async def read() -> float:
            if listing:
                return (await ex.fetch_open_orders("BTC/USDT"))[0].filled
            return (await ex.fetch_order("123", "BTC/USDT")).filled

        with pytest.raises(ExchangeError):
            await read()
        assert await read() == 0
        for _ in range(2):
            with pytest.raises(ExchangeError):
                await read()
        results = await asyncio.gather(read(), read(), return_exceptions=True)
        assert sum(isinstance(r, ExchangeError) for r in results) == 1
        assert (0 if listing else 0.4) in results
    assert len(httpx_mock.get_requests()) == 6


@pytest.mark.parametrize("action", ["create", "cancel"])
@pytest.mark.parametrize("market", ["spot", "linear"])
async def test_ambiguous_execution_after_write(action: str, market: str, httpx_mock: HTTPXMock) -> None:
    method = "POST" if action == "create" else "DELETE"
    status, actual = ("FILLED", "1") if action == "create" else ("CANCELED", "0.4")
    for qty in (None, actual, None, None, None, actual):
        httpx_mock.add_response(method=method, json=order_response(Binance, status, qty), is_optional=True)
    httpx_mock.add_response(method="GET", json=order_response(Binance, status, actual), is_optional=True)
    async with Binance(api_key="k", secret="s", market_type=market) as ex:

        async def write() -> float:
            if action == "create":
                return (await ex.create_order("BTC/USDT", "buy", "limit", 1, 100, client_order_id="test123")).filled
            return (await ex.cancel_order("123", "BTC/USDT")).filled

        with pytest.raises(ExchangeError):
            await write()
        assert (await ex.fetch_order(None, "BTC/USDT", client_order_id="test123")).filled == float(actual)
        assert await write() == float(actual)
        for _ in range(2):
            with pytest.raises(ExchangeError):
                await write()
        results = await asyncio.gather(write(), write(), return_exceptions=True)
        assert sum(isinstance(r, ExchangeError) for r in results) == 1
        assert float(actual) in results
    assert [r.method for r in httpx_mock.get_requests()] == [method, "GET", *([method] * 5)]


async def test_sparse_binance_ack(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", json={"orderId": 123})
    async with Binance(api_key="k", secret="s") as ex:
        assert (await ex.create_order("BTC/USDT", "buy", "limit", 1, 100)).id == "123"


@pytest.mark.parametrize("venue,field", [(Binance, "origQty"), (Bybit, "qty"), (Binance, "price"), (Bybit, "price")])
@pytest.mark.parametrize("market", ["spot", "linear"])
@pytest.mark.parametrize("action", ["fetch", "list", "cancel"])
@pytest.mark.parametrize("bad", [None, "", " ", "bad", "NaN", "Inf", False, "1e-500"])
async def test_invalid_order_number(
    venue: type[Binance] | type[Bybit], field: str, market: str, action: str, bad: Any, httpx_mock: HTTPXMock
) -> None:
    data = order_response(venue, "NEW" if venue is Binance else "New", "0", listing=action == "list")
    if venue is Binance:
        row = data[0] if action == "list" else data
    else:
        row = data["result"]["list"][0]
        if action == "cancel":
            data["result"] = row
    row[field] = bad
    httpx_mock.add_response(json=data)
    async with venue(api_key="k", secret="s", market_type=market) as ex:
        with pytest.raises(ExchangeError):
            if action == "fetch":
                await ex.fetch_order("123", "BTC/USDT")
            elif action == "list":
                await ex.fetch_open_orders("BTC/USDT")
            else:
                await ex.cancel_order("123", "BTC/USDT")


@pytest.mark.parametrize("venue", [Binance, Bybit])
async def test_requested_quantity_rechecks(venue: type[Binance] | type[Bybit], httpx_mock: HTTPXMock) -> None:
    for amount in (None, "1", "", "0"):
        data = order_response(venue, "NEW" if venue is Binance else "New", "0")
        row = data if venue is Binance else data["result"]["list"][0]
        row["origQty" if venue is Binance else "qty"] = amount
        httpx_mock.add_response(json=data, is_optional=True)
    async with venue(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_order("123", "BTC/USDT")
        order = await ex.fetch_order("123", "BTC/USDT")
        assert (order.amount, order.filled) == (1, 0)
        results = await asyncio.gather(
            ex.fetch_order("123", "BTC/USDT"), ex.fetch_order("123", "BTC/USDT"), return_exceptions=True
        )
        assert sum(isinstance(r, ExchangeError) for r in results) == 1
        assert [r.amount for r in results if not isinstance(r, BaseException)] == [0]
    assert len(httpx_mock.get_requests()) == 4


@pytest.mark.parametrize("venue", [Binance, Bybit])
async def test_missing_requested_quantity(venue: type[Binance] | type[Bybit], httpx_mock: HTTPXMock) -> None:
    data = order_response(venue, "NEW" if venue is Binance else "New", "0")
    row = data if venue is Binance else data["result"]["list"][0]
    del row["origQty" if venue is Binance else "qty"]
    httpx_mock.add_response(json=data)
    async with venue(api_key="k", secret="s") as ex:
        with pytest.raises(ExchangeError):
            await ex.fetch_order("123", "BTC/USDT")

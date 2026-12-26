"""Binance exchange adapter — spot (``/api/v3``) and USDT-M linear perpetuals (``/fapi``).

``market_type="linear"`` switches the base URL to ``fapi.binance.com`` (or its
testnet) and every endpoint to its ``/fapi/v1``|``/fapi/v2`` counterpart via the
``_PATHS`` table (see :meth:`Binance._p`), so no per-method ``if market_type``
branching is needed.

Doc verification (2026-08-30) — not a blanket "confirmed", itemized:
- Live-fetched and confirmed: ``POST /fapi/v1/order`` params
  (``symbol/side/type/quantity/price/positionSide/timeInForce``) and
  ``GET /fapi/v1/userTrades`` response fields (``id, orderId, price, qty,
  commission, commissionAsset, time, side`` — futures trades carry an explicit
  ``side``, unlike spot) from
  developers.binance.com/docs/derivatives/usds-margined-futures/trade/rest-api;
  ``GET /fapi/v1/klines`` (12-column array, index 0 = open time ms),
  ``GET /fapi/v1/premiumIndex`` (``symbol, markPrice, indexPrice,
  lastFundingRate, nextFundingTime, interestRate, time``), and
  ``GET /fapi/v1/exchangeInfo`` (``symbols[].{symbol,baseAsset,quoteAsset,status}``,
  ``PRICE_FILTER.tickSize``, ``LOT_SIZE.stepSize``, ``MIN_NOTIONAL.notional``) from
  developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api;
  ``GET /api/v3/exchangeInfo`` ``symbols[].{symbol,baseAsset,quoteAsset,status}`` and
  ``PRICE_FILTER.tickSize`` from
  developers.binance.com/docs/binance-spot-api-docs/rest-api/general-endpoints
  (``LOT_SIZE.stepSize``/``NOTIONAL.minNotional`` for spot weren't spelled out in
  that fetch's excerpt, but are load-bearing verbatim in the recorded fixture
  ``tests/fixtures/binance/markets_spot.json``).
- Reviewer-verified 2026-08-30 (not independently live-fetched in this pass):
  ``GET /fapi/v2/positionRisk`` fields (``symbol, positionAmt, entryPrice,
  unRealizedProfit, leverage, liquidationPrice, updateTime``) and
  ``GET /fapi/v2/balance`` fields (``asset, balance, availableBalance`` — a bare
  list, not ``{"balances":[...]}`` like spot's ``/api/v3/account``).
- Not documented in either fetched page and not independently reconfirmed:
  the ``-4061`` hedge-mode error code below is long-standing, widely-documented
  Binance Futures API behavior, not a value pulled from a docs page in this
  session — treat it as unverified-by-fetch if it ever needs to be relied on
  precisely (e.g. matching on the numeric code programmatically).

Error mapping (2026-08-30, live-fetched and confirmed against
developers.binance.com/docs/binance-spot-api-docs/errors): ``-2010``
("Account has insufficient balance for requested action.") -> insufficient
balance; ``-2014``/``-2015`` (bad API-key format / invalid key-IP-permissions)
-> authentication; ``-2013`` ("Order does not exist.") -> order not found;
``-1003`` (too many requests / weight-limit / IP ban) -> rate limit. Wired via
``_error_mapper`` into ``HTTPClient`` the same way as OKX/Bitget/Bybit, so a
previously-unmapped Binance HTTP>=400 body (``{"code": ..., "msg": ...}``) now
raises the matching typed exception instead of the generic ``ExchangeError``
fallback.

``create_order`` never sends ``positionSide`` — this assumes the linear account
is in one-way mode (Binance's default). A hedge-mode account requires
``positionSide=LONG``/``SHORT`` on every order; without it Binance rejects the
order with ``ExchangeError`` code ``-4061`` ("Order's position side does not
match user's setting."), which surfaces to the caller unchanged.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from pycex.auth import binance_headers, binance_sign
from pycex.base import BaseExchange
from pycex.constants import (
    BINANCE_BASE,
    BINANCE_BROKER_ID,
    BINANCE_FAPI,
    BINANCE_FAPI_TESTNET,
    BINANCE_TESTNET,
    CANDLE_VENUES,
    QUOTE_SUFFIXES,
)
from pycex.exceptions import (
    AuthenticationError,
    DuplicateOrderError,
    ExchangeError,
    InsufficientBalanceError,
    InvalidOrderError,
    NotSupportedError,
    OrderNotFoundError,
    PyCexError,
    RateLimitError,
    SymbolNotFoundError,
)
from pycex.exchanges._attached import ensure as ensure_exits
from pycex.exchanges._attached import failure_reason, number, pending, plain, protection_market, validate
from pycex.exchanges._response import response_number
from pycex.http import HTTPClient
from pycex.models.balance import Balance, BalanceEntry
from pycex.models.candle import Candle
from pycex.models.funding import FundingRate
from pycex.models.market import Market, parse_listing_time, select_markets
from pycex.models.mytrade import MyTrade
from pycex.models.order import Order
from pycex.models.orderbook import OrderBook, OrderBookEntry
from pycex.models.position import Position
from pycex.models.ticker import Ticker
from pycex.models.trade import Trade
from pycex.ratelimit import ExchangeRateLimiter
from pycex.symbols import MarketType, parse_symbol
from pycex.symbols import linear as make_linear_symbol
from pycex.symbols import spot as make_spot_symbol

_TIMEFRAME_MAP = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "1h": "1h",
    "4h": "4h",
    "1d": "1d",
    "1w": "1w",
}

# Endpoint prefix per market_type, keyed by a logical name — kept as a table
# rather than scattered `if self.market_type == "linear"` branches per method.
_PATHS: dict[str, dict[str, str]] = {
    "spot": {
        "klines": "/api/v3/klines",
        "ticker": "/api/v3/ticker/24hr",
        "depth": "/api/v3/depth",
        "trades": "/api/v3/trades",
        "exchangeInfo": "/api/v3/exchangeInfo",
        "order": "/api/v3/order",
        "openOrders": "/api/v3/openOrders",
        "userTrades": "/api/v3/myTrades",
        "balance": "/api/v3/account",
    },
    "linear": {
        "klines": "/fapi/v1/klines",
        "ticker": "/fapi/v1/ticker/24hr",
        "depth": "/fapi/v1/depth",
        "trades": "/fapi/v1/trades",
        "exchangeInfo": "/fapi/v1/exchangeInfo",
        "order": "/fapi/v1/order",
        "openOrders": "/fapi/v1/openOrders",
        "userTrades": "/fapi/v1/userTrades",
        "balance": "/fapi/v2/balance",
        "positionRisk": "/fapi/v2/positionRisk",
        "leverage": "/fapi/v1/leverage",
        "marginType": "/fapi/v1/marginType",
        "premiumIndex": "/fapi/v1/premiumIndex",
    },
}


class Binance(BaseExchange):
    name = "binance"
    # `startTime` serves the oldest `limit` bars from it (live probe 2026-08-30).
    candle_page_limit = CANDLE_VENUES["binance"].page_limit
    candle_paging = CANDLE_VENUES["binance"].paging
    supported_timeframes = CANDLE_VENUES["binance"].timeframes

    def __init__(
        self,
        api_key: str = "",
        secret: str = "",
        *,
        sandbox: bool = False,
        market_type: MarketType = "spot",
        testnet: bool | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._api_key = api_key
        self._secret = secret
        self.market_type = market_type
        self.sandbox = self._resolve_sandbox(sandbox, testnet, None)
        self._markets: dict[str, Market] = {}
        self._rate_limiter = ExchangeRateLimiter(self.name, market_type)
        if market_type == "linear":
            base = BINANCE_FAPI_TESTNET if self.sandbox else BINANCE_FAPI
        else:
            base = BINANCE_TESTNET if self.sandbox else BINANCE_BASE
        broker_headers: dict[str, str] = {}
        if BINANCE_BROKER_ID:
            broker_headers["X-MBX-BROKER-ID"] = BINANCE_BROKER_ID
        # Endpoint weights follow Binance REST docs:
        # https://raw.githubusercontent.com/binance/binance-spot-api-docs/master/rest-api.md
        # ExchangeRateLimiter is the sole request gate; keep the legacy HTTP gate inert.
        self._http = HTTPClient(
            base, timeout=timeout, rate=float("inf"), default_headers=broker_headers, error_mapper=_error_mapper
        )

    def _p(self, name: str) -> str:
        return _PATHS[self.market_type][name]

    def to_native(self, symbol: str) -> str:
        sym = parse_symbol(symbol)
        return f"{sym.base}{sym.quote}"

    def from_native(self, native: str) -> str:
        if native in self._markets:
            return self._markets[native].symbol
        for quote in QUOTE_SUFFIXES:
            if native.endswith(quote) and len(native) > len(quote):
                base = native[: -len(quote)]
                if self.market_type == "linear":
                    return make_linear_symbol(base, quote)
                return make_spot_symbol(base, quote)
        raise SymbolNotFoundError(f"cannot resolve native symbol {native!r} for {self.name}")

    def _auth_headers(self) -> dict[str, str]:
        return binance_headers(self._api_key)

    def _signed_params(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return binance_sign(self._secret, params or {})

    # ── Market Data ──

    async def fetch_ticker(self, symbol: str) -> Ticker:
        native = self.to_native(symbol)
        # https://raw.githubusercontent.com/binance/binance-spot-api-docs/master/rest-api.md
        async with self._rate_limiter.request("query", weight=2):
            data = await self._http.get(self._p("ticker"), params={"symbol": native})
        return _parse_ticker(symbol, _expect_dict(data, f"ticker for {symbol}"))

    async def fetch_order_book(self, symbol: str, *, limit: int = 20) -> OrderBook:
        native = self.to_native(symbol)
        if self.market_type == "linear":
            weight = 2 if limit <= 100 else 5 if limit <= 500 else 10 if limit <= 1000 else 20
        else:
            weight = 5 if limit <= 100 else 25 if limit <= 500 else 50 if limit <= 1000 else 250
        async with self._rate_limiter.request("query", weight=weight):
            data = await self._http.get(self._p("depth"), params={"symbol": native, "limit": limit})
        return _parse_order_book(symbol, _expect_dict(data, f"order book for {symbol}"))

    async def _fetch_candles_page(
        self, native: str, timeframe: str, *, since: int | None, until: int | None, limit: int
    ) -> list[Candle]:
        params: dict[str, Any] = {
            "symbol": native,
            "interval": _TIMEFRAME_MAP.get(timeframe, timeframe),
            "limit": limit,
        }
        if since is not None:
            params["startTime"] = since
        if until is not None:
            params["endTime"] = until
        if self.market_type == "linear":
            weight = 1 if limit < 100 else 2 if limit < 500 else 5 if limit <= 1000 else 10
        else:
            weight = 2
        async with self._rate_limiter.request("query", weight=weight):
            data = await self._http.get(self._p("klines"), params=params)
        return [_parse_candle(k) for k in _expect_list(data, "candles")]

    async def fetch_trades(self, symbol: str, *, limit: int = 100) -> list[Trade]:
        native = self.to_native(symbol)
        async with self._rate_limiter.request("query", weight=5 if self.market_type == "linear" else 25):
            data = await self._http.get(self._p("trades"), params={"symbol": native, "limit": limit})
        return [_parse_trade(symbol, t) for t in _expect_list(data, "trades")]

    async def fetch_markets(self, *, symbols: Sequence[str] | None = None) -> list[Market]:
        async with self._rate_limiter.request("query", weight=1 if self.market_type == "linear" else 20):
            data = await self._http.get(self._p("exchangeInfo"))
        payload = _expect_dict(data, "exchangeInfo")
        markets = [_parse_market(s, self.market_type) for s in _rows_or_empty(payload.get("symbols"), "symbols")]
        self._markets = {m.native: m for m in markets}
        return select_markets(markets, symbols)

    # ── Account ──

    async def fetch_balance(self) -> Balance:
        async with self._rate_limiter.request("query", weight=5 if self.market_type == "linear" else 20):
            params = self._signed_params()
            data = await self._http.get(self._p("balance"), params=params, headers=self._auth_headers())
        if self.market_type == "linear":
            return _parse_balance_linear(_expect_list(data, "balance"))
        return _parse_balance(_expect_dict(data, "balance"))

    async def fetch_positions(self, symbols: list[str] | None = None) -> list[Position]:
        if self.market_type != "linear":
            return await super().fetch_positions(symbols)
        async with self._rate_limiter.request("query", weight=10):
            params = self._signed_params()
            data = await self._http.get(self._p("positionRisk"), params=params, headers=self._auth_headers())
        positions = [
            _parse_position(self.from_native(str(p.get("symbol", ""))), p)
            for p in _expect_list(data, "positions")
            if float(p.get("positionAmt", 0) or 0) != 0
        ]
        if symbols is not None:
            wanted = set(symbols)
            positions = [p for p in positions if p.symbol in wanted]
        return positions

    async def fetch_funding_rate(self, symbol: str) -> FundingRate:
        if self.market_type != "linear":
            return await super().fetch_funding_rate(symbol)
        native = self.to_native(symbol)
        async with self._rate_limiter.request("query", weight=1):
            data = await self._http.get(self._p("premiumIndex"), params={"symbol": native})
        return _parse_funding(symbol, _expect_dict(data, f"funding rate for {symbol}"))

    # ── Trading ──

    async def create_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        amount: float,
        price: float | None = None,
        *,
        client_order_id: str | None = None,
        reduce_only: bool = False,
        tp_px: float | None = None,
        sl_px: float | None = None,
    ) -> Order:
        """``reduce_only`` (USDT-M futures, one-way mode) sends ``reduceOnly=true``
        (POST /fapi/v1/order); spot has no position to reduce, so it is refused."""
        attached = validate(self.market_type, reduce_only, tp_px, sl_px, self.name)
        native = self.to_native(symbol)
        if reduce_only and self.market_type != "linear":
            raise InvalidOrderError(
                "binance: reduce_only applies to USDT-M futures (market_type='linear') only",
                code="reduceOnly",
                exchange="binance",
            )
        params: dict[str, Any] = {
            "symbol": native,
            "side": side.upper(),
            "type": order_type.upper(),
            "quantity": _wire_number(amount, field="quantity", exchange="binance"),
        }
        if reduce_only:
            params["reduceOnly"] = "true"
        if client_order_id is not None:
            params["newClientOrderId"] = client_order_id
        if price is not None:
            params["price"] = _wire_number(price, field="price", exchange="binance")
            params["timeInForce"] = "GTC"
        async with self._rate_limiter.request("order", weight=1):
            params = self._signed_params(params)
            data = await self._http.post(self._p("order"), params=params, headers=self._auth_headers())
        order = _parse_order(symbol, _expect_order_ack(data, "create_order"), ack=True)
        if attached:
            order.raw = {**order.raw, "attached_exits": pending()}
        return order

    async def ensure_attached_exits(
        self,
        symbol: str,
        side: str,
        parent_order_id: str,
        client_order_id: str | None,
        filled_qty: Any,
        tp_px: float | None = None,
        sl_px: float | None = None,
        existing: Any = None,
    ) -> dict[str, Any]:
        """Protect only confirmed fill deltas after the caller persists the parent receipt.

        One-way USD-M: reduceOnly prevents either sibling leg reversing the position.
        https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/trade
        The caller must durably claim writes and reconcile unknown outcomes; this never retries.
        """
        validate(self.market_type, False, tp_px, sl_px, self.name)

        async def place(kind: str, oid: str, quantity: Decimal, trigger: Decimal) -> dict[str, Any]:
            params = self._signed_params(
                {
                    "symbol": self.to_native(symbol),
                    "algoType": "CONDITIONAL",
                    "side": "SELL" if side.lower() == "buy" else "BUY",
                    "type": "STOP_MARKET" if kind == "sl" else "TAKE_PROFIT_MARKET",
                    "quantity": plain(quantity),
                    "triggerPrice": plain(trigger),
                    "reduceOnly": "true",
                    "workingType": "CONTRACT_PRICE",
                    "clientAlgoId": oid,
                }
            )
            async with self._rate_limiter.request("order", weight=1):
                data = await self._http.post("/fapi/v1/algoOrder", params=params, headers=self._auth_headers())
            data = _expect_dict(data, "algoOrder")
            if int(data.get("code", 0)) < 0:
                raise _map_error(str(data["code"]), str(data.get("msg", "protection rejected")))
            return {"algo_id": str(data.get("algoId") or ""), "state": data.get("algoStatus", "NEW")}

        return await ensure_exits(
            exchange=self.name,
            side=side,
            parent_order_id=parent_order_id,
            client_order_id=client_order_id,
            filled_qty=filled_qty,
            tp_px=tp_px,
            sl_px=sl_px,
            existing=existing,
            place=place,
            market=lambda: protection_market(self, symbol),
        )

    async def attached_algo_orders(self, symbol: str) -> list[dict[str, Any]]:
        """List conditional exits; parent ownership is matched using persisted child ids."""
        if self.market_type != "linear":
            raise NotSupportedError("binance: conditional exits require linear market")
        async with self._rate_limiter.request("query", weight=1):
            params = self._signed_params({"symbol": self.to_native(symbol), "algoType": "CONDITIONAL"})
            data = await self._http.get("/fapi/v1/openAlgoOrders", params=params, headers=self._auth_headers())
        if not isinstance(data, list):
            raise ExchangeError("binance: malformed conditional order snapshot", exchange=self.name)
        rows = []
        for row in data:
            kind = str(row.get("orderType") or row.get("type") or "")
            if kind not in ("STOP_MARKET", "TAKE_PROFIT_MARKET", "STOP", "TAKE_PROFIT"):
                continue
            rows.append(
                {
                    "algo_id": str(row.get("algoId") or ""),
                    "client_order_id": str(row.get("clientAlgoId") or ""),
                    "parent_client_order_id": None,
                    "order_id": None,
                    "tp_trigger": number(row.get("triggerPrice")) if kind.startswith("TAKE_PROFIT") else None,
                    "sl_trigger": number(row.get("triggerPrice")) if kind.startswith("STOP") else None,
                    "quantity": number(row.get("quantity")),
                    "state": row.get("algoStatus", ""),
                    "reduce_only": row.get("reduceOnly") in (True, "true"),
                    "raw": row,
                }
            )
        return rows

    async def cancel_algo_orders(self, symbol: str, algo_ids: list[str]) -> list[dict[str, Any]]:
        """Cancel exact owned IDs; never uses the symbol-wide cancellation endpoint."""
        if self.market_type != "linear":
            raise NotSupportedError("binance: conditional exits require linear market")
        results = []
        for algo_id in dict.fromkeys(algo_ids):
            if not algo_id:
                raise InvalidOrderError("binance: empty protection id", exchange=self.name)
            try:
                async with self._rate_limiter.request("order", weight=1):
                    data = await self._http.delete(
                        "/fapi/v1/algoOrder",
                        headers=self._auth_headers(),
                        params=self._signed_params({"algoId": algo_id}),
                    )
                data = _expect_dict(data, "cancel_algo_order")
                success = str(data.get("algoId", "")) == str(algo_id) and str(data.get("code", 200)) == "200"
                results.append({"algo_id": algo_id, "status": "cancelled" if success else "failed", "raw": data})
            except PyCexError as exc:
                results.append({"algo_id": algo_id, "status": "failed", "reason": failure_reason(exc)})
        return results

    async def fetch_leverage(self, symbol: str, mgn_mode: str = "isolated") -> list[dict[str, Any]]:
        """``GET /fapi/v2/positionRisk?symbol=`` — current leverage and margin type of one symbol.

        Returns the venue rows plus ``mgnMode`` (``isolated``/``cross``) and ``lever`` (str) so the caller
        can confirm a setting actually took before ordering. ``mgn_mode`` is validated, not filtered:
        a row in the other mode is returned as-is. Works with or without an open position.
        """
        if self.market_type != "linear":
            raise NotSupportedError("binance: leverage settings require market_type='linear'")
        if mgn_mode not in ("isolated", "cross", "crossed"):
            raise InvalidOrderError("binance: unknown margin mode", code="marginType", exchange="binance")
        async with self._rate_limiter.request("query", weight=5):
            params = self._signed_params({"symbol": self.to_native(symbol)})
            data = await self._http.get(self._p("positionRisk"), params=params, headers=self._auth_headers())
        if not isinstance(data, list) or not data:
            raise ExchangeError("binance: incomplete leverage snapshot", exchange="binance")
        rows: list[dict[str, Any]] = []
        for r in data:
            row = dict(r)
            row["mgnMode"] = "isolated" if str(row.get("marginType", "")).lower() == "isolated" else "cross"
            row["lever"] = None if row.get("leverage") in (None, "") else str(row["leverage"])
            rows.append(row)
        return rows

    async def set_margin_type(self, symbol: str, mgn_mode: str = "isolated") -> dict[str, Any]:
        """``POST /fapi/v1/marginType`` (``ISOLATED``/``CROSSED``).

        Error ``-4046`` ("No need to change margin type") means the symbol is already in that mode and
        is treated as success. Any other error (e.g. ``-4047``/``-4048``: open position/order) is raised.
        """
        if self.market_type != "linear":
            raise NotSupportedError("binance: margin type applies to market_type='linear' only")
        if mgn_mode not in ("isolated", "cross", "crossed"):
            raise InvalidOrderError(
                f"binance: mgn_mode must be 'cross' or 'isolated', got {mgn_mode!r}",
                code="marginType",
                exchange="binance",
            )
        wire = "ISOLATED" if mgn_mode == "isolated" else "CROSSED"
        try:
            async with self._rate_limiter.request("order", weight=1):
                params = self._signed_params({"symbol": self.to_native(symbol), "marginType": wire})
                data = await self._http.post(self._p("marginType"), params=params, headers=self._auth_headers())
        except ExchangeError as e:
            if str(e.code) == "-4046":
                return {"code": 200, "msg": "already " + wire, "marginType": wire}
            raise
        return data if isinstance(data, dict) else {}

    async def set_leverage(self, symbol: str, lever: float, mgn_mode: str = "cross") -> dict[str, Any]:
        """``POST /fapi/v1/leverage`` (integer 1..125 per symbol).

        Sets the margin type first (``mgn_mode``; already-in-mode is success) then the leverage. Binance
        refuses lowering leverage in isolated mode with an open position (``-4161``) — that error is
        raised, never swallowed. A non-integer leverage is rejected before the request: Binance takes
        integers only and silent rounding would place a different leverage than asked. No cap here.
        """
        if self.market_type != "linear":
            raise NotSupportedError("binance: leverage applies to market_type='linear' only")
        if not math.isfinite(lever) or lever < 1 or float(lever) != int(lever):
            raise InvalidOrderError(
                f"binance: lever must be a positive integer, got {lever!r}", code="leverage", exchange="binance"
            )
        await self.set_margin_type(symbol, mgn_mode)
        async with self._rate_limiter.request("order", weight=1):
            params = self._signed_params({"symbol": self.to_native(symbol), "leverage": int(lever)})
            data = await self._http.post(self._p("leverage"), params=params, headers=self._auth_headers())
        return data if isinstance(data, dict) else {}

    async def cancel_order(self, order_id: str, symbol: str) -> Order:
        native = self.to_native(symbol)
        async with self._rate_limiter.request("order", weight=1):
            params = self._signed_params({"symbol": native, "orderId": order_id})
            data = await self._http.delete(self._p("order"), params=params, headers=self._auth_headers())
        return _parse_order(symbol, _expect_order_ack(data, "cancel_order"))

    async def fetch_order(self, order_id: str | None, symbol: str, *, client_order_id: str | None = None) -> Order:
        if bool(order_id) == bool(client_order_id):
            raise InvalidOrderError("Provide exactly one of order_id or client_order_id")
        native = self.to_native(symbol)
        lookup = {"origClientOrderId": client_order_id} if client_order_id else {"orderId": order_id}
        async with self._rate_limiter.request("query", weight=1 if self.market_type == "linear" else 4):
            params = self._signed_params({"symbol": native, **lookup})
            data = await self._http.get(self._p("order"), params=params, headers=self._auth_headers())
        return _parse_order(symbol, _expect_dict(data, "fetch_order"))

    async def fetch_open_orders(self, symbol: str | None = None) -> list[Order]:
        p: dict[str, Any] = {}
        if symbol:
            p["symbol"] = self.to_native(symbol)
        # https://developers.binance.com/docs/derivatives/usds-margined-futures/trade/rest-api/Current-All-Open-Orders
        weight = (1 if symbol else 40) if self.market_type == "linear" else (6 if symbol else 80)
        async with self._rate_limiter.request("query", weight=weight):
            params = self._signed_params(p)
            data = await self._http.get(self._p("openOrders"), params=params, headers=self._auth_headers())
        return [_parse_order(self.from_native(str(o.get("symbol") or "")), o) for o in _expect_list(data, "openOrders")]

    async def fetch_my_trades(
        self, symbol: str | None = None, *, since: int | None = None, limit: int | None = None
    ) -> list[MyTrade]:
        if symbol is None:
            raise ValueError("binance requires symbol for my trades")
        native = self.to_native(symbol)
        p: dict[str, Any] = {"symbol": native}
        if since is not None:
            p["startTime"] = since
        if limit is not None:
            p["limit"] = limit
        async with self._rate_limiter.request("query", weight=5 if self.market_type == "linear" else 20):
            params = self._signed_params(p)
            data = await self._http.get(self._p("userTrades"), params=params, headers=self._auth_headers())
        return [_parse_my_trade(symbol, t) for t in _expect_list(data, "myTrades")]


# ── Wire guards ──


def _wire_number(value: Any, *, field: str, exchange: str = "binance") -> str:
    """Format a finite numeric value without exponent notation or rounding."""
    if isinstance(value, bool):
        raise InvalidOrderError(
            f"{exchange}: {field} must be a finite number, got {value!r}", code=field, exchange=exchange
        )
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


def _expect_dict(data: Any, what: str) -> dict[str, Any]:
    if not isinstance(data, dict) or data.keys() == {"raw_text"}:
        raise ExchangeError(
            f"binance: response for {what} is not a Binance JSON object; outcome unknown", exchange="binance"
        )
    return data


def _expect_list(data: Any, what: str) -> list[Any]:
    if not isinstance(data, list):
        raise ExchangeError(
            f"binance: response for {what} is not a Binance JSON array; outcome unknown", exchange="binance"
        )
    return data


def _rows_or_empty(value: Any, what: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ExchangeError(f"binance: malformed {what} list", exchange="binance")
    return value


def _expect_order_ack(data: Any, what: str) -> dict[str, Any]:
    row = _expect_dict(data, what)
    order_id = row.get("orderId")
    if not order_id or isinstance(order_id, bool) or not str(order_id).strip():
        raise ExchangeError(f"binance returned no orderId for {what}; outcome unknown, look it up", exchange="binance")
    return row


# ── Parsers ──


def _parse_ticker(symbol: str, d: dict[str, Any]) -> Ticker:
    return Ticker(
        symbol=symbol,
        last=float(response_number(d.get("lastPrice", 0), "lastPrice", "binance")),
        bid=float(response_number(d.get("bidPrice", 0), "bidPrice", "binance")),
        ask=float(response_number(d.get("askPrice", 0), "askPrice", "binance")),
        high=float(response_number(d.get("highPrice", 0), "highPrice", "binance")),
        low=float(response_number(d.get("lowPrice", 0), "lowPrice", "binance")),
        volume=float(response_number(d.get("volume", 0), "volume", "binance")),
        quote_volume=float(response_number(d.get("quoteVolume", 0), "quoteVolume", "binance")),
        timestamp=int(d.get("closeTime", 0) or 0),
        raw=d,
    )


def _parse_order_book(symbol: str, d: dict[str, Any]) -> OrderBook:
    return OrderBook(
        symbol=symbol,
        bids=[OrderBookEntry(price=float(b[0]), amount=float(b[1])) for b in _rows_or_empty(d.get("bids"), "bids")],
        asks=[OrderBookEntry(price=float(a[0]), amount=float(a[1])) for a in _rows_or_empty(d.get("asks"), "asks")],
        raw=d,
    )


def _parse_candle(k: list[Any]) -> Candle:
    return Candle(
        timestamp=int(k[0]),
        open=float(k[1]),
        high=float(k[2]),
        low=float(k[3]),
        close=float(k[4]),
        volume=float(k[5]),
    )


def _parse_trade(symbol: str, t: dict[str, Any]) -> Trade:
    # `isBuyerMaker=true` means the BUYER sat on the book as the maker, so the
    # aggressor SOLD. `Trade.side` is the taker side everywhere else in pycex
    # (Korbit's `isBuyerTaker`, the explicit `side` field on OKX/Bitget/Bybit),
    # so the flag inverts here.
    return Trade(
        id=str(t["id"]),
        symbol=symbol,
        side="sell" if t.get("isBuyerMaker") else "buy",
        price=float(response_number(t.get("price"), "price", "binance")),
        amount=float(response_number(t.get("qty"), "qty", "binance")),
        timestamp=int(t.get("time", 0)),
    )


def _parse_market(d: dict[str, Any], market_type: MarketType) -> Market:
    """Parse one ``exchangeInfo`` symbol entry.

    Ticks come from ``filters[]``: ``PRICE_FILTER.tickSize`` -> ``price_tick``,
    ``LOT_SIZE.stepSize`` -> ``amount_step``, and minimum notional from
    ``NOTIONAL.minNotional`` (spot) or ``MIN_NOTIONAL.notional`` (fapi) — the two
    market types use different filter names for the same concept.
    """
    base = str(d.get("baseAsset", ""))
    quote = str(d.get("quoteAsset", ""))
    native = str(d.get("symbol", ""))
    symbol = make_linear_symbol(base, quote) if market_type == "linear" else make_spot_symbol(base, quote)
    price_tick: float | None = None
    amount_step: float | None = None
    min_notional: float | None = None
    for f in _rows_or_empty(d.get("filters"), "filters"):
        ft = f.get("filterType")
        if ft == "PRICE_FILTER" and f.get("tickSize") is not None:
            price_tick = float(f["tickSize"])
        elif ft == "LOT_SIZE" and f.get("stepSize") is not None:
            amount_step = float(f["stepSize"])
        elif ft == "NOTIONAL" and f.get("minNotional") is not None:
            min_notional = float(f["minNotional"])
        elif ft == "MIN_NOTIONAL" and f.get("notional") is not None:
            min_notional = float(f["notional"])
    return Market(
        symbol=symbol,
        native=native,
        base=base,
        quote=quote,
        market_type=market_type,
        price_tick=price_tick,
        amount_step=amount_step,
        min_notional=min_notional,
        active=d.get("status") == "TRADING",
        listed_at=parse_listing_time(d.get("onboardDate")) if market_type == "linear" else None,
        raw=d,
    )


def _parse_balance(d: dict[str, Any]) -> Balance:
    entries = []
    for b in _rows_or_empty(d.get("balances"), "balances"):
        free = float(response_number(b.get("free"), "free", "binance", signed=True))
        locked = float(response_number(b.get("locked"), "locked", "binance", signed=True))
        if free > 0 or locked > 0:
            entries.append(BalanceEntry(asset=b["asset"], free=free, locked=locked))
    return Balance(assets=entries, raw=d)


def _parse_balance_linear(data: list[dict[str, Any]]) -> Balance:
    """Parse ``GET /fapi/v2/balance`` — a bare list, unlike spot's ``{"balances": [...]}``.

    ``locked`` has no direct field on this endpoint; it is derived as
    ``balance - availableBalance`` (funds held as position margin/unrealized loss).
    """
    entries = []
    for b in data:
        total = float(response_number(b.get("balance", 0), "balance", "binance", signed=True))
        available = float(response_number(b.get("availableBalance", 0), "availableBalance", "binance", signed=True))
        if total != 0 or available != 0:
            entries.append(BalanceEntry(asset=str(b.get("asset", "")), free=available, locked=total - available))
    return Balance(assets=entries, raw=data)


def _none_if_zero(v: Any) -> float | None:
    """``0``/``"0"``/missing all mean "not meaningful" for these fields (e.g. a
    cross-margin position reports ``liquidationPrice: "0"`` when Binance can't
    compute one) — same treatment as ``_parse_order``'s ``price`` field."""
    if v in (None, ""):
        return None
    f = float(v)
    return f if f != 0 else None


def _parse_position(symbol: str, d: dict[str, Any]) -> Position:
    amt = float(d.get("positionAmt", 0) or 0)
    return Position(
        symbol=symbol,
        side="long" if amt > 0 else "short",
        amount=abs(amt),
        entry_price=_none_if_zero(d.get("entryPrice")),
        unrealized_pnl=float(d.get("unRealizedProfit", 0) or 0),
        leverage=_none_if_zero(d.get("leverage")),
        liquidation_price=_none_if_zero(d.get("liquidationPrice")),
        timestamp=int(d.get("updateTime", 0) or 0),
        raw=d,
    )


def _parse_funding(symbol: str, d: dict[str, Any]) -> FundingRate:
    return FundingRate(
        symbol=symbol,
        rate=float(d.get("lastFundingRate", 0) or 0),
        interval_hours=8,
        next_funding_time=int(d.get("nextFundingTime", 0) or 0),
        timestamp=int(d.get("time", 0) or 0),
        raw=d,
    )


def _parse_my_trade(symbol: str, t: dict[str, Any]) -> MyTrade:
    # Spot `myTrades` has no `side` field, only `isBuyer` (bool); futures
    # `userTrades` has an explicit `side` ("BUY"/"SELL") instead.
    side = str(t["side"]).lower() if "side" in t else ("buy" if t.get("isBuyer") else "sell")
    return MyTrade(
        id=str(t.get("id", "")),
        order_id=str(t.get("orderId", "")),
        symbol=symbol,
        side=side,
        price=float(response_number(t.get("price", 0), "price", "binance")),
        amount=float(response_number(t.get("qty", 0), "qty", "binance")),
        fee=float(t.get("commission", 0) or 0),
        fee_asset=str(t.get("commissionAsset", "") or ""),
        timestamp=int(t.get("time", 0) or 0),
        raw=t,
    )


def _parse_order(symbol: str, d: dict[str, Any], *, ack: bool = False) -> Order:
    status = str(d.get("status") or "")
    partial = status.upper() == "PARTIALLY_FILLED"
    requires_fill = partial or status.upper() == "FILLED"
    # A create ACK may contain only the order ID. Explicit null is never a quantity.
    kind = "partial fill" if partial else "fill"
    executed = response_number(
        d.get("executedQty", 0 if ack and status.upper() in ("", "NEW") else None), kind, "binance"
    )
    if requires_fill and executed == 0:
        raise ExchangeError(f"binance: unknown {kind} quantity, look up the order again", exchange="binance")
    requested = response_number(d.get("origQty", 0 if ack else None), "origQty", "binance")
    price = float(response_number(d.get("price", 0), "price", "binance"))
    return Order(
        id=str(d.get("orderId") or ""),
        client_order_id=d.get("clientOrderId") or None,
        symbol=symbol,
        side=str(d.get("side") or "").lower(),
        type=str(d.get("type") or "").lower(),
        amount=float(requested),
        price=price or None,
        filled=float(executed),
        status=status,
        timestamp=int(d.get("transactTime", 0) or d.get("time", 0) or d.get("updateTime", 0)),
        raw=d,
    )


# ── Errors ──

# Confirmed via developers.binance.com/docs/binance-spot-api-docs/errors (see module docstring).
_INSUFFICIENT_BALANCE_CODES = frozenset({"-2010"})
_AUTH_CODES = frozenset({"-2014", "-2015"})
_ORDER_NOT_FOUND_CODES = frozenset({"-2013"})
_RATE_LIMIT_CODES = frozenset({"-1003"})


# -2010 NEW_ORDER_REJECTED is shared: "Duplicate order sent." means the clientOrderId is already in use
# (https://developers.binance.com/docs/binance-spot-api-docs/errors), so the message decides, not the code.
_DUPLICATE_ORDER_MSG = "duplicate order sent"
# USDT-M futures -4116 DUPLICATED_CLIENT_ORDER_ID "clientOrderId is duplicated"
# (https://developers.binance.com/docs/derivatives/usds-margined-futures/error-code). The spot errors page has no
# -4xxx codes, so this code alone identifies it. (-4115 DUPLICATED_CLIENT_TRAN_ID is a transfer id, not an order.)
_DUPLICATE_ORDER_CODES = frozenset({"-4116"})


def _map_error(code: str, msg: str) -> PyCexError:
    if (code == "-2010" and _DUPLICATE_ORDER_MSG in msg.lower()) or code in _DUPLICATE_ORDER_CODES:
        return DuplicateOrderError(msg, code=code, exchange="binance")
    if code in _INSUFFICIENT_BALANCE_CODES:
        return InsufficientBalanceError(msg, code=code, exchange="binance")
    if code in _AUTH_CODES:
        return AuthenticationError(msg)
    if code in _ORDER_NOT_FOUND_CODES:
        return OrderNotFoundError(msg, code=code, exchange="binance")
    if code in _RATE_LIMIT_CODES:
        return RateLimitError(msg, code=code, exchange="binance")
    return ExchangeError(msg, code=code, exchange="binance")


def _error_mapper(status: int, data: dict[str, Any]) -> PyCexError | None:
    """Binance's wire ``code`` is a JSON number (e.g. ``-2011``), not a string
    like OKX/Bitget/Bybit's. ``_map_error`` still takes ``str`` for a uniform
    cross-adapter interface (see ``tests/test_exceptions.py``), but the raw
    numeric code is restored onto the resulting exception's ``.code`` so
    callers who compare it against the documented integer codes still see the
    type they expect (an unmapped code -> the generic ``ExchangeError``
    fallback branch, still carrying the original int)."""
    code = data.get("code")
    if code is None:
        return None
    err = _map_error(str(code), str(data.get("msg", "Unknown error")))
    if isinstance(err, ExchangeError):
        err.code = code
    return err

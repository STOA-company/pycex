"""Upbit spot exchange adapter — reference implementation for the KRW exchanges.

Upbit has no sandbox/demo environment and is spot-only. Private endpoints are
signed with a JWT (HS256): the payload carries the API access key, a random
nonce, and — when the request has a query (GET/DELETE) or a JSON body that
Upbit treats as a query (POST) — a SHA-512 hash of the urlencoded params as
``query_hash``. See :func:`pycex.auth.upbit_headers`.

The public-market-data surface (symbols, candles, ticker, order book, public
trades) is shared with :class:`pycex.exchanges.bithumb.Bithumb` via
:class:`pycex.exchanges._krw_v1.KrwV1Mixin` — see that module's docstring for
what's shared and why the private/trading methods below are not.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from pycex.auth import upbit_headers
from pycex.base import BaseExchange
from pycex.constants import CANDLE_VENUES, UPBIT_BASE
from pycex.exceptions import ExchangeError, InvalidOrderError, NotSupportedError, PyCexError
from pycex.exchanges._krw_v1 import (
    KrwV1Mixin,
    _parse_balance,
    _parse_iso_to_ms,
    _parse_order,
    _parse_order_book,
    map_krw_error,
)
from pycex.exchanges._krw_v1 import _parse_candle as _parse_candle
from pycex.exchanges._krw_v1 import _parse_market as _parse_market
from pycex.exchanges._krw_v1 import _parse_ticker as _parse_ticker
from pycex.exchanges._response import check_krw_order, check_present, response_number
from pycex.http import HTTPClient
from pycex.models.balance import Balance
from pycex.models.market import Market, select_markets
from pycex.models.mytrade import MyTrade
from pycex.models.order import Order
from pycex.models.orderbook import OrderBook
from pycex.ratelimit import ExchangeRateLimiter
from pycex.symbols import MarketType

# `invalid_jwt` confirmed live 2026-08-30: GET /v1/accounts with a garbage bearer
# token -> HTTP 401 {"error":{"name":"invalid_jwt"}}.
_AUTH_NAMES = frozenset(
    {"invalid_query_payload", "jwt_verification", "invalid_jwt", "expired_access_key", "no_authorization_ip"}
)
_RATE_LIMIT_NAMES = frozenset({"too_many_requests"})

# `identifier` (client_order_id): docs.upbit.com/kr/reference/new-order — unique per account, never reusable,
# max 64 chars. The docs state no character set, but the JWT ``query_hash`` covers the query as urlencoded here
# while Upbit hashes it unencoded, so any char urlencode rewrites (``+ / : = space``...) would fail signing with a
# 401. Restricting to chars urlencode leaves alone keeps both forms identical.
_IDENTIFIER_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_IDENTIFIER_ERROR = "client_order_id must be 1-64 characters of A-Z a-z 0-9 - _ ."

# KRW-market price tick ladder, (min_price inclusive, tick): docs.upbit.com/kr/docs/krw-market-info, identical to the
# "new tick" column of the 2025-07-31 notice (docs.upbit.com/kr/changelog/krw_tick_unit_change_250731). BTC/USDT
# quote markets are outside that notice, so only KRW gets a ladder. USDT/USDC KRW markets use it too — see the
# PR's confirm_needed on the 2025-03-21 0.5 tick.
_KRW_TICK_LADDER = (
    ("0", "0.00000001"),
    ("0.00001", "0.0000001"),
    ("0.0001", "0.000001"),
    ("0.001", "0.00001"),
    ("0.01", "0.0001"),
    ("0.1", "0.001"),
    ("1", "0.01"),
    ("10", "0.1"),
    ("100", "1"),
    ("1000", "1"),
    ("5000", "5"),
    ("10000", "10"),
    ("50000", "50"),
    ("100000", "100"),
    ("500000", "500"),
    ("1000000", "1000"),
    ("2000000", "1000"),
)


class Upbit(KrwV1Mixin, BaseExchange):
    """Upbit spot exchange — no sandbox, spot only."""

    name = "upbit"
    candle_page_limit = CANDLE_VENUES["upbit"].page_limit
    # `to` is the only candle cursor this API has: a page is always the newest
    # `count` bars at or before it. Live probe 2026-08-30, 1d bars, since = now-400d,
    # limit 200 -> the API served the newest slice, not the oldest.
    candle_paging = CANDLE_VENUES["upbit"].paging
    _auth_error_names = _AUTH_NAMES
    _rate_limit_error_names = _RATE_LIMIT_NAMES
    supported_timeframes = CANDLE_VENUES["upbit"].timeframes

    def __init__(
        self,
        api_key: str = "",
        secret: str = "",
        *,
        sandbox: bool = False,
        market_type: MarketType = "spot",
        timeout: float = 30.0,
    ) -> None:
        if sandbox:
            raise NotSupportedError("upbit has no sandbox environment")
        if market_type != "spot":
            raise NotSupportedError("upbit is spot only")
        self._api_key = api_key
        self._secret = secret
        self.market_type = market_type
        self.sandbox = False
        self._markets: dict[str, Market] = {}
        self._rate_limiter = ExchangeRateLimiter(self.name, market_type)
        # ExchangeRateLimiter is the sole request gate; keep the legacy HTTP gate inert.
        self._http = HTTPClient(UPBIT_BASE, timeout=timeout, rate=float("inf"), error_mapper=_map_error)

    def _headers(self, params: dict[str, Any] | None = None) -> dict[str, str]:
        return upbit_headers(self._api_key, self._secret, params)

    def _check(self, data: Any) -> Any:
        if not isinstance(data, (dict, list)) or (isinstance(data, dict) and data.keys() == {"raw_text"}):
            raise ExchangeError("upbit: response is not an Upbit JSON body; outcome unknown", exchange="upbit")
        return super()._check(data)

    async def fetch_order_book(self, symbol: str, *, limit: int = 20) -> OrderBook:
        native = self.to_native(symbol)
        async with self._rate_limiter.request("query", group="orderbook"):
            data = self._check(await self._http.get("/v1/orderbook", params={"markets": native}))
        if not isinstance(data, list):
            raise ExchangeError("upbit: malformed order book response", exchange="upbit")
        if not data:
            return OrderBook(symbol=symbol, bids=[], asks=[], raw={})
        row = data[0]
        if not isinstance(row, dict):
            raise ExchangeError("upbit: malformed order book entry", exchange="upbit")
        units = row.get("orderbook_units")
        if units is None:
            row = {**row, "orderbook_units": []}
        elif not isinstance(units, list):
            raise ExchangeError("upbit: malformed orderbook_units", exchange="upbit")
        return _parse_order_book(symbol, row, limit)

    async def fetch_markets(self, *, symbols: Sequence[str] | None = None) -> list[Market]:
        """Include documented KRW rules without an authenticated request.

        ``public_rules`` alone carries the effective market-buy fill quantum
        in base units, derived from the FAQ's eight-decimal truncation example.
        The generic ``amount_step`` remains unknown (None): the FAQ does not
        establish a general order increment or a separate minimum quantity, and
        no limit-order quantity step is published, so none is filled in.
        ``price_tick_ladder`` (same dict) is the official KRW price ladder.
        """
        markets = await super().fetch_markets()  # full catalogue: rules attach to the cached objects too
        for market in markets:
            if market.quote == "KRW":
                market.min_notional = 5000.0
                market.public_rules = {
                    "amount_step": "0.00000001",
                    "amount_unit": market.base,
                    "amount_step_scope": "market_buy_fill",
                    "amount_rounding": "truncate",
                    "min_quantity": None,
                    "min_notional": "5000",
                    "notional_unit": "KRW",
                    "amount_step_source": "https://docs.upbit.com/kr/docs/faq-order",
                    "min_notional_source": "https://docs.upbit.com/kr/docs/krw-market-info",
                    "verified_on": "2026-09-20",
                    "price_tick_ladder": [{"min_price": floor, "tick": tick} for floor, tick in _KRW_TICK_LADDER],
                    "price_tick_ladder_source": "https://docs.upbit.com/kr/docs/krw-market-info",
                    "price_tick_ladder_verified_on": "2026-09-26",
                }
        return select_markets(markets, symbols)

    # ── Account ──

    async def fetch_balance(self) -> Balance:
        async with self._rate_limiter.request("query", group="query30"):
            data = self._check(await self._http.get("/v1/accounts", headers=self._headers()))
        if not isinstance(data, list):
            raise ExchangeError("upbit: malformed balance response", exchange="upbit")
        for row in data:
            check_present(row, "upbit", "balance", "locked")
        return _parse_balance(data)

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
    ) -> Order:
        """Place an order.

        Market buys use Upbit's ``ord_type="price"`` — ``amount`` is then the
        **quote-currency total to spend**, not a base-asset quantity. Market
        sells use ``ord_type="market"`` with ``amount`` as the base-asset
        volume, matching every other adapter's convention.

        Returned Order amounts are base quantities. For a quote-budget buy,
        amount_quote holds the budget; amount=0/amount_exact=None means the
        requested base quantity is unknown. raw preserves the venue response.
        """
        if client_order_id is not None and not _IDENTIFIER_RE.fullmatch(client_order_id):
            raise InvalidOrderError(_IDENTIFIER_ERROR, exchange="upbit")
        native = self.to_native(symbol)
        canonical_side = side.lower()
        canonical_type = order_type.lower()
        upbit_side = "bid" if canonical_side == "buy" else "ask"
        body: dict[str, Any] = {"market": native, "side": upbit_side}
        if canonical_type == "limit":
            if price is None:
                raise InvalidOrderError("limit order requires a price", exchange="upbit")
            body["ord_type"] = "limit"
            body["volume"] = _wire_number(amount, field="volume", exchange="upbit")
            body["price"] = _wire_number(price, field="price", exchange="upbit")
        elif upbit_side == "bid":
            body["ord_type"] = "price"
            body["price"] = _wire_number(amount, field="price", exchange="upbit")
        else:
            body["ord_type"] = "market"
            body["volume"] = _wire_number(amount, field="volume", exchange="upbit")
        if client_order_id is not None:
            body["identifier"] = client_order_id
        async with self._rate_limiter.request("order"):
            data = self._check(await self._http.post("/v1/orders", data=body, headers=self._headers(body)))
        data = _require_uuid(data, "create_order")
        parsed = _parse_order(symbol, data)
        return parsed.model_copy(
            update={
                "client_order_id": data.get("identifier") or client_order_id,
                "side": canonical_side,
                "type": canonical_type,
                "amount": 0 if canonical_side == "buy" and canonical_type != "limit" else amount,
                "amount_exact": None if canonical_side == "buy" and canonical_type != "limit" else Decimal(str(amount)),
                "amount_quote": Decimal(str(amount)) if canonical_side == "buy" and canonical_type != "limit" else None,
                "price": price if canonical_type == "limit" else None,
            }
        )

    async def cancel_order(self, order_id: str, symbol: str) -> Order:
        params = {"uuid": order_id}
        async with self._rate_limiter.request("order"):
            data = self._check(await self._http.delete("/v1/order", params=params, headers=self._headers(params)))
        data = _require_uuid(data, "cancel_order")
        return _parse_upbit_order(symbol, data)

    async def fetch_order(self, order_id: str | None, symbol: str, *, client_order_id: str | None = None) -> Order:
        if bool(order_id) == bool(client_order_id):
            raise InvalidOrderError("Provide exactly one of order_id or client_order_id", exchange="upbit")
        if client_order_id and not _IDENTIFIER_RE.fullmatch(client_order_id):
            raise InvalidOrderError(_IDENTIFIER_ERROR, exchange="upbit")
        # Upbit prefers uuid when both are sent; exactly one is enforced above so the lookup key is unambiguous.
        params = {"identifier": client_order_id} if client_order_id else {"uuid": order_id}
        async with self._rate_limiter.request("query", group="query30"):
            data = self._check(await self._http.get("/v1/order", params=params, headers=self._headers(params)))
        if not isinstance(data, dict):
            raise ExchangeError("upbit: malformed order response", exchange="upbit")
        return _parse_upbit_order(symbol, data)

    async def fetch_open_orders(self, symbol: str | None = None) -> list[Order]:
        params: dict[str, Any] = {"state": "wait"}
        if symbol is not None:
            params["market"] = self.to_native(symbol)
        async with self._rate_limiter.request("query", group="query30"):
            data = self._check(await self._http.get("/v1/orders", params=params, headers=self._headers(params)))
        if not isinstance(data, list):
            raise ExchangeError("upbit: malformed open orders response", exchange="upbit")
        return [_parse_upbit_order(self.from_native(str(o.get("market") or "")), o) for o in data]

    async def fetch_my_trades(
        self, symbol: str | None = None, *, since: int | None = None, limit: int | None = None
    ) -> list[MyTrade]:
        """Upbit has no dedicated fills endpoint — flatten the ``trades`` array of
        completed (``state=done``) orders instead. Per-trade fees are not prorated
        from the order's ``paid_fee``: ``fee`` is always ``0.0`` (see ``raw`` for the
        original trade payload)."""
        params: dict[str, Any] = {"state": "done", "limit": limit or 100}
        if symbol is not None:
            params["market"] = self.to_native(symbol)
        async with self._rate_limiter.request("query", group="query30"):
            data = self._check(await self._http.get("/v1/orders", params=params, headers=self._headers(params)))
        if not isinstance(data, list):
            raise ExchangeError("upbit: malformed orders response", exchange="upbit")
        trades: list[MyTrade] = []
        for order in data:
            order_symbol = self.from_native(str(order.get("market") or ""))
            quote = order_symbol.split("/")[1]
            order_side = "buy" if order.get("side") == "bid" else "sell"
            created_at = order.get("created_at")
            ts = _parse_iso_to_ms(created_at) if created_at else 0
            order_trades = order.get("trades")
            if order_trades is None:
                order_trades = []
            elif not isinstance(order_trades, list):
                raise ExchangeError("upbit: malformed order trades list", exchange="upbit")
            for t in order_trades:
                trades.append(
                    MyTrade(
                        id=str(t.get("uuid", "")),
                        order_id=str(order.get("uuid", "")),
                        symbol=order_symbol,
                        side=order_side,
                        price=float(response_number(t.get("price", 0), "price", "upbit")),
                        amount=float(response_number(t.get("volume", 0), "volume", "upbit")),
                        fee=0.0,
                        fee_asset=quote,
                        timestamp=ts,
                        raw=t,
                    )
                )
        if since is not None:
            trades = [t for t in trades if t.timestamp >= since]
        return trades


def _wire_number(value: Any, *, field: str, exchange: str = "upbit") -> str:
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


def _require_uuid(data: Any, what: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ExchangeError(f"upbit: malformed response for {what}; outcome unknown", exchange="upbit")
    order_id = data.get("uuid")
    if not order_id or isinstance(order_id, bool) or not str(order_id).strip():
        raise ExchangeError(f"upbit returned no uuid for {what}; outcome unknown, look it up", exchange="upbit")
    return data


def _parse_upbit_order(symbol: str, data: dict[str, Any]) -> Order:
    """Shared KRW order parse plus Upbit's ``identifier`` echo (orders created after 2024-10-18 carry it)."""
    check_krw_order(data, "upbit")
    return _parse_order(symbol, data).model_copy(update={"client_order_id": data.get("identifier") or None})


# ── Errors ──


def _map_error(status: int, data: dict[str, Any]) -> PyCexError | None:
    return map_krw_error(
        status,
        data,
        exchange="upbit",
        auth_names=_AUTH_NAMES,
        rate_limit_names=_RATE_LIMIT_NAMES,
        # `duplicated_identifier` (400): https://docs.upbit.com/kr/reference/rest-api-guide
        duplicate_order_names=frozenset({"duplicated_identifier"}),
    )

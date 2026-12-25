"""Bitget V2 exchange adapter — spot (``/api/v2/spot/...``) and USDT-margined
linear perpetual futures (``/api/v2/mix/...``, ``market_type="linear"``).

Both market types share the same host (``api.bitget.com``); only the path
prefix and a mandatory ``productType`` param (``"USDT-FUTURES"``, or
``"SUSDT-FUTURES"`` in sandbox mode) differ for ``linear``, so routing is a
``_PATHS`` lookup table (see :meth:`Bitget._p`) rather than per-method
``if market_type`` branching, matching the Binance adapter's convention.

Doc verification (2026-08-30): Bitget's ``api-doc`` site is a client-rendered
SPA — every URL in the brief (``Get-All-Symbols-Contracts``, ``Get-Candle-
Data``, ``Get-History-Candle-Data``, ``Get-Current-Funding-Rate``) returned
via ``WebFetch`` as the same generic "Unified Trading Account" landing
content instead of the endpoint page (same failure mode noted in the OKX
module docstring). Cross-checked instead against ccxt's ``ts/src/bitget.ts``
(fetched directly via ``curl`` and grepped locally — a well-established,
independently maintained third-party mapping of Bitget's real wire format):

- Endpoint paths confirmed verbatim: ``v2/mix/market/contracts``,
  ``v2/mix/market/candles``, ``v2/mix/market/history-candles``,
  ``v2/mix/market/current-fund-rate``, ``v2/mix/position/all-position``,
  ``v2/mix/order/fills``, ``v2/mix/order/place-order``,
  ``v2/mix/order/cancel-order``, ``v2/mix/order/detail``,
  ``v2/mix/order/orders-pending``, ``v2/mix/account/accounts`` (plural — not
  the singular ``v2/mix/account/account`` a naive guess might produce).
- ``fetch_markets`` (mix): confirmed field names ``symbol, baseCoin,
  quoteCoin, pricePlace, sizeMultiplier, minTradeUSDT, symbolStatus`` (value
  ``"normal"`` for active) via ccxt's inline comment dump of a real recorded
  contracts response, matching the local fixture
  ``tests/fixtures/bitget/markets_linear.json`` field-for-field.
- Candle array shape ``[ts, open, high, low, close, baseVolume, quoteVolume]``
  confirmed (7 elements, ``ts`` = bar open ms) — matches
  ``tests/fixtures/bitget/candles_linear_1d.json``. Limits: the "recent"
  endpoint (``market/candles``) caps at 1000 (default 100); "history-candles"
  caps at 200 — ccxt takes the tighter of the two for its shared pagination
  path, so ``candle_page_limit = 200`` here too (same reasoning as OKX's
  ``candle_page_limit = 100`` for its own tighter-of-two-endpoints cap).
  Granularity value for ``1d`` is ``"1Dutc"`` (UTC-aligned bar boundaries),
  not the ``"1D"``/``"1day"`` a naive guess might produce — ccxt's swap
  timeframe table maps ``1d -> 1Dutc`` specifically, which matches this
  library's UTC-epoch-ms candle contract.
- ``fetch_funding_rate``: fixture ``tests/fixtures/bitget/funding.json`` and
  ccxt's ``parseFundingRate`` agree on ``fundingRate`` (rate) and
  ``fundingRateInterval`` (hours, present per-symbol as ``"8"`` here) plus
  ``nextUpdate`` (ms) for the next funding timestamp — *not* ``nextFundingTime``
  as an initial guess from the OKX/Binance field name might suggest. The brief
  said to hardcode ``interval_hours=8``; since the real field is present and
  the fixture's value is ``"8"`` anyway, this adapter reads it dynamically
  (``int(fundingRateInterval)``, falling back to 8) — strictly more correct,
  same fixture-observed value, so no behavior change from the brief's target.
- ``fetch_positions`` (``all-position``): bare list under ``data`` (not
  wrapped), fields ``symbol, holdSide, total, openPriceAvg, unrealizedPL,
  leverage, liquidationPrice, cTime`` confirmed via ccxt's ``parsePosition``
  comment block.
- ``fetch_my_trades`` (mix ``order/fills``): **not** a bare list — ``data`` is
  ``{"fillList": [...], "endId": "..."}`` (confirmed via ccxt's
  ``this.safeList(data, 'fillList', [])`` for swap/future, vs. a bare list for
  plain spot fills). This adapter's generic ``_check`` (which wraps a non-list
  ``data`` into a one-item list) can't unwrap this on its own, so
  ``fetch_my_trades``/``fetch_open_orders`` for ``linear`` pull the nested
  ``fillList``/``entrustedList`` key out of ``_check(data)[0]`` explicitly.
  Per-fill field names for mix differ from spot too: ``price``/``baseVolume``
  (not spot's ``priceAvg``/``size``), and ``feeDetail`` is a *list* of
  ``{feeCoin, totalFee}`` dicts for mix vs. a single dict for spot.
- ``create_order``/``cancel_order`` rejections: unlike OKX (which wraps a
  ``code=="0"`` success with a per-item ``sCode``/``sMsg`` rejection inside
  ``data[0]``), Bitget's place-order/cancel-order responses in ccxt are a bare
  ``{"orderId": ..., "clientOid": ...}`` dict with no secondary rejection
  field — the top-level ``code`` (already handled by ``_check``) is Bitget's
  only rejection signal for these two endpoints. No additional per-item
  rejection helper is needed here.
- Error codes (from ccxt's exception-code table, itself built from Bitget's
  published error-code list): auth (``40001-40012``, ``40037``), insufficient
  balance (``40711, 40712, 40762, 43012``), order not found (``40109, 40768,
  43001``), rate limit (``1001``, plus generic HTTP ``429`` already handled by
  ``HTTPClient._handle_response``).
- Sandbox/demo naming (brief calls out this exact point as needing
  verification): Bitget actually exposes **two independent** demo mechanisms,
  confirmed from ccxt's own request-builder (``sign()`` method) --
  (1) a header-only mode (``PAPTRADING: 1`` on top of the *live* host with
  ordinary symbols/productTypes — this is what ccxt's own ``sandboxMode``
  flag uses by default), and (2) a dedicated simulated-trading productType
  family (``SUSDT-FUTURES``/``SCOIN-FUTURES``/``SUSDC-FUTURES``) with
  ``S``-prefixed native symbols (e.g. ``SBTCSUSDT``) that trade against a
  separate demo orderbook. ccxt's own ``sign()`` explicitly *skips* adding the
  ``PAPTRADING`` header when the request's ``productType`` is already one of
  the ``S*`` variants. The brief specifies mechanism (2) for
  ``sandbox=True, market_type="linear"`` (``productType ==
  "SUSDT-FUTURES"``, native symbol ``S{base}S{quote}``), which this adapter
  implements. **Header (changed 2026-11-01, coin-demo-1101):** Bitget's official demo-trading
  REST guide (bitget.com/docs/classic/demo-trading/rest-api) says every demo REST call
  uses a Demo API Key *and* the ``paptrading: 1`` header, without a futures exception, so
  the header is now sent on every private call in sandbox (spot and linear). The earlier
  "no header for linear" followed ccxt only. This is not verified against a live demo
  key from this repo -- tests/live-style walk in the trader repo does that.

Inverse (coin-margined) perpetuals and hedge-mode (``tradeSide``) are out of
scope — only USDT-settled linear in one-way mode, matching the OKX/Binance
adapters' posture in this phase.
"""

from __future__ import annotations

import functools
import json
import math
import time
import uuid
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from pycex.auth import bitget_headers
from pycex.base import BaseExchange
from pycex.constants import BITGET_BASE, BITGET_BROKER_ID, CANDLE_VENUES, QUOTE_SUFFIXES
from pycex.exceptions import (
    AuthenticationError,
    DuplicateOrderError,
    ExchangeError,
    InsufficientBalanceError,
    InvalidOrderError,
    NetworkError,
    NotSupportedError,
    OrderNotFoundError,
    PyCexError,
    RateLimitError,
    SymbolNotFoundError,
)
from pycex.exchanges._attached import ensure as ensure_exits
from pycex.exchanges._attached import failure_reason, number, pending, plain, protection_market, validate
from pycex.exchanges._wire import wire_number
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

# 🚨 Live-verified 2026-08-30: Bitget spot's plain "1day" bar aligns to Hong
# Kong time (UTC+8), same trap as OKX's bare "1D" — `granularity=1day`
# returns bars exactly 28_800_000ms (8h) earlier than `granularity=1Dutc` for
# the same symbol (diffed live: 1day gives ts=1788019200000, 1Dutc gives
# ts=1788048000000; re-confirmed against the re-recorded fixture
# tests/fixtures/bitget/candles_linear_1d.json, see tests/fixtures/NOTES.md).
# Spot supports the same "*utc" suffix family as mix, so daily bars use it
# here too, matching this library's UTC-epoch-ms bar-open contract. "1w" is
# left as the bare "1week" — it is not in BaseExchange.supported_timeframes
# (this library's timeframe contract is 1m/5m/15m/1h/4h/1d only) and its
# Hong-Kong-time behavior was not live-verified in this pass.
_TIMEFRAME_MAP = {
    "1m": "1min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1h": "1h",
    "4h": "4h",
    "1d": "1Dutc",
    "1w": "1week",
}

# Confirmed via ccxt's swap timeframe table (see module docstring) — "1Dutc"
# aligns daily bars to UTC boundaries, matching this library's UTC-epoch-ms
# candle contract (the spot map above uses different, unrelated granularity
# strings and is untouched by this task).
_MIX_TIMEFRAME_MAP = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "1h": "1H",
    "4h": "4H",
    "1d": "1Dutc",
}

# Endpoint prefix per market_type, keyed by a logical name — a table rather
# than scattered `if self.market_type == "linear"` branches per method (same
# convention as the Binance adapter's `_PATHS`).
_PATHS: dict[str, dict[str, str]] = {
    "spot": {
        "ticker": "/api/v2/spot/market/tickers",
        "orderbook": "/api/v2/spot/market/orderbook",
        "candles": "/api/v2/spot/market/candles",
        "trades": "/api/v2/spot/market/fills",
        "markets": "/api/v2/spot/public/symbols",
        "balance": "/api/v2/spot/account/assets",
        "order": "/api/v2/spot/trade/place-order",
        "cancel": "/api/v2/spot/trade/cancel-order",
        "orderInfo": "/api/v2/spot/trade/orderInfo",
        "openOrders": "/api/v2/spot/trade/unfilled-orders",
        "fills": "/api/v2/spot/trade/fills",
    },
    "linear": {
        "ticker": "/api/v2/mix/market/ticker",
        "orderbook": "/api/v2/mix/market/merge-depth",
        "candles": "/api/v2/mix/market/candles",
        "historyCandles": "/api/v2/mix/market/history-candles",
        "trades": "/api/v2/mix/market/fills",
        "markets": "/api/v2/mix/market/contracts",
        "funding": "/api/v2/mix/market/current-fund-rate",
        "positions": "/api/v2/mix/position/all-position",
        "balance": "/api/v2/mix/account/accounts",
        "account": "/api/v2/mix/account/account",
        "setLeverage": "/api/v2/mix/account/set-leverage",
        "setMarginMode": "/api/v2/mix/account/set-margin-mode",
        "order": "/api/v2/mix/order/place-order",
        "cancel": "/api/v2/mix/order/cancel-order",
        "orderInfo": "/api/v2/mix/order/detail",
        "openOrders": "/api/v2/mix/order/orders-pending",
        "fills": "/api/v2/mix/order/fills",
    },
}


# ── Unified Trading Account (UTA, v3) ──
#
# A UTA API key cannot call Classic (v2) endpoints: Bitget answers code 40085 ("Unified Account
# mode, Classic Account API not supported"). The first 40085 on a key marks that key as UTA
# (process-wide cache) and the same call is replayed against the v3 endpoints below. Classic keys
# never see a 40085, so their request sequence, bodies and signatures are untouched.
# Docs: https://www.bitget.com/docs/uta/catalog (paths/fields cross-read 2026-10-28, see tests/test_bitget_uta.py)
_UTA_KEYS: set[str] = set()
_UNIFIED_REJECT = "40085"
# Per the place-order docs: for these codes query the order by clientOid to learn whether it was placed.
_UTA_UNKNOWN_CODES = frozenset({"40010", "40725", "45001"})


def _bitget_margin_mode(mode: str) -> str:
    """Normalise ``cross``/``crossed``/``isolated`` to Bitget's wire value (``crossed``/``isolated``)."""
    m = str(mode).lower()
    if m in ("cross", "crossed"):
        return "crossed"
    if m == "isolated":
        return "isolated"
    raise InvalidOrderError(
        f"bitget: margin mode must be 'cross' or 'isolated', got {mode!r}", code="marginMode", exchange="bitget"
    )


def _bitget_num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else wire_number(v, field="number", exchange="bitget")


def _uta_fallback(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Route a private method to ``_uta_<name>`` once the key is known to be UTA."""

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def wrapper(self: Bitget, *a: Any, **kw: Any) -> Any:
            if self._is_uta():
                return await getattr(self, f"_uta_{name}")(*a, **kw)
            try:
                return await fn(self, *a, **kw)
            except ExchangeError as e:
                if str(e.code) == _UNIFIED_REJECT and self._mark_uta():
                    return await getattr(self, f"_uta_{name}")(*a, **kw)
                raise

        return wrapper

    return deco


class Bitget(BaseExchange):
    """Bitget V2 spot exchange and USDT-margined linear perpetual futures.

    Paper trading: pass ``sandbox=True``. Private calls carry the
    ``paptrading: 1`` header (requires a demo API key). For ``market_type=
    "linear"`` the dedicated simulated-futures productType (``SUSDT-FUTURES``)
    with ``S``-prefixed native symbols is used as well — see the module
    docstring.
    """

    name = "bitget"
    candle_page_limit = CANDLE_VENUES["bitget"].page_limit
    supported_timeframes = CANDLE_VENUES["bitget"].timeframes
    # `startTime` is only a floor on both market types: the page served is the NEWEST
    # `limit` bars at or before `endTime` (live probe 2026-08-30: spot 1d, since =
    # now-400d -> 2026-02-12..2026-08-30). On mix, sending both bounds over a wide
    # window is a hard error ("startTime and endTime interval cannot be greater than
    # 90 days"), which a backward walk never triggers because it only ever sends
    # `endTime`.
    candle_paging = CANDLE_VENUES["bitget"].paging

    def __init__(
        self,
        api_key: str = "",
        secret: str = "",
        passphrase: str = "",
        *,
        sandbox: bool = False,
        market_type: MarketType = "spot",
        demo: bool | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._api_key = api_key
        self._secret = secret
        self._passphrase = passphrase
        self.market_type = market_type
        self.sandbox = self._resolve_sandbox(sandbox, None, demo)
        self._markets: dict[str, Market] = {}
        self._rate_limiter = ExchangeRateLimiter(self.name, market_type)
        self._product_type = "SUSDT-FUTURES" if (market_type == "linear" and self.sandbox) else "USDT-FUTURES"
        broker_headers: dict[str, str] = {}
        if BITGET_BROKER_ID:
            broker_headers["X-CHANNEL-API-CODE"] = BITGET_BROKER_ID
        self._http = HTTPClient(
            # ExchangeRateLimiter is the sole admission gate; keep HTTPClient from delaying after signing.
            BITGET_BASE,
            timeout=timeout,
            rate=float("inf"),
            default_headers=broker_headers,
            error_mapper=_error_mapper,
        )

    def _p(self, name: str) -> str:
        return _PATHS[self.market_type][name]

    def to_native(self, symbol: str) -> str:
        sym = parse_symbol(symbol)
        if self.market_type == "linear":
            if sym.settle is not None and sym.settle != sym.quote:
                raise SymbolNotFoundError(
                    f"bitget: inverse/cross-settle perpetuals are out of scope (USDT-settled only): {symbol!r}"
                )
            prefix = "S" if self.sandbox else ""
            return f"{prefix}{sym.base}{prefix}{sym.quote}"
        return f"{sym.base}{sym.quote}"

    def from_native(self, native: str) -> str:
        if native in self._markets:
            return self._markets[native].symbol
        if self.market_type == "linear":
            suffixes = [f"S{q}" for q in QUOTE_SUFFIXES] if self.sandbox else list(QUOTE_SUFFIXES)
            for suf in suffixes:
                if native.endswith(suf) and len(native) > len(suf):
                    base = native[: -len(suf)]
                    quote = suf[1:] if self.sandbox else suf
                    if self.sandbox and base.startswith("S"):
                        base = base[1:]
                    return make_linear_symbol(base, quote, quote)
            raise SymbolNotFoundError(f"cannot resolve native symbol {native!r} for {self.name}")
        for quote in QUOTE_SUFFIXES:
            if native.endswith(quote) and len(native) > len(quote):
                return make_spot_symbol(native[: -len(quote)], quote)
        raise SymbolNotFoundError(f"cannot resolve native symbol {native!r} for {self.name}")

    def _check(self, data: Any) -> list[Any]:
        # Bitget wraps success as code "00000"; auth/API errors arrive as HTTP 200 + non-zero code.
        # No code at all (an HTML page served as HTTP 200) is not an answer, so not "empty" either.
        if not isinstance(data, dict) or data.get("code") in (None, ""):
            raise ExchangeError("bitget: response is not a Bitget JSON body; outcome unknown", exchange="bitget")
        code = str(data["code"])
        if code != "00000":
            raise _map_error(code, str(data.get("msg") or "Unknown error"))
        result = data.get("data")
        if result is None:  # success + ``data: null`` is how Bitget says "none"
            return []
        return result if isinstance(result, list) else [result]

    def _first(self, data: Any, what: str) -> dict[str, Any]:
        """The one object a non-list endpoint must return; its absence is never a default value."""
        result = self._check(data)
        if not result or not isinstance(result[0], dict):
            raise ExchangeError(f"bitget returned no {what}", exchange="bitget")
        row: dict[str, Any] = result[0]
        return row

    def _order_ack(self, data: Any) -> dict[str, Any]:
        row = self._first(data, "order result; outcome unknown, look it up")
        if not row.get("orderId"):
            # Not a rejection: the order may be live. Code-less on purpose (see _attached.ensure).
            raise ExchangeError("bitget returned no order id; outcome unknown, look it up", exchange="bitget")
        return row

    def _unwrap(self, data: Any, key: str) -> list[dict[str, Any]]:
        """Rows of a list endpoint, whether ``data`` is ``{key: [...], ...cursor fields}``
        (``order/fills`` -> ``fillList``, ``order/orders-pending`` -> ``entrustedList``,
        v3 -> ``list``) or a bare list (v2 spot).

        🚨 An account with nothing to list gets ``{key: null}`` or ``data: null``, not ``[]``;
        both are "none". Any other shape raises, so a malformed body never reads as "no orders".
        """
        self._check(data)
        payload = data.get("data")
        rows = payload.get(key) if isinstance(payload, dict) else payload
        if rows is None:
            return []
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ExchangeError(f"bitget: malformed {key} response", exchange="bitget")
        return rows

    def _signed_get(self, path: str) -> dict[str, str]:
        return bitget_headers(self._api_key, self._secret, self._passphrase, "GET", path, "", demo=self.sandbox)

    def _signed_post(self, path: str, body: str) -> dict[str, str]:
        return bitget_headers(self._api_key, self._secret, self._passphrase, "POST", path, body, demo=self.sandbox)

    @staticmethod
    def _path(path: str, params: dict[str, Any] | None) -> str:
        # Sign over the exact query string we send → build it into the path and pass params=None.
        return f"{path}?{urlencode(params)}" if params else path

    def _mix_params(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"productType": self._product_type}
        if extra:
            params.update(extra)
        return params

    # ── Market Data (public, no signing) ──

    async def fetch_ticker(self, symbol: str) -> Ticker:
        native = self.to_native(symbol)
        params: dict[str, Any] = {"symbol": native}
        if self.market_type == "linear":
            params = self._mix_params(params)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(self._p("ticker"), params=params)
        return _parse_ticker(symbol, self._first(data, f"ticker for {symbol}"))

    async def fetch_order_book(self, symbol: str, *, limit: int = 20) -> OrderBook:
        native = self.to_native(symbol)
        params: dict[str, Any] = {"symbol": native, "limit": limit}
        if self.market_type == "linear":
            params = self._mix_params(params)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(self._p("orderbook"), params=params)
        return _parse_order_book(symbol, self._first(data, f"order book for {symbol}"))

    async def _fetch_candles_page(
        self, native: str, timeframe: str, *, since: int | None, until: int | None, limit: int
    ) -> list[Candle]:
        if self.market_type == "linear":
            limit = min(limit, 200)
            params: dict[str, Any] = self._mix_params(
                {"symbol": native, "granularity": _MIX_TIMEFRAME_MAP.get(timeframe, timeframe), "limit": limit}
            )
            if since is not None:
                params["startTime"] = since
            if until is not None:
                params["endTime"] = until
            async with self._rate_limiter.request("query"):
                data = await self._http.get(self._p("candles"), params=params)
            result = self._check(data)
            if not result:
                # Mirrors OKX's recent-endpoint-empty -> history-endpoint fallback
                # (see module docstring): not independently confirmed live for
                # Bitget in this session, but harmless when the recent endpoint
                # already returns data (this branch is then never taken).
                async with self._rate_limiter.request("query"):
                    data = await self._http.get(self._p("historyCandles"), params=params)
                result = self._check(data)
            candles = [_parse_candle(k) for k in result]
            candles.sort(key=lambda c: c.timestamp)
            return candles
        params = {
            "symbol": native,
            "granularity": _TIMEFRAME_MAP.get(timeframe, timeframe),
            "limit": limit,
        }
        if since is not None:
            params["startTime"] = since
        if until is not None:
            params["endTime"] = until
        async with self._rate_limiter.request("query"):
            data = await self._http.get(self._p("candles"), params=params)
        # Sorted for the same reason the mix branch above is: ascending is the
        # library-wide contract, and it must not depend on which market type
        # (or which of Bitget's two candle endpoints) served the page.
        return sorted((_parse_candle(k) for k in self._check(data)), key=lambda c: c.timestamp)

    async def fetch_trades(self, symbol: str, *, limit: int = 100) -> list[Trade]:
        native = self.to_native(symbol)
        params: dict[str, Any] = {"symbol": native, "limit": limit}
        if self.market_type == "linear":
            params = self._mix_params(params)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(self._p("trades"), params=params)
        return [_parse_trade(symbol, t) for t in self._check(data)]

    async def fetch_markets(self, *, symbols: Sequence[str] | None = None) -> list[Market]:
        params = self._mix_params() if self.market_type == "linear" else None
        async with self._rate_limiter.request("query"):
            data = await self._http.get(self._p("markets"), params=params)
        markets = [_parse_market(d, self.market_type) for d in self._check(data)]
        self._markets = {m.native: m for m in markets}
        return select_markets(markets, symbols)

    # ── Account ──

    @_uta_fallback("balance")
    async def fetch_balance(self) -> Balance:
        params = self._mix_params() if self.market_type == "linear" else None
        path = self._path(self._p("balance"), params)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(path, headers=self._signed_get(path))
        result = self._check(data)
        if self.market_type == "linear":
            return _parse_balance_linear(result, data)
        return _parse_balance(result, data)

    @_uta_fallback("positions")
    async def fetch_positions(self, symbols: list[str] | None = None) -> list[Position]:
        if self.market_type != "linear":
            return await super().fetch_positions(symbols)
        params = self._mix_params({"marginCoin": "USDT"})
        path = self._path(self._p("positions"), params)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(path, headers=self._signed_get(path))
        result = self._check(data)
        positions = [
            _parse_position(self.from_native(str(p.get("symbol", ""))), p)
            for p in result
            if float(p.get("total", 0) or 0) != 0
        ]
        if symbols is not None:
            wanted = set(symbols)
            positions = [p for p in positions if p.symbol in wanted]
        return positions

    async def fetch_funding_rate(self, symbol: str) -> FundingRate:
        if self.market_type != "linear":
            return await super().fetch_funding_rate(symbol)
        native = self.to_native(symbol)
        params = self._mix_params({"symbol": native})
        async with self._rate_limiter.request("query"):
            data = await self._http.get(self._p("funding"), params=params)
        result = self._check(data)
        return _parse_funding(symbol, result[0] if result else {})

    # ── Trading ──

    @_uta_fallback("create_order")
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
        margin_mode: str = "crossed",
    ) -> Order:
        """``reduce_only`` (linear, one-way position mode) sends ``reduceOnly=YES``
        (POST /api/v2/mix/order/place-order); ``margin_mode`` ("crossed" default, or "isolated")
        is the order's ``marginMode`` — it must match the symbol's margin mode set through
        :meth:`set_margin_mode`. Both are rejected on spot, which has neither."""
        attached = validate(self.market_type, reduce_only, tp_px, sl_px, self.name)
        native = self.to_native(symbol)
        path = self._p("order")
        wire_margin = _bitget_margin_mode(margin_mode)
        if self.market_type != "linear" and (reduce_only or wire_margin != "crossed"):
            raise InvalidOrderError(
                "bitget: reduce_only/margin_mode apply to linear perpetuals only", code="reduceOnly", exchange="bitget"
            )
        body: dict[str, Any]
        if self.market_type == "linear":
            body = {
                "symbol": native,
                "productType": self._product_type,
                "marginMode": wire_margin,
                "marginCoin": "USDT",
                "size": wire_number(amount, field="size", exchange="bitget"),
                "side": side.lower(),
                "orderType": "limit" if order_type.lower() == "limit" else "market",
            }
            if reduce_only:
                body["reduceOnly"] = "YES"
            if order_type.lower() == "limit":
                body["force"] = "gtc"
                if price is not None:
                    body["price"] = wire_number(price, field="price", exchange="bitget")
        else:
            body = {
                "symbol": native,
                "side": side.lower(),
                "orderType": "limit" if order_type.lower() == "limit" else "market",
                "size": wire_number(amount, field="size", exchange="bitget"),
            }
            if order_type.lower() == "limit":
                body["force"] = "gtc"
                if price is not None:
                    body["price"] = wire_number(price, field="price", exchange="bitget")
        if client_order_id is not None:
            body["clientOid"] = client_order_id
        body_str = json.dumps(body)
        async with self._rate_limiter.request("order"):
            data = await self._http.post_raw(path, body=body_str, headers=self._signed_post(path, body_str))
        first = self._order_ack(data)
        if attached:
            data = {**data, "attached_exits": pending()}
        quote_amount = self.market_type == "spot" and body["orderType"] == "market" and side.lower() == "buy"
        return Order(
            id=first.get("orderId", ""),
            client_order_id=first.get("clientOid") or client_order_id or None,
            symbol=symbol,
            side=side.lower(),
            type=order_type.lower(),
            amount=0.0 if quote_amount else amount,
            amount_exact=None if quote_amount or self.market_type != "spot" else Decimal(str(amount)),
            amount_quote=Decimal(str(amount)) if quote_amount else None,
            price=price,
            raw=data,
        )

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
        """Persist the parent before calling; quantity-specific TPSL closes the held side.

        We use explicit child clientOid because preset orders do not expose a reliable
        parent link. profit_plan/loss_plan are closing plans, never ordinary opening orders.
        https://www.bitget.com/docs/catalog/classic-contract-plan/classic-contract-plan
        """
        validate(self.market_type, False, tp_px, sl_px, self.name)
        if self._api_key in _UTA_KEYS:
            raise NotSupportedError("bitget: UTA attached exits require v3 protection transport")

        async def place(kind: str, oid: str, quantity: Decimal, trigger: Decimal) -> dict[str, Any]:
            path = "/api/v2/mix/order/place-tpsl-order"
            body = self._mix_params(
                {
                    "symbol": self.to_native(symbol),
                    "marginCoin": "USDT",
                    "planType": "loss_plan" if kind == "sl" else "profit_plan",
                    "triggerPrice": plain(trigger),
                    "triggerType": "fill_price",
                    "executePrice": "0",
                    "holdSide": side.lower(),
                    "size": plain(quantity),
                    "clientOid": oid,
                }
            )
            body_str = json.dumps(body)
            async with self._rate_limiter.request("order"):
                data = await self._http.post_raw(path, body=body_str, headers=self._signed_post(path, body_str))
            result = self._check(data)
            row = result[0] if result else {}
            return {"algo_id": str(row.get("orderId") or ""), "state": "live", "plan_type": body["planType"]}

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
        """Paginated TPSL snapshot; never infer a parent from prices or position side."""
        if self.market_type != "linear":
            raise NotSupportedError("bitget: conditional exits require linear market")
        params = self._mix_params({"symbol": self.to_native(symbol), "planType": "profit_loss", "limit": "100"})
        rows: list[dict[str, Any]] = []
        cursors: set[str] = set()
        seen: set[str] = set()
        while True:
            path = self._path("/api/v2/mix/order/orders-plan-pending", params)
            async with self._rate_limiter.request("query"):
                data = await self._http.get(path, headers=self._signed_get(path))
            result = self._check(data)
            page = result[0] if result else None
            if not isinstance(page, dict) or "entrustedList" not in page:
                raise ExchangeError("bitget: malformed TPSL snapshot", exchange=self.name)
            items = self._unwrap(data, "entrustedList")
            for row in items:
                plan = row.get("planType")
                if plan not in ("profit_plan", "loss_plan", "pos_profit", "pos_loss"):
                    continue
                rows.append(
                    {
                        "algo_id": str(row.get("orderId") or ""),
                        "client_order_id": str(row.get("clientOid") or ""),
                        "parent_client_order_id": None,
                        "order_id": None,
                        "tp_trigger": number(row.get("triggerPrice"))
                        if plan in ("profit_plan", "pos_profit")
                        else None,
                        "sl_trigger": number(row.get("triggerPrice")) if plan in ("loss_plan", "pos_loss") else None,
                        "quantity": number(row.get("size")),
                        "state": row.get("planStatus", ""),
                        "plan_type": plan,
                        "reduce_only": True,
                        "raw": row,
                    }
                )
            if len(items) < 100:
                return rows
            cursor = str(page.get("endId") or "")
            ids = {str(row.get("orderId")) for row in items}
            # A repeated cursor, or a full page of rows already seen, would walk forever.
            if not cursor or cursor in cursors or ids <= seen:
                raise ExchangeError("bitget: incomplete TPSL pagination", exchange=self.name)
            cursors.add(cursor)
            seen |= ids
            params["idLessThan"] = cursor

    async def cancel_algo_orders(self, symbol: str, algo_ids: list[str]) -> list[dict[str, Any]]:
        """Cancel exact IDs with their plan types; inspect every per-item acknowledgement."""
        if not algo_ids:
            return []
        known = {row["algo_id"]: row for row in await self.attached_algo_orders(symbol)}
        results: list[dict[str, Any]] = []
        for algo_id in dict.fromkeys(algo_ids):
            if not algo_id:
                raise InvalidOrderError("bitget: empty protection id", exchange=self.name)
            row = known.get(algo_id)
            if row is None:
                results.append({"algo_id": algo_id, "status": "not_found", "reason": "absent_from_open_snapshot"})
                continue
            path = "/api/v2/mix/order/cancel-plan-order"
            body = self._mix_params(
                {
                    "symbol": self.to_native(symbol),
                    "marginCoin": "USDT",
                    "orderIdList": [{"orderId": algo_id}],
                    "planType": row["plan_type"],
                }
            )
            body_str = json.dumps(body)
            try:
                async with self._rate_limiter.request("order"):
                    data = await self._http.post_raw(path, body=body_str, headers=self._signed_post(path, body_str))
                result = self._check(data)
                ack = result[0] if result else {}
                success = any(str(item.get("orderId")) == str(algo_id) for item in ack.get("successList") or [])
                failure = next(
                    (item for item in ack.get("failureList") or [] if str(item.get("orderId")) == str(algo_id)), None
                )
                results.append(
                    {
                        "algo_id": algo_id,
                        "status": "cancelled" if success and not failure else "failed",
                        "reason": "cancel_item_rejected" if failure else None,
                        "raw": data,
                    }
                )
            except PyCexError as exc:
                results.append({"algo_id": algo_id, "status": "failed", "reason": failure_reason(exc)})
        return results

    async def fetch_leverage(self, symbol: str, mgn_mode: str = "isolated") -> list[dict[str, Any]]:
        """``GET /api/v2/mix/account/account`` — the symbol's margin mode and leverage settings.

        Returns one row: the raw venue fields (``marginMode``, ``crossedMarginLeverage``,
        ``isolatedLongLever``, ``isolatedShortLever``) plus ``mgnMode`` and ``lever`` (the leverage of the
        requested ``mgn_mode``; ``None`` when long/short isolated leverage differ). A row whose
        ``marginMode`` is not the requested mode is returned as-is — the caller must compare it.
        Classic (v2) keys only.
        """
        if self.market_type != "linear":
            raise NotSupportedError("bitget: leverage settings require market_type='linear'")
        want = _bitget_margin_mode(mgn_mode)
        params = self._mix_params({"symbol": self.to_native(symbol), "marginCoin": "USDT"})
        path = self._path(self._p("account"), params)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(path, headers=self._signed_get(path))
        result = self._check(data)
        if not result or not isinstance(result[0], dict):
            raise ExchangeError("bitget: incomplete leverage snapshot", exchange="bitget")
        row = dict(result[0])
        row["mgnMode"] = str(row.get("marginMode", "")).lower()
        if want == "crossed":
            lever: Any = row.get("crossedMarginLeverage")
        else:
            lo, sh = row.get("isolatedLongLever"), row.get("isolatedShortLever")
            lever = lo if lo is not None and str(lo) == str(sh) else None
        row["lever"] = None if lever in (None, "") else str(lever)
        return [row]

    async def set_margin_mode(self, symbol: str, mgn_mode: str = "isolated") -> dict[str, Any]:
        """``POST /api/v2/mix/account/set-margin-mode`` — ``isolated``/``crossed`` per symbol.

        Bitget refuses a change while the symbol has an open position or order (non-zero ``code``);
        that error is raised, never swallowed. Classic (v2) keys only.
        """
        if self.market_type != "linear":
            raise NotSupportedError("bitget: margin mode applies to market_type='linear' only")
        body = {
            "symbol": self.to_native(symbol),
            "productType": self._product_type,
            "marginCoin": "USDT",
            "marginMode": _bitget_margin_mode(mgn_mode),
        }
        path = self._p("setMarginMode")
        body_str = json.dumps(body)
        async with self._rate_limiter.request("order"):
            data = await self._http.post_raw(path, body=body_str, headers=self._signed_post(path, body_str))
        result = self._check(data)
        return result[0] if result and isinstance(result[0], dict) else {}

    async def set_leverage(
        self,
        symbol: str,
        lever: float,
        mgn_mode: str = "cross",
        *,
        hold_side: str | None = None,
        ensure_margin_mode: bool = False,
    ) -> dict[str, Any]:
        """``POST /api/v2/mix/account/set-leverage``.

        ``mgn_mode`` only selects what is validated here (Bitget keeps one leverage per margin mode and
        applies it to the symbol's *current* mode — call :meth:`set_margin_mode` first). ``hold_side``
        ("long"/"short") is only for isolated hedge-mode positions. ``ensure_margin_mode=True`` first reads
        the symbol's margin mode and calls :meth:`set_margin_mode` only when it differs (so an
        already-isolated symbol sends no mode change). No risk cap lives here.
        """
        if self.market_type != "linear":
            raise NotSupportedError("bitget: leverage applies to market_type='linear' only")
        wire_mode = _bitget_margin_mode(mgn_mode)
        if not math.isfinite(lever) or lever <= 0:
            raise InvalidOrderError(
                f"bitget: lever must be a finite positive number, got {lever!r}", code="lever", exchange="bitget"
            )
        body: dict[str, Any] = {
            "symbol": self.to_native(symbol),
            "productType": self._product_type,
            "marginCoin": "USDT",
            "leverage": _bitget_num(lever),
        }
        if hold_side is not None:
            if hold_side not in ("long", "short"):
                raise InvalidOrderError(
                    "bitget: hold_side must be 'long' or 'short'", code="holdSide", exchange="bitget"
                )
            body["holdSide"] = hold_side
        if ensure_margin_mode:
            current = (await self.fetch_leverage(symbol, mgn_mode))[0]["mgnMode"]
            if current != wire_mode:
                await self.set_margin_mode(symbol, mgn_mode)
        path = self._p("setLeverage")
        body_str = json.dumps(body)
        async with self._rate_limiter.request("order"):
            data = await self._http.post_raw(path, body=body_str, headers=self._signed_post(path, body_str))
        result = self._check(data)
        return result[0] if result and isinstance(result[0], dict) else {}

    @_uta_fallback("cancel_order")
    async def cancel_order(self, order_id: str, symbol: str) -> Order:
        native = self.to_native(symbol)
        path = self._p("cancel")
        body: dict[str, Any]
        if self.market_type == "linear":
            body = self._mix_params({"symbol": native, "orderId": order_id})
        else:
            body = {"symbol": native, "orderId": order_id}
        body_str = json.dumps(body)
        async with self._rate_limiter.request("order"):
            data = await self._http.post_raw(path, body=body_str, headers=self._signed_post(path, body_str))
        first = self._first(data, "cancel result; outcome unknown, look it up")
        return Order(id=first.get("orderId") or order_id, symbol=symbol, side="", type="", amount=0, raw=data)

    @_uta_fallback("fetch_order")
    async def fetch_order(self, order_id: str | None, symbol: str, *, client_order_id: str | None = None) -> Order:
        if bool(order_id) == bool(client_order_id):
            raise InvalidOrderError("Provide exactly one of order_id or client_order_id")
        native = self.to_native(symbol)
        lookup = {"clientOid": client_order_id} if client_order_id else {"orderId": order_id}
        params: dict[str, Any]
        if self.market_type == "linear":
            params = self._mix_params({"symbol": native, **lookup})
        else:
            # Bitget's spot order-info endpoint has no symbol filter to convert.
            params = lookup
        path = self._path(self._p("orderInfo"), params)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(path, headers=self._signed_get(path))
        r = self._check(data)
        if not r:
            return Order(id=order_id or "", symbol=symbol, side="", type="", amount=0)
        return _parse_order_mix(symbol, r[0]) if self.market_type == "linear" else _parse_order(symbol, r[0])

    @_uta_fallback("open_orders")
    async def fetch_open_orders(self, symbol: str | None = None) -> list[Order]:
        native = self.to_native(symbol) if symbol else None
        if self.market_type == "linear":
            params: dict[str, Any] = self._mix_params({"symbol": native} if native else None)
            path = self._path(self._p("openOrders"), params)
            async with self._rate_limiter.request("query"):
                data = await self._http.get(path, headers=self._signed_get(path))
            items = self._unwrap(data, "entrustedList")
            return [_parse_order_mix(self.from_native(str(o.get("symbol") or "")), o) for o in items]
        path = self._path(self._p("openOrders"), {"symbol": native} if native else None)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(path, headers=self._signed_get(path))
        return [_parse_order(self.from_native(str(o.get("symbol") or "")), o) for o in self._unwrap(data, "orderList")]

    @_uta_fallback("my_trades")
    async def fetch_my_trades(
        self, symbol: str | None = None, *, since: int | None = None, limit: int | None = None
    ) -> list[MyTrade]:
        if symbol is None:
            raise ValueError(f"bitget:{self.market_type} requires symbol for my trades")
        native = self.to_native(symbol)
        if self.market_type == "linear":
            params: dict[str, Any] = self._mix_params({"symbol": native})
            if since is not None:
                params["startTime"] = str(since)
            if limit is not None:
                params["limit"] = str(limit)
            path = self._path(self._p("fills"), params)
            async with self._rate_limiter.request("query"):
                data = await self._http.get(path, headers=self._signed_get(path))
            fills = self._unwrap(data, "fillList")
            return [_parse_my_trade_mix(symbol, t) for t in fills]
        params = {"symbol": native}
        if since is not None:
            params["startTime"] = str(since)
        if limit is not None:
            params["limit"] = str(limit)
        path = self._path(self._p("fills"), params)
        async with self._rate_limiter.request("query"):
            data = await self._http.get(path, headers=self._signed_get(path))
        return [_parse_my_trade_spot(symbol, t) for t in self._unwrap(data, "fillList")]

    # ── UTA (v3) ──

    def _is_uta(self) -> bool:
        return bool(self._api_key) and self._api_key in _UTA_KEYS

    def _mark_uta(self) -> bool:
        # Demo (paptrading) UTA needs its own header contract, which is unverified -> never auto-switch in sandbox.
        if self.sandbox or not self._api_key:
            return False
        _UTA_KEYS.add(self._api_key)
        return True

    @property
    def _uta_category(self) -> str:
        return "USDT-FUTURES" if self.market_type == "linear" else "SPOT"

    async def _uta_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        full = self._path(path, params)
        async with self._rate_limiter.request("query"):
            return await self._http.get(full, headers=self._signed_get(full))  # type: ignore[no-any-return]

    async def _uta_post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        body_str = json.dumps(body)
        async with self._rate_limiter.request("order"):
            return await self._http.post_raw(path, body=body_str, headers=self._signed_post(path, body_str))  # type: ignore[no-any-return]

    async def _uta_balance(self) -> Balance:
        data = await self._uta_get("/api/v3/account/assets")
        entries = []
        for a in self._unwrap(data, "assets"):
            free = float(a.get("available", 0) or 0)
            locked = float(a.get("locked", 0) or 0)
            if free > 0 or locked > 0:
                entries.append(BalanceEntry(asset=str(a.get("coin", "")), free=free, locked=locked))
        return Balance(assets=entries, raw=data)

    async def _uta_positions(self, symbols: list[str] | None = None) -> list[Position]:
        if self.market_type != "linear":
            return await BaseExchange.fetch_positions(self, symbols)
        data = await self._uta_get("/api/v3/position/current-position", {"category": "USDT-FUTURES"})
        rows = self._unwrap(data, "list")
        positions = []
        for p in rows:
            if float(p.get("total", 0) or 0) == 0:
                continue
            classic = {
                "symbol": p.get("symbol", ""),
                "holdSide": p.get("posSide"),
                "total": p.get("total"),
                "openPriceAvg": p.get("avgPrice"),
                "unrealizedPL": p.get("unrealisedPnl"),
                "leverage": p.get("leverage"),
                "liquidationPrice": p.get("liquidationPrice"),
                "cTime": p.get("createdTime", 0),
            }
            positions.append(_parse_position(self.from_native(str(classic["symbol"])), classic))
        if symbols is not None:
            wanted = set(symbols)
            positions = [p for p in positions if p.symbol in wanted]
        return positions

    def _uta_order_row(self, d: dict[str, Any]) -> dict[str, Any]:
        """v3 order row -> the classic row shape the existing parsers read."""
        st = d.get("orderStatus", "")
        st = "live" if st == "new" else ("canceled" if (st == "cancelled" and self.market_type == "linear") else st)
        size = d.get("qty")
        if (
            self.market_type == "spot"
            and str(d.get("orderType", "")).lower() == "market"
            and str(d.get("side", "")).lower() == "buy"
        ):
            size = d.get("amount") or size  # spot market buy is sized in quote coin
        return {
            **d,
            "size": size,
            "baseVolume": d.get("cumExecQty"),
            "quoteVolume": d.get("cumExecValue"),
            "status": st,
            "state": st,
            "cTime": d.get("createdTime", 0),
        }

    def _uta_parse_order(self, symbol: str, d: dict[str, Any]) -> Order:
        row = self._uta_order_row(d)
        return _parse_order_mix(symbol, row) if self.market_type == "linear" else _parse_order(symbol, row)

    async def _uta_create_order(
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
        margin_mode: str = "crossed",
    ) -> Order:
        if tp_px is not None or sl_px is not None:
            raise NotSupportedError("bitget: UTA attached exits require v3 protection transport")
        native = self.to_native(symbol)
        if _bitget_margin_mode(margin_mode) != "crossed":
            raise NotSupportedError("bitget: isolated margin on a UTA key is unverified (refused, not made cross)")
        is_limit = order_type.lower() == "limit"
        oid = client_order_id or ("q" + uuid.uuid4().hex[:31])  # docs: always send clientOid (^[.A-Za-z0-9:/_-]{1,32}$)
        body: dict[str, Any] = {
            "category": self._uta_category,
            "symbol": native,
            "qty": wire_number(amount, field="qty", exchange="bitget"),
            "side": side.lower(),
            "orderType": "limit" if is_limit else "market",
            "clientOid": oid,
        }
        if self.market_type == "linear":
            body["marginMode"] = "crossed"
            if reduce_only:
                body["reduceOnly"] = "yes"
        if is_limit:
            body["timeInForce"] = "gtc"
            if price is not None:
                body["price"] = wire_number(price, field="price", exchange="bitget")
        try:
            data = await self._uta_post("/api/v3/trade/place-order", body)
            first = self._order_ack(data)  # HTTP 200 + non-zero code raises here too
        except (NetworkError, ExchangeError, AuthenticationError) as e:
            code = str(getattr(e, "code", None) or "")
            unknown = (
                isinstance(e, NetworkError)
                or (not code and isinstance(e, ExchangeError))  # 200 without a usable acknowledgement
                or code in _UTA_UNKNOWN_CODES
                or (code.isdigit() and int(code) >= 500)
            )
            if not unknown or isinstance(e, DuplicateOrderError):
                raise
            # Result unknown: look the order up by clientOid, never resend.
            found = await self._uta_lookup(oid)
            if found is None:
                raise
            first = {"orderId": found.get("orderId", ""), "clientOid": oid}
            data = {"code": "00000", "data": first}
        quote_amount = self.market_type == "spot" and body["orderType"] == "market" and side.lower() == "buy"
        return Order(
            id=first.get("orderId") or "",
            client_order_id=first.get("clientOid") or oid,
            symbol=symbol,
            side=side.lower(),
            type=order_type.lower(),
            amount=0.0 if quote_amount else amount,
            amount_exact=None if quote_amount or self.market_type != "spot" else Decimal(str(amount)),
            amount_quote=Decimal(str(amount)) if quote_amount else None,
            price=price,
            raw=data,
        )

    async def _uta_lookup(self, client_oid: str) -> dict[str, Any] | None:
        try:
            data = await self._uta_get("/api/v3/trade/order-info", {"clientOid": client_oid})
            r = self._check(data)
        except PyCexError:
            return None
        return r[0] if r and isinstance(r[0], dict) and r[0].get("orderId") else None

    async def _uta_cancel_order(self, order_id: str, symbol: str) -> Order:
        data = await self._uta_post("/api/v3/trade/cancel-order", {"category": self._uta_category, "orderId": order_id})
        first = self._first(data, "cancel result; outcome unknown, look it up")
        return Order(id=first.get("orderId") or order_id, symbol=symbol, side="", type="", amount=0, raw=data)

    async def _uta_fetch_order(self, order_id: str | None, symbol: str, *, client_order_id: str | None = None) -> Order:
        if bool(order_id) == bool(client_order_id):
            raise InvalidOrderError("Provide exactly one of order_id or client_order_id")
        lookup = {"clientOid": client_order_id} if client_order_id else {"orderId": order_id}
        data = await self._uta_get("/api/v3/trade/order-info", lookup)
        r = self._check(data)
        if not r:
            return Order(id=order_id or "", symbol=symbol, side="", type="", amount=0)
        return self._uta_parse_order(symbol, r[0])

    async def _uta_open_orders(self, symbol: str | None = None) -> list[Order]:
        params: dict[str, Any] = {"category": self._uta_category}
        if symbol:
            params["symbol"] = self.to_native(symbol)
        data = await self._uta_get("/api/v3/trade/unfilled-orders", params)
        rows = self._unwrap(data, "list")
        return [self._uta_parse_order(self.from_native(str(o.get("symbol") or "")), o) for o in rows]

    async def _uta_my_trades(
        self, symbol: str | None = None, *, since: int | None = None, limit: int | None = None
    ) -> list[MyTrade]:
        if symbol is None:
            raise ValueError(f"bitget:{self.market_type} requires symbol for my trades")
        native = self.to_native(symbol)
        params: dict[str, Any] = {"category": self._uta_category}
        if since is not None:
            params["startTime"] = str(since)
            # docs: startTime..endTime must not exceed 30 days
            params["endTime"] = str(min(int(time.time() * 1000), since + 30 * 86_400_000))
        if limit is not None:
            params["limit"] = str(limit)
        data = await self._uta_get("/api/v3/trade/fills", params)
        rows = self._unwrap(data, "list")
        out = []
        for t in rows:
            if t.get("symbol") != native:
                continue  # v3 fills has no symbol filter
            fee0 = (t.get("feeDetail") or [{}])[0] or {}
            row = {
                "tradeId": t.get("execId"),
                "orderId": t.get("orderId"),
                "side": t.get("side"),
                "price": t.get("execPrice"),
                "priceAvg": t.get("execPrice"),
                "baseVolume": t.get("execQty"),
                "size": t.get("execQty"),
                "cTime": t.get("createdTime", 0),
                "feeDetail": (
                    [{"feeCoin": fee0.get("feeCoin"), "totalFee": fee0.get("fee")}]
                    if self.market_type == "linear"
                    else {"feeCoin": fee0.get("feeCoin"), "totalFee": fee0.get("fee")}
                ),
            }
            out.append(
                _parse_my_trade_mix(symbol, row) if self.market_type == "linear" else _parse_my_trade_spot(symbol, row)
            )
        return out


# ── Parsers ──


def _parse_ticker(symbol: str, d: dict[str, Any]) -> Ticker:
    return Ticker(
        symbol=symbol,
        last=float(d.get("lastPr", 0) or 0),
        bid=float(d.get("bidPr", 0) or 0),
        ask=float(d.get("askPr", 0) or 0),
        high=float(d.get("high24h", 0) or 0),
        low=float(d.get("low24h", 0) or 0),
        volume=float(d.get("baseVolume", 0) or 0),
        quote_volume=float(d.get("quoteVolume", 0) or 0),
        timestamp=int(d.get("ts", 0) or 0),
        raw=d,
    )


def _parse_order_book(symbol: str, d: dict[str, Any]) -> OrderBook:
    return OrderBook(
        symbol=symbol,
        bids=[OrderBookEntry(price=float(b[0]), amount=float(b[1])) for b in d.get("bids") or []],
        asks=[OrderBookEntry(price=float(a[0]), amount=float(a[1])) for a in d.get("asks") or []],
        timestamp=int(d.get("ts", 0) or 0),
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
    return Trade(
        id=str(t.get("tradeId", "")),
        symbol=symbol,
        side=t.get("side", "").lower(),
        price=float(t.get("price", 0) or 0),
        amount=float(t.get("size", 0) or 0),
        timestamp=int(t.get("ts", 0) or 0),
    )


def _parse_market(d: dict[str, Any], market_type: MarketType) -> Market:
    """Parse one ``fetch_markets`` row.

    spot: ``pricePrecision``/``quantityPrecision`` are decimal-place *counts*
    (``price_tick = 10 ** -pricePrecision``). mix: ``pricePlace`` is likewise a
    decimal-place count (``price_tick = 10 ** -pricePlace``), but
    ``sizeMultiplier`` is already the step itself (used directly as
    ``amount_step``, not exponentiated) — the two market types encode amount
    precision differently, confirmed against the recorded
    ``markets_spot``/``markets_linear`` fixtures.
    """
    native = str(d.get("symbol", ""))
    base = str(d.get("baseCoin", ""))
    quote = str(d.get("quoteCoin", ""))
    min_notional_raw = d.get("minTradeUSDT")
    min_notional = float(min_notional_raw) if min_notional_raw not in (None, "") else None
    if market_type == "linear":
        symbol = make_linear_symbol(base, quote, quote)
        price_place = d.get("pricePlace")
        price_tick = 10 ** -int(price_place) if price_place not in (None, "") else None
        size_multiplier = d.get("sizeMultiplier")
        amount_step = float(size_multiplier) if size_multiplier not in (None, "") else None
        active = d.get("symbolStatus") == "normal"
    else:
        symbol = make_spot_symbol(base, quote)
        price_precision = d.get("pricePrecision")
        price_tick = 10 ** -int(price_precision) if price_precision not in (None, "") else None
        qty_precision = d.get("quantityPrecision")
        amount_step = 10 ** -int(qty_precision) if qty_precision not in (None, "") else None
        active = d.get("status") == "online"
    listed_at = parse_listing_time(d.get("launchTime")) or parse_listing_time(d.get("onlineTime"))
    return Market(
        symbol=symbol,
        native=native,
        base=base,
        quote=quote,
        market_type=market_type,
        price_tick=price_tick,
        amount_step=amount_step,
        min_notional=min_notional,
        active=active,
        listed_at=listed_at,
        raw=d,
    )


def _parse_balance(result: list[Any], raw: dict[str, Any]) -> Balance:
    entries = []
    for coin in result:
        free = float(coin.get("available", 0) or 0)
        locked = float(coin.get("frozen", 0) or 0) + float(coin.get("locked", 0) or 0)
        if free > 0 or locked > 0:
            entries.append(BalanceEntry(asset=coin.get("coin", ""), free=free, locked=locked))
    return Balance(assets=entries, raw=raw)


def _parse_balance_linear(result: list[Any], raw: dict[str, Any]) -> Balance:
    """Parse ``GET /api/v2/mix/account/accounts`` — bare list under ``data``,
    fields ``marginCoin, available, locked`` (confirmed via ccxt)."""
    entries = []
    for acc in result:
        free = float(acc.get("available", 0) or 0)
        locked = float(acc.get("locked", 0) or 0)
        if free > 0 or locked > 0:
            entries.append(BalanceEntry(asset=str(acc.get("marginCoin", "")), free=free, locked=locked))
    return Balance(assets=entries, raw=raw)


def _none_if_zero(v: Any) -> float | None:
    """``0``/``""``/missing all mean "not meaningful" (e.g. ``liquidationPrice``
    is ``"0"`` when Bitget can't compute one for a low-risk position) — same
    treatment as the OKX/Binance adapters' equivalent helper."""
    if v in (None, ""):
        return None
    f = float(v)
    return f if f != 0 else None


def _parse_position(symbol: str, d: dict[str, Any]) -> Position:
    total = float(d.get("total", 0) or 0)
    hold_side = str(d.get("holdSide", "")).lower()
    side = hold_side if hold_side in ("long", "short") else ("long" if total >= 0 else "short")
    return Position(
        symbol=symbol,
        side=side,
        amount=abs(total),
        entry_price=_none_if_zero(d.get("openPriceAvg")),
        unrealized_pnl=float(d.get("unrealizedPL", 0) or 0),
        leverage=_none_if_zero(d.get("leverage")),
        liquidation_price=_none_if_zero(d.get("liquidationPrice")),
        timestamp=int(d.get("cTime", 0) or 0),
        raw=d,
    )


def _parse_funding(symbol: str, d: dict[str, Any]) -> FundingRate:
    interval = d.get("fundingRateInterval")
    return FundingRate(
        symbol=symbol,
        rate=float(d.get("fundingRate", 0) or 0),
        interval_hours=int(interval) if interval not in (None, "") else 8,
        next_funding_time=int(d.get("nextUpdate", 0) or 0),
        timestamp=0,
        raw=d,
    )


def _parse_my_trade_spot(symbol: str, t: dict[str, Any]) -> MyTrade:
    fee_detail = t.get("feeDetail") or {}
    return MyTrade(
        id=str(t.get("tradeId") or ""),
        order_id=str(t.get("orderId") or ""),
        symbol=symbol,
        side=str(t.get("side", "")).lower(),
        price=float(t.get("priceAvg", 0) or 0),
        amount=float(t.get("size", 0) or 0),
        fee=float(fee_detail.get("totalFee", 0) or 0),
        fee_asset=str(fee_detail.get("feeCoin", "") or ""),
        timestamp=int(t.get("cTime", 0) or 0),
        raw=t,
    )


def _parse_my_trade_mix(symbol: str, t: dict[str, Any]) -> MyTrade:
    """mix fills: ``price``/``baseVolume`` (not spot's ``priceAvg``/``size``);
    ``feeDetail`` is a *list* of ``{feeCoin, totalFee}`` here, not a dict."""
    fee_detail = t.get("feeDetail") or []
    fee0 = (fee_detail[0] if isinstance(fee_detail, list) and fee_detail else None) or {}
    return MyTrade(
        id=str(t.get("tradeId") or ""),
        order_id=str(t.get("orderId") or ""),
        symbol=symbol,
        side=str(t.get("side", "")).lower(),
        price=float(t.get("price", 0) or 0),
        amount=float(t.get("baseVolume", 0) or 0),
        fee=float(fee0.get("totalFee", 0) or 0),
        fee_asset=str(fee0.get("feeCoin", "") or ""),
        timestamp=int(t.get("cTime", 0) or 0),
        raw=t,
    )


def _parse_order(symbol: str, d: dict[str, Any]) -> Order:
    price = float(d.get("price", 0) or 0)
    spot = True
    quote_amount = (
        spot and str(d.get("orderType") or "").lower() == "market" and str(d.get("side") or "").lower() == "buy"
    )
    requested = Decimal(str(d.get("size") or 0))
    executed = Decimal(str(d.get("baseVolume") or 0))
    terminal = str(d.get("status") or "").lower() in ("filled", "cancelled")
    remaining = (
        (Decimal(0) if terminal else None if quote_amount else max(Decimal(0), requested - executed)) if spot else None
    )
    cost = Decimal(str(d["quoteVolume"])) if spot and d.get("quoteVolume") not in (None, "") else None
    return Order(
        id=str(d.get("orderId") or ""),
        symbol=symbol,
        side=str(d.get("side") or "").lower(),
        type=str(d.get("orderType") or "").lower(),
        amount=0.0 if quote_amount else float(requested),
        amount_exact=requested if spot and not quote_amount else None,
        amount_quote=requested if quote_amount else None,
        filled_exact=executed if spot else None,
        cost=cost,
        remaining=float(remaining) if remaining is not None else None,
        remaining_exact=remaining,
        price=price if price > 0 else None,
        filled=float(d.get("baseVolume", 0) or 0),
        status=str(d.get("status") or ""),
        timestamp=int(d.get("cTime", 0) or 0),
        raw=d,
    )


def _parse_order_mix(symbol: str, d: dict[str, Any]) -> Order:
    """mix order rows are inconsistent about the status field name across
    endpoints: ``/mix/order/detail`` uses ``state``, but
    ``/mix/order/orders-pending`` (``entrustedList``) uses ``status`` instead
    (ccxt handles this the same way — ``safeStringN(order, ['status',
    'state'])``). Read ``status`` first, fall back to ``state``."""
    price = float(d.get("price", 0) or 0)
    status = d.get("status")
    if status is None:
        status = d.get("state") or ""
    return Order(
        id=str(d.get("orderId") or ""),
        client_order_id=d.get("clientOid") or None,
        symbol=symbol,
        side=str(d.get("side") or "").lower(),
        type=str(d.get("orderType") or "").lower(),
        amount=float(d.get("size", 0) or 0),
        price=price if price > 0 else None,
        filled=float(d.get("baseVolume", 0) or 0),
        status=status,
        timestamp=int(d.get("cTime", 0) or 0),
        raw=d,
    )


# ── Errors ──

# Confirmed via ccxt's Bitget exception-code table (see module docstring).
_AUTH_CODES = frozenset(
    {"40001", "40002", "40003", "40004", "40005", "40006", "40008", "40009", "40010", "40011", "40012", "40037"}
)
_INSUFFICIENT_BALANCE_CODES = frozenset({"40711", "40712", "40762", "43012", "25202", "25203"})  # 252xx: UTA
_ORDER_NOT_FOUND_CODES = frozenset({"40109", "40768", "43001", "25204", "60050"})  # 25204/60050: UTA
_RATE_LIMIT_CODES = frozenset({"1001"})
# Duplicate client order id, all in the same Error Code table (https://bitgetlimited.github.io/apidoc/en/spot/):
# 40786 "Duplicate clientOid" (place-order), 40708 "client_oid duplicate", 43118 "clientOrderId duplicate"
# (also the spot place-order "Duplicate clientOrderId Response" example), 45034 "clientOid duplicate",
# 50060 "Duplicated clientOid".
_DUPLICATE_ORDER_CODES = frozenset({"40786", "40708", "43118", "45034", "50060", "25212"})  # 25212: UTA


def _map_error(code: str, msg: str) -> PyCexError:
    if code in _INSUFFICIENT_BALANCE_CODES:
        return InsufficientBalanceError(msg, code=code, exchange="bitget")
    if code in _AUTH_CODES:
        auth_err = AuthenticationError(msg)
        auth_err.code = code  # lets the UTA place-order path see 40010 ("look it up, don't resend")
        return auth_err
    if code in _ORDER_NOT_FOUND_CODES:
        return OrderNotFoundError(msg, code=code, exchange="bitget")
    if code in _RATE_LIMIT_CODES:
        return RateLimitError(msg, code=code, exchange="bitget")
    if code in _DUPLICATE_ORDER_CODES:
        return DuplicateOrderError(msg, code=code, exchange="bitget")
    return ExchangeError(msg, code=code, exchange="bitget")


def _error_mapper(status: int, data: dict[str, Any]) -> PyCexError | None:
    code = data.get("code")
    if code is None or code == "00000":
        return None
    return _map_error(str(code), str(data.get("msg") or "Unknown error"))

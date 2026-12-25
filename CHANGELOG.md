# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Bitget: `data: null` and `list`/`entrustedList`/`orderList`/`fillList`/`assets: null` (what an account with nothing to
  list gets, v2 and UTA v3) are read as empty instead of crashing. TPSL paging also stops when a page repeats rows.
- Bitget and OKX: an HTTP 200 body that is not the venue's JSON (no `code`), and on OKX `data: null`, raises
  `ExchangeError` with `code=None`. Before, it could read as "no orders", "no balance" or an order with id `""`.
- Bitget and OKX: `create_order`/`cancel_order` without a result row raise `ExchangeError` (`code=None`, "outcome
  unknown"). It is **not** a rejection: look the order up by `client_order_id`, never resend. On a UTA key
  `create_order` does that lookup itself.
- Bitget and OKX: sizes and prices below `0.0001` are sent as `0.00001`, not `1e-05`. Digits are never rounded.
  NaN/Infinity raises `InvalidOrderError` before any request.
- OKX: key refusals raise `AuthenticationError` with `code` and `exchange` set. Newly included: `50110` (IP allowlist),
  `50120` (function permission), `50123` (coin permission), `50030`, `50035`, `50101`, `50103`-`50107`, `50119`.
  **Behaviour change:** these were `ExchangeError`, and `AuthenticationError` is not a subclass of it, so
  `except ExchangeError` no longer catches them.
- OKX: `50001`/`50013` are `retryable` on every call except `create_order`; `50040`, `50061` and body code `429` are `RateLimitError`. `50004` and `50026`
  stay non-retryable because an order may have been placed.

### Changed

- Binance USDS-M futures sandbox host is now `https://demo-fapi.binance.com` (Binance docs, 2026-11-01); the old
  `testnet.binancefuture.com` stays as `BINANCE_FAPI_TESTNET_LEGACY`. Spot sandbox unchanged (`testnet.binance.vision`).
- Bitget sandbox now sends the `paptrading: 1` header on private calls for `linear` (SUSDT-FUTURES) as well as spot,
  following Bitget's demo REST guide. Live never sends it.

### Added

- Bybit v5 USDT linear: isolated margin + leverage control. `set_leverage` (buyLeverage=sellLeverage; retCode `110043`
  = already that value = success; non-positive/NaN rejected before any request), `set_margin_mode` (unified account:
  `/v5/account/set-margin-mode`, **account-wide** (other symbols' positions change too; Bybit does not require a flat
  account), refusal `reasons` raised; classic accounts are retired and refused), `fetch_leverage` (`/v5/position/list` + `/v5/account/info`), `fetch_account_config`,
  `fetch_open_orders()` without symbol = all USDT orders, paged; `fetch_positions` (paged, read failure never means flat), `create_order(reduce_only=True)` (`reduceOnly`; refused on spot).
- Binance USDT-M and Bitget linear: isolated margin + leverage control. Binance `set_leverage` (marginType
  then leverage; `-4046` already-in-mode = success; non-integer leverage rejected), `set_margin_type`,
  `fetch_leverage` (positionRisk), `create_order(reduce_only=True)`. Bitget `set_margin_mode`, `set_leverage`,
  `fetch_leverage`, `create_order(reduce_only=, margin_mode=)` (defaults unchanged: crossed, no reduce-only).

## [0.4.6] - 2026-10-28

### Fixed

- Upbit and Bithumb: authentication failures now carry `code` = the response's `error.name`
  (e.g. `no_authorization_ip`, `NotAllowIP`, `jwt_verification`, `expired_access_key`).
  Before, `map_krw_error` dropped the name and raised `AuthenticationError(message)` only,
  so callers could not tell an IP-allowlist rejection from a bad key.

### Changed

- `AuthenticationError` accepts keyword-only `code` and `exchange` (same as `ExchangeError`);
  both default to empty (`None` / `""`), so existing positional `AuthenticationError(msg)`
  calls keep working.

### Compatibility

- `message` is unchanged; no existing field or call signature is removed. Backward compatible.

### Docs

- Official error tables: https://docs.upbit.com/kr/reference/rest-api-guide (Upbit),
  https://apidocs.bithumb.com/docs/api-주요-에러-코드 (Bithumb).

### Tests

- Four new Upbit tests: `no_authorization_ip` carries code/exchange/message, and
  `invalid_query_payload`, `jwt_verification`, `expired_access_key` each carry their name as `code`.

## [0.4.5] - 2026-09-27

### Added

- Upbit: pin identifier signing compatibility with a regression test for the query hash
  behavior used by signed requests (#24).
- Bybit: support `client_order_id` as `orderLinkId` on order creation and lookup, and
  reconcile lookups across realtime orders and order history. Bybit duplicate codes
  `110072` and `170141` map to `DuplicateOrderError`; ticker timestamps use the response
  time; market pagination guards against repeated cursors (#25).

### Changed

- Bybit: `fetch_order` now raises `OrderNotFoundError` when the order is missing from
  both realtime orders and order history (#25).

## [0.4.4] - 2026-09-26

### Added

- `DuplicateOrderError` (an `ExchangeError`, **not** an `InvalidOrderError`): the venue refused a
  `client_order_id` it has already seen, so an order with that id may already exist — reconcile by
  querying it, never resubmit. Mapped only from documented codes: OKX `51016`, Binance `-2010`
  with "Duplicate order sent." (other `-2010` messages stay insufficient balance) and USDT-M
  futures `-4116` (`DUPLICATED_CLIENT_ORDER_ID`), Bitget `40786` plus `40708`, `43118`, `45034`
  and `50060` (the same error-code table's duplicate `clientOid` / `clientOrderId` rows), Upbit
  `duplicated_identifier`, Korbit `DUPLICATE_CLIENT_ORDER_ID`. Bithumb documents no such error,
  so it is unchanged. OKX `51784` ("Client order ID is being processed") is documented only for
  the finance flexible-loan endpoints, not `trade/order`, so it stays a plain `ExchangeError`.
  All other mappings are unchanged.
- `fetch_markets(*, symbols=None)` (and `fetch_markets_sync`) on every venue: an optional
  sequence of canonical symbols that narrows the returned list. `None` keeps today's
  behavior; a bare string raises `TypeError`; unlisted symbols are just absent. The
  `from_native` cache still covers the full catalogue. Korbit also restricts its
  `GET /v2/tickSizePolicy` calls to the requested KRW markets (1+k requests instead of
  1+N), so callers no longer need the private `_fetch_tick_ladder`. Other venues make
  the same single catalogue request and only trim the result.
- Korbit: a market whose tick-size policy call fails or comes back malformed/empty now
  carries `public_rules["price_tick_ladder_error"]` (`"request_failed"` or `"malformed"`)
  next to the missing `price_tick_ladder`, instead of being silently left without one.
  Treat it like no ladder (fail closed).

### Changed

- Upbit: `client_order_id` (`identifier`) is now limited to 1-64 characters of
  `A-Za-z0-9_.-`, on both `create_order` and `fetch_order(None, ..., client_order_id=)`;
  anything else raises `InvalidOrderError` before any request. The JWT `query_hash` is
  built from the urlencoded query while Upbit hashes it unencoded, so `+ / : =` or a
  space in an identifier would have been rejected with a 401 at signing time.
- Bithumb: `fetch_order(None, ..., client_order_id=)` validates the id with the same rule
  as `create_order` (1-36 characters of `A-Za-z0-9_-`); anything else raises
  `InvalidOrderError` before any request.

## [0.4.3] - 2026-09-26

### Added

- Price-tier tick ladder representation: `Market.public_rules["price_tick_ladder"]`
  (list of `{"min_price", "tick"}` decimal strings, `min_price` inclusive) and the
  `tick_for_price(market, price)` / `tick_ladder(market)` helpers in
  `pycex.models`. Without a ladder `tick_for_price` returns the scalar
  `price_tick`; `Market.price_tick` itself is unchanged.
- Upbit: `create_order(..., client_order_id=...)` is sent as `identifier` (1-64
  characters, unique per account and never reusable per the docs; other
  lengths raise `InvalidOrderError` before any request) and
  `fetch_order(None, symbol, client_order_id=...)` looks it up by `identifier`.
  Exactly one of `order_id`/`client_order_id` is required. The order parsers echo
  `identifier` as `Order.client_order_id`.
- Upbit: KRW markets' `public_rules` now carries `price_tick_ladder` (the 17-tier
  official KRW ladder, post 2025-07-31) in the same dict as the amount rules.
  BTC/USDT quote markets get none, and no limit-order quantity step is published.
- Bithumb: `create_order(..., client_order_id=...)` is sent as the v2 `client_order_id`
  body field (1-36 characters of `A-Za-z0-9_-` per the docs; anything else raises
  `InvalidOrderError` before any request) and `fetch_order(None, symbol,
  client_order_id=...)` looks it up via `GET /v1/order?client_order_id=`. Exactly one
  of `order_id`/`client_order_id` is required. The order parsers echo
  `client_order_id` as `Order.client_order_id`.
- Bithumb: `fetch_markets` fills KRW markets' `public_rules` (same keys as Upbit) from the
  official 원화 마켓 거래 정책 안내: `min_notional` 5,000 KRW, `amount_step` 0.00000001
  (`Market.min_notional`/`amount_step` set too) and the 11-tier `price_tick_ladder`. The
  page does not say whether an off-step quantity is rounded or rejected, so
  `amount_rounding`/`min_quantity` are `None`. BTC-quote markets get no rules.
- Korbit: `create_order(..., client_order_id=...)` is sent as `clientOrderId`
  (`[0-9a-zA-Z.:_-]{1,36}` per the docs; other values raise `InvalidOrderError`
  before any request) and `fetch_order(None, symbol, client_order_id=...)` looks it
  up by `clientOrderId`. Exactly one of `order_id`/`client_order_id` is required
  (previously `NotSupportedError`). The order parser echoes `clientOrderId`.
- Korbit: launched KRW markets' `public_rules` now carries `price_tick_ladder`,
  read from the public `GET /v2/tickSizePolicy` (one call per market, `fetch_markets`
  makes 1 + N public requests), plus the Upbit-shaped rule keys (`min_notional`,
  `max_notional`, units, sources). A market whose policy call fails gets no ladder.
  Korbit publishes no order-quantity step, so `amount_step` stays `None`.

## [0.4.2] - 2026-09-26

### Added

- `client_order_id` contract (#13): `create_order(..., client_order_id=...)` and
  `fetch_order(order_id, symbol, *, client_order_id=...)` take the caller's
  idempotency key on the base signature and the sync stubs.
  - Binance: sent as `newClientOrderId` on create and looked up with
    `origClientOrderId` on fetch; the order parser echoes `clientOrderId`.
  - Bitget: `clientOid` on create and fetch; echoed on create and by the mix
    parser.
  - OKX: create is unchanged (`clOrdId`); `fetch_order` now looks an order up by
    `clOrdId`.

### Changed

- `fetch_order`'s `order_id` is `str | None`; pass `client_order_id` instead of
  it on Binance, Bitget, and OKX.
- Upbit, Bithumb, Bybit, and Korbit raise `NotSupportedError` when
  `client_order_id` is given, and their `fetch_order` requires an exchange
  order ID.

## [0.4.1] - 2026-09-22

### Removed

- Removed: `CONSERVATIVE_RATE_LIMIT`, `CONSERVATIVE_MAX_INFLIGHT` (breaking).
  No call sites remain in quantus-mono or trader.

### Changed

- Rate-limit defaults are 80% of each venue's published cap (floored).
  OKX orders stay at the previous 5/s cap. Bitget orders stay at 5/s.
  Confirmed venues allow 4 in-flight calls. Bybit uses the same
  pre-flight limiter. `fetch_candles_history` 429 backoff is unchanged.

## [0.4.0] - 2026-09-22

### Added

- `fetch_candles(..., closed_only=True)` drops a bar that has not ended
  (`timestamp + timeframe_ms <= now_ms`). `Candle.timestamp` stays the bar
  open on every adapter.
- `Market.listed_at` — venue listing time when the exchange publishes one
  (OKX `listTime`, Binance linear `onboardDate`, Bitget `launchTime` /
  `onlineTime`, Bybit `launchTime`). Otherwise `None`.
- `fetch_candles_history(symbol, timeframe, since, until=None)` async
  generator and `fetch_candles_history_sync` list twin. Pages at
  `CANDLE_VENUES` limits, stops on an empty page, and when `until` is omitted
  stops at the last closed bar. `RateLimitError` backs off on `retry_after`
  (or 1, 2, 4, 8, 16 seconds) at most five times. Other methods still do not
  retry.
- `CANDLE_VENUES` in `pycex.constants` is the page-limit, paging-direction,
  bar-open, and timeframe table. An unsupported timeframe raises
  `NotSupportedError`.

## [0.3.0] - 2026-09-10

Hardening pass on the OKX adapter, driven by six **real-money OKX runs** on
2026-09-10 (`ledger.jsonl`, 321 records, 32 rejected orders). Every item below
answers something that actually went wrong on a live account. Recorded
request/response pairs from those runs are kept in
`tests/fixtures/okx/live_20260910.json` and replayed as contract tests
(`tests/exchanges/test_okx_live_replay.py`) — no live keys, no network.

### Fixed

- **`*_sync` twins now survive repeated calls on the same instance.** Each
  twin runs its call in a fresh `asyncio.run` loop, but the `httpx.AsyncClient`
  (and its connection pool) was built once in `HTTPClient.__init__` and bound
  to the first loop — so the **second** call died with `RuntimeError: Event
  loop is closed`. `HTTPClient` now tracks the loop its client belongs to and
  rebuilds the client **and its transport** when the loop changes or the client
  was closed; each sync twin releases the pool before its loop dies. The rate
  limiter is deliberately **not** rebuilt — its token budget belongs to the
  `HTTPClient`, not to one loop (see below).
- **An injected transport survives the rebuild — it used to be silently
  dropped.** Recorded-fixture tests installed a mock by assigning a finished
  `httpx.AsyncClient` to `HTTPClient._client`. Because the rebuild in `_bind()`
  only knows about `transport_factory`, the **second** `*_sync` call built a
  real client and went out to the live venue: a probe on 2026-09-10 saw call 1
  return the mocked `last=1.0` and call 2 return `78048.9` — a genuine OKX
  price — from an `AsyncHTTPTransport`. Injecting a client object is now
  rejected (`_client` is read-only); `HTTPClient.set_transport_factory()` is the
  one supported path, and a factory that returns `None` raises rather than
  letting httpx substitute a real transport.
- **The rate limiter is no longer reset on every `*_sync` call.** `_bind()`
  rebuilt the `RateLimiter` along with the client, and a fresh bucket starts
  full — so every sync call was a "first" call and the limit did not exist.
  Measured on 2026-09-10: 40 calls took 0.03 s via the sync twins against
  3.02 s via `await` at `rate=10/s`; both are 3.0 s now. Only the loop-bound
  `asyncio.Lock` is rebuilt when the running loop changes; the token budget
  carries over.
- **Spot `tdMode` is decided from the measured account level, never assumed.**
  It was hard-coded to `"cash"`, which an `acctLv=3` (multi-currency margin)
  account rejects outright — `51000 Parameter tdMode error` wiped out four
  live scenarios. `create_order` now measures `acctLv` once via
  `fetch_account_config()` (1/2 -> `cash`, 3/4 -> `cross`) and **raises rather
  than sending an order** when the level is unknown or the lookup fails.
- **Order rejections keep their reason.** A rejected OKX order arrives as HTTP
  200 with top-level `code: "1"`, an empty `msg`, and the real reason in
  `data[0].sCode`/`sMsg`. Reading the top-level code first reported every
  rejection as the meaningless code `"1"`; order/cancel responses now read
  `sCode` first.
- `Position` parsing: hedge-mode rows (`posSide`) are read correctly, and a
  zero position is `"flat"` instead of being reported as a short.

### Added

- `create_order(..., client_order_id=...)` — OKX `clOrdId`, the venue-level
  idempotency key, validated (1-32 alphanumeric) before the request goes out.
  pycex never generates one: the key is the caller's policy. `Order` gains
  `client_order_id`.
- `create_order(..., reduce_only=, tgt_ccy=, tp_px=, sl_px=)` — reduce-only
  (SWAP), attached take-profit/stop-loss (`attachAlgoOrds`), and the spot
  market-order size unit. A spot market order **always** states `tgtCcy`
  (buy -> `quote_ccy`, sell -> `base_ccy`) instead of relying on the venue
  default.
- `set_leverage(symbol, lever, mgn_mode)` (`BaseExchange` contract + OKX
  implementation, with a `set_leverage_sync` twin). No leverage cap lives in
  the SDK — that is the caller's risk policy.
- `fetch_available_balance(asset)` (`BaseExchange` contract + OKX per-currency
  `availBal` implementation, with a sync twin). Re-measures on every call and
  never caches: this is the only honest answer to "has my last fill settled".
- `Position.margin_mode` (`cross`/`isolated` as reported, `None` when the venue
  did not say) and `Position.signed_amount`. `Position.amount` is documented as
  **absolute** — direction lives in `side` alone.
- `fetch_account_config()` on OKX — `acctLv`, `posMode`, `perm`, `kycLv` for a
  read-only connectivity probe; `OKX.account_level` exposes the measured level
  read-only.
- `PyCexError.retryable` and `SettlementPendingError` — OKX `51008` is
  classified as "not settled **yet**" (retryable, still an
  `InsufficientBalanceError`) rather than a flat "insufficient funds". pycex
  classifies only; it never retries and holds no wait policy.

## [0.2.0] - 2026-08-30

### Added

- **Upbit**, **Bithumb**, **Korbit** — three new Korean-won (KRW) spot
  exchange adapters, full unified interface (tickers, order book, candles,
  trades, markets, balance, place/cancel/fetch orders, my trades; sync +
  async). None has a sandbox/demo environment; `sandbox=True` or
  `market_type="linear"` raises `NotSupportedError` on all three.
- **USDT-margined linear perpetual support** for **Binance**, **OKX**, and
  **Bitget** via `market_type="linear"` — linear symbols use canonical
  `BASE/QUOTE:SETTLE` notation (e.g. `BTC/USDT:USDT`). New unified methods on
  these three: `fetch_positions`, `fetch_funding_rate`. **Bybit** also gains
  `market_type="linear"`/`category="linear"` coverage for markets, candles,
  orders, balance, and my_trades — `fetch_positions`/`fetch_funding_rate`
  are not wired for Bybit (out of phase-1 scope for that adapter; still
  raise `NotSupportedError`). `fetch_my_trades` is now part of the base
  interface for every adapter.
- `fetch_markets()` — unified `Market` model (native symbol, base/quote,
  price tick, amount step, min notional, active flag) on every adapter.
- Candle pagination via `since=`/`until=` on `fetch_candles` — pages over each
  adapter's `_fetch_candles_page` hook, dedupes, sorts ascending and cuts at
  `until`. The page walk follows `BaseExchange.candle_paging`, set per venue
  from a live probe rather than from the docs: **forward** (cursor is `since`,
  oldest slice first) on Binance spot/linear; **backward** (cursor is `until`
  or the venue's "now", newest slice first) on Upbit/Bithumb (`to`), Korbit
  (`end`), OKX (`after`), Bitget spot+mix (`endTime`) and Bybit (`end`).
  Page limit is 200 bars everywhere except OKX (100). Verified live on
  2026-08-30 across all 11 exchange/market-type surfaces: 1h bars over 15 days
  = 360/360, 1d bars over 300 days = 300/300, ascending, no duplicates
  (`pytest -m live tests/live -k pagination`).
- Canonical symbol notation everywhere: spot `BASE/QUOTE`, linear perpetual
  `BASE/QUOTE:SETTLE` (`pycex.symbols.parse_symbol`/`Symbol`).
- Unified `sandbox: bool` flag on every adapter constructor, replacing the
  per-exchange `testnet=`/`demo=` kwargs (see Deprecated).
- `pycex.factory.create_exchange(name, *, api_key, secret, passphrase,
  sandbox, market_type)` — single construction path shared by the CLI and
  MCP server, with `PYCEX_{EXCHANGE}_API_KEY`/`_SECRET`/`_PASSPHRASE`
  per-exchange env var fallback.
- CLI: `--sandbox`/`--market-type`, and support for all seven exchanges
  through the shared factory.
- MCP server: all seven exchanges (`get_ticker`/`get_order_book`/
  `get_balance`/`place_order`/`cancel_order` now go through
  `pycex.factory.create_exchange`), plus multi-exchange `compare_prices` and
  `aggregate_balance` tools.
- New unified Pydantic models: `Market`, `MyTrade`, `Position`, `FundingRate`.
- Live smoke test suite (`@pytest.mark.live`, `tests/live/`) exercising
  public/authenticated endpoints on real exchange APIs across all 11
  exchange/market-type surfaces, plus a `nightly-live` GitHub Actions
  workflow (`workflow_dispatch` + daily cron, no secrets required for the
  public-surface subset).
- **Bitget** spot exchange (V2 API) — `Bitget(api_key, secret, passphrase, *, demo=False)`.
  Implements the full unified interface (tickers, order book, candles, trades,
  balance, place/cancel/fetch orders; sync + async). `demo=True` routes private
  calls to Bitget demo (simulated) trading via the `paptrading: 1` header.

### Changed

- **Sync methods are now auto-generated.** Every public async method
  (`fetch_ticker`, `fetch_order_book`, `fetch_candles`, `fetch_trades`,
  `fetch_markets`, `fetch_balance`, `create_order`, `cancel_order`,
  `fetch_order`, `fetch_open_orders`, `fetch_my_trades`, `fetch_positions`,
  `fetch_funding_rate`) gets a blocking `<name>_sync` twin generated by
  `BaseExchange.__init_subclass__` — hand-written sync wrappers were removed
  from every adapter.
- `HTTPClient.get`/`.post` now return `Any` (adapters parse the exchange's
  own response shape); added `HTTPClient.post_raw` (sends an exact
  caller-supplied body string, byte-for-byte, for exchanges whose signature
  covers the literal request body), `post_form`
  (`application/x-www-form-urlencoded`, for Korbit's signed-body contract),
  and `delete`. `HTTPClient(error_mapper=...)` lets each adapter translate
  its own error-body shape into the shared exception hierarchy.
- **Breaking:** canonical symbols (`BASE/QUOTE` / `BASE/QUOTE:SETTLE`) are now
  required on every public per-symbol method, on all seven adapters — a
  caller passing an exchange-native symbol (e.g. `"BTCUSDT"`, `"BTC-USDT"`,
  `"KRW-BTC"`) gets `SymbolNotFoundError` instead of a successful call. Every
  returned model's `.symbol` field is likewise always canonical.

### Deprecated

- `testnet=`/`demo=` constructor kwargs on every adapter — use `sandbox=`.
  Passing either still works but emits a `DeprecationWarning` and maps onto
  `sandbox=`.
- CLI `--testnet` flag — use `--sandbox`. Emits a `DeprecationWarning`.

### Fixed

- **Binance**: `cancel_order` bypassed the shared error-mapping path on a
  non-2xx response.
- **OKX, Bitget, Bybit**: signed-body/query mismatch that broke **every real
  POST order** — httpx's own `json=` encoding re-serializes a dict with
  different whitespace than `json.dumps`, which silently invalidated the
  HMAC signature on every signed `create_order`/`cancel_order` call on all
  three exchanges. Fixed via `HTTPClient.post_raw` (OKX, Bitget — signs and
  sends the identical JSON string) and by signing the exact GET query string
  as sent, not a re-sorted copy (Bybit).
- **Bybit**: a `"list"`-keyed response shape regression in the shared
  response-unwrapping path.
- **OKX, Bitget (spot)**: daily (`1d`) candles requested the bare
  `bar=1D`/`granularity=1day` granularity, which both exchanges align to
  Hong Kong time (UTC+8), not UTC — every daily bar landed 8 hours off the
  `Candle.timestamp` = UTC-midnight contract. Fixed by requesting the
  `...utc`-suffixed granularity (`1Dutc`) on both.
- **All seven adapters**: `fetch_candles(since=..., until=...)` silently
  truncated any range longer than one page on every venue except Binance —
  the page walk assumed a forward `since` cursor, which five of the seven
  ignore. Requesting 500 daily bars returned 200 (Upbit, Korbit), 100 (OKX)
  or 199 (Bybit). See the `candle_paging` entry under Added.
- **Bithumb**: `fetch_candles(since=..., until=...)` raised `TypeError` — the
  `to` cursor was sent with a `Z` suffix, which Bithumb rejects (HTTP 200 +
  `{"error":{"name":400,...}}`); it reads `to` as naive **KST** where Upbit
  reads it as **UTC**. The formatter is now a per-exchange hook.
- **Upbit, Bithumb**: neither could raise a `PyCexError` for a bad request.
  Bithumb serves error envelopes with HTTP **200**, which never reached the
  error mapper (`fetch_ticker("NOPE/KRW")` died with `KeyError`), and both
  return an **integer** `error.name` for an unknown market, which the mapper's
  substring test blew up on (`TypeError: argument of type 'int' is not
  iterable`). Envelopes are now checked on every response of any status, and
  an unknown market raises `SymbolNotFoundError`.
- **Binance**: public `fetch_trades` reported the maker side —
  `isBuyerMaker=true` means the taker **sold**. Every other adapter reports
  the taker side.
- **Bybit**: `fetch_candles(symbol, tf, limit=n)` returned bars newest-first
  while every other adapter returned them ascending.
- **Bitget**: the spot candle page was returned unsorted (the mix page was
  sorted), so bar ordering depended on `market_type`.
- **OKX**: an empty `data` array raised `IndexError` on `fetch_ticker` and
  returned an empty order book on `fetch_order_book`; both raise
  `ExchangeError` now.
- `close_sync()` / `with Exchange() as ex:` closed an unused sync HTTP client
  and left the async client — the one every `*_sync` wrapper actually drives —
  open. The dead sync client and its `sync_get`/`sync_post`/`sync_delete`
  methods are gone.
- CLI/MCP help advertised exchange-native symbol examples (`BTCUSDT`), which
  v0.2 rejects; `Balance.raw` on bare-list balance endpoints carried a
  fabricated `{"balances": ...}` envelope; only 4 of the 12 models were
  re-exported from the package root.
- `mcp` dependency pinned to `mcp[cli]>=1.0.0,<2` to avoid an untested major
  version.

## [0.1.0] - 2025-05-19

### Added

- Binance exchange adapter with full spot API support
- Bybit V5 exchange adapter with full spot API support
- OKX V5 exchange adapter with full spot API support
- Unified Pydantic models: `Ticker`, `OrderBook`, `Balance`, `Order`, `Candle`, `Trade`
- Sync and async API for all exchange operations
- Context manager support (`with` / `async with`) for automatic cleanup
- Token bucket rate limiter built into `HTTPClient`
- MCP server for Claude Desktop and AI assistant integration
- CLI tool (`pycex`) for terminal-based exchange operations
- PEP 561 `py.typed` marker for full type safety
- Exception hierarchy: `PyCexError`, `ExchangeError`, `RateLimitError`, etc.
- Testnet/demo mode support for all exchanges
- `.raw` field on all models for accessing original exchange responses

[Unreleased]: https://github.com/Jaeminyx-Stoa/pycex/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/Jaeminyx-Stoa/pycex/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Jaeminyx-Stoa/pycex/releases/tag/v0.1.0

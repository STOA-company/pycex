"""Cross-adapter security & reliability regression suite (100% mocked, 0 network calls).

Covers every exchange adapter registered in ``pycex.factory.EXCHANGES``:
Binance, Bybit, OKX, Bitget, Upbit, Bithumb, Korbit, and DigitalX (HMAC + Ed25519).

1. Non-JSON response safety (HTTP 200, 4xx/5xx, 429; HTML maintenance page, empty body,
   truncated JSON) — must raise ``ExchangeError`` / domain ``PyCexError``, never raw
   ``JSONDecodeError`` / ``AttributeError`` / ``KeyError`` or silent empty ``Order(id='')``.
2. Secret & signature non-disclosure — ``repr()``/``str()``, exception messages
   (``NetworkError``, ``ExchangeError``, ``AuthenticationError``, ``RateLimitError``),
   and ``DEBUG``/``INFO`` request/response logs must never expose ``api_key``,
   ``api_secret``, ``passphrase``, ``private_key``, ``Authorization``, or signing headers.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pycex import OKX, Binance, Bitget, Bithumb, Bybit, DigitalX, Korbit, Upbit
from pycex.base import BaseExchange
from pycex.exceptions import AuthenticationError, ExchangeError, NetworkError, PyCexError, RateLimitError
from pycex.factory import EXCHANGES
from pycex.http import HTTPClient
from pycex.redact import REDACTED, is_sensitive_header, redact_headers, redact_mapping, redact_text, redact_url

# Synthetic, obviously non-real test values (no live keys, no PII).
SYNTH_API_KEY = "syn_test_apikey_998877665544"
SYNTH_SECRET = "syn_test_secret_112233445566"
SYNTH_PASSPHRASE = "syn_test_passphrase_776655"

ALL_ADAPTER_SPECS: list[tuple[str, str]] = [
    ("binance", "BTC/USDT"),
    ("bybit", "BTC/USDT"),
    ("okx", "BTC/USDT"),
    ("bitget", "BTC/USDT"),
    ("upbit", "BTC/KRW"),
    ("bithumb", "BTC/KRW"),
    ("korbit", "BTC/KRW"),
    ("digitalx", "BTC/KRW"),
]

NON_JSON_BODIES: list[tuple[str, str]] = [
    ("html_maintenance", "<html><body><h1>503 Maintenance</h1></body></html>"),
    ("empty_body", ""),
    ("whitespace_only", "   \n\t  "),
    ("truncated_json", '{"code": "0", "data": [{"symbol": "BTC'),
]


def _ephemeral_ed25519_pem() -> str:
    key = Ed25519PrivateKey.generate()
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


def _build_adapter(
    name: str,
    *,
    api_key: str = SYNTH_API_KEY,
    secret: str = SYNTH_SECRET,
    passphrase: str = SYNTH_PASSPHRASE,
    market_type: str = "spot",
    auth_type: str = "hmac",
) -> BaseExchange:
    if name == "binance":
        return Binance(api_key=api_key, secret=secret, market_type=market_type)  # type: ignore[arg-type]
    if name == "bybit":
        return Bybit(api_key=api_key, secret=secret, market_type=market_type)  # type: ignore[arg-type]
    if name == "okx":
        return OKX(api_key=api_key, secret=secret, passphrase=passphrase, market_type=market_type)  # type: ignore[arg-type]
    if name == "bitget":
        return Bitget(api_key=api_key, secret=secret, passphrase=passphrase, market_type=market_type)  # type: ignore[arg-type]
    if name == "upbit":
        return Upbit(api_key=api_key, secret=secret)
    if name == "bithumb":
        return Bithumb(api_key=api_key, secret=secret)
    if name == "korbit":
        return Korbit(api_key=api_key, secret=secret)
    if name == "digitalx":
        return DigitalX(api_key=api_key, secret=secret, auth_type=auth_type)
    raise ValueError(f"unexpected adapter {name!r}")


def _extract_wire_secrets(request: httpx.Request) -> list[str]:
    """Pull actual wire auth header values and query/form signatures sent by an adapter."""
    found: list[str] = []
    for k, v in request.headers.items():
        if is_sensitive_header(k) and v:
            found.append(v)
            if v.lower().startswith("bearer "):
                found.append(v.split(None, 1)[1])
    sig = request.url.params.get("signature")
    if sig:
        found.append(sig)
    if request.content:
        body = request.content.decode("utf-8", errors="ignore")
        for part in body.split("&"):
            if part.startswith("signature="):
                found.append(part.split("=", 1)[1])
    return [s for s in found if len(s) >= 4]


# ── Coverage guard ──


def test_every_registered_exchange_is_audited() -> None:
    """Adding a new exchange to EXCHANGES must also add it to this security suite."""
    assert {name for name, _ in ALL_ADAPTER_SPECS} == set(EXCHANGES.keys())


# ── 1. Non-JSON HTTP 200 safety across all 8 adapters ──


@pytest.mark.parametrize("name,symbol", ALL_ADAPTER_SPECS, ids=[n for n, _ in ALL_ADAPTER_SPECS])
@pytest.mark.parametrize("kind,body", NON_JSON_BODIES, ids=[k for k, _ in NON_JSON_BODIES])
async def test_http_200_non_json_raises_exchange_error_on_market_and_account_calls(
    name: str, symbol: str, kind: str, body: str
) -> None:
    """HTTP 200 HTML/empty/truncated bodies must raise ExchangeError on every adapter."""
    ex = _build_adapter(name)
    ex._http.set_transport_factory(lambda: httpx.MockTransport(lambda req: httpx.Response(200, text=body)))

    for call in (
        lambda: ex.fetch_markets(),
        lambda: ex.fetch_ticker(symbol),
        lambda: ex.fetch_candles(symbol, "1h", limit=5),
        lambda: ex.fetch_balance(),
    ):
        with pytest.raises(ExchangeError, match="Non-JSON response") as exc_info:
            await call()
        assert exc_info.value.exchange == name
        assert exc_info.value.code is None
        assert exc_info.value.outcome_unknown is True
        assert not isinstance(exc_info.value, json.JSONDecodeError)

    await ex.close()


@pytest.mark.parametrize("name,symbol", ALL_ADAPTER_SPECS, ids=[n for n, _ in ALL_ADAPTER_SPECS])
@pytest.mark.parametrize("kind,body", NON_JSON_BODIES, ids=[k for k, _ in NON_JSON_BODIES])
async def test_http_200_non_json_create_order_never_returns_empty_order(
    name: str, symbol: str, kind: str, body: str
) -> None:
    """Non-JSON HTTP 200 on POST order must raise ExchangeError, never Order(id='')."""
    ex = _build_adapter(name)

    def handler(req: httpx.Request) -> httpx.Response:
        # OKX spot calls GET /api/v5/account/config before POST /api/v5/trade/order.
        if req.url.path == "/api/v5/account/config":
            return httpx.Response(200, json={"code": "0", "msg": "", "data": [{"acctLv": "2"}]})
        return httpx.Response(200, text=body)

    ex._http.set_transport_factory(lambda: httpx.MockTransport(handler))
    with pytest.raises(ExchangeError, match="Non-JSON response") as exc_info:
        await ex.create_order(symbol, "buy", "limit", 0.01, price=50_000.0)
    assert exc_info.value.exchange == name
    assert exc_info.value.code is None
    assert exc_info.value.outcome_unknown is True
    await ex.close()


# ── 2. Non-JSON HTTP 4xx / 5xx / 429 safety across all 8 adapters ──


@pytest.mark.parametrize("name,symbol", ALL_ADAPTER_SPECS, ids=[n for n, _ in ALL_ADAPTER_SPECS])
@pytest.mark.parametrize("status", [400, 403, 500, 502, 503])
@pytest.mark.parametrize("kind,body", NON_JSON_BODIES[:3], ids=[k for k, _ in NON_JSON_BODIES[:3]])
async def test_http_4xx_5xx_non_json_raises_domain_error(
    name: str, symbol: str, status: int, kind: str, body: str
) -> None:
    """4xx/5xx HTML or empty responses must raise PyCexError (ExchangeError/AuthenticationError)."""
    ex = _build_adapter(name)
    ex._http.set_transport_factory(lambda: httpx.MockTransport(lambda req: httpx.Response(status, text=body)))

    expected: tuple[type[PyCexError], ...] = (
        (AuthenticationError, ExchangeError) if status == 403 and name in ("korbit", "digitalx") else (ExchangeError,)
    )
    with pytest.raises(expected) as exc_info:
        await ex.fetch_ticker(symbol)
    assert isinstance(exc_info.value, PyCexError)
    await ex.close()


@pytest.mark.parametrize("name,symbol", ALL_ADAPTER_SPECS, ids=[n for n, _ in ALL_ADAPTER_SPECS])
@pytest.mark.parametrize("kind,body", NON_JSON_BODIES, ids=[k for k, _ in NON_JSON_BODIES])
async def test_http_429_non_json_raises_rate_limit_error(name: str, symbol: str, kind: str, body: str) -> None:
    """HTTP 429 with non-JSON body must raise RateLimitError, never JSONDecodeError."""
    ex = _build_adapter(name)
    ex._http.set_transport_factory(
        lambda: httpx.MockTransport(lambda req: httpx.Response(429, headers={"Retry-After": "5"}, text=body))
    )
    with pytest.raises(RateLimitError) as exc_info:
        await ex.fetch_ticker(symbol)
    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after == 5.0
    await ex.close()


# ── 3. Defense-in-depth direct _check / _unwrap sentinel rejection ──


def test_adapter_check_and_unwrap_reject_raw_text_sentinel() -> None:
    """Even if called directly with a raw_text sentinel dict, every envelope helper raises ExchangeError."""
    from pycex.exchanges.digitalx import _unwrap as digitalx_unwrap
    from pycex.exchanges.korbit import _unwrap as korbit_unwrap
    from pycex.exchanges.okx import _check_order_response as okx_check_order

    sentinel = {"raw_text": "<html>maintenance</html>"}
    for fn in (
        Bybit()._check,
        OKX()._check,
        okx_check_order,
        Bitget()._check,
        Upbit()._check,
        Bithumb()._check,
        korbit_unwrap,
        digitalx_unwrap,
    ):
        with pytest.raises(ExchangeError):
            fn(sentinel)


# ── 4. repr() / str() secret non-disclosure across all 8 adapters (+ Ed25519 + HTTPClient) ──


@pytest.mark.parametrize("name,_symbol", ALL_ADAPTER_SPECS, ids=[n for n, _ in ALL_ADAPTER_SPECS])
def test_adapter_repr_and_str_never_expose_secrets(name: str, _symbol: str) -> None:
    ex = _build_adapter(name)
    for rendered in (repr(ex), str(ex), repr(ex._http), str(ex._http)):
        assert SYNTH_API_KEY not in rendered
        assert SYNTH_SECRET not in rendered
        assert SYNTH_PASSPHRASE not in rendered
    assert f"name={name!r}" in repr(ex)
    assert "authenticated=True" in repr(ex)


def test_digitalx_ed25519_repr_and_str_never_expose_private_key() -> None:
    pem = _ephemeral_ed25519_pem()
    pem_lines = [line.strip() for line in pem.splitlines() if line.strip() and not line.startswith("-----")]
    ex = DigitalX(api_key=SYNTH_API_KEY, secret=pem, auth_type="ed25519")
    for rendered in (repr(ex), str(ex), repr(ex._http), str(ex._http)):
        assert SYNTH_API_KEY not in rendered
        assert "PRIVATE KEY" not in rendered
        for line in pem_lines:
            assert line not in rendered


def test_httpclient_repr_redacts_url_credentials_and_omits_auth_headers() -> None:
    c = HTTPClient(
        f"https://user:{SYNTH_SECRET}@example.invalid",
        default_headers={"Authorization": f"Bearer {SYNTH_SECRET}", "X-MBX-APIKEY": SYNTH_API_KEY},
        exchange="binance",
    )
    for rendered in (repr(c), str(c)):
        assert SYNTH_API_KEY not in rendered
        assert SYNTH_SECRET not in rendered
        assert REDACTED in rendered


# ── 5. Exception message secret/signature redaction across all 8 adapters ──


@pytest.mark.parametrize("name,_symbol", ALL_ADAPTER_SPECS, ids=[n for n, _ in ALL_ADAPTER_SPECS])
async def test_transport_error_redacts_url_signature_and_auth_headers(name: str, _symbol: str) -> None:
    """When httpx raises HTTPError echoing URL/headers/body, NetworkError never discloses secrets."""
    ex = _build_adapter(name)
    wire_secrets: list[str] = []

    def fail_transport(request: httpx.Request) -> httpx.Response:
        wire_secrets.extend(_extract_wire_secrets(request))
        leaked = (
            f"connection reset url={request.url} "
            f"headers={dict(request.headers)} "
            f"body={request.content.decode('utf-8', errors='ignore')} "
            f"api_key={SYNTH_API_KEY} api_secret={SYNTH_SECRET} passphrase={SYNTH_PASSPHRASE}"
        )
        raise httpx.ConnectError(leaked, request=request)

    ex._http.set_transport_factory(lambda: httpx.MockTransport(fail_transport))
    with pytest.raises(NetworkError) as exc_info:
        await ex.fetch_balance()

    assert exc_info.value.__suppress_context__ is True
    assert exc_info.value.__cause__ is None
    for rendered in (str(exc_info.value), repr(exc_info.value)):
        assert SYNTH_API_KEY not in rendered
        assert SYNTH_SECRET not in rendered
        assert SYNTH_PASSPHRASE not in rendered
        for secret_val in wire_secrets:
            assert secret_val not in rendered, f"wire secret leaked for {name}: {rendered}"

    await ex.close()


@pytest.mark.parametrize("name,_symbol", ALL_ADAPTER_SPECS, ids=[n for n, _ in ALL_ADAPTER_SPECS])
@pytest.mark.parametrize("status", [200, 400, 500, 429])
async def test_echoed_secret_in_error_response_is_redacted(name: str, _symbol: str, status: int) -> None:
    """If an exchange/WAF echoes auth headers, signature, or credentials in an error, redact them."""
    ex = _build_adapter(name)
    wire_secrets: list[str] = []

    def echo_handler(request: httpx.Request) -> httpx.Response:
        wire_secrets.extend(_extract_wire_secrets(request))
        echo_blob = (
            f"Rejected Authorization: Bearer {SYNTH_SECRET} "
            f"api_key={SYNTH_API_KEY} passphrase={SYNTH_PASSPHRASE} "
            f"headers={dict(request.headers)} url={request.url}"
        )
        if status == 400:
            return httpx.Response(400, json={"code": -9999, "retCode": 9999, "msg": echo_blob, "retMsg": echo_blob})
        if status == 429:
            return httpx.Response(429, json={"code": -1003, "msg": echo_blob})
        return httpx.Response(status, text=f"<html>{echo_blob}</html>")

    ex._http.set_transport_factory(lambda: httpx.MockTransport(echo_handler))
    with pytest.raises(PyCexError) as exc_info:
        await ex.fetch_balance()

    for rendered in (str(exc_info.value), repr(exc_info.value)):
        assert SYNTH_API_KEY not in rendered
        assert SYNTH_SECRET not in rendered
        assert SYNTH_PASSPHRASE not in rendered
        for secret_val in wire_secrets:
            assert secret_val not in rendered, f"wire secret leaked on HTTP {status} for {name}"

    await ex.close()


async def test_digitalx_ed25519_error_redacts_private_key_and_signature() -> None:
    pem = _ephemeral_ed25519_pem()
    pem_lines = [line.strip() for line in pem.splitlines() if line.strip() and not line.startswith("-----")]
    ex = DigitalX(api_key=SYNTH_API_KEY, secret=pem, auth_type="ed25519")
    wire_secrets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        wire_secrets.extend(_extract_wire_secrets(request))
        return httpx.Response(200, text=f"<html>{pem} {request.url} {dict(request.headers)}</html>")

    ex._http.set_transport_factory(lambda: httpx.MockTransport(handler))
    with pytest.raises(ExchangeError) as exc_info:
        await ex.fetch_balance()

    rendered = str(exc_info.value)
    assert SYNTH_API_KEY not in rendered
    assert "PRIVATE KEY" not in rendered
    for line in pem_lines:
        assert line not in rendered
    for secret_val in wire_secrets:
        assert secret_val not in rendered
    await ex.close()


def test_pycex_error_direct_construction_redacts_patterns() -> None:
    pem = _ephemeral_ed25519_pem()
    jwt_like = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJhY2Nlc3Nfa2V5IjoiMTIzNDU2Nzg5MCJ9."
        "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    )
    raw = (
        f"Authorization: Bearer {jwt_like} "
        f"api_key={SYNTH_API_KEY} api_secret={SYNTH_SECRET} "
        f"passphrase={SYNTH_PASSPHRASE} private_key=abc123456789 "
        f"OK-ACCESS-SIGN: deadbeef12345678 {pem}"
    )
    for err in (PyCexError(raw), ExchangeError(raw, exchange="okx"), AuthenticationError(raw), NetworkError(raw)):
        text = str(err)
        assert jwt_like not in text
        assert SYNTH_API_KEY not in text
        assert SYNTH_SECRET not in text
        assert SYNTH_PASSPHRASE not in text
        assert "abc123456789" not in text
        assert "deadbeef12345678" not in text
        assert "PRIVATE KEY" not in text


# ── 6. Debug / HTTP log redaction across all 8 adapters ──


def _valid_balance_payload(name: str) -> Any:
    if name == "binance":
        return {"balances": [{"asset": "USDT", "free": "10", "locked": "0"}]}
    if name == "bybit":
        return {"retCode": 0, "retMsg": "OK", "result": {"list": [{"coin": []}]}}
    if name == "okx":
        return {"code": "0", "msg": "", "data": [{"details": []}]}
    if name == "bitget":
        return {"code": "00000", "msg": "success", "data": []}
    if name in ("upbit", "bithumb"):
        return []
    if name in ("korbit", "digitalx"):
        return {"success": True, "data": []}
    raise ValueError(name)


@pytest.mark.parametrize("name,_symbol", ALL_ADAPTER_SPECS, ids=[n for n, _ in ALL_ADAPTER_SPECS])
async def test_debug_logs_never_expose_credentials_or_signatures(
    name: str, _symbol: str, caplog: pytest.LogCaptureFixture
) -> None:
    """With DEBUG enabled on pycex/httpx/httpcore, logs must mask all secrets & wire signatures."""
    ex = _build_adapter(name)
    wire_secrets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        wire_secrets.extend(_extract_wire_secrets(request))
        return httpx.Response(200, json=_valid_balance_payload(name))

    ex._http.set_transport_factory(lambda: httpx.MockTransport(handler))
    with caplog.at_level(logging.DEBUG):
        await ex.fetch_balance()

    logged = caplog.text
    assert "pycex request" in logged
    assert REDACTED in logged
    assert SYNTH_API_KEY not in logged
    assert SYNTH_SECRET not in logged
    assert SYNTH_PASSPHRASE not in logged
    assert wire_secrets, f"expected {name} to send at least one wire auth header or signature"
    for secret_val in wire_secrets:
        assert secret_val not in logged, f"wire secret leaked into DEBUG logs for {name}"

    await ex.close()


def test_httpcore_and_httpx_log_filter_redacts_byte_tuples_and_signed_urls(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify SecretRedactingFilter strips httpcore byte-tuple headers and httpx signed URLs."""
    httpcore_log = logging.getLogger("httpcore.http11")
    httpx_log = logging.getLogger("httpx")
    with caplog.at_level(logging.DEBUG):
        httpcore_log.debug(
            "send_request_headers.started request=%r",
            [
                (b"authorization", b"Bearer super-secret-jwt-value-999"),
                (b"x-mbx-apikey", SYNTH_API_KEY.encode()),
                (b"ok-access-passphrase", SYNTH_PASSPHRASE.encode()),
                (b"ok-access-sign", b"c2lnbmF0dXJlLWJhc2U2NA=="),
                (b"x-bapi-sign", b"deadbeef0123456789abcdef"),
                (b"access-sign", b"Yml0Z2V0LXNpZw=="),
                (b"x-kapi-key", b"korbit-api-key-12345"),
            ],
        )
        httpx_log.info(
            'HTTP Request: %s %s "HTTP/1.1 200 OK"',
            "GET",
            httpx.URL(
                "https://api.binance.com/api/v3/account?timestamp=1700000000000&signature=0123456789abcdef012345"
            ),
        )

    logged = caplog.text
    for secret in (
        "super-secret-jwt-value-999",
        SYNTH_API_KEY,
        SYNTH_PASSPHRASE,
        "c2lnbmF0dXJlLWJhc2U2NA==",
        "deadbeef0123456789abcdef",
        "Yml0Z2V0LXNpZw==",
        "korbit-api-key-12345",
        "0123456789abcdef012345",
    ):
        assert secret not in logged
    assert REDACTED in logged


def test_redact_utility_helpers() -> None:
    url = "https://u:p@api.binance.com/api/v3/order?symbol=BTCUSDT&timestamp=1&signature=abcdef123456"
    redacted_u = redact_url(url)
    assert "u:p@" not in redacted_u
    assert "abcdef123456" not in redacted_u
    assert "symbol=BTCUSDT" in redacted_u

    hdrs = redact_headers(
        {
            "Authorization": f"Bearer {SYNTH_SECRET}",
            "X-MBX-APIKEY": SYNTH_API_KEY,
            "OK-ACCESS-PASSPHRASE": SYNTH_PASSPHRASE,
            "Content-Type": "application/json",
        }
    )
    assert hdrs["Authorization"] == REDACTED
    assert hdrs["X-MBX-APIKEY"] == REDACTED
    assert hdrs["OK-ACCESS-PASSPHRASE"] == REDACTED
    assert hdrs["Content-Type"] == "application/json"

    mapped = redact_mapping({"symbol": "BTCUSDT", "signature": "sig12345", "nested": {"private_key": "pk12345"}})
    assert mapped["symbol"] == "BTCUSDT"
    assert mapped["signature"] == REDACTED
    assert mapped["nested"]["private_key"] == REDACTED
    assert redact_text(f"raw {SYNTH_PASSPHRASE}", extra_secrets=(SYNTH_PASSPHRASE,)) == f"raw {REDACTED}"


# ── P1 & P2 regression tests (Claude R1 rv-xfam-pycex-57) ──


@pytest.mark.parametrize(
    "kind,body",
    [
        ("html", "<html><body>502 Maintenance</body></html>"),
        ("empty", ""),
        ("truncated", '{"code":"00000","data":{"orderId":'),
        ("json_list", "[]"),
    ],
    ids=["html", "empty", "truncated", "json_list"],
)
async def test_bitget_uta_create_order_reconciles_by_client_oid_on_200_malformed(kind: str, body: str) -> None:
    """P1: HTTP 200 HTML/empty/truncated/[] on Bitget UTA place-order must lookup clientOid (1 lookup, 0 resends)."""
    ex = _build_adapter("bitget")
    ex._mark_uta()
    places: list[str] = []
    lookups: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v3/trade/place-order":
            payload = json.loads(req.content.decode())
            places.append(payload["clientOid"])
            return httpx.Response(200, text=body)
        if req.url.path == "/api/v3/trade/order-info":
            oid = req.url.params.get("clientOid", "")
            lookups.append(oid)
            return httpx.Response(200, json={"code": "00000", "data": [{"orderId": "LIVE-1", "clientOid": oid}]})
        raise AssertionError(f"Unexpected path {req.url.path}")

    ex._http.set_transport_factory(lambda: httpx.MockTransport(handler))
    order = await ex.create_order("BTC/USDT", "buy", "limit", 0.01, price=50_000.0)
    assert order.id == "LIVE-1"
    assert len(places) == 1
    assert lookups == places
    await ex.close()


async def test_bitget_uta_create_order_unresolved_lookup_preserves_client_oid() -> None:
    """P1: When UTA clientOid lookup returns empty, raised ExchangeError must preserve client_order_id."""
    ex = _build_adapter("bitget")
    ex._mark_uta()
    sent_oids: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v3/trade/place-order":
            sent_oids.append(json.loads(req.content.decode())["clientOid"])
            return httpx.Response(200, text="<html>empty</html>")
        if req.url.path == "/api/v3/trade/order-info":
            return httpx.Response(200, json={"code": "00000", "data": []})
        raise AssertionError(f"Unexpected path {req.url.path}")

    ex._http.set_transport_factory(lambda: httpx.MockTransport(handler))
    with pytest.raises(ExchangeError) as exc_info:
        await ex.create_order("BTC/USDT", "buy", "limit", 0.01, price=50_000.0)
    assert len(sent_oids) == 1
    assert exc_info.value.outcome_unknown is True
    assert exc_info.value.code is None
    assert exc_info.value.client_order_id == sent_oids[0]
    assert sent_oids[0] in str(exc_info.value)
    await ex.close()


def test_secret_providers_thread_safe_and_exc_info_redacted() -> None:
    """P2-1 & P2-4: Concurrent WeakSet registration/read never raises RuntimeError, and exc_info is redacted."""
    import threading

    from pycex.redact import SecretRedactingFilter, _active_secrets, register_secret_source

    errors: list[BaseException] = []

    class _Dummy:
        def _redaction_secrets(self) -> tuple[str, ...]:
            return (SYNTH_API_KEY,)

    def writer() -> None:
        try:
            for _ in range(300):
                register_secret_source(_Dummy())
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(300):
                _active_secrets()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader), threading.Thread(target=writer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []

    # P2-4: logger.exception exc_info tracebacks are redacted by SecretRedactingFilter
    flt = SecretRedactingFilter()
    holder = _Dummy()
    register_secret_source(holder)
    try:
        raise RuntimeError(f"boom with {SYNTH_API_KEY}")
    except RuntimeError:
        import sys

        rec = logging.LogRecord("pycex", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    assert flt.filter(rec) is True
    assert rec.exc_text is not None
    assert SYNTH_API_KEY not in rec.exc_text
    assert REDACTED in rec.exc_text


def test_safe_body_preview_linear_on_large_adversarial_body() -> None:
    """P2-2: 100KB adversarial hex HTML completes quickly without quadratic regex backtracking."""
    import time

    from pycex.http import _safe_body_preview

    huge = f"<html>{SYNTH_API_KEY} " + ("a" * 100_000) + "</html>"
    t0 = time.monotonic()
    preview = _safe_body_preview(huge, extra_secrets=(SYNTH_API_KEY,))
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5, f"_safe_body_preview took {elapsed:.3f}s"
    assert SYNTH_API_KEY not in preview
    assert REDACTED in preview

"""Exception hierarchy for pycex."""

from __future__ import annotations

from pycex.redact import redact_text


class PyCexError(Exception):
    """Base exception for all pycex errors.

    ``retryable`` says only this: **the same request could succeed later**,
    because what blocked it is a condition of the moment (settlement lag, a
    rate limit) rather than a wrong request or a wrong account. pycex
    classifies; it never retries. How long to wait, how many times to look
    again, and when to give up is the caller's execution policy — a settlement
    -aware loop re-measures the available balance and only then re-sends. The
    default is ``False``: an error nobody has classified is not optimistically
    assumed to be temporary.
    """

    retryable: bool = False

    def __init__(self, *args: object) -> None:
        safe_args = tuple(redact_text(a) if isinstance(a, str) else a for a in args)
        super().__init__(*safe_args)


class AuthenticationError(PyCexError):
    """Invalid or missing API credentials.

    ``code`` is the exchange's symbolic/numeric error name when it gave one
    (same attribute ``ExchangeError`` carries); ``None`` when the venue reports
    a key rejection without a code.
    """

    def __init__(self, message: str = "", *, code: str | int | None = None, exchange: str = "") -> None:
        self.code = code
        self.exchange = exchange
        super().__init__(message)


class ExchangeError(PyCexError):
    """Error returned by the exchange API."""

    def __init__(
        self,
        message: str,
        *,
        code: str | int | None = None,
        exchange: str = "",
        outcome_unknown: bool = False,
        client_order_id: str | None = None,
    ) -> None:
        self.code = code
        self.exchange = exchange
        self.outcome_unknown = outcome_unknown
        self.client_order_id = client_order_id
        super().__init__(message)


class RateLimitError(ExchangeError):
    """Request was rate-limited by the exchange."""

    retryable = True
    retry_after: float | None = None
    #: HTTP status when the limit came from the transport (429), else None.
    status_code: int | None = None


class InsufficientBalanceError(ExchangeError):
    """Insufficient funds for the requested operation."""


class SettlementPendingError(InsufficientBalanceError):
    """The funds are not available **yet** — the previous fill has not settled.

    🚨 OKX answers this with ``51008`` ("Order failed. Your available BTC
    balance is insufficient..."). Measured live on 2026-09-10: a sell placed
    right after its buy filled was refused for ~70 seconds, then went through
    unchanged once ``availBal`` caught up (27 such rejections across the run).

    It stays a subclass of :class:`InsufficientBalanceError` — the funds really
    are not there right now — but it is marked ``retryable`` so a caller can
    tell "not yet" from "not ever". The answer to it is to re-measure the
    available balance (``fetch_available_balance``), not to fire the same order
    again blindly.
    """

    retryable = True


class InvalidOrderError(ExchangeError):
    """Order parameters are invalid."""


class DuplicateOrderError(ExchangeError):
    """The exchange refused a ``client_order_id`` it has already seen.

    A same-id order may already exist on the exchange — reconcile by querying
    it (``fetch_order(..., client_order_id=)``), never resubmit. It is
    deliberately **not** an :class:`InvalidOrderError`: the request was not
    wrong, the exchange is telling you the first attempt landed, so treating it
    as a definite rejection would record a live order as rejected.
    """


class OrderNotFoundError(ExchangeError):
    """Order was not found."""


class NetworkError(PyCexError):
    """Network-level error (timeout, connection refused, etc.)."""


class SymbolNotFoundError(PyCexError):
    """Trading pair/symbol does not exist on the exchange."""


class NotSupportedError(PyCexError):
    """The exchange or market type does not support this operation."""

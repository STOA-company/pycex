"""Secret, credential, and signature redaction helpers for logs, URLs, and errors."""

from __future__ import annotations

import logging
import re
import threading
import weakref
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit

REDACTED = "[REDACTED]"

#: HTTP header names whose values must never be logged or echoed in plaintext.
SENSITIVE_HEADER_NAMES: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-mbx-apikey",
        "x-bapi-api-key",
        "x-bapi-sign",
        "ok-access-key",
        "ok-access-sign",
        "ok-access-passphrase",
        "access-key",
        "access-sign",
        "access-passphrase",
        "x-kapi-key",
        "x-api-key",
        "x-api-secret",
        "x-api-passphrase",
        "x-api-sign",
        "x-signature",
        "api-key",
        "api-secret",
        "api-passphrase",
    }
)

_SENSITIVE_HEADER_MARKERS: tuple[str, ...] = (
    "secret",
    "passphrase",
    "authorization",
    "private-key",
    "private_key",
    "apikey",
    "api-key",
    "access-key",
    "kapi-key",
    "access-sign",
    "bapi-sign",
    "x-signature",
    "x-api-sign",
)

#: Query / form / JSON field names whose values must be redacted.
SENSITIVE_PARAM_NAMES: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "access_key",
        "accesskey",
        "api_secret",
        "apisecret",
        "secret",
        "secret_key",
        "secretkey",
        "passphrase",
        "pass_phrase",
        "private_key",
        "privatekey",
        "signature",
        "sign",
        "sig",
        "authorization",
        "access_token",
        "x-mbx-apikey",
        "x-bapi-api-key",
        "x-bapi-sign",
        "ok-access-key",
        "ok-access-sign",
        "ok-access-passphrase",
        "access-key",
        "access-sign",
        "access-passphrase",
        "x-kapi-key",
    }
)

# Short or generic words that may appear as dummy credentials in unit tests and
# also in ordinary English error messages — never blindly substring-replace them.
_GENERIC_WORDS: frozenset[str] = frozenset(
    {
        "key",
        "keys",
        "pass",
        "test",
        "none",
        "null",
        "true",
        "false",
        "code",
        "error",
        "secret",
        "token",
        "sign",
        "data",
        "order",
        "symbol",
        "invalid",
        "missing",
        "failed",
        "unknown",
        "passphrase",
        "signature",
        "apikey",
        "api_key",
        "api_secret",
        "private_key",
    }
)

_PEM_BLOCK_RE = re.compile(
    r"-{5}BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-{5}[\s\S]{0,8192}?-{5}END [A-Z0-9 ]{0,40}PRIVATE KEY-{5}",
)
_PEM_TRUNCATED_RE = re.compile(
    r"-{5}BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-{5}[^\n]{0,512}",
)
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b",
)
_BEARER_RE = re.compile(
    r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{4,}",
)
_URL_USERINFO_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]{0,15}://)([^/\s@]{1,256})@",
)

# Matches httpcore / httpx debug header tuples like (b'authorization', b'Bearer ...')
# or ('OK-ACCESS-PASSPHRASE', '...').
_HEADER_NAMES_ALT = "|".join(re.escape(h) for h in sorted(SENSITIVE_HEADER_NAMES, key=len, reverse=True))
_TUPLE_HEADER_RE = re.compile(
    rf"(?i)(\(\s*b?['\"](?:{_HEADER_NAMES_ALT})['\"]\s*,\s*)(b?)(['\"])(?:\\.|(?!\3).)*\3(\s*\))",
)

# Matches HTTP header lines or dict/JSON entries for known exchange auth headers.
_KV_FIELDS_ALT = "|".join(
    re.escape(name)
    for name in sorted(
        SENSITIVE_HEADER_NAMES
        | {
            "api_key",
            "apikey",
            "apiKey",
            "access_key",
            "accessKey",
            "api_secret",
            "apisecret",
            "apiSecret",
            "secret_key",
            "secretKey",
            "secret",
            "passphrase",
            "pass_phrase",
            "private_key",
            "privateKey",
            "signature",
            "access_token",
        },
        key=len,
        reverse=True,
    )
)

# Quoted JSON/dict/repr pair: "api_key": "value" or 'OK-ACCESS-SIGN': 'value'
_QUOTED_KV_RE = re.compile(
    rf"(?i)(['\"](?:{_KV_FIELDS_ALT})['\"]\s*[:=]\s*b?)(['\"])(?:\\.|(?!\2).)*\2",
)

# Header/colon or query/form key=value pair: Authorization: Bearer ... or signature=abcdef
_UNQUOTED_KV_RE = re.compile(
    rf"(?i)((?<![A-Za-z0-9_-])(?:{_KV_FIELDS_ALT})\s*[:=]\s*)(?:(?:Bearer|Basic)\s+)?[^\s&'\",;)}}\]]+",
)

_SECRET_PROVIDERS_LOCK = threading.RLock()
_SECRET_PROVIDERS: weakref.WeakSet[Any] = weakref.WeakSet()


def register_secret_source(obj: Any) -> None:
    """Track an active object exposing ``_redaction_secrets()`` without pinning it in memory."""
    with _SECRET_PROVIDERS_LOCK:
        _SECRET_PROVIDERS.add(obj)


def _active_secrets() -> list[str]:
    with _SECRET_PROVIDERS_LOCK:
        snapshot = list(_SECRET_PROVIDERS)
    out: list[str] = []
    for obj in snapshot:
        fn: Callable[[], Iterable[str]] | None = getattr(obj, "_redaction_secrets", None)
        if fn is None:
            continue
        try:
            out.extend(fn())
        except Exception:
            continue
    return out


def is_sensitive_header(name: str) -> bool:
    """Return True when HTTP header ``name`` carries credentials or signatures."""
    low = name.strip().lower()
    if low in SENSITIVE_HEADER_NAMES:
        return True
    return any(marker in low for marker in _SENSITIVE_HEADER_MARKERS)


def is_sensitive_param(name: str) -> bool:
    """Return True when query/form/JSON field ``name`` carries credentials or signatures."""
    low = name.strip().lower()
    return low in SENSITIVE_PARAM_NAMES or is_sensitive_header(low)


def extract_sensitive_values(
    *,
    headers: Mapping[str, str] | None = None,
    params: Mapping[str, Any] | None = None,
) -> list[str]:
    """Pull non-empty string values from sensitive headers and params of an outbound request."""
    values: list[str] = []
    if headers:
        for k, v in headers.items():
            if is_sensitive_header(k) and isinstance(v, str) and v:
                values.append(v)
                if v.lower().startswith(("bearer ", "basic ")):
                    token = v.split(None, 1)[1].strip()
                    if token:
                        values.append(token)
    if params:
        for k, v in params.items():
            if is_sensitive_param(k) and v is not None:
                s = str(v)
                if s:
                    values.append(s)
    return values


def _expand_exact_secrets(extra_secrets: Iterable[str]) -> list[str]:
    """Build exact-literal replacement candidates, longest-first, skipping tiny generic words."""
    candidates: set[str] = set()
    for raw in extra_secrets:
        if not isinstance(raw, str) or not raw:
            continue
        s = raw.strip()
        if len(s) < 4 or s.lower() in _GENERIC_WORDS:
            continue
        candidates.add(s)
        # Also catch URL-encoded forms of the secret (e.g. '+' / '=' / '/' in base64 signatures).
        for encoded in (quote(s, safe=""), quote_plus(s)):
            if encoded and encoded != s and len(encoded) >= 4:
                candidates.add(encoded)
        # For multiline PEM keys, redact each substantial body line too in case a line is echoed.
        if "\n" in s:
            for line in s.splitlines():
                line_s = line.strip()
                if len(line_s) >= 16 and not line_s.startswith("-----"):
                    candidates.add(line_s)
    return sorted(candidates, key=len, reverse=True)


def redact_text(text: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Redact credentials, signatures, tokens, and PEM keys from arbitrary text."""
    if not text:
        return text
    out = _PEM_BLOCK_RE.sub(REDACTED, text)
    out = _PEM_TRUNCATED_RE.sub(REDACTED, out)
    out = _JWT_RE.sub(REDACTED, out)
    out = _URL_USERINFO_RE.sub(rf"\1{REDACTED}@", out)
    out = _TUPLE_HEADER_RE.sub(rf"\1\2\3{REDACTED}\3\4", out)
    out = _QUOTED_KV_RE.sub(rf"\1\2{REDACTED}\2", out)
    out = _UNQUOTED_KV_RE.sub(rf"\1{REDACTED}", out)
    out = _BEARER_RE.sub(rf"\1 {REDACTED}", out)
    for secret in _expand_exact_secrets(extra_secrets):
        if secret in out:
            out = out.replace(secret, REDACTED)
    return out


def redact_url(url: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Redact sensitive query parameters and userinfo from a URL string."""
    if not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return redact_text(url, extra_secrets=extra_secrets)
    netloc = parts.netloc
    if "@" in netloc:
        _, host = netloc.rsplit("@", 1)
        netloc = f"{REDACTED}@{host}"
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        redacted_pairs = [(k, REDACTED if is_sensitive_param(k) else v) for k, v in pairs]
        query = urlencode(redacted_pairs, doseq=True)
    rebuilt = urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
    return redact_text(rebuilt, extra_secrets=extra_secrets)


def redact_headers(headers: Mapping[str, str] | None, *, extra_secrets: Iterable[str] = ()) -> dict[str, str]:
    """Return a copy of ``headers`` with every auth/signature header value masked."""
    if not headers:
        return {}
    return {
        k: REDACTED if is_sensitive_header(k) else redact_text(str(v), extra_secrets=extra_secrets)
        for k, v in headers.items()
    }


def redact_mapping(data: Mapping[str, Any] | None, *, extra_secrets: Iterable[str] = ()) -> dict[str, Any]:
    """Return a copy of ``data`` with sensitive keys masked (recursively for nested dicts)."""
    if not data:
        return {}
    out: dict[str, Any] = {}
    for k, v in data.items():
        if is_sensitive_param(str(k)):
            out[k] = REDACTED
        elif isinstance(v, Mapping):
            out[k] = redact_mapping(v, extra_secrets=extra_secrets)
        elif isinstance(v, str):
            out[k] = redact_text(v, extra_secrets=extra_secrets)
        else:
            out[k] = v
    return out


_EXC_FORMATTER = logging.Formatter()


class SecretRedactingFilter(logging.Filter):
    """Logging filter that strips secrets, signatures, and auth headers from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            secrets = _active_secrets()
            try:
                rendered = record.getMessage()
            except Exception:
                rendered = str(record.msg)
            redacted = redact_text(rendered, extra_secrets=secrets)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
            if record.exc_info and not record.exc_text:
                record.exc_text = _EXC_FORMATTER.formatException(record.exc_info)
            if record.exc_text:
                record.exc_text = redact_text(record.exc_text, extra_secrets=secrets)
        except Exception:
            return True
        return True


_REDACTED_LOGGERS: tuple[str, ...] = (
    "pycex",
    "pycex.http",
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)


def install_log_redaction() -> None:
    """Attach a single idempotent :class:`SecretRedactingFilter` to pycex/httpx/httpcore loggers."""
    for name in _REDACTED_LOGGERS:
        log = logging.getLogger(name)
        if not any(isinstance(f, SecretRedactingFilter) for f in log.filters):
            log.addFilter(SecretRedactingFilter())

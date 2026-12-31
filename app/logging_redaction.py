"""Secret-redacting logging and FastAPI audit middleware for ClipGrid.

Sanitizes ClipGrid API keys, AI provider keys, Bearer tokens, and sensitive
headers/query params from:

* Application logs (root logging.Filter on every handler)
* httpx / httpcore wire logs (URLs with ?key=AIza..., Authorization headers)
* Exception tracebacks (formatted exc_text scrubbed before handlers write)
* FastAPI request/response audit logs (structured middleware)

Designed to be installed once at FastAPI startup in app/server.py.
"""

from __future__ import annotations

import logging
import re
import time
import traceback
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import FastAPI, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

REDACTED = "[REDACTED]"

# ---------------------------------------------------------------------------
# 1. Secret redaction patterns
# ---------------------------------------------------------------------------

SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Userinfo embedded in URLs: scheme://user:pass@host
    (
        re.compile(r"(?i)(://)([^/@\s:]+):([^/@\s]+)@"),
        rf"\1{REDACTED}:{REDACTED}@",
    ),
    # Authorization / Proxy-Authorization / x-api-key / x-goog-api-key headers
    # in stringified dicts or raw log lines
    (
        re.compile(
            r"(?i)(['\"]?(?:authorization|proxy-authorization|x-api-key|"
            r"api-key|x-goog-api-key)['\"]?\s*[:=]\s*['\"]?(?:Bearer\s+|"
            r"Basic\s+|ApiKey\s+)?)([^\s,'\"}\]]+)"
        ),
        rf"\1{REDACTED}",
    ),
    # Cookie / Set-Cookie header values in raw log lines
    (
        re.compile(r"(?i)\b((?:set-)?cookie)\s*[:=]\s*['\"]?([^'\r\n]+)"),
        rf"\1={REDACTED}",
    ),
    # Standalone Bearer tokens in prose or error messages
    (
        re.compile(r"(?i)\b(Bearer\s+)([^\s,'\"}\]]{4,})"),
        rf"\1{REDACTED}",
    ),
    # Sensitive query parameters (e.g., Google Gemini ?key=AIza...)
    (
        re.compile(
            r"(?i)([?&](?:key|api_key|apikey|access_token|refresh_token|"
            r"client_secret|token|secret|signature)=)([^&\s'\"]+)"
        ),
        rf"\1{REDACTED}",
    ),
    # ClipGrid API keys and known provider key prefixes
    # (cgk_..., OpenAI sk-..., Anthropic sk-ant-..., Google AIza...)
    (
        re.compile(
            r"\b(?:cgk_[A-Za-z0-9_\-]{8,}|"
            r"sk-(?:proj-|ant-|svcacct-)?[A-Za-z0-9_\-]{8,}|"
            r"AIza[0-9A-Za-z_\-]{12,})\b"
        ),
        REDACTED,
    ),
]

SENSITIVE_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "x-goog-api-key",
        "cookie",
        "set-cookie",
    }
)

SENSITIVE_MAPPING_KEYS = SENSITIVE_HEADER_NAMES | frozenset(
    {
        "apikey",
        "api_key",
        "secret",
        "password",
        "token",
        "access_token",
        "refresh_token",
        "client_secret",
    }
)

SENSITIVE_QUERY_KEYS = frozenset(
    {
        "key",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "refresh_token",
        "client_secret",
        "secret",
        "signature",
    }
)


def mask_secret(value: str, visible_suffix: int = 4) -> str:
    """Preserves only the last N characters for operator debugging (e.g., ****d65c)."""
    if len(value) <= visible_suffix:
        return REDACTED
    return f"****{value[-visible_suffix:]}"


def redact_text(text: str) -> str:
    """Applies all compiled secret patterns to a string."""
    if not text:
        return text
    sanitized = text
    for pattern, replacement in SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def _strip_userinfo(netloc: str) -> str:
    if "@" not in netloc:
        return netloc
    _, host_part = netloc.rsplit("@", 1)
    return f"{REDACTED}@{host_part}"


def redact_url(raw_url: str) -> str:
    """Scrubs credentials, sensitive query parameters, and tokens from URLs."""
    parsed = urlsplit(raw_url)
    clean_netloc = _strip_userinfo(parsed.netloc)
    if not parsed.query:
        rebuilt = urlunsplit(
            (parsed.scheme, clean_netloc, parsed.path, "", parsed.fragment)
        )
        return redact_text(rebuilt)

    scrubbed_params = [
        (k, REDACTED if k.lower() in SENSITIVE_QUERY_KEYS else v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
    ]
    # Redact path/fragment before encoding so [REDACTED] stays percent-encoded
    # in query values instead of being replaced literally by SECRET_PATTERNS.
    safe_prefix = redact_text(
        urlunsplit((parsed.scheme, clean_netloc, parsed.path, "", parsed.fragment))
    )
    parts = urlsplit(safe_prefix)
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(scrubbed_params),
            parts.fragment,
        )
    )


def redact_headers(headers: dict[str, str] | Any) -> dict[str, str]:
    """Return a copy of headers with sensitive header values redacted."""
    cleaned: dict[str, str] = {}
    for k, v in headers.items():
        key_str = str(k)
        val_str = str(v)
        if key_str.lower() in SENSITIVE_HEADER_NAMES:
            cleaned[key_str] = REDACTED
        else:
            cleaned[key_str] = redact_text(val_str)
    return cleaned


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return redact_mapping(value)
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(v) for v in value)
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_mapping(data: dict[str, Any]) -> dict[str, Any]:
    """Recursively redacts sensitive keys inside structured log extras or dicts."""
    cleaned: dict[str, Any] = {}
    for k, v in data.items():
        key_lower = str(k).lower()
        if key_lower in SENSITIVE_MAPPING_KEYS:
            cleaned[k] = REDACTED
        else:
            cleaned[k] = _redact_value(v)
    return cleaned


# ---------------------------------------------------------------------------
# 2. Python Logging Filter (covers app logs, httpx, httpcore, tracebacks)
# ---------------------------------------------------------------------------


class SecretRedactingFilter(logging.Filter):
    """
    Sanitizes LogRecord messages, interpolation arguments, and formatted
    tracebacks before any handler writes them.
    """

    _SKIP_ATTRS = frozenset(
        {
            "name",
            "msg",
            "args",
            "levelname",
            "levelno",
            "pathname",
            "filename",
            "module",
            "exc_info",
            "exc_text",
            "stack_info",
            "lineno",
            "funcName",
            "created",
            "msecs",
            "relativeCreated",
            "thread",
            "threadName",
            "processName",
            "process",
            "message",
        }
    )

    def filter(self, record: logging.LogRecord) -> bool:
        rendered_message = record.getMessage()
        record.msg = redact_text(rendered_message)
        record.args = None

        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        elif record.exc_info and record.exc_info[0] is not None:
            record.exc_text = redact_text(
                "".join(traceback.format_exception(*record.exc_info))
            )

        for attr_name in list(record.__dict__.keys()):
            if attr_name in self._SKIP_ATTRS:
                continue
            val = getattr(record, attr_name)
            scrubbed = _redact_value(val)
            if scrubbed is not val:
                setattr(record, attr_name, scrubbed)

        return True


def _attach_filter_to_logger(logger_obj: logging.Logger) -> None:
    for h in logger_obj.handlers:
        if not any(isinstance(f, SecretRedactingFilter) for f in h.filters):
            h.addFilter(SecretRedactingFilter())


def configure_redacted_logging(level: int = logging.INFO) -> None:
    """
    Attaches SecretRedactingFilter to root and known server/audit handlers
    and quiets noisy wire-level loggers unless explicitly needed.
    """
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not root_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
        )
        root_logger.addHandler(handler)

    _attach_filter_to_logger(root_logger)
    for name in (
        "uvicorn",
        "uvicorn.access",
        "uvicorn.error",
        "fastapi",
        "clipgrid.audit",
    ):
        _attach_filter_to_logger(logging.getLogger(name))

    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# 3. FastAPI Structured Audit Middleware with automatic header/URL scrubbing
# ---------------------------------------------------------------------------

audit_logger = logging.getLogger("clipgrid.audit")


class RedactedAuditMiddleware(BaseHTTPMiddleware):
    """Emits structured request/response audit logs with secrets scrubbed."""

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        start = time.perf_counter()
        safe_url = redact_url(str(request.url))
        safe_req_headers = redact_headers(request.headers)

        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            audit_logger.exception(
                "HTTP %s %s failed after %sms headers=%s",
                request.method,
                safe_url,
                duration_ms,
                safe_req_headers,
            )
            raise

        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        safe_resp_headers = redact_headers(response.headers)
        audit_logger.info(
            "HTTP %s %s -> %s (%sms) resp_headers=%s",
            request.method,
            safe_url,
            response.status_code,
            duration_ms,
            safe_resp_headers,
        )
        return response


def install_logging_security(app: FastAPI) -> None:
    """Call once during FastAPI startup in app/server.py.

    Wires SecretRedactingFilter into root logging and adds RedactedAuditMiddleware
    so Uvicorn, FastAPI, httpx, and httpcore all inherit secret redaction.
    """
    configure_redacted_logging()
    app.add_middleware(RedactedAuditMiddleware)

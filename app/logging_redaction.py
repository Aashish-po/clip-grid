"""Secret-redacting logging and FastAPI audit middleware for ClipGrid.

Sanitizes AI provider keys, Bearer tokens, and sensitive headers/query params
from:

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
    # Authorization / Proxy-Authorization / x-api-key / x-goog-api-key headers
    # in stringified dicts or raw log lines
    (
        re.compile(
            r"(?i)(['\"]?(?:authorization|proxy-authorization|x-api-key|"
            r"api-key|x-goog-api-key)['\"]?\s*[:=]\s*['\"]?(?:Bearer\s+|"
            r"Basic\s+)?)([A-Za-z0-9._\-+/=]{8,})"
        ),
        rf"\1{REDACTED}",
    ),
    # Standalone Bearer tokens in prose or error messages
    (
        re.compile(r"(?i)\b(Bearer\s+)([A-Za-z0-9._\-+/=]{12,})"),
        rf"\1{REDACTED}",
    ),
    # Sensitive query parameters (e.g., Google Gemini ?key=AIza...)
    (
        re.compile(
            r"(?i)([?&](?:key|api_key|apikey|access_token|token|secret)=)"
            r"([^&\s'\"]+)"
        ),
        rf"\1{REDACTED}",
    ),
    # Known provider key prefixes (OpenAI sk-..., Anthropic sk-ant-...,
    # Google AIza...)
    (
        re.compile(
            r"\b(sk-(?:proj-|ant-|svcacct-)?[A-Za-z0-9_\-]{16,}|"
            r"AIza[0-9A-Za-z_\-]{20,})\b"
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


def redact_url(raw_url: str) -> str:
    """Scrubs sensitive query parameters from URLs while preserving path/host."""
    parsed = urlsplit(raw_url)
    if not parsed.query:
        return redact_text(raw_url)

    scrubbed_params = [
        (k, REDACTED if k.lower() in SENSITIVE_QUERY_KEYS else v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
    ]
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode(scrubbed_params),
            parsed.fragment,
        )
    )


def redact_mapping(data: dict[str, Any]) -> dict[str, Any]:
    """Recursively redacts sensitive keys inside structured log extras or dicts."""
    cleaned: dict[str, Any] = {}
    for k, v in data.items():
        key_lower = str(k).lower()
        if key_lower in SENSITIVE_HEADER_NAMES or key_lower in {
            "apikey",
            "api_key",
            "secret",
            "password",
            "token",
        }:
            cleaned[k] = REDACTED
        elif isinstance(v, dict):
            cleaned[k] = redact_mapping(v)
        elif isinstance(v, str):
            cleaned[k] = redact_text(v)
        else:
            cleaned[k] = v
    return cleaned


# ---------------------------------------------------------------------------
# 2. Python Logging Filter (covers app logs, httpx, httpcore, tracebacks)
# ---------------------------------------------------------------------------


class SecretRedactingFilter(logging.Filter):
    """
    Sanitizes LogRecord messages, interpolation arguments, and formatted
    tracebacks before any handler writes them.

    Calls record.getMessage() first so httpx/httpcore interpolated args
    (e.g. full URLs with ?key=AIza...) are rendered into a single string,
    then scrubs secrets from the rendered output.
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
        # Format the message first so positional/dict args are rendered.
        rendered_message = record.getMessage()
        record.msg = redact_text(rendered_message)
        record.args = None

        # Scrub cached exception text if present; otherwise pre-format a
        # fresh exc_info so a later Formatter cannot emit it unredacted.
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        elif record.exc_info and record.exc_info[0] is not None:
            record.exc_text = redact_text(
                "".join(traceback.format_exception(*record.exc_info))
            )

        # Scrub structured extra attributes attached to the record
        for attr_name in list(record.__dict__.keys()):
            if attr_name in self._SKIP_ATTRS:
                continue
            val = getattr(record, attr_name)
            if isinstance(val, str):
                setattr(record, attr_name, redact_text(val))
            elif isinstance(val, dict):
                setattr(record, attr_name, redact_mapping(val))

        return True


def configure_redacted_logging(level: int = logging.INFO) -> None:
    """
    Attaches SecretRedactingFilter to all root handlers and quiets noisy
    wire-level loggers unless explicitly needed.
    """
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not root_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
        )
        root_logger.addHandler(handler)

    redactor = SecretRedactingFilter()
    for h in root_logger.handlers:
        h.addFilter(redactor)

    # Prevent httpcore from dumping raw wire frames at DEBUG level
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
        safe_headers = {
            k: (REDACTED if k.lower() in SENSITIVE_HEADER_NAMES else v)
            for k, v in request.headers.items()
        }

        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            audit_logger.exception(
                "HTTP %s %s failed after %sms headers=%s",
                request.method,
                safe_url,
                duration_ms,
                safe_headers,
            )
            raise

        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        audit_logger.info(
            "HTTP %s %s -> %s (%sms)",
            request.method,
            safe_url,
            response.status_code,
            duration_ms,
        )
        return response


def install_logging_security(app: FastAPI) -> None:
    """Call once during FastAPI startup in app/server.py.

    Wires SecretRedactingFilter into root logging and adds RedactedAuditMiddleware
    so Uvicorn, FastAPI, httpx, and httpcore all inherit secret redaction.
    """
    configure_redacted_logging()
    app.add_middleware(RedactedAuditMiddleware)

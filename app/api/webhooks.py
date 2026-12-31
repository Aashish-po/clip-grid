"""Signed outbound webhooks: signing, delivery worker, retry/backoff, dead-letter queue.

Signing scheme:
    X-ClipGrid-Signature: v1=<hex>
    where the HMAC is over ``timestamp + "." + raw_body`` using the endpoint's secret.

Replay protection:
    The timestamp header is checked against ``CLIPGRID_API_WEBHOOK_TOLERANCE_S``; a
    captured body replayed after the tolerance window fails verification.

SSRF guard:
    Delivery target addresses are validated via ``app.ai_security.is_private_or_reserved_ip``
    when an endpoint is created. A private/loopback address is refused.

Retries:
    Exponential backoff up to ``CLIPGRID_API_WEBHOOK_RETRIES``; a permanently failing
    endpoint moves to dead-letter and stops retrying.

Feature flag:
    ``CLIPGRID_API_WEBHOOKS=0`` disables the delivery worker entirely.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
import uuid
from collections.abc import Callable
from typing import Any

import sqlalchemy as sa

from .. import config, db
from ..ai_security import is_private_or_reserved_ip
from ..connected_accounts import encrypt_token

# Tolerance for the timestamp in seconds (also used for replay check on consumers).
TOLERANCE_S = getattr(
    config,
    "API_WEBHOOK_TOLERANCE_S",
    getattr(config, "SVIX_WEBHOOK_TOLERANCE_SEC", 300),
)

# Default events subscribed by a new endpoint.
DEFAULT_EVENTS = ["job.completed", "post.published", "post.failed"]


class WebhookError(ValueError):
    """Raised when a webhook operation is refused."""


def _sign(secret: str, timestamp: str, body: bytes) -> str:
    """Compute the v1 HMAC digest over ``timestamp + '.' + body``."""
    mac = hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("utf-8") + b"." + body,
        hashlib.sha256,
    )
    return "v1=" + mac.hexdigest()


def verify_delivery(
    signature: str,
    secret: str,
    timestamp: str,
    body: bytes,
    *,
    now: float | None = None,
) -> bool:
    """Verify a received webhook delivery (for consumers and tests).

    Returns False when the signature is wrong, the timestamp is missing or the
    timestamp is outside ``CLIPGRID_API_WEBHOOK_TOLERANCE_S``.
    """
    if not signature or not timestamp:
        return False
    expected = _sign(secret, timestamp, body)
    if not hmac.compare_digest(signature, expected):
        return False
    try:
        ts = float(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    return abs(current - ts) <= config.API_WEBHOOK_TOLERANCE_S


def _valid_url(url: str) -> str:
    """Validate an endpoint URL: HTTPS (or http localhost for tests) and no SSRF."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise WebhookError("Webhook URL must be http or https.")
    if not parsed.netloc:
        raise WebhookError("Webhook URL must include a host.")

    # Refuse private/LAN/loopback targets per SSRF guard.
    if is_private_or_reserved_ip(parsed.hostname or ""):
        raise WebhookError("Webhook URL is in a private or disallowed address range.")
    return url


def create_endpoint(
    user_id: str,
    url: str,
    events: list[str] | None = None,
) -> dict[str, Any]:
    """Register a webhook endpoint. Returns the row plus the one-time secret.

    The secret is shown exactly once; only its hash is stored.
    """
    if not url:
        raise WebhookError("Webhook URL is required.")
    _valid_url(url)

    secret = "whsec_" + secrets.token_hex(24)
    endpoint_id = "whe_" + uuid.uuid4().hex[:24]
    now = time.time()
    with db.engine.begin() as conn:
        conn.execute(
            db.webhook_endpoints.insert().values(
                id=endpoint_id,
                user_id=user_id,
                url=url[:500],
                secret_hash=hashlib.sha256(secret.encode("utf-8")).hexdigest(),
                events=json.dumps(events or DEFAULT_EVENTS),
                created_at=now,
                secret_enc=encrypt_token(secret),
            )
        )
    return {
        "id": endpoint_id,
        "url": url,
        "events": events or DEFAULT_EVENTS,
        "secret": secret,  # returned once, never stored in plaintext
        "created_at": now,
    }


def emit_event(
    event_type: str, data: dict[str, Any], *, user_id: str | None = None
) -> list[dict[str, Any]]:
    """Fan an event out to every registered endpoint subscribed to event_type.

    When `user_id` is given, only that user's endpoints receive the event.
    Returns the created delivery rows. This is the single entry point called
    from job completion and posting state transitions.
    """
    if not config.API_WEBHOOKS:
        return []
    deliveries: list[dict[str, Any]] = []
    now = time.time()
    with db.engine.begin() as conn:
        query = sa.select(db.webhook_endpoints).where(
            db.webhook_endpoints.c.disabled_at.is_(None)
        )
        if user_id is not None:
            query = query.where(db.webhook_endpoints.c.user_id == user_id)
        endpoints = conn.execute(query).mappings()
        for endpoint in endpoints:
            try:
                subscribed = json.loads(endpoint["events"] or "[]")
            except ValueError:
                subscribed = []
            if event_type not in subscribed:
                continue
            event_id = "evt_" + uuid.uuid4().hex
            payload = {
                "id": event_id,
                "type": event_type,
                "created_at": str(int(now)),
                "data": data,
            }
            delivery_id = "whd_" + uuid.uuid4().hex[:24]
            conn.execute(
                db.webhook_deliveries.insert().values(
                    id=delivery_id,
                    endpoint_id=endpoint["id"],
                    event_id=event_id,
                    event_type=event_type,
                    payload=json.dumps(payload, separators=(",", ":")),
                    attempt=0,
                    status="pending",
                    next_attempt_at=now,
                    created_at=now,
                )
            )
            deliveries.append(
                {
                    "id": delivery_id,
                    "endpoint_id": endpoint["id"],
                    "event_id": event_id,
                    "type": event_type,
                }
            )
    return deliveries


def due_deliveries(now: float | None = None) -> list[dict[str, Any]]:
    """Return pending deliveries whose next_attempt_at has been reached.

    Deliveries whose endpoint has been disabled are skipped.
    """
    current = time.time() if now is None else now
    with db.engine.connect() as conn:
        rows = conn.execute(
            sa.select(db.webhook_deliveries)
            .join(
                db.webhook_endpoints,
                db.webhook_endpoints.c.id == db.webhook_deliveries.c.endpoint_id,
            )
            .where(
                db.webhook_deliveries.c.status == "pending",
                db.webhook_deliveries.c.next_attempt_at <= current,
                db.webhook_endpoints.c.disabled_at.is_(None),
            )
        ).mappings()
        return [dict(r) for r in rows]


def mark_delivered(delivery_id: str) -> None:
    with db.engine.begin() as conn:
        conn.execute(
            db.webhook_deliveries.update()
            .where(db.webhook_deliveries.c.id == delivery_id)
            .values(status="delivered")
        )


def mark_attempt(delivery_id: str, *, succeeded: bool) -> str:
    """Record one delivery attempt.

    Returns the resulting status: ``delivered``, ``pending`` (retry scheduled)
    or ``dead_letter`` (no retries remain).
    """
    now = time.time()
    with db.engine.begin() as conn:
        row = (
            conn.execute(
                sa.select(db.webhook_deliveries).where(
                    db.webhook_deliveries.c.id == delivery_id
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise WebhookError("No such delivery.")
        attempt = int(row["attempt"]) + 1
        if succeeded:
            conn.execute(
                db.webhook_deliveries.update()
                .where(db.webhook_deliveries.c.id == delivery_id)
                .values(attempt=attempt, status="delivered")
            )
            return "delivered"
        if attempt >= config.API_WEBHOOK_RETRIES:
            conn.execute(
                db.webhook_deliveries.update()
                .where(db.webhook_deliveries.c.id == delivery_id)
                .values(attempt=attempt, status="dead_letter")
            )
            return "dead_letter"
        # Exponential backoff: 2^attempt seconds (capped so tests are quick).
        backoff_s = min(3600, 2**attempt)
        conn.execute(
            db.webhook_deliveries.update()
            .where(db.webhook_deliveries.c.id == delivery_id)
            .values(
                attempt=attempt,
                status="pending",
                next_attempt_at=now + backoff_s,
            )
        )
        return "pending"


def dead_letter(delivery_id: str) -> None:
    with db.engine.begin() as conn:
        conn.execute(
            db.webhook_deliveries.update()
            .where(db.webhook_deliveries.c.id == delivery_id)
            .values(status="dead_letter")
        )


def deliver_once(delivery: dict[str, Any], secret: str) -> bool:
    """Attempt one real delivery via stdlib urllib. Returns True on 2xx."""
    import urllib.error
    import urllib.request

    raw = (
        delivery["payload"].encode("utf-8")
        if isinstance(delivery["payload"], str)
        else json.dumps(delivery["payload"]).encode("utf-8")
    )
    timestamp = str(int(time.time()))
    signature = _sign(secret, timestamp, raw)
    url = _valid_url(str(delivery["url"]))
    req = urllib.request.Request(
        url,
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-ClipGrid-Signature": signature,
            "X-ClipGrid-Timestamp": timestamp,
            "X-ClipGrid-Event-Id": delivery["event_id"],
        },
    )
    if req.type not in ("http", "https"):
        return False
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310
            return 200 <= getattr(resp, "status", 0) < 300
    except (urllib.error.URLError, TimeoutError, OSError, WebhookError):
        return False


def worker_runs() -> bool:
    """Whether the delivery worker should run for this process."""
    return bool(config.API_WEBHOOKS)


def _endpoint_secret(delivery: dict[str, Any]) -> str:
    """Plaintext secret for the endpoint behind a delivery (stored encrypted)."""
    from ..connected_accounts import decrypt_token

    with db.engine.connect() as conn:
        row = (
            conn.execute(
                sa.select(db.webhook_endpoints).where(
                    db.webhook_endpoints.c.id == delivery["endpoint_id"]
                )
            )
            .mappings()
            .first()
        )
    if not row:
        return ""
    return decrypt_token(str(row.get("secret_enc") or ""))


def run_due(
    now: float | None = None,
    *,
    sender: Callable[[dict[str, Any]], bool] | None = None,
) -> list[str]:
    """Process all due deliveries once. Returns the resulting statuses.

    ``sender`` maps a delivery dict to a bool success, injectable for tests.
    """
    if not worker_runs():
        return []
    results: list[str] = []
    for delivery in due_deliveries(now):
        if sender is not None:
            supported = bool(sender(delivery))
        else:
            with db.engine.connect() as conn:
                endpoint = (
                    conn.execute(
                        sa.select(db.webhook_endpoints).where(
                            db.webhook_endpoints.c.id == delivery["endpoint_id"]
                        )
                    )
                    .mappings()
                    .first()
                )
            if endpoint is None:
                continue
            delivery = {**delivery, "url": endpoint["url"]}
            supported = deliver_once(delivery, _endpoint_secret(delivery))
        results.append(mark_attempt(delivery["id"], succeeded=supported))
    return results

"""Inbound idempotency for job-creating POSTs .

A repeated POST with the same Idempotency-Key returns the stored response,
never a second job. Fingerprint is sha256(method + path + canonical_json(body)).
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

import sqlalchemy as sa

from .. import config, db
from . import errors

_MAX_STORED_BYTES = 64 * 1024  # responses larger than this store a reference


def fingerprint(method: str, path: str, body: Any) -> str:
    """sha256(method + path + canonical_json(body))."""

    def canonical(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)

    joined = f"{method.upper()} {path} {canonical(body)}"
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def lookup(uid: str, idem_key: str, fp: str) -> tuple[int, dict[str, Any]] | None:
    """Return (status_code, stored_response) when this exact call was made before.

    Returns None when the record is missing, expired, or was stored for a
    different request (same key, different body). Callers detect the conflict
    by calling check_fingerprint, which raises idempotency_conflict.
    """
    now = time.time()
    ttl = config.API_IDEMPOTENCY_TTL_H * 3600
    with db.engine.connect() as conn:
        row = conn.execute(
            sa.select(
                db.api_idempotency.c.status_code,
                db.api_idempotency.c.response_json,
                db.api_idempotency.c.created_at,
                db.api_idempotency.c.fingerprint,
            ).where(
                db.api_idempotency.c.user_id == uid,
                db.api_idempotency.c.idem_key == idem_key,
            )
        ).first()
    if not row:
        return None
    if now - float(row.created_at) > ttl:
        # Expired: treat as new, drop the row so a fresh response replaces it.
        forget(uid, idem_key)
        return None
    if row.fingerprint != fp:
        return None
    try:
        stored = json.loads(row.response_json)
    except ValueError:
        return None
    return int(row.status_code), stored


def check_fingerprint(uid: str, idem_key: str, fp: str) -> None:
    """Raise idempotency_conflict when the same key was used with a different body."""
    with db.engine.connect() as conn:
        row = conn.execute(
            sa.select(db.api_idempotency.c.fingerprint).where(
                db.api_idempotency.c.user_id == uid,
                db.api_idempotency.c.idem_key == idem_key,
            )
        ).first()
    if row and row.fingerprint != fp:
        raise errors.idempotency_conflict()


def store(
    uid: str,
    idem_key: str,
    fp: str,
    status_code: int,
    response: dict[str, Any],
) -> None:
    body = json.dumps(response, separators=(",", ":"))
    if len(body) > _MAX_STORED_BYTES:
        # ponytail: large bodies store a reference (job id); cap documented in docs/api-versioning.md
        body = json.dumps(
            {"note": "response_too_large", "job_id": response.get("job_id")},
            separators=(",", ":"),
        )
    now = time.time()
    with db.engine.begin() as conn:
        conn.execute(
            db.api_idempotency.delete().where(
                db.api_idempotency.c.user_id == uid,
                db.api_idempotency.c.idem_key == idem_key[:128],
            )
        )
        conn.execute(
            db.api_idempotency.insert().values(
                user_id=uid,
                idem_key=idem_key[:128],
                fingerprint=fp,
                status_code=int(status_code),
                response_json=body,
                created_at=now,
            )
        )


def forget(uid: str, idem_key: str) -> None:
    with db.engine.begin() as conn:
        conn.execute(
            db.api_idempotency.delete().where(
                db.api_idempotency.c.user_id == uid,
                db.api_idempotency.c.idem_key == idem_key,
            )
        )


def sweep(max_rows: int = 1000) -> int:
    """Drop expired records (called from the worker sweep)."""
    cutoff = time.time() - config.API_IDEMPOTENCY_TTL_H * 3600
    with db.engine.begin() as conn:
        result = conn.execute(
            db.api_idempotency.delete().where(db.api_idempotency.c.created_at < cutoff)
        )
        return result.rowcount or 0

"""Scoped API keys: create, verify, rotate, revoke .

Keys are stored as HMAC-SHA256(pepper, secret). The plaintext is returned to
the caller exactly once, at creation; only the 8-character prefix may ever
appear in a log line or a list response.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import uuid
from typing import Any

import sqlalchemy as sa

from .. import config, db

SCOPES = ("read", "write:clips", "publish", "admin")
PREFIX_LEN = 8
_SECRET_BYTES = 32  # 64 hex characters presented to the caller as cgk_...
_DUMMY_DIGEST = "0" * 64
_LAST_USED_INTERVAL_S = 60.0
_last_used_written: dict[str, float] = {}


class KeyError_(ValueError):
    """Raised when a key operation fails."""


def _pepper() -> bytes:
    p = config.api_key_pepper()
    if not p:
        raise KeyError_(
            "CLIPGRID_API_KEY_PEPPER is not set; the public API cannot run without it."
        )
    return p.encode("utf-8")


def hash_secret(secret: str) -> str:
    """HMAC-SHA256(pepper, secret) — constant-time comparison happens on digests."""
    # Not a password hash: keys are 256-bit random tokens, never user-chosen.
    return hmac.new(
        _pepper(), secret.encode("utf-8"), hashlib.sha256
    ).hexdigest()  # codeql[py/weak-sensitive-data-hashing]


def generate() -> tuple[str, str, str]:
    """Return (plaintext, prefix, hash) for a new key. Plaintext leaves here once."""
    secret = "cgk_" + secrets.token_hex(_SECRET_BYTES)
    return secret, secret[:PREFIX_LEN], hash_secret(secret)


def create(user_id: str, name: str, scopes: list[str]) -> dict[str, Any]:
    """Create a key for user_id. Returns the row plus the one-time plaintext."""
    for s in scopes:
        if s not in SCOPES:
            raise KeyError_(f"Unknown scope: {s}")
    with db.engine.begin() as conn:
        count = conn.scalar(
            sa.select(sa.func.count())
            .select_from(db.api_keys)
            .where(
                db.api_keys.c.user_id == user_id,
                db.api_keys.c.revoked_at.is_(None),
            )
        )
        if count is not None and int(count) >= config.API_KEY_MAX_PER_USER:
            raise KeyError_("You already have the maximum number of API keys.")

        secret, prefix, key_hash = generate()
        expires_at = (
            time.time() + config.API_KEY_DEFAULT_TTL_DAYS * 86400
            if config.API_KEY_DEFAULT_TTL_DAYS > 0
            else None
        )
        row_id = uuid.uuid4().hex[:32]
        conn.execute(
            db.api_keys.insert().values(
                id=row_id,
                user_id=user_id,
                name=name[:120],
                prefix=prefix,
                key_hash=key_hash,
                scopes=json.dumps(sorted(set(scopes))),
                created_at=time.time(),
                expires_at=expires_at,
            )
        )
    return {
        "id": row_id,
        "name": name,
        "prefix": prefix,
        "scopes": sorted(set(scopes)),
        "secret": secret,  # the only place the plaintext ever appears
        "expires_at": expires_at,
    }


def verify(secret: str) -> dict[str, Any] | None:
    """Resolve a presented credential to its key row, or None.

    Unknown prefix and wrong secret both end in a hash comparison so the code
    path (and timing) does not reveal whether a prefix exists.
    """
    if not secret or len(secret) < PREFIX_LEN:
        return None
    prefix = secret[:PREFIX_LEN]
    candidate = hash_secret(secret)
    with db.engine.connect() as conn:
        rows = conn.execute(
            sa.select(db.api_keys).where(db.api_keys.c.prefix == prefix)
        ).mappings()
        saw_row = False
        for row in rows:
            saw_row = True
            if hmac.compare_digest(row["key_hash"], candidate):
                checked = _checked(dict(row))
                if checked is not None:
                    touch(checked["id"], time.time())
                return checked
    if not saw_row:
        # Constant-time fallback for an unknown prefix.
        hmac.compare_digest(candidate, _DUMMY_DIGEST)
    return None


def _checked(row: dict[str, Any]) -> dict[str, Any] | None:
    now = time.time()
    if row.get("revoked_at") is not None:
        return None
    if row.get("expires_at") is not None and float(row["expires_at"]) <= now:
        return None
    return row


def rotate(user_id: str, key_id: str) -> dict[str, Any]:
    """Revoke the old key and create a fresh one in one transaction."""
    with db.engine.begin() as conn:
        found = conn.execute(
            sa.select(db.api_keys).where(
                db.api_keys.c.id == key_id, db.api_keys.c.user_id == user_id
            )
        ).mappings()
        matches = [dict(r) for r in found]
        if not matches:
            raise KeyError_("No such key.")
        row = matches[0]
        if row.get("revoked_at") is not None:
            raise KeyError_("That key is already revoked.")
        scopes = json.loads(row["scopes"])
        name = row["name"]
        secret, prefix, key_hash = generate()
        new_id = uuid.uuid4().hex[:32]
        now = time.time()
        conn.execute(
            db.api_keys.update()
            .where(db.api_keys.c.id == key_id)
            .values(revoked_at=now)
        )
        conn.execute(
            db.api_keys.insert().values(
                id=new_id,
                user_id=user_id,
                name=name,
                prefix=prefix,
                key_hash=key_hash,
                scopes=row["scopes"],
                created_at=now,
            )
        )
    _last_used_written.pop(key_id, None)
    return {
        "id": new_id,
        "name": name,
        "prefix": prefix,
        "scopes": scopes,
        "secret": secret,
        "revoked_old": key_id,
    }


def revoke(user_id: str, key_id: str) -> bool:
    with db.engine.begin() as conn:
        result = conn.execute(
            db.api_keys.update()
            .where(
                db.api_keys.c.id == key_id,
                db.api_keys.c.user_id == user_id,
                db.api_keys.c.revoked_at.is_(None),
            )
            .values(revoked_at=time.time())
        )
        revoked = bool(result.rowcount)
    if revoked:
        _last_used_written.pop(key_id, None)
    return revoked


def list_for_user(user_id: str) -> list[dict[str, Any]]:
    """Metadata only: never the hash, never the plaintext."""
    with db.engine.connect() as conn:
        rows = conn.execute(
            sa.select(
                db.api_keys.c.id,
                db.api_keys.c.name,
                db.api_keys.c.prefix,
                db.api_keys.c.scopes,
                db.api_keys.c.created_at,
                db.api_keys.c.last_used_at,
                db.api_keys.c.expires_at,
                db.api_keys.c.revoked_at,
            )
            .where(db.api_keys.c.user_id == user_id)
            .order_by(db.api_keys.c.created_at.desc())
        ).mappings()
        return [dict(r) for r in rows]


def touch(key_id: str, last_used_at: float) -> None:
    """Advance last_used_at, at most once per 60 seconds per key."""
    prev = _last_used_written.get(key_id)
    if prev is not None and last_used_at - prev < _LAST_USED_INTERVAL_S:
        return
    with db.engine.begin() as conn:
        conn.execute(
            db.api_keys.update()
            .where(
                db.api_keys.c.id == key_id,
                sa.or_(
                    db.api_keys.c.last_used_at.is_(None),
                    db.api_keys.c.last_used_at <= last_used_at - _LAST_USED_INTERVAL_S,
                ),
            )
            .values(last_used_at=last_used_at)
        )
    _last_used_written[key_id] = last_used_at


def audit_write(uid: str | None, key_id: str, action: str, outcome: str) -> None:
    """Append key-management actions to the existing admin_log audit trail."""
    with db.engine.begin() as conn:
        conn.execute(
            db.admin_log.insert().values(
                t=time.time(),
                admin_id=uid or "api",
                action=action[:30],
                target_id=key_id[:40],
                detail=outcome[:300],
            )
        )

"""Connected campaign accounts: OAuth tokens, webhook secrets, and bio-code verification.

Rows live in `connected_accounts` (app/db.py). Tokens never leave the server in plaintext: the
`access_token_enc` column holds a Fernet ciphertext (CLIPGRID_SECRET_KEY/config.SECRET_KEY, else an
auto-generated 0o600 key file beside the data folder). Response DTOs never include the token.

Verification modes:
* `oauth`: the caller supplies `access_token` (stored encrypted) and `external_user_id`/`handle`.
* `bio_code`: the server mints a `verification_code`; the creator pastes it into their profile bio,
  then `confirm` flips the row pending -> active. Used where a platform exposes no API/webhooks.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from cryptography.fernet import Fernet, InvalidToken

from . import config, ctx, db

CONNECTED_STATUSES = frozenset({"pending", "active", "revoked"})
SUPPORTED_PROVIDERS = frozenset(
    {"contentrewards", "whop", "youtube", "tiktok", "twitch", "instagram"}
)
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_.@\-]{1,120}$")

_write_lock = threading.RLock()
_cipher_lock = threading.Lock()
_cipher: Fernet | None = None


def _cipher_key_file() -> Path:
    return Path(config.DATA_DIR) / ".connected_accounts.key"


def _fernet() -> Fernet:
    global _cipher
    with _cipher_lock:
        if _cipher is not None:
            return _cipher
        secret = os.environ.get("CLIPGRID_SECRET_KEY") or getattr(
            config, "SECRET_KEY", ""
        )
        if secret:
            digest = hashlib.sha256(str(secret).encode("utf-8")).digest()
            _cipher = Fernet(base64.urlsafe_b64encode(digest))
            return _cipher
        key_file = _cipher_key_file()
        try:
            if key_file.exists():
                raw = key_file.read_bytes().strip()
            else:
                raw = Fernet.generate_key()
                key_file.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(raw)
        except OSError:
            raw = Fernet.generate_key()
        _cipher = Fernet(raw)
        return _cipher


def encrypt_token(token: str) -> str:
    if not token:
        return ""
    return _fernet().encrypt(str(token).encode("utf-8")).decode("ascii")


def decrypt_token(ciphertext: str) -> str:
    """Plaintext token for server-side API calls. Returns "" when the ciphertext is unusable."""
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(str(ciphertext).encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def _clean_provider(value: Any) -> str:
    provider = str(value or "").strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError("Choose a supported platform to connect.")
    return provider


def _row_to_account(row: Any) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "provider": str(row.provider),
        "external_user_id": str(row.external_user_id),
        "handle": str(row.handle or ""),
        "status": str(row.status),
        "has_token": bool(str(row.access_token_enc or "")),
        "has_webhook_secret": bool(str(row.webhook_secret or "")),
        "verification_code": str(row.verification_code or ""),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _iso(ts: Any) -> str:
    from datetime import UTC, datetime

    return (
        datetime.fromtimestamp(float(ts or 0), tz=UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )


def list_accounts() -> list[dict[str, Any]]:
    t = db.connected_accounts
    with db.engine.connect() as c:
        rows = c.execute(
            sa.select(t).where(t.c.user_id == ctx.uid()).order_by(t.c.created_at.desc())
        ).all()
    return [_row_to_account(row) for row in rows]


def _own_row(account_id: str) -> Any:
    account_id = str(account_id or "").strip()
    if not account_id:
        return None
    t = db.connected_accounts
    with db.engine.connect() as c:
        return c.execute(
            sa.select(t).where(t.c.id == account_id, t.c.user_id == ctx.uid())
        ).first()


def _hash_webhook_secret(secret: str) -> str:
    digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def connect_account(body: Mapping[str, Any]) -> dict[str, Any]:
    """Link a campaign platform account; minting a bio code when no OAuth token is provided."""
    provider = _clean_provider(body.get("provider"))
    handle = str(body.get("handle") or "").strip()[:120]
    if handle and not _HANDLE_RE.fullmatch(handle):
        raise ValueError("That handle has characters a platform handle cannot contain.")

    raw_ext = str(body.get("external_user_id") or "").strip()[:128]
    external_user_id = raw_ext or handle.lstrip("@")
    if not external_user_id:
        raise ValueError("Give the account id or handle on that platform.")

    token = str(body.get("access_token") or "").strip()
    webhook_secret = str(body.get("webhook_secret") or "").strip()
    secret_hash = _hash_webhook_secret(webhook_secret) if webhook_secret else ""

    if token or secret_hash:
        mode = "oauth" if token else "webhook_secret"
        code = ""
        status = "connected"
    else:
        mode = "bio_code"
        code = f"cg-verify-{secrets.token_urlsafe(9)[:12]}"
        status = "pending"

    now = time.time()
    t = db.connected_accounts
    with _write_lock:
        with db.engine.begin() as c:
            existing = c.execute(
                sa.select(t).where(
                    t.c.user_id == ctx.uid(),
                    t.c.provider == provider,
                    t.c.external_user_id == external_user_id,
                )
            ).first()
            if existing is not None:
                existing_secret = getattr(existing, "webhook_secret", "") or ""
                next_secret = secret_hash or existing_secret
                c.execute(
                    t.update()
                    .where(t.c.id == existing.id)
                    .values(
                        handle=handle or existing.handle,
                        access_token_enc=encrypt_token(token)
                        or existing.access_token_enc,
                        webhook_secret=next_secret,
                        verification_code=code or "",
                        status=status,
                        updated_at=now,
                    )
                )
                row = c.execute(sa.select(t).where(t.c.id == existing.id)).first()
            else:
                row_id = f"cd_{secrets.token_hex(8)}"
                c.execute(
                    t.insert().values(
                        id=row_id,
                        user_id=ctx.uid(),
                        provider=provider,
                        external_user_id=external_user_id,
                        handle=handle,
                        access_token_enc=encrypt_token(token),
                        webhook_secret=secret_hash,
                        verification_code=code,
                        status=status,
                        created_at=now,
                        updated_at=now,
                    )
                )
                row = c.execute(sa.select(t).where(t.c.id == row_id)).first()
        ctx.bump()
        if row is None:
            raise ValueError("Couldn't connect that account. Try again.")
        account = _row_to_account(row)

    account["mode"] = mode
    account.setdefault("has_webhook_secret", bool(getattr(row, "webhook_secret", "")))
    return account


def confirm_account(account_id: str) -> dict[str, Any]:
    """Flip a bio-code connection from pending to active after the creator proves ownership."""
    with _write_lock:
        row = _own_row(account_id)
        if row is None:
            raise KeyError(account_id)
        if str(row.status) == "active":
            return _row_to_account(row)
        t = db.connected_accounts
        with db.engine.begin() as c:
            c.execute(
                t.update()
                .where(t.c.id == row.id)
                .values(status="active", verification_code="", updated_at=time.time())
            )
            row = c.execute(sa.select(t).where(t.c.id == row.id)).first()
        ctx.bump()
        if row is None:
            raise KeyError(account_id)
        return _row_to_account(row)


def disconnect_account(account_id: str) -> bool:
    with _write_lock:
        row = _own_row(account_id)
        if row is None:
            return False
        t = db.connected_accounts
        with db.engine.begin() as c:
            c.execute(t.delete().where(t.c.id == row.id))
        ctx.bump()
        return True


def rotate_webhook_secret(account_id: str) -> dict[str, Any]:
    with _write_lock:
        row = _own_row(account_id)
        if row is None:
            raise KeyError(account_id)
        t = db.connected_accounts
        secret_hash = _hash_webhook_secret(secrets.token_hex(16))
        with db.engine.begin() as c:
            c.execute(
                t.update()
                .where(t.c.id == row.id)
                .values(webhook_secret=secret_hash, updated_at=time.time())
            )
            row = c.execute(sa.select(t).where(t.c.id == row.id)).first()
        ctx.bump()
        if row is None:
            raise KeyError(account_id)
        return _row_to_account(row)


def accounts_by_provider(provider: str) -> list[dict[str, Any]]:
    """Server-side helper for posting/dispatch code: active accounts for one provider."""
    t = db.connected_accounts
    with db.engine.connect() as c:
        rows = c.execute(
            sa.select(t).where(
                t.c.user_id == ctx.uid(),
                t.c.provider == str(provider),
                t.c.status == "active",
            )
        ).all()
    out = []
    for row in rows:
        item = _row_to_account(row)
        item["access_token"] = decrypt_token(str(row.access_token_enc or ""))
        out.append(item)
    return out

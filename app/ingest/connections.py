"""CRUD for ingest_connections rows (DS-07).

Separate from publish accounts.json and campaign connected_accounts: these hold
provider tokens used only for ingestion. Tokens are Fernet-encrypted with the
same cipher as connected_accounts (CLIPGRID_SECRET_KEY or the key file).
"""

from __future__ import annotations

import secrets
import time
from typing import Any

import sqlalchemy as sa

from app import ctx, db
from app.connected_accounts import decrypt_token, encrypt_token
from app.ingest.base import SourceAuthError


def _row_to_public(row: Any) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "provider": str(row.provider),
        "external_user_id": str(row.external_user_id),
        "handle": str(row.handle or ""),
        "scopes": str(row.scopes or "[]"),
        "status": str(row.status),
        "created_at": float(row.created_at or 0),
        "updated_at": float(row.updated_at or 0),
        "has_token": bool(str(row.access_token_enc or "")),
    }


def list_connections(provider: str | None = None) -> list[dict[str, Any]]:
    t = db.ingest_connections
    stmt = sa.select(t).where(t.c.user_id == ctx.uid()).order_by(t.c.created_at.desc())
    if provider:
        stmt = stmt.where(t.c.provider == str(provider).strip().lower())
    with db.engine.connect() as c:
        rows = c.execute(stmt).all()
    return [_row_to_public(r) for r in rows]


def create_connection(
    provider: str,
    external_user_id: str,
    *,
    handle: str = "",
    access_token: str = "",
    refresh_token: str = "",
    scopes: str = "[]",
    status: str = "active",
) -> dict[str, Any]:
    provider = str(provider or "").strip().lower()
    external_user_id = str(external_user_id or "").strip()
    if not provider or not external_user_id:
        raise ValueError("Provider and external_user_id are required.")
    now = time.time()
    t = db.ingest_connections
    with db.engine.begin() as c:
        existing = c.execute(
            sa.select(t).where(
                t.c.user_id == ctx.uid(),
                t.c.provider == provider,
                t.c.external_user_id == external_user_id,
            )
        ).first()
        if existing is not None:
            values = {
                "access_token_enc": encrypt_token(access_token)
                if access_token
                else str(existing.access_token_enc or ""),
                "refresh_token_enc": encrypt_token(refresh_token)
                if refresh_token
                else str(existing.refresh_token_enc or ""),
                "scopes": scopes,
                "handle": handle or str(existing.handle or ""),
                "status": status,
                "updated_at": now,
            }
            c.execute(t.update().where(t.c.id == existing.id).values(**values))
            row_id = str(existing.id)
        else:
            row_id = secrets.token_urlsafe(12)[:40]
            c.execute(
                t.insert().values(
                    id=row_id,
                    user_id=ctx.uid(),
                    provider=provider,
                    external_user_id=external_user_id,
                    handle=handle,
                    access_token_enc=encrypt_token(access_token)
                    if access_token
                    else "",
                    refresh_token_enc=encrypt_token(refresh_token)
                    if refresh_token
                    else "",
                    scopes=scopes,
                    status=status,
                    created_at=now,
                    updated_at=now,
                )
            )
    ctx.bump()
    with db.engine.connect() as c:
        row = c.execute(sa.select(t).where(t.c.id == row_id)).first()
    return _row_to_public(row)


def get_connection(connection_id: str) -> dict[str, Any] | None:
    t = db.ingest_connections
    with db.engine.connect() as c:
        row = c.execute(
            sa.select(t).where(t.c.id == str(connection_id), t.c.user_id == ctx.uid())
        ).first()
    return _row_to_public(row) if row else None


def connection_token(connection_id: str, expected_provider: str | None = None) -> str:
    """Decrypted access token for a connection; raises SourceAuthError when unusable."""
    t = db.ingest_connections
    with db.engine.connect() as c:
        row = c.execute(
            sa.select(t).where(t.c.id == str(connection_id), t.c.user_id == ctx.uid())
        ).first()
    if row is None:
        raise SourceAuthError("Connection not found for this source.")
    if expected_provider is not None:
        want = str(expected_provider).strip().lower()
        actual = str(getattr(row, "provider", "") or "").strip().lower()
        if want and actual and actual != want:
            raise SourceAuthError(
                "The selected connection does not match this source type."
            )
    if str(row.status or "active").lower() not in ("active", "connected"):
        raise SourceAuthError("The connected source account is no longer active.")
    enc = str(row.access_token_enc or "")
    token = decrypt_token(enc) if enc else ""
    if not token:
        raise SourceAuthError(
            "The connected source account has no usable access token; reconnect it."
        )
    return token


def update_connection(
    connection_id: str,
    *,
    access_token: str | None = None,
    refresh_token: str | None = None,
    scopes: str | None = None,
    status: str | None = None,
    handle: str | None = None,
) -> dict[str, Any]:
    values: dict[str, Any] = {"updated_at": time.time()}
    if access_token is not None:
        values["access_token_enc"] = encrypt_token(access_token)
    if refresh_token is not None:
        values["refresh_token_enc"] = encrypt_token(refresh_token)
    if scopes is not None:
        values["scopes"] = scopes
    if status is not None:
        values["status"] = status
    if handle is not None:
        values["handle"] = handle
    t = db.ingest_connections
    with db.engine.begin() as c:
        res = c.execute(
            t.update()
            .where(t.c.id == str(connection_id), t.c.user_id == ctx.uid())
            .values(**values)
        )
        if res.rowcount == 0:
            raise ValueError("Connection not found.")
    ctx.bump()
    got = get_connection(connection_id)
    return got or {}


def delete_connection(connection_id: str) -> bool:
    t = db.ingest_connections
    with db.engine.begin() as c:
        res = c.execute(
            t.delete().where(t.c.id == str(connection_id), t.c.user_id == ctx.uid())
        )
    deleted = res.rowcount > 0
    if deleted:
        ctx.bump()
    return deleted


__all__ = [
    "connection_token",
    "create_connection",
    "delete_connection",
    "get_connection",
    "list_connections",
    "update_connection",
]

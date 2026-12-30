"""v1 API key management (admin scope).

Keys are returned in plaintext exactly once at creation; no route can read
a secret back afterwards.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ...api import errors
from ...api import keys as api_keys
from ...api.v1.common import AdminPrincipal
from .schemas import KeyCreatedOut, KeyCreateIn, KeyOut

router = APIRouter(prefix="/keys", tags=["public_api"])


@router.get("", response_model=list[KeyOut])
async def list_keys(p: AdminPrincipal) -> list[dict[str, Any]]:
    """List this user's API keys (no secret material)."""
    return api_keys.list_for_user(p.user_id)


@router.post("", response_model=KeyCreatedOut, status_code=201)
async def create_key(p: AdminPrincipal, body: KeyCreateIn) -> dict[str, Any]:
    """Create a key. The plaintext secret is returned only in this response."""
    try:
        return api_keys.create(p.user_id, body.name, list(body.scopes))
    except api_keys.KeyError_ as exc:
        raise errors.invalid_request(str(exc), "scopes") from exc


@router.post("/{key_id}/rotate", response_model=KeyCreatedOut)
async def rotate_key(p: AdminPrincipal, key_id: str) -> dict[str, Any]:
    """Rotate: issue a new key and revoke the old one."""
    try:
        return api_keys.rotate(p.user_id, key_id)
    except api_keys.KeyError_ as exc:
        raise errors.ApiError(404, "not_found", str(exc)) from exc


@router.delete("/{key_id}")
async def revoke_key(p: AdminPrincipal, key_id: str) -> dict[str, bool]:
    """Revoke a key immediately."""
    if not api_keys.revoke(p.user_id, key_id):
        raise errors.ApiError(404, "not_found", "No such key.")
    return {"ok": True}

"""v1 webhook endpoint management (admin scope)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ...api import errors
from ...api import webhooks as api_webhooks
from ...api.v1.common import AdminPrincipal
from .schemas import WebhookListOut, WebhookOut

router = APIRouter(prefix="/webhooks", tags=["public_api"])


class WebhookCreateIn(BaseModel):
    url: str = Field(..., min_length=5, max_length=500)
    events: list[str] | None = None


@router.get("")
async def list_webhooks(p: AdminPrincipal) -> WebhookListOut:
    """List this user's webhook endpoints (no secrets)."""
    import json

    import sqlalchemy as sa

    from ... import db

    with db.engine.connect() as conn:
        rows = conn.execute(
            sa.select(db.webhook_endpoints).where(
                db.webhook_endpoints.c.user_id == p.user_id
            )
        ).mappings()
        out = [
            WebhookOut(
                id=r["id"],
                url=r["url"],
                events=json.loads(r["events"] or "[]"),
                created_at=r["created_at"],
                disabled_at=r["disabled_at"],
            )
            for r in rows
        ]
    return WebhookListOut(webhooks=out, total=len(out))


@router.post("", status_code=201)
async def create_webhook(p: AdminPrincipal, body: WebhookCreateIn) -> dict[str, Any]:
    """Register a webhook endpoint. The signing secret is shown once."""
    try:
        return api_webhooks.create_endpoint(p.user_id, body.url, body.events)
    except api_webhooks.WebhookError as exc:
        raise errors.invalid_request(str(exc), "url") from exc


@router.delete("/{endpoint_id}")
async def delete_webhook(p: AdminPrincipal, endpoint_id: str) -> dict[str, bool]:
    """Disable a webhook endpoint."""

    from ... import db

    with db.engine.begin() as conn:
        result = conn.execute(
            db.webhook_endpoints.update()
            .where(
                db.webhook_endpoints.c.id == endpoint_id,
                db.webhook_endpoints.c.user_id == p.user_id,
            )
            .values(disabled_at=__import__("time").time())
        )
    if not result.rowcount:
        raise errors.ApiError(404, "not_found", "No such webhook endpoint.")
    return {"ok": True}

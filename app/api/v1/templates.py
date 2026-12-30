"""v1 templates endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ... import templates
from ...api import errors
from ...api.v1.common import ReadPrincipal
from .schemas import TemplateListOut, TemplateOut

router = APIRouter(prefix="/templates", tags=["public_api"])


@router.get("", response_model=TemplateListOut)
async def list_templates(p: ReadPrincipal) -> dict[str, Any]:
    """List available caption styles, layouts and the default."""
    result = templates.all_templates()
    return {
        "templates": [
            {
                "id": t.get("id"),
                "name": t.get("name", ""),
                "look": t.get("look", {}),
            }
            for t in result.get("templates", [])
        ],
        "default": result.get("default"),
        "layouts": result.get("layouts", []),
    }


@router.get("/{tid}", response_model=TemplateOut)
async def get_template(tid: str, p: ReadPrincipal) -> dict[str, Any]:
    """Get one template's details."""
    row = templates.get(tid)
    if not row:
        raise errors.ApiError(404, "not_found", "No such template.")
    return {
        "id": row.get("id"),
        "name": row.get("name", ""),
        "look": row.get("look", {}),
    }

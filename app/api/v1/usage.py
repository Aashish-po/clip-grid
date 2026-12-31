"""v1 usage/introspection endpoint .

Serves ``quotas.snapshot`` directly so introspection agrees with the
enforcement path to within one request and exposes no key material.
"""

from __future__ import annotations

from fastapi import APIRouter

from .. import quotas
from .common import ReadPrincipal
from .schemas import UsageOut

router = APIRouter(prefix="/usage", tags=["public_api"])


@router.get("", response_model=UsageOut)
async def get_usage(p: ReadPrincipal) -> UsageOut:
    """Remaining quota, in-flight concurrency and reset times for this key."""
    return UsageOut(**quotas.snapshot(p.user_id, key_id=p.key_id).model_dump())

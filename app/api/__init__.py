"""Public API v1 package assembly point.

This module owns only the router assembly. No route logic lives here.
"""

from __future__ import annotations

from fastapi import APIRouter

from .v1 import router as v1_router

api_router = APIRouter()
api_router.include_router(v1_router)

__all__ = ["api_router", "v1_router"]

"""Shared guards and helpers for /api/v1 routers .

Every v1 route resolves a KeyPrincipal (bearer key) via deps.quota_guard in the
fixed check order: auth -> scope -> rate -> concurrency -> monthly -> ctx bind.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends

from .. import deps


def guard(scope: str, *, mutating: bool = False) -> Callable[..., Any]:
    """Delegate directly to deps.quota_guard (single enforcement path)."""
    return deps.quota_guard(scope, mutating=mutating)


# Reusable dependency aliases (FastAPI reads the annotation).
ReadPrincipal = Annotated[deps.KeyPrincipal, Depends(guard("read"))]
WritePrincipal = Annotated[
    deps.KeyPrincipal, Depends(guard("write:clips", mutating=True))
]
PublishPrincipal = Annotated[
    deps.KeyPrincipal, Depends(guard("publish", mutating=True))
]
AdminPrincipal = Annotated[deps.KeyPrincipal, Depends(guard("admin"))]

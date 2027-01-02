"""Publish adapter registry.

Populated once from ``CLIPGRID_PUBLISH_ADAPTERS`` (default
``youtube,instagram,tiktok``), validated against known platforms. Unknown names
are logged and ignored.
"""

from __future__ import annotations

import importlib
import logging
import os
from typing import cast

from .base import Platform, PublishAdapter

logger = logging.getLogger(__name__)

_REGISTRY: dict[str, type[PublishAdapter]] = {}
_unused_loaded = False
_unused_loading = False


def reset() -> None:
    """Clear cached registry state (used by tests to re-evaluate env flags)."""
    global _unused_loaded, _unused_loading
    _REGISTRY.clear()
    _unused_loaded = False
    _unused_loading = False


def _x_budget_enabled() -> bool:
    raw = os.environ.get("CLIPGRID_PUBLISH_X_BUDGET_USD", "0")
    try:
        return float(raw) > 0.0
    except (TypeError, ValueError):
        return False


def _load() -> None:
    global _unused_loaded, _unused_loading
    if _unused_loaded or _unused_loading:
        return
    _unused_loading = True
    try:
        loaded: dict[str, type[PublishAdapter]] = {}
        raw = os.environ.get("CLIPGRID_PUBLISH_ADAPTERS", "youtube,instagram,tiktok")
        for name in (n.strip() for n in raw.split(",") if n.strip()):
            try:
                platform = Platform(name)
            except ValueError:
                logger.info("Ignoring unknown publish adapter: %r", name)
                continue
            if platform is Platform.X and not _x_budget_enabled():
                logger.info(
                    "Skipping X adapter: CLIPGRID_PUBLISH_X_BUDGET_USD must be > 0"
                )
                continue
            cls = _import_adapter(platform.value)
            if cls is not None:
                loaded[platform.value] = cls
        _REGISTRY.clear()
        _REGISTRY.update(loaded)
        _unused_loaded = True
    finally:
        _unused_loading = False


def _import_adapter(name: str) -> type[PublishAdapter] | None:
    module_name = f"app.publish.adapters.{name}"
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError:
        logger.info("No adapter module for %r", name)
        return None
    cls_name = "".join(part.capitalize() for part in name.split("_")) + "Adapter"
    cls = getattr(module, cls_name, None)
    if cls is None:
        # Accept common camel-case variants (e.g. YouTubeAdapter).
        for alt in (name.upper() + "Adapter", name.capitalize() + "Adapter"):
            cls = getattr(module, alt, None)
            if cls is not None:
                break
    if cls is None:
        # Fallback: first adapter class in module exposing a platform attribute.
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and obj is not PublishAdapter
                and obj.__name__.endswith("Adapter")
                and hasattr(obj, "platform")
            ):
                cls = cast(type[PublishAdapter], obj)
                break

    if cls is None:
        logger.info("No %s in %s", cls_name, module_name)
        return None
    return cls


def get(platform: str) -> type[PublishAdapter]:
    """Return the adapter class for *platform*, raising KeyError if unknown."""
    _load()
    try:
        return _REGISTRY[platform]
    except KeyError:
        raise KeyError(
            f"No publish adapter registered for {platform!r}. "
            f"Registered: {sorted(_REGISTRY)}"
        ) from None


def all() -> dict[str, type[PublishAdapter]]:
    """Return a copy of the platform name -> adapter class map."""
    _load()
    return dict(_REGISTRY)
